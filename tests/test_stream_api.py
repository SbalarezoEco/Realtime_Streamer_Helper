"""Pruebas de integración para los endpoints de la API de streaming y chat."""

import os
import pytest
import asyncio
from httpx import AsyncClient, ASGITransport
from unittest.mock import patch, MagicMock
from app.main import create_app
from app.core.config import get_settings
from app.db.database import init_db

TEST_STREAM_DB = "test_stream_api.db"


@pytest.fixture(autouse=True)
def setup_teardown_db():
    settings = get_settings()
    orig = settings.database_path
    settings.database_path = TEST_STREAM_DB
    yield
    settings.database_path = orig
    if os.path.exists(TEST_STREAM_DB):
        try:
            os.remove(TEST_STREAM_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_api_session_lifecycle_flow():
    """Valida los endpoints para iniciar y finalizar sesión de transmisión."""
    await init_db(TEST_STREAM_DB)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Iniciar sesión
        start_res = await client.post("/api/stream/session/start")
        assert start_res.status_code == 200
        start_data = start_res.json()
        assert start_data["success"] is True
        assert "stream_" in start_data["session_id"]

        session_id = start_data["session_id"]

        # 2. Intentar iniciar de nuevo (debe ser idempotente y reportar sesión activa)
        dup_res = await client.post("/api/stream/session/start")
        assert dup_res.status_code == 200
        assert dup_res.json()["session_id"] == session_id

        # 3. Finalizar sesión
        stop_res = await client.post("/api/stream/session/stop")
        assert stop_res.status_code == 200
        assert stop_res.json()["success"] is True
        assert stop_res.json()["session_id"] == session_id


@pytest.mark.asyncio
async def test_api_chat_connect_and_status():
    """Valida el endpoint de conexión al chat de YouTube y consulta de estado."""
    app = create_app()
    transport = ASGITransport(app=app)

    mock_chat = MagicMock()
    mock_chat.is_alive.return_value = True
    mock_chat.get.return_value = MagicMock(items=[])

    with patch("pytchat.create", return_value=mock_chat):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Conectar con URL válida
            connect_res = await client.post(
                "/api/stream/chat/connect",
                json={"url_or_id": "https://www.youtube.com/live/dQw4w9WgXcQ"}
            )
            assert connect_res.status_code == 200
            assert connect_res.json()["video_id"] == "dQw4w9WgXcQ"

            # 2. Consultar estado del chat
            status_res = await client.get("/api/stream/chat/status")
            assert status_res.status_code == 200
            status_data = status_res.json()
            assert status_data["video_id"] == "dQw4w9WgXcQ"
            assert status_data["is_service_running"] is True

            # 3. Desconectar
            disc_res = await client.post("/api/stream/chat/disconnect")
            assert disc_res.status_code == 200


@pytest.mark.asyncio
async def test_api_chat_connect_with_invalid_url():
    """Valida que URLs inválidas o links de canal retornen error 400 amigable."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Enviar enlace de canal
        res = await client.post(
            "/api/stream/chat/connect",
            json={"url_or_id": "https://www.youtube.com/@Streamer"}
        )
        assert res.status_code == 400
        assert "enlace de un canal" in res.json()["detail"]


@pytest.mark.asyncio
async def test_api_test_widget_endpoint():
    """Valida el endpoint /api/stream/widget/test para calibrar OBS Studio."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/stream/widget/test",
            json={
                "texto": "Sugerencia personalizada de prueba para OBS",
                "tipo": "trivia",
                "timeout": 10
            }
        )
        assert res.status_code == 200
        data = res.json()
        assert data["success"] is True
        assert data["event"]["texto"] == "Sugerencia personalizada de prueba para OBS"
        assert data["event"]["tipo"] == "trivia"
        assert data["event"]["timeout"] == 10
