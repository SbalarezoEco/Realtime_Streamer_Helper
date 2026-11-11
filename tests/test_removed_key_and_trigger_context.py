"""Borrados de claves que persisten tras reiniciar.

- «Quitar clave» sobrevive al reinicio aunque la clave siga en el .env.
- Guardar una clave nueva quita esa marca; una instalación nueva sigue usando el .env.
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
