"""Pruebas unitarias para la capa de persistencia asíncrona SQLite."""

import os
import pytest
from app.db.database import init_db, get_db_connection
from app.db.crud import (
    get_user_config,
    update_user_config,
    save_chat_message,
    get_recent_chat_messages,
    get_chat_message_count,
    save_suggestion,
    get_session_suggestions,
    save_validation,
    get_validation_by_suggestion_id,
    get_session_metrics
)

TEST_DB = "test_streamer_helper.db"


@pytest.fixture(autouse=True)
def cleanup_test_db():
    """Limpia el archivo de base de datos de pruebas antes y después de cada test."""
    if os.path.exists(TEST_DB):
        try:
            os.remove(TEST_DB)
        except Exception:
            pass
    yield
    if os.path.exists(TEST_DB):
        try:
            os.remove(TEST_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_init_db_creates_tables_and_seed():
    """Verifica la creación automática de tablas y del registro de configuración inicial."""
    await init_db(TEST_DB)

    async with get_db_connection(TEST_DB) as db:
        # Verificar tablas creadas
        async with db.execute("SELECT name FROM sqlite_master WHERE type='table';") as cursor:
            tables = [row["name"] for row in await cursor.fetchall()]
            assert "Configuracion_Usuario" in tables
            assert "Log_Chat" in tables
            assert "Registro_Sugerencias_LLM" in tables
            assert "Validacion_Desempeno_IA" in tables

    # Verificar que el seed inicial de configuración se creó
    config = await get_user_config(TEST_DB)
    assert config.id is not None
    assert config.tiempo_inactividad_chat == 45
    assert config.modo_audio == "performance"


@pytest.mark.asyncio
async def test_init_db_is_idempotent():
    """Comprueba que llamar a init_db varias veces no borre ni duplique la configuración."""
    await init_db(TEST_DB)
    # Modificar configuración
    await update_user_config({"tiempo_inactividad_chat": 99}, TEST_DB)
    
    # Re-inicializar
    await init_db(TEST_DB)
    config = await get_user_config(TEST_DB)
    # El valor debe persistir
    assert config.tiempo_inactividad_chat == 99


@pytest.mark.asyncio
async def test_user_config_crud():
    """Prueba actualización selectiva de la configuración."""
    await init_db(TEST_DB)

    updated = await update_user_config({
        "api_key": "AIzaSy_test_123",
        "idioma": "en",
        "sonido_notificacion": False,
        "auto_finalizar_stream": True
    }, TEST_DB)

    assert updated.api_key == "AIzaSy_test_123"
    assert updated.idioma == "en"
    assert updated.sonido_notificacion is False
    assert updated.auto_finalizar_stream is True


@pytest.mark.asyncio
async def test_chat_sliding_window_crud():
    """Prueba la inserción de mensajes y consulta de ventana deslizante."""
    await init_db(TEST_DB)
    session_id = "session_test_01"

    # Insertar 5 mensajes
    for i in range(5):
        await save_chat_message(session_id, f"User_{i}", f"Mensaje número {i}", TEST_DB)

    count = await get_chat_message_count(session_id, TEST_DB)
    assert count == 5

    # Obtener los 3 más recientes en orden cronológico
    recent = await get_recent_chat_messages(session_id, limit=3, db_path=TEST_DB)
    assert len(recent) == 3
    assert recent[0].texto == "Mensaje número 2"
    assert recent[1].texto == "Mensaje número 3"
    assert recent[2].texto == "Mensaje número 4"


@pytest.mark.asyncio
async def test_suggestion_and_validation_workflow():
    """Prueba el ciclo completo de registro de sugerencia y validación semántica."""
    await init_db(TEST_DB)
    session_id = "session_test_02"

    # Guardar sugerencia emitida
    sug_id = await save_suggestion(
        sesion_id=session_id,
        texto_sugerencia="Pregunta a la audiencia sobre su juego favorito",
        espectadores=5,
        tokens_usados=42,
        tipo_sugerencia="rompehielos",
        db_path=TEST_DB
    )
    assert sug_id > 0

    # Guardar validación semántica
    val_id = await save_validation(
        sugerencia_id=sug_id,
        texto_transcrito="Oigan chicos, ¿cuál es su juego favorito de todos los tiempos?",
        score_similitud=0.88,
        estado="Correspondencia alta",
        db_path=TEST_DB
    )
    assert val_id > 0

    # Consultar validación
    val = await get_validation_by_suggestion_id(sug_id, TEST_DB)
    assert val is not None
    assert val.estado == "Correspondencia alta"
    assert val.score_similitud == 0.88

    # Verificar métricas de sesión
    metrics = await get_session_metrics(session_id, TEST_DB)
    assert metrics["total_sugerencias"] == 1
    assert metrics["total_correspondencia_alta"] == 1
    assert metrics["total_correspondencia_baja"] == 0
    assert metrics["correspondencia_estimada_alta_pct"] == 100.0
    assert metrics["total_tokens"] == 42
