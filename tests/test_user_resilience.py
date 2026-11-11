"""Pruebas de resiliencia y casos de uso de usuarios no técnicos."""

import os
import pytest
from app.db.database import init_db
from app.db.crud import (
    update_user_config,
    save_chat_message,
    get_recent_chat_messages,
    get_session_metrics,
)

RESILIENCE_DB = "test_resilience.db"


@pytest.fixture(autouse=True)
def cleanup_db():
    if os.path.exists(RESILIENCE_DB):
        try:
            os.remove(RESILIENCE_DB)
        except Exception:
            pass
    yield
    if os.path.exists(RESILIENCE_DB):
        try:
            os.remove(RESILIENCE_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_unicode_and_emojis_in_chat_and_suggestions():
    """Valida que mensajes con emojis, acentos o caracteres especiales no rompan SQLite."""
    await init_db(RESILIENCE_DB)
    session_id = "stream_emoji_test"

    complex_message = "¡Qué buena jugada! 🔥🔥🔥 🎮 Let's go! (っ◕‿◕)っ"
    msg_id = await save_chat_message(session_id, "Gamer_Pro_👑", complex_message, RESILIENCE_DB)
    assert msg_id > 0

    messages = await get_recent_chat_messages(session_id, limit=5, db_path=RESILIENCE_DB)
    assert len(messages) == 1
    assert messages[0].autor == "Gamer_Pro_👑"
    assert messages[0].texto == complex_message


@pytest.mark.asyncio
async def test_session_metrics_with_zero_data():
    """Asegura que pedir métricas de una sesión sin sugerencias no cause división por cero ni errores."""
    await init_db(RESILIENCE_DB)
    metrics = await get_session_metrics("sesion_inexistente", RESILIENCE_DB)

    assert metrics["total_sugerencias"] == 0
    assert metrics["correspondencia_estimada_alta_pct"] == 0.0
    assert metrics["promedio_correspondencia_estimada"] == 0.0


@pytest.mark.asyncio
async def test_unsupported_fields_ignored_in_config_update():
    """Asegura que si el usuario envía campos adicionales desconocidos en el formulario web, se ignoren sin fallar."""
    await init_db(RESILIENCE_DB)
    config = await update_user_config({
        "tiempo_inactividad_chat": 60,
        "campo_fantasma_inventado": "valor_invalido",
        "hacker_injection": "1; DROP TABLE Configuracion_Usuario;"
    }, RESILIENCE_DB)

    assert config.tiempo_inactividad_chat == 60
