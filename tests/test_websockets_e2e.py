"""Prueba de integración para los endpoints WebSocket de FastAPI."""

import pytest
from unittest.mock import AsyncMock
from fastapi import WebSocket, WebSocketDisconnect
from app.main import create_app
from app.api.websockets import ws_manager


@pytest.mark.asyncio
async def test_websocket_endpoints_integration():
    """Valida los endpoints /ws/widget y /ws/dashboard invocando los manejadores con WebSockets simulados."""
    app = create_app()

    # 1. Simular cliente Widget conectándose y desconectándose
    mock_widget_ws = AsyncMock(spec=WebSocket)
    mock_widget_ws.receive_text.side_effect = WebSocketDisconnect()

    # Obtener el router y la función de la ruta /ws/widget
    widget_route = next(r for r in app.routes if getattr(r, "path", None) == "/ws/widget")
    await widget_route.endpoint(mock_widget_ws)

    # Debe haber aceptado la conexión y luego haberse desconectado limpiamente
    mock_widget_ws.accept.assert_called_once()
    assert ws_manager.get_connection_counts()["widgets"] == 0

    # 2. Simular cliente Dashboard conectándose y recibiendo el snapshot inicial
    mock_dashboard_ws = AsyncMock(spec=WebSocket)
    mock_dashboard_ws.receive_text.side_effect = WebSocketDisconnect()

    dashboard_route = next(r for r in app.routes if getattr(r, "path", None) == "/ws/dashboard")
    await dashboard_route.endpoint(mock_dashboard_ws)

    mock_dashboard_ws.accept.assert_called_once()
    # Debe haber recibido el mensaje con el estado inicial
    mock_dashboard_ws.send_json.assert_called_once()
    initial_sent = mock_dashboard_ws.send_json.call_args[0][0]
    assert initial_sent["event"] == "initial_state"
    assert "state" in initial_sent

    # Desconexión confirmada
    assert ws_manager.get_connection_counts()["dashboards"] == 0
