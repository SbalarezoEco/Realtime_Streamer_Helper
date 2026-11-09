"""Pruebas de integración para los endpoints de configuración y medidor de combustible."""

import os
import pytest
import asyncio
from httpx import AsyncClient, ASGITransport
from app.main import create_app
from app.core.config import get_settings
from app.db.database import init_db

TEST_CONFIG_API_DB = "test_config_api.db"


@pytest.fixture(autouse=True)
def setup_teardown_db():
    settings = get_settings()
    orig = settings.database_path
    settings.database_path = TEST_CONFIG_API_DB
    yield
    settings.database_path = orig
    if os.path.exists(TEST_CONFIG_API_DB):
        try:
            os.remove(TEST_CONFIG_API_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_get_and_update_configuration_api():
    """Valida lectura y actualización de configuración mediante la API REST."""
    await init_db(TEST_CONFIG_API_DB)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Obtener configuración
        get_res = await client.get("/api/config")
        assert get_res.status_code == 200
        get_data = get_res.json()
        assert "config" in get_data
        assert "has_api_key" in get_data

        # 2. Actualizar configuración
        update_payload = {
            "tiempo_inactividad_chat": 50,
            "tiempo_inactividad_voz": 20,
            "cooldown_segundos": 90,
            "idioma": "en",
            "sonido_notificacion": False
        }
        put_res = await client.put("/api/config", json=update_payload)
        assert put_res.status_code == 200
        put_data = put_res.json()
        assert put_data["success"] is True
        assert put_data["config"]["tiempo_inactividad_chat"] == 50
        assert put_data["config"]["idioma"] == "en"


@pytest.mark.asyncio
async def test_audio_devices_and_fuel_meter_api():
    """Valida los endpoints /api/config/audio-devices y /api/config/fuel-meter."""
    await init_db(TEST_CONFIG_API_DB)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Dispositivos de audio
        devices_res = await client.get("/api/config/audio-devices")
        assert devices_res.status_code == 200
        dev_data = devices_res.json()
        assert "devices" in dev_data
        assert "total" in dev_data

        # 2. Medidor de combustible
        fuel_res = await client.get("/api/config/fuel-meter")
        assert fuel_res.status_code == 200
        fuel_data = fuel_res.json()
        assert "intervalo_minimo_entre_sugerencias_segundos" in fuel_data
        assert "llamadas_ia_por_hora_estimadas" in fuel_data
        assert fuel_data["llamadas_ia_por_hora_estimadas"] > 0
        # Ya no se asume una cuota fija gratuita de Gemini
        assert "limite_diario_solicitudes" not in fuel_data
        assert "modo_salvaguarda" in fuel_data


@pytest.mark.asyncio
async def test_manual_trigger_and_post_stream_analysis_api():
    """Valida los endpoints para forzar sugerencia manual y solicitar análisis post-stream."""
    await init_db(TEST_CONFIG_API_DB)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Iniciar sesión
        start_res = await client.post("/api/stream/session/start")
        assert start_res.status_code == 200
        session_id = start_res.json()["session_id"]

        # 2. Disparar sugerencia manual a demanda
        trigger_res = await client.post("/api/stream/session/trigger-now")
        assert trigger_res.status_code == 200
        trig_data = trigger_res.json()
        assert trig_data["success"] is True
        assert "sugerencia" in trig_data
        assert trig_data["sugerencia"]["event"] == "nueva_sugerencia"

        # 3. Solicitar análisis post-stream de la sesión
        analyze_res = await client.post(
            "/api/stream/session/analyze",
            json={"session_id": session_id}
        )
        assert analyze_res.status_code == 200
        analyze_data = analyze_res.json()
        assert analyze_data["success"] is True
        assert "data" in analyze_data
        assert analyze_data["data"]["session_id"] == session_id
        assert "resumen_ejecutivo" in analyze_data["data"]

        # 4. Detener sesión para liberar recursos
        await client.post("/api/stream/session/stop")


@pytest.mark.asyncio
async def test_stream_category_is_saved_and_clears_ai_buffer():
    """La categoría del stream se guarda, se relee y vacía el búfer de IA (ya no aplica)."""
    await init_db(TEST_CONFIG_API_DB)
    app = create_app()
    app.state.manager.add_buffered_suggestions("ancla_narrativa", ["Idea de otra categoría"], proveedor="groq")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.put("/api/config", json={"categoria_stream": "gaming_story"})
        assert res.json()["config"]["categoria_stream"] == "gaming_story"
        assert (await client.get("/api/config")).json()["config"]["categoria_stream"] == "gaming_story"
    assert app.state.manager.stream_category == "gaming_story"
    assert app.state.manager.get_buffer_counts()["ancla_narrativa"] == 0
