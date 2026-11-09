"""Borrados que persisten y disparos que no emiten contexto caducado.

- «Quitar clave» sobrevive al reinicio aunque la clave siga en el .env.
- Guardar una clave nueva quita esa marca; una instalación nueva sigue usando el .env.
- Si la categoría o el idioma cambian mientras un disparo espera (IA, caché o registro),
  se vuelve a elegir con el contexto nuevo y OBS nunca recibe lo del anterior.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.seed_bank import SEED_BANK
from app.core.state import AppStateManager
from app.db import crud
from app.db.crud import get_provider_configs, get_session_suggestions, update_provider_config
from app.db.database import get_db_connection, init_db
from app.main import create_app
from app.services import trigger_service as ts
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from tests.llm_fakes import FakeProviders, make_router

ENV_KEY = "gsk_ENVKEY_1234567890abcdef"
MANUAL_KEY = "gsk_MANUAL_1234567890abcdef"


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original = settings.database_path
    path = str(tmp_path / "removed.db")
    settings.database_path = path
    yield path
    settings.database_path = original


@pytest.fixture
def env_groq_key():
    settings = get_settings()
    original = settings.groq_api_key
    settings.groq_api_key = ENV_KEY
    yield ENV_KEY
    settings.groq_api_key = original


async def _groq_key(db_file):
    return {p.proveedor: p.api_key for p in await get_provider_configs(db_file)}["groq"]


# --------------------------------------------------------------------------- 1. «Quitar clave»
@pytest.mark.asyncio
async def test_removed_key_stays_removed_after_restart(db_file, env_groq_key):
    await init_db(db_file)
    assert await _groq_key(db_file) == ENV_KEY          # primera vez: se toma del .env

    await update_provider_config("groq", {"api_key": ""}, db_path=db_file)   # «Quitar clave»
    await init_db(db_file)                               # reinicio
    await init_db(db_file)                               # y otro más
    assert await _groq_key(db_file) == ""


@pytest.mark.asyncio
async def test_removed_key_via_api_is_not_reloaded_on_restart(db_file, env_groq_key):
    """Recorrido real: PATCH con borrar_clave, reinicio de la app y Groq sigue sin clave."""
    await init_db(db_file)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.patch("/api/config/providers/groq", json={"borrar_clave": True})
        assert res.status_code == 200

    await init_db(db_file)
    restarted = create_app()
    restarted.state.llm_service.apply_saved_configs(await get_provider_configs(db_file))
    groq = {p["id"]: p for p in restarted.state.llm_service.provider_status()}["groq"]
    assert groq["tiene_clave"] is False and groq["estado"] == "sin_clave"
    assert await _groq_key(db_file) == ""


@pytest.mark.asyncio
async def test_saving_a_key_clears_removal_mark(db_file, env_groq_key):
    await init_db(db_file)
    await update_provider_config("groq", {"api_key": ""}, db_path=db_file)
    await update_provider_config("groq", {"api_key": MANUAL_KEY}, db_path=db_file)
    await init_db(db_file)
    assert await _groq_key(db_file) == MANUAL_KEY

    # Volver a quitarla también persiste
    await update_provider_config("groq", {"api_key": ""}, db_path=db_file)
    await init_db(db_file)
    assert await _groq_key(db_file) == ""


@pytest.mark.asyncio
async def test_env_key_added_later_fills_never_removed_provider(db_file):
    """Sin borrado explícito, añadir la clave al .env después sigue funcionando como antes."""
    settings = get_settings()
    original = settings.groq_api_key
    try:
        settings.groq_api_key = ""
        await init_db(db_file)
        assert await _groq_key(db_file) == ""
        settings.groq_api_key = ENV_KEY
        await init_db(db_file)
        assert await _groq_key(db_file) == ENV_KEY
    finally:
        settings.groq_api_key = original


@pytest.mark.asyncio
async def test_existing_table_without_column_is_migrated(db_file, env_groq_key):
    async with get_db_connection(db_file) as db:
        await db.execute(
            "CREATE TABLE Proveedores_IA (proveedor TEXT PRIMARY KEY, posicion INTEGER NOT NULL, "
            "habilitado INTEGER DEFAULT 1, api_key TEXT DEFAULT '', modelo TEXT DEFAULT '', "
            "pausa_hasta REAL DEFAULT 0, pausa_tipo TEXT DEFAULT '', pausa_detalle TEXT DEFAULT '', "
            "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"
        )
        await db.commit()
    await init_db(db_file)
    assert await _groq_key(db_file) == ENV_KEY
    await update_provider_config("groq", {"api_key": ""}, db_path=db_file)
    await init_db(db_file)
    assert await _groq_key(db_file) == ""


# --------------------------------------------------------------------------- 2. disparo y contexto
def _trigger(state, llm, db_file, wait=0.3):
    ws = AsyncMock()
    trigger = TriggerService(
        state_manager=state, llm_service=llm, validator_service=MagicMock(spec=ValidatorService),
        ws_manager=ws, db_path=db_file, ai_wait_seconds=wait,
    )
    return trigger, ws


def _pool(category, viewers=0):
    return SEED_BANK[category]["ancla_narrativa" if viewers <= 1 else "rompehielos"]


async def _session(db_file, session_id):
    await init_db(db_file)
    # La caché sirve «gaming_general» como genérico para cualquier categoría; sin ella, el texto
    # sale del banco semilla, que sí es propio de cada categoría y permite saber cuál se usó.
    async with get_db_connection(db_file) as db:
        await db.execute("DELETE FROM Sugerencias_Cache_Local;")
        await db.commit()
    state = AppStateManager()
    state.set_suggestion_context("gaming_general", "es")
    await state.start_session(session_id)
    return state


def _widget_texts(ws):
    return [call.args[0]["texto"] for call in ws.broadcast_to_widgets.await_args_list]


@pytest.mark.asyncio
async def test_category_change_while_waiting_for_ai_reselects(db_file):
    """El caso del informe: la categoría cambia mientras el disparo espera a la IA."""
    state = await _session(db_file, "s_espera")
    never = asyncio.Event()

    async def stuck_groq(request):
        await never.wait()

    llm = make_router(["groq"], fake=FakeProviders({"groq": stuck_groq}))
    trigger, ws = _trigger(state, llm, db_file)

    pending = asyncio.create_task(trigger.fire_trigger(language="es"))
    await asyncio.sleep(0.05)                                   # el disparo ya espera a la IA
    assert state.set_suggestion_context("gaming_story", None)  # el usuario cambia la categoría
    event = await asyncio.wait_for(pending, timeout=5)

    assert event is not None
    assert event["texto"] in _pool("gaming_story")
    assert event["texto"] not in _pool("gaming_general")
    assert _widget_texts(ws) == [event["texto"]]               # OBS solo recibe la nueva
    rows = await get_session_suggestions("s_espera", db_path=db_file)
    assert [r.texto_sugerencia for r in rows] == [event["texto"]]
    assert state.active_suggestion["texto"] == event["texto"]
    await trigger.stop()


@pytest.mark.asyncio
async def test_language_change_during_cache_lookup_is_not_reverted(db_file, monkeypatch):
    state = await _session(db_file, "s_cache")
    llm = make_router(["groq"], keys={"groq": ""}, fake=FakeProviders())   # sin IA: caché/semilla
    trigger, ws = _trigger(state, llm, db_file)
    real_lookup = crud.get_next_cached_suggestion
    calls = []

    async def lookup(categoria, tipo_sugerencia, db_path=None):
        calls.append(categoria)
        text = await real_lookup(categoria=categoria, tipo_sugerencia=tipo_sugerencia, db_path=db_path)
        if len(calls) == 1:
            state.set_suggestion_context("just_chatting", "en")     # cambia durante la consulta
        return text

    monkeypatch.setattr(ts, "get_next_cached_suggestion", lookup)
    event = await trigger.fire_trigger(language="es")

    assert calls == ["gaming_general", "just_chatting"]
    assert event["texto"] in _pool("just_chatting")
    assert state.suggestion_language == "en"                     # el reintento no vuelve a «es»
    assert _widget_texts(ws) == [event["texto"]]
    await trigger.stop()


@pytest.mark.asyncio
async def test_change_during_registry_save_deletes_stale_row(db_file, monkeypatch):
    state = await _session(db_file, "s_registro")
    llm = make_router(["groq"], keys={"groq": ""}, fake=FakeProviders())
    trigger, ws = _trigger(state, llm, db_file)
    real_save = crud.save_suggestion
    saved = []

    async def save(**kwargs):
        sug_id = await real_save(**kwargs)
        saved.append(kwargs["texto_sugerencia"])
        if len(saved) == 1:
            state.set_suggestion_context("creative_tech", None)
        return sug_id

    monkeypatch.setattr(ts, "save_suggestion", save)
    event = await trigger.fire_trigger(language="es")

    assert len(saved) == 2 and saved[0] in _pool("gaming_general")
    assert event["texto"] in _pool("creative_tech")
    rows = await get_session_suggestions("s_registro", db_path=db_file)
    assert [r.texto_sugerencia for r in rows] == [event["texto"]]   # la fila caducada se borró
    assert _widget_texts(ws) == [event["texto"]]
    await trigger.stop()


@pytest.mark.asyncio
async def test_context_changing_on_every_attempt_emits_nothing(db_file, monkeypatch):
    state = await _session(db_file, "s_inestable")
    llm = make_router(["groq"], keys={"groq": ""}, fake=FakeProviders())
    trigger, ws = _trigger(state, llm, db_file)
    categories = iter(["gaming_story", "just_chatting", "creative_tech", "gaming_competitive"])

    async def lookup(categoria, tipo_sugerencia, db_path=None):
        state.set_suggestion_context(next(categories), None)
        return None

    monkeypatch.setattr(ts, "get_next_cached_suggestion", lookup)
    event = await trigger.fire_trigger(language="es")

    assert event is None
    ws.broadcast_to_widgets.assert_not_awaited()
    assert await get_session_suggestions("s_inestable", db_path=db_file) == []
    assert state.active_suggestion is None and state.is_evaluating_validation is False
    await trigger.stop()
