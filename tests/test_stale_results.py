"""Resultados obsoletos: nada que llegue tarde debe pisar el estado actual.

- Un fallo de la clave anterior no pausa la clave recién guardada (ni en memoria ni en SQLite).
- Directo terminado u oculto ponen el contador a 0; un error de red conserva el último valor.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.state import AppStateManager
from app.db.crud import get_provider_configs, save_provider_pause, update_provider_config
from app.db.database import get_db_connection, init_db
from app.main import create_app
from app.services import llm_providers as lp
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from app.services.viewer_service import ViewerCountService
from tests.llm_fakes import FakeProviders, error, make_router, ok

OLD_KEY = "gsk_OLDKEY_1234567890abcdef"
NEW_KEY = "gsk_NEWKEY_1234567890abcdef"


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original = settings.database_path
    path = str(tmp_path / "stale.db")
    settings.database_path = path
    yield path
    settings.database_path = original


def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# --------------------------------------------------------------------------- 1. salud por versión
@pytest.mark.asyncio
async def test_old_key_failure_does_not_pause_new_key_in_memory():
    release = asyncio.Event()

    async def slow_401(request):
        await release.wait()
        return error(401, "Invalid API Key")

    fake = FakeProviders({"groq": slow_401})
    router = make_router(["groq"], keys={"groq": OLD_KEY}, fake=fake)
    saved = []

    async def persist(*args, **kwargs):
        saved.append((args, kwargs))

    router.set_pause_persistence(persist)

    pending = asyncio.create_task(router.generate_suggestion_batch())
    await asyncio.sleep(0.05)                  # la petición con la clave vieja ya salió
    router.update_api_key(NEW_KEY, "groq")     # el usuario guarda la clave corregida
    release.set()
    result = await pending

    assert result["error"]                      # la petición vieja falló...
    groq = {p["id"]: p for p in router.provider_status()}["groq"]
    assert groq["estado"] == "listo"            # ...pero la clave nueva no queda en pausa
    assert groq["pausa"] is None
    assert saved == []                          # y no se guardó ninguna pausa


@pytest.mark.asyncio
async def test_old_key_failure_does_not_pause_new_key_in_sqlite(db_file):
    """Recorrido real por la API: la pausa de la clave vieja no sobrevive a un reinicio."""
    await init_db(db_file)
    app = create_app()
    llm = app.state.llm_service
    release = asyncio.Event()

    async def slow_401(request):
        await release.wait()
        return error(401, "Invalid API Key")

    llm._transport = FakeProviders({"groq": slow_401}).transport()
    llm.set_pause_persistence(
        lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, db_file, **guard)
    )
    async with _client(app) as client:
        await client.patch("/api/config/providers/groq", json={"api_key": OLD_KEY})
        await client.put("/api/config/providers/order", json={"orden": ["groq", "gemini", "claude", "openai"]})
        pending = asyncio.create_task(llm.generate_suggestion_batch())
        await asyncio.sleep(0.05)
        await client.patch("/api/config/providers/groq", json={"api_key": NEW_KEY})
        release.set()
        await pending

    groq_row = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert groq_row.pausa_hasta == 0 and groq_row.pausa_tipo == ""

    restarted = create_app()
    async with _client(restarted) as client:
        data = (await client.get("/api/config/providers")).json()
    assert {p["id"]: p for p in data["proveedores"]}["groq"]["estado"] == "listo"


@pytest.mark.asyncio
async def test_pause_guard_skips_rows_whose_key_changed(db_file):
    """Aunque el fallo viejo llegue entre la escritura de la clave nueva y la recarga en memoria."""
    await init_db(db_file)
    await update_provider_config("groq", {"api_key": NEW_KEY}, db_file)
    await save_provider_pause("groq", 9e12, lp.CLAVE_INVALIDA, "Invalid", db_file, api_key=OLD_KEY)
    groq = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert groq.pausa_hasta == 0

    await save_provider_pause("groq", 9e12, lp.CLAVE_INVALIDA, "Invalid", db_file, api_key=NEW_KEY)
    groq = {c.proveedor: c for c in await get_provider_configs(db_file)}["groq"]
    assert groq.pausa_hasta == 9e12


@pytest.mark.asyncio
async def test_current_key_failure_still_pauses():
    router = make_router(["groq", "gemini"], fake=FakeProviders({"groq": error(401, "Invalid API Key")}))
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "gemini"
    groq = {p["id"]: p for p in router.provider_status()}["groq"]
    assert groq["estado"] == "en_pausa" and groq["pausa"]["tipo"] == lp.CLAVE_INVALIDA


# --------------------------------------------------------------------------- 2. lotes en curso
@pytest.mark.asyncio
@pytest.mark.parametrize("payload, status", [
    ({"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {"isLive": False}}}}]},
     "terminado"),
    ({"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {"isLive": True}}}}]},
     "oculto"),
    ({"actions": []}, "no_disponible"),
])
async def test_same_video_ended_or_hidden_resets_viewers(payload, status):
    state = AppStateManager()
    responses = [
        {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
            "isLive": True, "originalViewCount": "37"}}}}]},
        payload,
    ]

    async def fetch(video_id):
        return responses.pop(0)

    service = ViewerCountService(state, ws_manager=AsyncMock(), fetcher=fetch)
    service.video_id = "abc"
    first = await service.poll_once("abc")
    assert first["espectadores"] == 37 and first["modo"] == "comunidad"

    second = await service.poll_once("abc")
    assert second["estado"] == status
    assert second["espectadores"] == 0
    assert second["modo"] == "solo"
    assert second["actualizado_en"] is None
    assert "modo solo" in second["mensaje"]


@pytest.mark.asyncio
async def test_transient_error_keeps_last_viewers():
    state = AppStateManager()
    calls = {"n": 0}

    async def fetch(video_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
                "isLive": True, "originalViewCount": "37"}}}}]}
        raise ConnectionError("sin red")

    service = ViewerCountService(state, ws_manager=AsyncMock(), fetcher=fetch)
    service.video_id = "abc"
    await service.poll_once("abc")
    summary = await service.poll_once("abc")
    assert summary["estado"] == "error"
    assert summary["espectadores"] == 37 and summary["modo"] == "comunidad"


# --------------------------------------------------------------------------- 4. emisión vs generación
