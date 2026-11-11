"""Pruebas de la API de la cola de IA: secretos, orden arrastrable, validación, persistencia y migración."""

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings, resolve_project_path, BASE_DIR
from app.db.crud import get_provider_configs, save_provider_pause, update_user_config
from app.db.database import get_db_connection, init_db
from app.main import create_app
from tests.llm_fakes import FakeProviders, error

SECRET = "gsk_SUPERSECRETKEY1234567890"


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original = settings.database_path
    path = str(tmp_path / "providers_api.db")
    settings.database_path = path
    yield path
    settings.database_path = original


async def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_keys_are_never_returned(db_file):
    await init_db(db_file)
    app = create_app()
    async with await _client(app) as client:
        res = await client.patch("/api/config/providers/groq", json={"api_key": f"  {SECRET}  "})
        assert res.status_code == 200
        assert SECRET not in res.text

        for url in ("/api/config", "/api/config/providers", "/api/config/fuel-meter", "/api/health"):
            body = (await client.get(url)).text
            assert SECRET not in body, url
            assert '"api_key"' not in body, url

        legacy = await client.put("/api/config", json={"api_key": "AIzaLEGACYKEY1234567890", "idioma": "es"})
        assert legacy.status_code == 200
        assert "AIzaLEGACYKEY1234567890" not in legacy.text
        assert "api_key" not in legacy.json()["config"]

        data = (await client.get("/api/config/providers")).json()
        by_id = {p["id"]: p for p in data["proveedores"]}
        assert by_id["groq"]["tiene_clave"] is True
        assert by_id["gemini"]["tiene_clave"] is True  # la clave suelta va a Gemini
        assert (await client.get("/api/config")).json()["has_api_key"] is True

    stored = {p.proveedor: p.api_key for p in await get_provider_configs(db_file)}
    assert stored["groq"] == SECRET  # se guardó sin espacios


@pytest.mark.asyncio
async def test_order_validation_rejects_bad_input(db_file):
    await init_db(db_file)
    app = create_app()
    async with await _client(app) as client:
        for bad in (
            ["groq", "groq", "gemini", "claude"],          # duplicado
            ["groq", "gemini", "claude"],                  # falta uno
            ["groq", "gemini", "claude", "mistral"],       # desconocido
        ):
            res = await client.put("/api/config/providers/order", json={"orden": bad})
            assert res.status_code == 422, bad
        assert (await client.get("/api/config/providers")).json()["orden"] == ["groq", "gemini", "claude", "openai"]

        res = await client.patch("/api/config/providers/gemini", json={"modelo": "gemini-inventado"})
        assert res.status_code == 422
        res = await client.patch("/api/config/providers/inventado", json={"habilitado": False})
        assert res.status_code == 404
        res = await client.patch("/api/config/providers/claude", json={"api_key": "clave con espacios dentro"})
        assert res.status_code == 422


@pytest.mark.asyncio
async def test_order_survives_restart(db_file):
    await init_db(db_file)
    app = create_app()
    async with await _client(app) as client:
        res = await client.put("/api/config/providers/order", json={"orden": ["groq", "gemini", "openai", "claude"]})
        assert res.status_code == 200
        assert res.json()["orden"] == ["groq", "gemini", "openai", "claude"]
        await client.patch("/api/config/providers/openai", json={"habilitado": False, "modelo": "gpt-5.4"})

    # "Reinicio": nueva app, nueva inicialización de la base (idempotente) y nueva lectura
    await init_db(db_file)
    restarted = create_app()
    async with await _client(restarted) as client:
        data = (await client.get("/api/config/providers")).json()
    assert data["orden"] == ["groq", "gemini", "openai", "claude"]
    openai = {p["id"]: p for p in data["proveedores"]}["openai"]
    assert openai["habilitado"] is False
    assert openai["modelo"] == "gpt-5.4"
    assert restarted.state.llm_service.get_order() == ["groq", "gemini", "openai", "claude"]


