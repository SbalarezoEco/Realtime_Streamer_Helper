"""Pruebas de integración para las rutas de interfaz de usuario y archivos estáticos."""

import pytest
from httpx import AsyncClient, ASGITransport
from app.main import create_app


@pytest.mark.asyncio
async def test_frontend_dashboard_endpoint():
    """Valida que la ruta /config sirva el panel de control HTML5 con sus módulos clave."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/config")
        assert res.status_code == 200
        assert "text/html" in res.headers.get("content-type", "")
        html = res.text
        # Verificar componentes críticos
        assert "Realtime Streamer Helper" in html
        assert "Medidor de Combustible" in html
        assert "VU-Meter" in html
        assert "Gatillo por silencio de voz" in html
        assert "session-condition-select" in html
        assert "btn-manual-trigger" in html
        assert "report-modal" in html


@pytest.mark.asyncio
async def test_frontend_obs_widget_endpoint():
    """Valida que la ruta /widget sirva el widget para OBS Studio Browser Source."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/widget")
        assert res.status_code == 200
        assert "text/html" in res.headers.get("content-type", "")
        html = res.text
        assert "suggestion-card" in html
        assert "suggestion-text" in html
        # La sugerencia queda fija (sin cuenta atrás) y las anteriores quedan en el historial
        assert "suggestion-history" in html
        assert "/static/js/widget.js" in html


@pytest.mark.asyncio
async def test_frontend_root_redirect():
    """Valida que la raíz / redirija de forma intuitiva hacia /config."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/")
        assert res.status_code in (302, 307)
        assert "/config" in res.headers.get("location", "")


@pytest.mark.asyncio
async def test_static_assets_delivered_properly():
    """Valida que los archivos estáticos CSS y JS sean entregados correctamente."""
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Widget CSS
        res_w_css = await client.get("/static/css/widget.css")
        assert res_w_css.status_code == 200
        # Regla estricta OBS: fondo transparente
        assert "background: transparent" in res_w_css.text
        # Contraste extremo
        assert "text-shadow" in res_w_css.text

        # 2. Widget JS
        res_w_js = await client.get("/static/js/widget.js")
        assert res_w_js.status_code == 200
        assert "ws/widget" in res_w_js.text
        assert "AudioContext" in res_w_js.text

        # 3. Dashboard CSS
        res_c_css = await client.get("/static/css/config.css")
        assert res_c_css.status_code == 200
        assert "vu-meter" in res_c_css.text

        # 4. Dashboard JS
        res_c_js = await client.get("/static/js/config.js")
        assert res_c_js.status_code == 200
        assert "ws/dashboard" in res_c_js.text
