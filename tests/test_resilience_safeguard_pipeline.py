"""Pruebas de integración para la arquitectura de salvaguarda en 5 capas ante caídas y cuota 429."""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from app.core.state import AppStateManager
from app.services.llm_service import LLMService
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from app.db.database import init_db
from app.db.crud import get_next_cached_suggestion, save_cached_suggestions
from tests.llm_fakes import FakeProviders, make_router, error


@pytest.mark.asyncio
async def test_safeguard_layer1_dynamic_buffer_serving(tmp_path):
    """Valida que si el búfer en memoria tiene sugerencias, las entregue al instante (0 RPD)."""
    db_file = str(tmp_path / "test_pipeline.db")
    await init_db(db_file)

    state = AppStateManager()
    await state.start_session("session_buffer_test")
    state.concurrent_viewers = 0  # Solo mode

    # Pre-cargar búfer
    state.add_buffered_suggestions("ancla_narrativa", ["Ancla Precargada Número 1"])

    llm_service = LLMService(api_key="")
    validator_mock = MagicMock(spec=ValidatorService)
    validator_mock.start_validation = MagicMock()
    ws_mock = AsyncMock()

    trigger = TriggerService(
        state_manager=state,
        llm_service=llm_service,
        validator_service=validator_mock,
        ws_manager=ws_mock,
        db_path=db_file
    )

    event = await trigger.fire_trigger(language="es")
    assert event is not None
    assert event["texto"] == "Ancla Precargada Número 1"
    assert event["fuente"] == "buffer_dinamico"
    assert state.get_buffer_counts()["ancla_narrativa"] == 0
    validator_mock.start_validation.assert_called_once()


@pytest.mark.asyncio
async def test_safeguard_layer2_batch_generation_replenishes_buffer(tmp_path):
    """Valida que cuando el búfer se vacía y hay conexión, 1 sola llamada genera un lote de 10."""
    db_file = str(tmp_path / "test_pipeline.db")
    await init_db(db_file)

    state = AppStateManager()
    await state.start_session("session_batch_test")
    state.concurrent_viewers = 5  # Active mode -> Rompehielos

    llm_service = LLMService(api_key="mock_key")
    # Mockear generate_suggestion_batch
    mock_batch = {
        "anclas": ["Ancla Lote 1", "Ancla Lote 2", "Ancla Lote 3"],
        "rompehielos": ["Rompehielos Lote 1", "Rompehielos Lote 2", "Rompehielos Lote 3"],
        "proveedor": "gemini",
        "modelo": "gemini-3.6-flash",
        "is_429": False
    }
    llm_service.generate_suggestion_batch = AsyncMock(return_value=mock_batch)

    validator_mock = MagicMock(spec=ValidatorService)
    ws_mock = AsyncMock()

    trigger = TriggerService(
        state_manager=state,
        llm_service=llm_service,
        validator_service=validator_mock,
        ws_manager=ws_mock,
        db_path=db_file
    )

    event = await trigger.fire_trigger(language="es")
    assert event is not None
    assert event["texto"] == "Rompehielos Lote 1"
    assert event["fuente"] == "gemini_batch"
    assert event["proveedor"] == "gemini"
    assert event["modelo"] == "gemini-3.6-flash"

    # Verificar que el resto de las sugerencias quedaron en el búfer para el resto del stream
    assert state.get_buffer_counts()["rompehielos"] == 2
    assert state.get_buffer_counts()["ancla_narrativa"] == 3

    # Verificar que también se guardaron en la base de datos local
    cached = await get_next_cached_suggestion("gaming_general", "ancla_narrativa", db_path=db_file)
    assert cached is not None


@pytest.mark.asyncio
async def test_safeguard_layer3_provider_pause_on_429_uses_sqlite_cache(tmp_path):
    """Si el único proveedor responde 429 (cuota agotada), queda en pausa y se usa la caché SQLite sin crashear."""
    db_file = str(tmp_path / "test_pipeline.db")
    await init_db(db_file)

    # Insertar una sugerencia previa en la caché local
    await save_cached_suggestions([
        {"categoria": "gaming_general", "tipo_sugerencia": "ancla_narrativa", "texto": "Ancla desde SQLite Cache", "fuente": "sqlite"}
    ], db_path=db_file)

    state = AppStateManager()
    await state.start_session("session_429_test")
    state.concurrent_viewers = 0

    # Gemini responde 429 (cuota agotada) a nivel HTTP
    fake = FakeProviders({"gemini": error(429, "ResourceExhausted: 429 Quota Exceeded", code="RESOURCE_EXHAUSTED")})
    llm_service = make_router(["gemini"], fake=fake)

    validator_mock = MagicMock(spec=ValidatorService)
    ws_mock = AsyncMock()

    trigger = TriggerService(
        state_manager=state,
        llm_service=llm_service,
        validator_service=validator_mock,
        ws_manager=ws_mock,
        db_path=db_file
    )

    event = await trigger.fire_trigger(language="es")
    assert event is not None
    # Solo Gemini queda en pausa por límite de uso (no hay circuito global)
    gemini = {p["id"]: p for p in llm_service.provider_status()}["gemini"]
    assert gemini["estado"] == "en_pausa"
    assert gemini["pausa"]["tipo"].startswith("limite")
    assert not llm_service.has_available_provider()
    # Debe haber servido la sugerencia desde la caché de SQLite
    assert event["fuente"] == "sqlite_cache"
    assert isinstance(event["texto"], str) and len(event["texto"]) > 10


@pytest.mark.asyncio
async def test_safeguard_layer4_cold_seed_bank_at_t_zero():
    """Valida que en t=0 (sin clave, sin conexión, DB vacía), el Banco Semilla Frío responda de inmediato."""
    state = AppStateManager()
    await state.start_session("session_offline_test")
    state.concurrent_viewers = 1

    llm_service = LLMService(api_key="")  # Sin clave
    validator_mock = MagicMock(spec=ValidatorService)
    ws_mock = AsyncMock()

    # Base de datos inexistente / memoria pura
    trigger = TriggerService(
        state_manager=state,
        llm_service=llm_service,
        validator_service=validator_mock,
        ws_manager=ws_mock,
        db_path=":memory:"
    )

    event = await trigger.fire_trigger(language="es")
    assert event is not None
    assert event["fuente"] == "seed_bank_offline"
    assert len(event["texto"]) > 15
    assert event["tipo"] == "ancla_narrativa"