@pytest.mark.asyncio
async def test_concurrent_order_saves_never_mix(db_file):
    await init_db(db_file)
    app = create_app()
    first = ["groq", "gemini", "claude", "openai"]
    second = ["openai", "claude", "gemini", "groq"]
    async with await _client(app) as client:
        results = await asyncio.gather(*[
            client.put("/api/config/providers/order", json={"orden": order})
            for order in (first, second, first, second, first)
        ])
        assert all(r.status_code == 200 for r in results)
        final = (await client.get("/api/config/providers")).json()["orden"]
    assert final in (first, second)
    positions = sorted(p.posicion for p in await get_provider_configs(db_file))
    assert positions == [0, 1, 2, 3]


@pytest.mark.asyncio
async def test_legacy_gemini_key_is_migrated_and_removed(db_file):
    await init_db(db_file)
    # Simular una base de la versión anterior: clave en Configuracion_Usuario y sin tabla nueva
    await update_user_config({"api_key": "AIzaOLDVERSIONKEY123456"}, db_file)
    async with get_db_connection(db_file) as db:
        await db.execute("DROP TABLE Proveedores_IA;")
        await db.commit()

    await init_db(db_file)

    providers = {p.proveedor: p for p in await get_provider_configs(db_file)}
    assert set(providers) == {"gemini", "groq", "claude", "openai"}
    assert providers["gemini"].api_key == "AIzaOLDVERSIONKEY123456"
    async with get_db_connection(db_file) as db:
        async with db.execute("SELECT api_key FROM Configuracion_Usuario") as cursor:
            row = await cursor.fetchone()
    assert row["api_key"] == ""  # el secreto no queda duplicado


@pytest.mark.asyncio
async def test_old_suggestion_table_gets_origin_columns(db_file):
    async with get_db_connection(db_file) as db:
        await db.execute(
            "CREATE TABLE Registro_Sugerencias_LLM (id INTEGER PRIMARY KEY AUTOINCREMENT, sesion_id TEXT NOT NULL, "
            "timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP, espectadores INTEGER DEFAULT 0, "
            "texto_sugerencia TEXT NOT NULL, tokens_usados INTEGER DEFAULT 0, tipo_sugerencia TEXT);"
        )
        await db.commit()
    await init_db(db_file)
    async with get_db_connection(db_file) as db:
        async with db.execute("PRAGMA table_info(Registro_Sugerencias_LLM);") as cursor:
            columns = {row["name"] for row in await cursor.fetchall()}
    assert {"fuente", "proveedor", "modelo"} <= columns


@pytest.mark.asyncio
async def test_pause_persists_across_restart(db_file):
    await init_db(db_file)
    app = create_app()
    llm = app.state.llm_service
    fake = FakeProviders({"groq": error(429, "Weekly limit reached", headers={"retry-after": "7200"})})
    llm._transport = fake.transport()
    llm.set_pause_persistence(lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, db_file, **guard))
    async with await _client(app) as client:
        await client.patch("/api/config/providers/groq", json={"api_key": SECRET})
        await client.put("/api/config/providers/order", json={"orden": ["groq", "gemini", "claude", "openai"]})
    await llm.generate_suggestion_batch()

    restarted = create_app()
    async with await _client(restarted) as client:
        data = (await client.get("/api/config/providers")).json()
    groq = {p["id"]: p for p in data["proveedores"]}["groq"]
    assert groq["estado"] == "en_pausa"
    assert groq["pausa"]["tipo"] == "limite_semanal"
    assert 7000 < groq["pausa"]["segundos_restantes"] <= 7200

    # Cambiar la clave borra la pausa (la causa pudo ser la clave)
    async with await _client(restarted) as client:
        await client.patch("/api/config/providers/groq", json={"api_key": "gsk_NEWKEY1234567890ABC"})
        groq = {p["id"]: p for p in (await client.get("/api/config/providers")).json()["proveedores"]}["groq"]
    assert groq["estado"] == "listo"


