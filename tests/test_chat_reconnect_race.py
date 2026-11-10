"""Reconectar mientras termina una desconexión no detiene el contador nuevo.

`/chat/disconnect` detiene el chat y espera su difusión WebSocket antes de detener los
espectadores. Si en ese hueco entra `/chat/connect` con otro directo, la desconexión
anterior no debe cancelar el contador recién iniciado: ambas rutas comparten un candado
por aplicación y cada transición (chat + espectadores) se aplica completa.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.services.viewer_service import ViewerCountService

OLD_ID = "AAAAAAAAAAA"
NEW_ID = "BBBBBBBBBBB"


def _live(count: int):
    return {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
        "isLive": True, "originalViewCount": str(count)}}}}]}


class _BlockingDisconnectWs:
    """Difusión WebSocket que se queda suspendida en el aviso de chat desconectado."""

    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def broadcast_to_dashboards(self, payload):
        if payload.get("event") == "chat_status" and payload.get("connected") is False:
            self.entered.set()
            await self.release.wait()


def _fake_chat():
    chat = MagicMock()
    chat.is_alive.return_value = True
    chat.get.side_effect = lambda: (time.sleep(0.005), MagicMock(items=[]))[1]
    return chat


@pytest.mark.asyncio
async def test_disconnect_suspended_in_broadcast_does_not_stop_new_viewer_counter():
    app = create_app()
    ws = _BlockingDisconnectWs()
    app.state.chat_service._ws_manager = ws

    fetched = []

    async def fetch(video_id):
        fetched.append(video_id)
        return _live(42 if video_id == NEW_ID else 5)

    viewer = ViewerCountService(app.state.manager, ws_manager=AsyncMock(),
                                interval_seconds=10, fetcher=fetch)
    app.state.viewer_service = viewer

    with patch("pytchat.create", side_effect=lambda **_: _fake_chat()):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post("/api/stream/chat/connect", json={"url_or_id": OLD_ID})
            assert res.status_code == 200
            assert viewer.is_running and viewer.video_id == OLD_ID

            # 1. La desconexión queda suspendida dentro de la difusión del chat
            disconnect = asyncio.create_task(client.post("/api/stream/chat/disconnect"))
            await asyncio.wait_for(ws.entered.wait(), timeout=2)

            # 2. Mientras tanto se conecta otro directo
            connect = asyncio.create_task(
                client.post("/api/stream/chat/connect", json={"url_or_id": NEW_ID})
            )
            await asyncio.sleep(0.05)

            # 3. La desconexión anterior termina después
            ws.release.set()
            disc_res, conn_res = await asyncio.wait_for(asyncio.gather(disconnect, connect), timeout=5)
            assert disc_res.status_code == 200
            assert conn_res.status_code == 200
            assert conn_res.json()["video_id"] == NEW_ID

            for _ in range(20):
                await asyncio.sleep(0)

            # El chat nuevo y su contador siguen activos tras la desconexión anterior
            assert app.state.chat_service.is_running
            assert app.state.chat_service.video_id == NEW_ID
            assert viewer.is_running, "la desconexión anterior detuvo el contador del directo nuevo"
            assert viewer.video_id == NEW_ID
            assert NEW_ID in fetched

            summary = app.state.manager.get_viewers_summary()
            assert app.state.manager.viewers_video_id == NEW_ID
            assert summary["espectadores"] == 42

            await client.post("/api/stream/chat/disconnect")

    assert not viewer.is_running
