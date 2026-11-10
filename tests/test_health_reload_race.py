"""Carreras entre recargas de la cola y cambios de salud, y claves en campos redibujados.

- Una recarga que leyó una pausa antigua no puede aplicarla después de que «Probar» la quitara.
- Si SQLite no recibió el último cambio de salud, una recarga no restaura la pausa caducada.
- Al guardar o quitar una clave, el campo redibujado no conserva la clave escrita.
"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import app.api.routes_config as routes_config
from app.core.config import get_settings
from app.db.crud import get_provider_configs, save_provider_pause
from app.db.database import init_db
from app.main import create_app
from app.services import llm_providers as lp
from tests.llm_fakes import FakeProviders

KEY = "sk-ant-RACEKEY1234567890abc"
FAR_FUTURE = 9e12
CONFIG_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "config.js"


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original = settings.database_path
    path = str(tmp_path / "race.db")
    settings.database_path = path
    yield path
    settings.database_path = original


def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _paused_app(db_file, check_behavior):
    """App con la clave de Claude guardada y en pausa por clave inválida (memoria y SQLite)."""
    await init_db(db_file)
    app = create_app()
    llm = app.state.llm_service
    llm._transport = FakeProviders({"claude": check_behavior}).transport()
    llm.set_pause_persistence(
        lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, db_file, **guard)
    )
    async with _client(app) as client:
        await client.patch("/api/config/providers/claude", json={"api_key": KEY})
    await save_provider_pause("claude", FAR_FUTURE, lp.CLAVE_INVALIDA, "Invalid", db_file, api_key=KEY)
    async with _client(app) as client:
        data = (await client.get("/api/config/providers")).json()
    assert {p["id"]: p for p in data["proveedores"]}["claude"]["estado"] == "en_pausa"
    return app


@pytest.mark.asyncio
async def test_slow_reload_cannot_restore_pause_cleared_by_test(db_file, monkeypatch):
    check_gate = asyncio.Event()

    async def slow_check(request):
        await check_gate.wait()
        return httpx.Response(200, json={"id": "claude"})

    app = await _paused_app(db_file, slow_check)

    # La siguiente lectura de la cola se queda parada tras leer SQLite (todavía con la pausa)
    read_done = asyncio.Event()
    apply_gate = asyncio.Event()
    real_read = routes_config.get_provider_configs
    armed = {"on": False}

    async def slow_read(*args, **kwargs):
        configs = await real_read(*args, **kwargs)
        if armed["on"]:
            armed["on"] = False
            read_done.set()
            await apply_gate.wait()
        return configs

    monkeypatch.setattr(routes_config, "get_provider_configs", slow_read)

    async with _client(app) as client:
        probe = asyncio.create_task(client.post("/api/config/providers/claude/test"))
        await asyncio.sleep(0.05)              # «Probar» ya recargó y espera la respuesta de Claude
        armed["on"] = True
        listing = asyncio.create_task(client.get("/api/config/providers"))
        await asyncio.wait_for(read_done.wait(), 2)   # el GET ya tiene la pausa antigua en la mano
        check_gate.set()                        # la prueba sale bien e intenta quitar la pausa
        await asyncio.sleep(0.05)
        apply_gate.set()                        # el GET aplica su instantánea
        assert (await probe).json()["ok"] is True
        await listing
        data = (await client.get("/api/config/providers")).json()

    claude = {p["id"]: p for p in data["proveedores"]}["claude"]
    assert claude["estado"] == "listo"
    assert claude["pausa"] is None
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["claude"]
    assert row.pausa_hasta == 0 and row.pausa_tipo == ""


@pytest.mark.asyncio
async def test_failed_write_keeps_memory_as_source_of_truth(db_file):
    app = await _paused_app(db_file, httpx.Response(200, json={"id": "claude"}))
    llm = app.state.llm_service

    async def broken_persist(*args, **kwargs):
        raise RuntimeError("database is locked")

    llm.set_pause_persistence(broken_persist)
    async with _client(app) as client:
        assert (await client.post("/api/config/providers/claude/test")).json()["ok"] is True
        # SQLite sigue con la pausa vieja, pero la recarga no la devuelve a memoria
        data = (await client.get("/api/config/providers")).json()
    assert {p["id"]: p for p in data["proveedores"]}["claude"]["estado"] == "listo"
    row = {c.proveedor: c for c in await get_provider_configs(db_file)}["claude"]
    assert row.pausa_hasta == FAR_FUTURE


# --------------------------------------------------------------------------- campo de clave
def _extract_function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    if source[max(0, start - 6):start] == "async ":
        start -= 6
    depth = 0
    for index in range(source.index("{", start), len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError(f"no se encontró el final de {name}")


NODE_HARNESS = r"""
class FakeInput {
  constructor(provider, value) { this.dataset = { provider }; this.value = value; this.tagName = 'INPUT'; }
}
class FakeItem {
  constructor(input) { this.input = input; }
  querySelector() { return this.input; }
}
const queue = {
  inputs: [],
  contains: () => false,
  querySelectorAll() { return this.inputs; },
  set innerHTML(_) { this.inputs = []; },
  appendChild(item) { this.inputs.push(item.input); },
};
const document = { activeElement: null };
let providerQueue = queue, providersSnapshot = null, draggingItem = null, savingOrder = false;
let wantedOrder = null, confirmedOrder = null, orderEpoch = 0, deferredProviders = null;
function updateKeyBadge() {}
function buildProviderItem(p) { return new FakeItem(new FakeInput(p.id, '')); }
function showToast() {}
function refreshFuelMeter() {}
async function loadProviders() {}
const data = { proveedores: [{ id: 'groq' }, { id: 'claude' }] };
let fetch = async () => ({ ok: true, json: async () => data });

__FUNCTIONS__

(async () => {
  const out = {};
  // Guardar la clave de Groq mientras en Claude hay algo escrito sin guardar
  queue.inputs = [new FakeInput('groq', 'gsk_SECRET_SAVED'), new FakeInput('claude', 'sk-ant-TYPED')];
  await patchProvider('groq', { api_key: 'gsk_SECRET_SAVED' }, '');
  out.save = Object.fromEntries(queue.inputs.map(i => [i.dataset.provider, i.value]));
  // «Quitar clave» con texto en su campo
  queue.inputs = [new FakeInput('groq', 'gsk_SECRET_SAVED'), new FakeInput('claude', '')];
  await patchProvider('groq', { borrar_clave: true }, '');
  out.remove = Object.fromEntries(queue.inputs.map(i => [i.dataset.provider, i.value]));
  // Otros cambios (modelo) siguen conservando lo escrito
  queue.inputs = [new FakeInput('groq', 'gsk_TYPED_NOT_SAVED')];
  await patchProvider('groq', { modelo: 'x' }, '');
  out.model = Object.fromEntries(queue.inputs.map(i => [i.dataset.provider, i.value]));
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node no está instalado")
def test_saved_or_removed_key_is_not_copied_into_redrawn_field(tmp_path):
    source = CONFIG_JS.read_text(encoding="utf-8")
    functions = "\n\n".join(_extract_function(source, n) for n in ("renderProviders", "patchProvider"))
    script = tmp_path / "harness.js"
    script.write_text(NODE_HARNESS.replace("__FUNCTIONS__", functions), encoding="utf-8")
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["save"] == {"groq": "", "claude": "sk-ant-TYPED"}
    assert out["remove"] == {"groq": "", "claude": ""}
    assert out["model"] == {"groq": "gsk_TYPED_NOT_SAVED", "claude": ""}