@pytest.mark.asyncio
async def test_test_endpoint_checks_key(db_file):
    await init_db(db_file)
    app = create_app()
    import httpx
    fake = FakeProviders({"claude": httpx.Response(200, json={"id": "claude-haiku-5-5"})})
    app.state.llm_service._transport = fake.transport()
    async with await _client(app) as client:
        res = await client.post("/api/config/providers/claude/test")
        assert res.json()["ok"] is False  # sin clave todavía
        await client.patch("/api/config/providers/claude", json={"api_key": "sk-ant-TESTKEY1234567890"})
        res = await client.post("/api/config/providers/claude/test")
        assert res.json()["ok"] is True
        assert "sk-ant-TESTKEY1234567890" not in res.text
    assert fake.requests[-1].method == "GET"


def test_relative_paths_do_not_depend_on_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_project_path("streamer_helper.db") == str(BASE_DIR / "streamer_helper.db")
    assert resolve_project_path(":memory:") == ":memory:"
    absolute = str(tmp_path / "x.db")
    assert resolve_project_path(absolute) == absolute


@pytest.mark.asyncio
async def test_empty_legacy_key_does_not_erase_and_foreign_sites_are_blocked(db_file):
    await init_db(db_file)
    app = create_app()
    async with await _client(app) as client:
        await client.patch("/api/config/providers/gemini", json={"api_key": "AIzaKEEPTHISKEY1234567"})
        await client.put("/api/config", json={"api_key": "", "idioma": "es"})
        gemini = {p["id"]: p for p in (await client.get("/api/config/providers")).json()["proveedores"]}["gemini"]
        assert gemini["tiene_clave"] is True

        preflight = {"Origin": "https://sitio-malicioso.example", "Access-Control-Request-Method": "PATCH"}
        res = await client.options("/api/config/providers/gemini", headers=preflight)
        assert "access-control-allow-origin" not in res.headers

        local = {"Origin": "http://localhost:8000", "Access-Control-Request-Method": "PATCH"}
        res = await client.options("/api/config/providers/gemini", headers=local)
        assert res.headers.get("access-control-allow-origin") == "http://localhost:8000"


@pytest.mark.asyncio
async def test_slow_read_cannot_restore_a_replaced_key(db_file, monkeypatch):
    """Una recarga lenta (GET) iniciada antes de un PATCH no puede aplicar la clave vieja después."""
    from app.api import routes_config

    await init_db(db_file)
    app = create_app()
    old_key, new_key = "gsk_OLDKEY1234567890ABC", "gsk_NEWKEY1234567890XYZ"
    real_read = routes_config.get_provider_configs
    read_started = asyncio.Event()
    release_read = asyncio.Event()

    async def slow_first_read(*args, **kwargs):
        configs = await real_read(*args, **kwargs)
        if not read_started.is_set():  # solo la primera lectura queda suspendida tras leer
            read_started.set()
            await release_read.wait()
        return configs

    async with await _client(app) as client:
        await client.patch("/api/config/providers/groq", json={"api_key": old_key})
        monkeypatch.setattr(routes_config, "get_provider_configs", slow_first_read)

        listing = asyncio.create_task(client.get("/api/config/providers"))
        await asyncio.wait_for(read_started.wait(), timeout=2)   # ya leyó la clave vieja
        patch = asyncio.create_task(client.patch("/api/config/providers/groq", json={"api_key": new_key}))
        await asyncio.sleep(0.05)
        release_read.set()                                       # la lectura vieja se aplica ahora
        assert (await listing).status_code == 200
        assert (await patch).status_code == 200

    live = {p.id: p.api_key for p in app.state.llm_service._providers}
    assert live["groq"] == new_key
    stored = {p.proveedor: p.api_key for p in await get_provider_configs(db_file)}
    assert stored["groq"] == new_key
