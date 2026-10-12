"""Pruebas de integración del ciclo de vida y endpoints de FastAPI."""

import os
import pytest
from httpx import AsyncClient, ASGITransport
from app.main import create_app
from app.core.config import get_settings

TEST_APP_DB = "test_app_lifespan.db"


@pytest.fixture(autouse=True)
def override_db():
    settings = get_settings()
    original_db = settings.database_path
    settings.database_path = TEST_APP_DB
    yield
    settings.database_path = original_db
    if os.path.exists(TEST_APP_DB):
        try:
            os.remove(TEST_APP_DB)
        except Exception:
            pass


@pytest.mark.asyncio
async def test_health_check_endpoint():
    """Valida que el endpoint /api/health responda con estado del sistema y gestor inicializado."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert "state" in data
        assert data["state"]["is_session_active"] is False
