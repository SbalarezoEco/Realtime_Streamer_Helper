"""Prueba integral End-to-End (E2E) simulando la experiencia completa de un streamer."""

import os
import pytest
import numpy as np
from unittest.mock import MagicMock, AsyncMock, patch
from httpx import AsyncClient, ASGITransport

from app.main import create_app
from app.core.config import get_settings
from app.db.database import init_db
from app.db.crud import (
    get_session_suggestions,
    get_recent_chat_messages,
    get_chat_message_count,
    save_chat_message,
)

TEST_E2E_DB = "test_e2e_journey.db"


@pytest.fixture(autouse=True)
def setup_teardown_db():
    settings = get_settings()
    orig = settings.database_path
    settings.database_path = TEST_E2E_DB
    yield
    settings.database_path = orig
    if os.path.exists(TEST_E2E_DB):
        try:
            os.remove(TEST_E2E_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_full_streamer_workflow_journey():
    """Simula el flujo completo de un usuario micro-streamer desde la apertura hasta el post-stream."""
    await init_db(TEST_E2E_DB)
    app = create_app()

    # Mocks para servicios de hardware/red física durante la simulación E2E
    app.state.audio_service.get_buffered_audio = MagicMock(
        return_value=np.ones(16000, dtype=np.float32)
    )
    app.state.whisper_service.transcribe_audio = AsyncMock(
        return_value="Totalmente de acuerdo, este tema del juego es muy interesante"
    )
    app.state.llm_service.compute_similarity = AsyncMock(return_value=0.82)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # PASO 1: Streamer abre el Dashboard web
        res_dashboard = await client.get("/config")
        assert res_dashboard.status_code == 200
        assert "Medidor de Combustible" in res_dashboard.text

        # PASO 2: Streamer calibra y guarda su configuración
        config_payload = {
            "tiempo_inactividad_chat": 30,
            "tiempo_inactividad_voz": 10,
            "cooldown_segundos": 45,
            "umbral_ruido": 0.025,
            "idioma": "es",
            "sonido_notificacion": True
        }
        res_config = await client.put("/api/config", json=config_payload)
        assert res_config.status_code == 200
        assert res_config.json()["success"] is True

        # PASO 3: Streamer verifica el Medidor de Combustible
        res_fuel = await client.get("/api/config/fuel-meter")
        assert res_fuel.status_code == 200
        fuel_data = res_fuel.json()
        # Solo cuenta el silencio de voz (10 s) y el cooldown (45 s): el chat ya no es condición
        assert fuel_data["intervalo_minimo_entre_sugerencias_segundos"] == 45
        assert fuel_data["llamadas_ia_por_hora_estimadas"] > 0

        # PASO 4: Streamer calibra OBS Studio con una sugerencia de prueba
        res_test_widget = await client.post(
            "/api/stream/widget/test",
            json={"texto": "Probando widget en OBS", "tipo": "rompehielos", "timeout": 15}
        )
        assert res_test_widget.status_code == 200
        assert res_test_widget.json()["success"] is True

        # PASO 5: Streamer inicia sesión de directo oficial
        res_start = await client.post("/api/stream/session/start")
        assert res_start.status_code == 200
        session_id = res_start.json()["session_id"]
        assert "stream_" in session_id

        # PASO 6: Se reciben mensajes de chat de la audiencia
        await app.state.manager.add_chat_message("Espectador_1", "¡Hola streamer, buen directo!")
        await save_chat_message(session_id, "Espectador_1", "¡Hola streamer, buen directo!", TEST_E2E_DB)

        await app.state.manager.add_chat_message("Espectador_2", "¿Qué juego jugarás luego?")
        await save_chat_message(session_id, "Espectador_2", "¿Qué juego jugarás luego?", TEST_E2E_DB)

        chat_count = await get_chat_message_count(session_id, TEST_E2E_DB)
        assert chat_count == 2
        recent_msgs = await get_recent_chat_messages(session_id, limit=10, db_path=TEST_E2E_DB)
        assert len(recent_msgs) == 2

        # PASO 7: Ocurre un momento de silencio y se dispara una sugerencia
        res_trigger = await client.post("/api/stream/session/trigger-now")
        assert res_trigger.status_code == 200
        sug_data = res_trigger.json()
        assert sug_data["success"] is True
        assert "sugerencia" in sug_data
        suggestion_id = sug_data["sugerencia"]["id"]

        # Verificar que la sugerencia se persistió en SQLite
        suggestions = await get_session_suggestions(session_id, TEST_E2E_DB)
        assert len(suggestions) >= 1
        assert suggestions[0].id == suggestion_id

        # PASO 8: Streamer finaliza su transmisión
        res_stop = await client.post("/api/stream/session/stop")
        assert res_stop.status_code == 200
        assert res_stop.json()["session_id"] == session_id

        # PASO 9: Streamer solicita el análisis post-stream
        res_analysis = await client.post(
            "/api/stream/session/analyze",
            json={"session_id": session_id}
        )
        assert res_analysis.status_code == 200
        analysis_data = res_analysis.json()
        assert analysis_data["success"] is True
        assert "metricas_clave" in analysis_data["data"]
        assert analysis_data["data"]["metricas_clave"]["total_chat_mensajes"] == 2
        assert analysis_data["data"]["metricas_clave"]["total_sugerencias"] >= 1
        assert "markdown_completo" in analysis_data["data"]
        assert len(analysis_data["data"]["markdown_completo"]) > 100
