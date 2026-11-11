"""Pruebas unitarias para el Gatillo Dual y la ventana de validación de 30 segundos."""

import os
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock
from app.core.state import AppStateManager
from app.services.llm_service import LLMService
from app.services.validator_service import ValidatorService
from app.services.trigger_service import TriggerService
from app.db.database import init_db
from app.db.crud import get_validation_by_suggestion_id

TEST_TRIGGER_DB = "test_trigger_validation.db"


@pytest.fixture(autouse=True)
def cleanup_test_db():
    if os.path.exists(TEST_TRIGGER_DB):
        try:
            os.remove(TEST_TRIGGER_DB)
        except Exception:
            pass
    yield
    if os.path.exists(TEST_TRIGGER_DB):
        try:
            os.remove(TEST_TRIGGER_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_trigger_fire_and_estimated_correspondence_workflow():
    """Disparo en condición B y cálculo posterior de la correspondencia estimada con la transcripción."""
    await init_db(TEST_TRIGGER_DB)
    state = AppStateManager()
    await state.start_session("stream_test_eval", condition="B")

    llm_service = LLMService(api_key="")  # sin IA: respaldo local
    ws_manager = MagicMock()
    ws_manager.broadcast_to_widgets = AsyncMock()
    ws_manager.broadcast_to_dashboards = AsyncMock()

    validator = ValidatorService(
        state_manager=state,
        llm_service=llm_service,
        ws_manager=ws_manager,
        validation_window_seconds=1,
        similarity_threshold=0.60,
        db_path=TEST_TRIGGER_DB
    )
    trigger = TriggerService(
        state_manager=state,
        llm_service=llm_service,
        validator_service=validator,
        ws_manager=ws_manager,
        db_path=TEST_TRIGGER_DB
    )

    trigger_res = await trigger.fire_trigger()
    assert trigger_res is not None
    assert trigger_res["event"] == "nueva_sugerencia"
    assert trigger_res["id"] > 0
    assert trigger_res["fuente"] in ("cache", "semilla")
    ws_manager.broadcast_to_widgets.assert_called_once()

    # Lo que el creador dice después llega por la transcripción local (no se vuelve a transcribir)
    streamer_said = trigger_res["texto"]
    state.add_transcript_segment(trigger_res["t_emitida"] + 0.1, trigger_res["t_emitida"] + 0.5, streamer_said)

    await asyncio.sleep(1.3)
    val = await get_validation_by_suggestion_id(trigger_res["id"], TEST_TRIGGER_DB)
    assert val is not None
    assert val.texto_transcrito == streamer_said
    assert val.estado == "Correspondencia alta"
    assert val.score_similitud == 1.0
