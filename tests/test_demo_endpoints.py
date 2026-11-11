"""Pruebas unitarias y de integración para endpoints de demostración en vivo."""

import pytest
from httpx import AsyncClient, ASGITransport
from app.main import create_app


@pytest.mark.asyncio
async def test_demo_simulate_chat_endpoint():
    """Verifica que el endpoint de simulación de chat añade mensajes a la memoria y responde con éxito."""
    app = create_app()
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        payload = {
            "author": "GamerTester",
            "text": "Probando chat en vivo para grabación de video 🎮"
        }
        response = await client.post("/api/stream/demo/simulate-chat", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["author"] == "GamerTester"
        assert data["text"] == payload["text"]

        # Verificar que el mensaje está presente en el sliding window
        window = app.state.manager.get_sliding_window()
        assert any(m["texto"] == payload["text"] and m["autor"].startswith("esp_") for m in window)
        assert not any(m["autor"] == "GamerTester" for m in window)


@pytest.mark.asyncio
async def test_demo_simulate_audio_endpoint():
    """Verifica que la simulación de pulso de audio actualiza el nivel RMS del estado."""
    app = create_app()
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        payload = {
            "rms": 0.085,
            "is_speech": True
        }
        response = await client.post("/api/stream/demo/simulate-audio", json=payload)
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["rms"] == 0.085
        assert data["is_speech"] is True
        assert app.state.manager.current_audio_rms == 0.085
