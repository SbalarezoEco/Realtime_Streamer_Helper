"""Pruebas unitarias para el servicio de captura de chat de YouTube."""

import os
import pytest
import asyncio
from unittest.mock import patch, MagicMock
from app.core.state import AppStateManager
from app.services.chat_service import YouTubeChatService
from app.db.database import init_db
from app.db.crud import get_chat_message_count

TEST_CHAT_DB = "test_chat_service.db"


@pytest.fixture(autouse=True)
def cleanup_test_db():
    if os.path.exists(TEST_CHAT_DB):
        try:
            os.remove(TEST_CHAT_DB)
        except Exception:
            pass
    yield
    if os.path.exists(TEST_CHAT_DB):
        try:
            os.remove(TEST_CHAT_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_chat_service_ingestion_and_conditional_persistence():
    """Valida que los mensajes recibidos se añadan a memoria y se guarden en SQLite solo con sesión activa."""
    await init_db(TEST_CHAT_DB)
    state = AppStateManager()
    service = YouTubeChatService(state)

    # Crear datos simulados de pytchat
    mock_item1 = MagicMock()
    mock_item1.author.name = "Viewer_1"
    mock_item1.message = "Primer mensaje de prueba"
    mock_item1.datetime = "2026-10-11 23:00:00"

    mock_chat_instance = MagicMock()
    mock_chat_instance.is_alive.return_value = True
    # Devolver un lote con un mensaje en la primera llamada y luego terminar
    mock_data = MagicMock()
    mock_data.items = [mock_item1]
    mock_chat_instance.get.return_value = mock_data

    with patch("pytchat.create", return_value=mock_chat_instance):
        # 1. Probar captura SIN sesión activa (Modo prueba/pre-stream)
        res = await service.start("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert res["success"] is True
        assert service.is_running is True

        # Dar tiempo para que el bucle asíncrono procese
        await asyncio.sleep(0.1)
        await service.stop()

        # Debe estar en la ventana en memoria
        context = await state.get_recent_chat_context()
        assert len(context) >= 1
        # El autor se guarda con seudónimo, nunca con el nombre visible
        assert context[-1]["autor"].startswith("esp_")
        assert context[-1]["autor"] != "Viewer_1"

        # NO debe haberse guardado en SQLite porque no había sesión activa
        db_count = await get_chat_message_count("sin_sesion", TEST_CHAT_DB)
        assert db_count == 0

        # 2. Ahora iniciar sesión y probar CON sesión activa
        session_id = await state.start_session("sesion_activa_001")
        mock_item2 = MagicMock()
        mock_item2.author.name = "Viewer_2"
        mock_item2.message = "Mensaje durante transmisión oficial"
        mock_item2.datetime = "2026-10-11 23:01:00"
        mock_data.items = [mock_item2]

        # Patch temporal para usar TEST_CHAT_DB
        with patch("app.services.chat_service.save_chat_message") as mock_save:
            await service.start("dQw4w9WgXcQ")
            await asyncio.sleep(0.1)
            await service.stop()

            # Verificar que save_chat_message fue invocado con la sesión activa
            kwargs = mock_save.call_args.kwargs
            assert kwargs["sesion_id"] == "sesion_activa_001"
            assert kwargs["texto"] == "Mensaje durante transmisión oficial"
            assert kwargs["autor"].startswith("esp_") and kwargs["autor"] != "Viewer_2"
