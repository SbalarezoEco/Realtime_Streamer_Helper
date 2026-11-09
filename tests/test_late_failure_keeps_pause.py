"""Un fallo tardío no acorta una pausa vigente más larga.

Secuencia: un lote queda pendiente; se cambia la categoría y se pide otro con la misma clave y
modelo; el nuevo recibe 429 con Retry-After de cinco horas; luego el lote viejo termina por
timeout. La pausa de cinco horas (y su motivo) debe seguir en memoria y en SQLite.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.core.state import AppStateManager
from app.db.crud import get_provider_configs, save_provider_pause, update_provider_config
from app.db.database import init_db
from app.services import llm_providers as lp
from app.services.llm_service import LLMService
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from tests.llm_fakes import FakeClock, FakeProviders, error, make_router, ok

KEY = "gsk_SAMEKEY_1234567890abcdef"
RETRY_AFTER = 18000  # cinco horas


def _held_timeout_after_429():
    """1.ª petición: espera a `release` y acaba en timeout. 2.ª: 429 de 5 h. Resto: bien."""
    release = asyncio.Event()
    first_sent = asyncio.Event()
    calls = {"n": 0}

    async def behave(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            first_sent.set()
            await release.wait()
            raise httpx.ReadTimeout("timeout", request=request)
        if calls["n"] == 2:
            return error(429, "Rate limit reached", headers={"retry-after": str(RETRY_AFTER)})
        return ok("groq")

    return behave, release, first_sent


@pytest.mark.asyncio
async def test_old_batch_timeout_keeps_later_long_429_pause(tmp_path):
    db_file = str(tmp_path / "pause.db")
    await init_db(db_file)
    await update_provider_config("groq", {"api_key": KEY}, db_file)

    behave, release, first_sent = _held_timeout_after_429()
    fake = FakeProviders({"groq": behave})
    clock = FakeClock()
    llm = make_router(["groq"], keys={"groq": KEY}, fake=fake, clock=clock)
    llm.set_pause_persistence(
        lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, db_file, **guard)
    )
    state = AppStateManager()
    state.set_suggestion_context("gaming_general", "es")
    trigger = TriggerService(
        state_manager=state, llm_service=llm, validator_service=MagicMock(spec=ValidatorService),
        ws_manager=AsyncMock(), db_path=db_file, ai_wait_seconds=0.1,
    )

    old_refill = trigger.ensure_refill()
    await asyncio.wait_for(first_sent.wait(), 2)              # el lote viejo ya salió
    assert state.set_suggestion_context("gaming_story", None)  # cambio de categoría
    new_refill = trigger.ensure_refill()
    assert new_refill is not old_refill

    assert await asyncio.wait_for(new_refill, 2) is False      # 429: cinco horas de pausa
    expected_until = clock.now + RETRY_AFTER
    long_kind = llm._health["groq"].pause_type
    long_detail = llm._health["groq"].pause_detail
    assert long_kind.startswith(lp.LIMITE)

    clock.advance(5)
    release.set()                                              # el viejo termina por timeout
    assert await asyncio.wait_for(old_refill, 2) is False
    assert fake.calls_to("groq") == 2

    # Memoria: sigue la pausa larga con su motivo; el timeout solo queda como último error
    health = llm._health["groq"]
    assert health.paused_until == pytest.approx(expected_until, abs=1)
    assert health.pause_type == long_kind and health.pause_detail == long_detail
    assert health.consecutive_failures == 2
    assert "sin respuesta" in health.last_error
    groq = {p["id"]: p for p in llm.provider_status()}["groq"]
    assert groq["estado"] == "en_pausa" and groq["pausa"]["tipo"] == long_kind

    # SQLite: la fila conserva el vencimiento y el motivo del 429
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert row.pausa_hasta == pytest.approx(expected_until, abs=1)
    assert row.pausa_tipo == long_kind

    # Tras un reinicio se restaura la pausa larga
    restarted = make_router(["groq"], keys={"groq": KEY}, fake=fake, clock=clock)
    restarted.apply_saved_configs(await get_provider_configs(db_file), restore_pauses=True)
    assert restarted._health["groq"].paused_until == pytest.approx(expected_until, abs=1)

    # Ni a los 61 s ni a las 4 h se vuelve a llamar: se respeta el plazo del proveedor
    clock.advance(61)
    assert (await llm.generate_suggestion_batch())["error"]
    clock.advance(4 * 3600)
    assert (await llm.generate_suggestion_batch())["error"]
    assert fake.calls_to("groq") == 2
    # Pasado el Retry-After vuelve a responder y su éxito limpia la pausa
    clock.advance(RETRY_AFTER)
    assert not (await llm.generate_suggestion_batch()).get("error")
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert row.pausa_hasta == 0 and row.pausa_tipo == ""
    await trigger.stop()


def _llm(clock: FakeClock) -> LLMService:
    return make_router(["groq"], keys={"groq": KEY}, clock=clock)


async def _fail(llm: LLMService, err: lp.ProviderError) -> None:
    provider = llm._providers[0]
    assert await llm._record_failure(provider, err, llm.config_version("groq"))


@pytest.mark.asyncio
async def test_longer_failure_extends_shorter_pause():
    clock = FakeClock()
    llm = _llm(clock)
    await _fail(llm, lp.ProviderError(lp.RED, "sin respuesta"))
    await _fail(llm, lp.ProviderError(lp.LIMITE, "cuota", retry_after=RETRY_AFTER, window="5h"))
    health = llm._health["groq"]
    assert health.paused_until == pytest.approx(clock.now + RETRY_AFTER)
    assert health.pause_type == f"{lp.LIMITE}_5h"


@pytest.mark.asyncio
async def test_expired_pause_is_replaced_by_new_failure():
    clock = FakeClock()
    llm = _llm(clock)
    await _fail(llm, lp.ProviderError(lp.LIMITE, "cuota", retry_after=600))
    clock.advance(601)
    await _fail(llm, lp.ProviderError(lp.RED, "sin respuesta"))
    health = llm._health["groq"]
    assert health.pause_type == lp.RED
    assert health.paused_until == pytest.approx(clock.now + 60)  # 2.º fallo seguido: 60 s


@pytest.mark.asyncio
async def test_late_failure_still_blocks_older_success():
    """Aunque no cambie el plazo, el fallo es más nuevo que los éxitos de peticiones previas."""
    clock = FakeClock()
    llm = _llm(clock)
    provider = llm._providers[0]
    await _fail(llm, lp.ProviderError(lp.LIMITE, "cuota", retry_after=RETRY_AFTER, window="5h"))
    seq_before = llm.health_seq()
    await _fail(llm, lp.ProviderError(lp.RED, "sin respuesta"))
    await llm._record_success(provider, "sugerencias", llm.config_version("groq"), seq_before)
    assert llm._health["groq"].paused_until == pytest.approx(clock.now + RETRY_AFTER)
