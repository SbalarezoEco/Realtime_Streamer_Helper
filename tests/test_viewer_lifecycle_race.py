"""Inicio y parada del contador de espectadores sin carreras.

- Dos conexiones simultáneas dejan una sola tarea viva, y desconectar la detiene.
- Una lectura en vuelo al desconectar no restablece espectadores ni el modo comunidad.
- Una lectura del video anterior no pisa la del video nuevo tras reconectar.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.core.state import AppStateManager
from app.services.viewer_service import ViewerCountService


def _live(count: int):
    return {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
        "isLive": True, "originalViewCount": str(count)}}}}]}


async def _settle(rounds: int = 20):
    for _ in range(rounds):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_concurrent_starts_leave_single_stoppable_task():
    state = AppStateManager()
    calls = []

    async def fetch(video_id):
        calls.append(video_id)
        return _live(12)

    service = ViewerCountService(state, ws_manager=AsyncMock(), interval_seconds=0.01, fetcher=fetch)
    await service.start("AAAAAAAAAAA")
    await _settle()

    # Dos reconexiones concurrentes que esperan la cancelación de la misma tarea
    await asyncio.gather(service.start("BBBBBBBBBBB"), service.start("CCCCCCCCCCC"))
    loops = [t for t in asyncio.all_tasks() if t.get_coro().__qualname__.endswith("ViewerCountService._loop")]
    assert len(loops) == 1
    assert service.is_running

    await service.stop()
    await _settle()
    remaining = [t for t in asyncio.all_tasks() if t.get_coro().__qualname__.endswith("ViewerCountService._loop")]
    assert remaining == []

    calls.clear()
    await asyncio.sleep(0.05)
    assert calls == []
    summary = state.get_viewers_summary()
    assert summary["espectadores"] == 0 and summary["modo"] == "solo"
    assert summary["estado"] == "sin_video"


@pytest.mark.asyncio
async def test_inflight_read_after_stop_is_discarded():
    state = AppStateManager()
    started = asyncio.Event()
    release = asyncio.Event()
    ws = AsyncMock()

    async def fetch(video_id):
        started.set()
        await release.wait()
        return _live(50)

    service = ViewerCountService(state, ws_manager=ws, fetcher=fetch)
    service.video_id = "AAAAAAAAAAA"
    manual = asyncio.create_task(service.poll_once("AAAAAAAAAAA"))
    await started.wait()

    await service.stop()
    ws.broadcast_to_dashboards.reset_mock()
    release.set()
    await manual

    summary = state.get_viewers_summary()
    assert summary["espectadores"] == 0 and summary["modo"] == "solo"
    assert summary["estado"] == "sin_video"
    ws.broadcast_to_dashboards.assert_not_called()


@pytest.mark.asyncio
async def test_old_video_read_does_not_overwrite_new_video():
    state = AppStateManager()
    gate = asyncio.Event()

    async def fetch(video_id):
        if video_id == "AAAAAAAAAAA":
            await gate.wait()
            return _live(99)
        return _live(7)

    service = ViewerCountService(state, ws_manager=AsyncMock(), interval_seconds=10, fetcher=fetch)
    stale = asyncio.create_task(service.poll_once("AAAAAAAAAAA"))
    await _settle()

    await service.start("BBBBBBBBBBB")
    await _settle()
    gate.set()
    await stale

    summary = state.get_viewers_summary()
    assert state.viewers_video_id == "BBBBBBBBBBB"
    assert summary["espectadores"] == 7
    await service.stop()
