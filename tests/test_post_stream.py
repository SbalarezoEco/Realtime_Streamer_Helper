"""Pruebas unitarias para el servicio de análisis post-stream."""

import os
import pytest
from app.services.llm_service import LLMService
from app.services.post_stream_service import PostStreamService
from app.db.database import init_db
from app.db.crud import save_chat_message, save_suggestion, save_validation

TEST_POST_DB = "test_post_stream.db"


@pytest.fixture(autouse=True)
def cleanup_test_db():
    if os.path.exists(TEST_POST_DB):
        try:
            os.remove(TEST_POST_DB)
        except Exception:
            pass
    yield
    if os.path.exists(TEST_POST_DB):
        try:
            os.remove(TEST_POST_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_post_stream_empty_session():
    """Valida el reporte cuando la sesión no tuvo mensajes ni sugerencias."""
    await init_db(TEST_POST_DB)
    llm = LLMService(api_key="")
    service = PostStreamService(llm)

    report = await service.generate_analysis("sesion_vacia_123", TEST_POST_DB)
    assert report["session_id"] == "sesion_vacia_123"
    assert "sin actividad" in report["resumen_ejecutivo"]
    assert report["metricas_clave"]["total_sugerencias"] == 0
    assert len(report["consejos_retencion"]) >= 1
    assert "markdown_completo" in report


@pytest.mark.asyncio
async def test_post_stream_populated_session():
    """Valida el análisis post-stream en una sesión con chat y sugerencias evaluadas."""
    await init_db(TEST_POST_DB)
    session_id = "stream_session_real_01"

    # Insertar mensajes de chat
    await save_chat_message(session_id, "Viewer_A", "¡Hola streamer!", TEST_POST_DB)
    await save_chat_message(session_id, "Viewer_B", "Buena jugada", TEST_POST_DB)

    # Insertar sugerencia y validación
    sug_id = await save_suggestion(
        sesion_id=session_id,
        texto_sugerencia="Pregunta qué juego prefieren ver después",
        espectadores=12,
        tokens_usados=40,
        tipo_sugerencia="rompehielos",
        db_path=TEST_POST_DB
    )

    await save_validation(
        sugerencia_id=sug_id,
        texto_transcrito="Oigan, ¿qué juego quieren que juguemos en el siguiente directo?",
        score_similitud=0.85,
        estado="Correspondencia alta",
        db_path=TEST_POST_DB
    )

    llm = LLMService(api_key="")
    service = PostStreamService(llm)

    report = await service.generate_analysis(session_id, TEST_POST_DB)
    assert report["session_id"] == session_id
    assert report["metricas_clave"]["total_chat_mensajes"] == 2
    assert report["metricas_clave"]["total_sugerencias"] == 1
    assert report["metricas_clave"]["total_correspondencia_alta"] == 1
    assert report["metricas_clave"]["correspondencia_estimada_alta_pct"] == 100.0
    assert len(report["consejos_retencion"]) >= 2
    assert len(report["areas_mejora"]) >= 2
    assert "# 📊 Reporte Post-Stream" in report["markdown_completo"]
