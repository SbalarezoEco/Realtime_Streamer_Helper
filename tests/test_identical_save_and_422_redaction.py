"""Guardar los mismos valores no libera una pausa, y los errores 422 nunca devuelven la clave.

1. Secuencia: un 429 pausa a Groq cinco horas; se vuelve a guardar la misma clave (y el mismo
   modelo) y se reinicia la app. La pausa debe seguir, en memoria y en SQLite. Cambiar de verdad
   la clave o el modelo sí la borra.
2. Una clave pegada con un salto de línea interno o con un largo inválido se rechaza con 422 sin
   que su valor aparezca en la respuesta, tanto en la ruta nueva como en la compatible.
"""

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.llm_catalog import PROVIDERS
from app.db.crud import get_provider_configs, save_provider_pause, update_provider_config
from app.db.database import init_db
from app.main import create_app
from tests.llm_fakes import FakeProviders, error

KEY = "gsk_SAMEKEY_FIVEHOURS_1234567890"
FIVE_HOURS = 5 * 3600


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original = settings.database_path
    path = str(tmp_path / "identical_save.db")
    settings.database_path = path
    yield path
    settings.database_path = original


def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _groq_status(app):
    async with _client(app) as client:
        data = (await client.get("/api/config/providers")).json()
    return {p["id"]: p for p in data["proveedores"]}["groq"]


async def _pause_groq_five_hours(db_file):
    app = create_app()
    llm = app.state.llm_service
    llm._transport = FakeProviders({"groq": error(429, "Rate limit reached", headers={"retry-after": str(FIVE_HOURS)})}).transport()
    llm.set_pause_persistence(lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, db_file, **guard))
    async with _client(app) as client:
        await client.patch("/api/config/providers/groq", json={"api_key": KEY})
        await client.put("/api/config/providers/order", json={"orden": ["groq", "gemini", "claude", "openai"]})
    await llm.generate_suggestion_batch()
    assert (await _groq_status(app))["estado"] == "en_pausa"
    return app


@pytest.mark.asyncio
async def test_saving_the_same_key_and_model_keeps_the_pause_after_restart(db_file):
    await init_db(db_file)
    app = await _pause_groq_five_hours(db_file)
    stored_before = {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"]
    assert stored_before.pausa_hasta > 0

    async with _client(app) as client:
        # Misma clave (con espacios alrededor, que se quitan igual que en memoria) y mismo modelo
        res = await client.patch(
            "/api/config/providers/groq",
            json={"api_key": f"  {KEY}  ", "modelo": PROVIDERS["groq"].modelo_por_defecto},
        )
        assert res.status_code == 200
    assert (await _groq_status(app))["estado"] == "en_pausa"

    stored_after = {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"]
    assert stored_after.pausa_hasta == stored_before.pausa_hasta
    assert stored_after.pausa_tipo == stored_before.pausa_tipo

    # Reinicio: la pausa sigue y le quedan casi cinco horas
    await init_db(db_file)
    restarted = create_app()
    groq = await _groq_status(restarted)
    assert groq["estado"] == "en_pausa"
    assert FIVE_HOURS - 120 < groq["pausa"]["segundos_restantes"] <= FIVE_HOURS


@pytest.mark.asyncio
async def test_saving_a_different_key_or_model_clears_the_pause(db_file):
    await init_db(db_file)
    await _pause_groq_five_hours(db_file)

    # Otro modelo del catálogo: la causa pudo ser el modelo, la pausa se borra
    other_models = [m for m in PROVIDERS["groq"].modelos if m != PROVIDERS["groq"].modelo_por_defecto]
    if other_models:
        await update_provider_config("groq", {"modelo": other_models[0]}, db_file)
        assert {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"].pausa_hasta == 0
        await save_provider_pause("groq", 9e12, "limite_5h", "x", db_file)

    # Misma clave sola: se conserva
    await update_provider_config("groq", {"api_key": KEY}, db_file)
    assert {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"].pausa_hasta > 0

    # Clave nueva: se borra
    await update_provider_config("groq", {"api_key": "gsk_OTHERKEY_1234567890abc"}, db_file)
    groq = {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"]
    assert groq.pausa_hasta == 0 and groq.pausa_tipo == ""


@pytest.mark.asyncio
async def test_legacy_endpoint_same_gemini_key_keeps_pause(db_file):
    await init_db(db_file)
    gemini_key = "AIzaSAMELEGACYKEY1234567890"
    await update_provider_config("gemini", {"api_key": gemini_key}, db_file)
    await save_provider_pause("gemini", 9e12, "limite_5h", "cuota", db_file)

    app = create_app()
    async with _client(app) as client:
        res = await client.put("/api/config", json={"api_key": gemini_key})
        assert res.status_code == 200
    assert {p.proveedor: p for p in await get_provider_configs(db_file)}["gemini"].pausa_hasta == 9e12


BAD_KEYS = [
    "gsk_FIRSTHALF_abcdef\ngsk_SECONDHALF_123456",  # pegada con un salto de línea en medio
    "gsk_SPACED KEY_abcdef123456",                   # espacio interno
    "gsk_" + "X" * 400,                              # demasiado larga
    "gsk_short",                                     # demasiado corta
]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_key", BAD_KEYS)
async def test_422_never_echoes_the_rejected_key(db_file, bad_key):
    await init_db(db_file)
    app = create_app()
    fragments = [part for part in bad_key.split() if len(part) >= 6] or [bad_key]
    async with _client(app) as client:
        responses = [
            await client.patch("/api/config/providers/groq", json={"api_key": bad_key}),
            await client.put("/api/config", json={"api_key": bad_key, "idioma": "es"}),
        ]
    for res in responses:
        assert res.status_code == 422
        for fragment in fragments:
            assert fragment not in res.text
        errors = res.json()["detail"]
        assert errors and all(set(err) == {"type", "loc", "msg"} for err in errors)
        assert any("api_key" in err["loc"] for err in errors)
    # Nada se guardó
    assert {p.proveedor: p for p in await get_provider_configs(db_file)}["groq"].api_key == ""
