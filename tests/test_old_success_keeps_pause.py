"""Un éxito de una petición anterior no borra una pausa registrada después.

Secuencia: un lote queda pendiente; se cambia la categoría y se pide otro con la misma clave y
modelo; el nuevo recibe 429 con Retry-After y pausa al proveedor; luego el lote viejo termina
bien. La pausa debe seguir en memoria y en SQLite hasta que pase el tiempo indicado.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.core.state import AppStateManager
from app.db.crud import get_provider_configs, save_provider_pause, update_provider_config
from app.db.database import init_db
from app.services import llm_providers as lp
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from tests.llm_fakes import FakeClock, FakeProviders, error, make_router, ok

KEY = "gsk_SAMEKEY_1234567890abcdef"
RETRY_AFTER = 600


def _held_then_429():
    """1.ª petición: espera a `release` y responde bien. 2.ª: 429 con Retry-After. Resto: bien."""
    release = asyncio.Event()
    first_sent = asyncio.Event()
    calls = {"n": 0}

    async def behave(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            first_sent.set()
            await release.wait()
            return ok("groq")
        if calls["n"] == 2:
            return error(429, "Rate limit reached", headers={"retry-after": str(RETRY_AFTER)})
        return ok("groq")

    return behave, release, first_sent


@pytest.mark.asyncio
async def test_old_batch_success_keeps_later_429_pause(tmp_path):
    db_file = str(tmp_path / "pause.db")
    await init_db(db_file)
    await update_provider_config("groq", {"api_key": KEY}, db_file)

    behave, release, first_sent = _held_then_429()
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

    assert await asyncio.wait_for(new_refill, 2) is False      # 429: groq queda en pausa
    expected_until = clock.now + RETRY_AFTER
    release.set()                                              # ahora termina bien el viejo
    assert await asyncio.wait_for(old_refill, 2) is False      # se descarta por contexto caduco
    assert fake.calls_to("groq") == 2

    # Memoria: la pausa del 429 sigue entera
    groq = {p["id"]: p for p in llm.provider_status()}["groq"]
    assert groq["estado"] == "en_pausa"
    assert groq["pausa"]["tipo"]
    assert groq["pausa"]["hasta"] == pytest.approx(expected_until, abs=1)
    assert not llm.has_available_provider()
    # SQLite: la fila conserva la pausa (sobrevive a un reinicio)
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert row.pausa_hasta == pytest.approx(expected_until, abs=1)
    assert row.pausa_tipo == groq["pausa"]["tipo"]

    # Una petición posterior no sale durante la espera indicada
    assert (await llm.generate_suggestion_batch())["error"]
    assert fake.calls_to("groq") == 2
    # Pasado el Retry-After vuelve a estar disponible y su éxito sí limpia la pausa
    clock.advance(RETRY_AFTER + 1)
    assert llm.has_available_provider()
    assert not (await llm.generate_suggestion_batch()).get("error")
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert row.pausa_hasta == 0 and row.pausa_tipo == ""
    await trigger.stop()


@pytest.mark.asyncio
async def test_success_started_after_pause_still_clears_it():
    """El control no bloquea a las peticiones que salieron después del fallo."""
    clock = FakeClock()
    fake = FakeProviders({"groq": [error(429, "Rate limit", headers={"retry-after": "30"}), ok("groq")]})
    llm = make_router(["groq"], fake=fake, clock=clock)
    assert (await llm.generate_suggestion_batch())["error"]
    clock.advance(31)
    assert not (await llm.generate_suggestion_batch()).get("error")
    health = llm._health["groq"]
    assert health.paused_until == 0 and health.pause_type == "" and health.consecutive_failures == 0


@pytest.mark.asyncio
async def test_slow_test_button_does_not_clear_later_invalid_key_pause():
    """«Probar» que salió antes de un 401 de otra petición no quita esa pausa al volver bien."""
    release = asyncio.Event()
    sent = asyncio.Event()

    async def behave(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models") or request.method == "GET":
            sent.set()
            await release.wait()
            return httpx.Response(200, json={"id": "llama", "data": []})
        return error(401, "Invalid API Key")

    llm = make_router(["groq"], fake=FakeProviders({"groq": behave}))
    probe = asyncio.create_task(llm.check_provider("groq"))
    await asyncio.wait_for(sent.wait(), 2)
    assert (await llm.generate_suggestion_batch())["error"]       # 401 posterior: pausa
    release.set()
    assert (await probe)["ok"] is True
    groq = {p["id"]: p for p in llm.provider_status()}["groq"]
    assert groq["estado"] == "en_pausa" and groq["pausa"]["tipo"] == lp.CLAVE_INVALIDA
