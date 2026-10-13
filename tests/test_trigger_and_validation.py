"""Pruebas unitarias para el Gatillo Dual y la ventana de validación de 30 segundos."""

import os
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock
from app.core.state import AppStateManager
from app.services.audio_service import AudioService
from app.services.whisper_service import AcousticTranscriptionService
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
async def test_trigger_fire_and_validation_workflow():
    """Valida la emisión de sugerencia por el gatillo y la posterior evaluación semántica."""
    await init_db(TEST_TRIGGER_DB)
    state = AppStateManager()
    session_id = await state.start_session("stream_test_eval")

    # Mocks de servicios
    audio_service = AudioService(state_manager=state)
    import numpy as np
    audio_service.get_buffered_audio = MagicMock(return_value=np.ones(16000, dtype=np.float32))
    whisper_service = AcousticTranscriptionService()
    llm_service = LLMService(api_key="")
    ws_manager = MagicMock()
    ws_manager.broadcast_to_widgets = AsyncMock()
    ws_manager.broadcast_to_dashboards = AsyncMock()

    # Configurar Validator con ventana reducida de 1s para tests veloces
    validator = ValidatorService(
        state_manager=state,
        audio_service=audio_service,
        whisper_service=whisper_service,
        llm_service=llm_service,
        ws_manager=ws_manager,
        validation_window_seconds=1,  # 1 segundo para prueba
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

    # Simular que el streamer dice algo tras la sugerencia
    streamer_said = "Oigan chicos, esta nueva armadura me parece genial"
    whisper_service.transcribe_audio = AsyncMock(return_value=streamer_said)
    llm_service.compute_similarity = AsyncMock(return_value=0.85)

    # 1. Disparar el gatillo
    trigger_res = await trigger.fire_trigger(language="es")
    assert trigger_res is not None
    assert trigger_res["event"] == "nueva_sugerencia"
    assert trigger_res["id"] > 0

    # Verificar que se emitió al widget de OBS
    ws_manager.broadcast_to_widgets.assert_called_once()

    # 2. Esperar a que la ventana de validación (1s) culmine
    await asyncio.sleep(1.2)

    # 3. Verificar que se registró la validación en SQLite
    val = await get_validation_by_suggestion_id(trigger_res["id"], TEST_TRIGGER_DB)
    assert val is not None
    assert val.texto_transcrito == streamer_said
    assert val.estado in ("Aceptada", "Ignorada")
    assert val.score_similitud > 0.0
