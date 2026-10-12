"""Pruebas unitarias para el ConnectionManager y la segmentación de canales WebSockets."""

import pytest
from unittest.mock import AsyncMock
from app.api.websockets import ConnectionManager


@pytest.mark.asyncio
async def test_websocket_channel_isolation():
    """Verifica que los mensajes emitidos al widget NO lleguen al dashboard y viceversa."""
    manager = ConnectionManager()

    # Mocks para 2 clientes: un Widget (OBS) y un Dashboard (Web)
    mock_widget = AsyncMock()
    mock_dashboard = AsyncMock()

    await manager.connect_widget(mock_widget)
    await manager.connect_dashboard(mock_dashboard)

    counts = manager.get_connection_counts()
    assert counts["widgets"] == 1
    assert counts["dashboards"] == 1
    assert counts["total"] == 2

    # 1. Emitir evento al widget (OBS)
    suggestion_event = {"event": "nueva_sugerencia", "texto": "Saluda a los nuevos", "timeout": 15}
    await manager.broadcast_to_widgets(suggestion_event)

    # El widget debe haber recibido el mensaje
    mock_widget.send_json.assert_called_once_with(suggestion_event)
    # El dashboard NO debe haber recibido este mensaje
    mock_dashboard.send_json.assert_not_called()

    # Reset mocks
    mock_widget.send_json.reset_mock()
    mock_dashboard.send_json.reset_mock()

    # 2. Emitir evento de telemetría/chat al dashboard
    chat_event = {"event": "chat_message", "autor": "Fan1", "texto": "¡Hola streamer!"}
    await manager.broadcast_to_dashboards(chat_event)

    # El dashboard debe haber recibido el mensaje
    mock_dashboard.send_json.assert_called_once_with(chat_event)
    # El widget (OBS) NO debe haber recibido el chat
    mock_widget.send_json.assert_not_called()


@pytest.mark.asyncio
async def test_websocket_prune_dead_connections():
    """Valida que clientes con conexiones caídas sean removidos sin lanzar excepciones."""
    manager = ConnectionManager()

    good_widget = AsyncMock()
    dead_widget = AsyncMock()
    # Simular que dead_widget lanza excepción al intentar enviar
    dead_widget.send_json.side_effect = Exception("Conexión perdida por el cliente")

    await manager.connect_widget(good_widget)
    await manager.connect_widget(dead_widget)
    assert manager.get_connection_counts()["widgets"] == 2

    # Emitir mensaje
    await manager.broadcast_to_widgets({"event": "nueva_sugerencia"})

    # La conexión buena recibió el mensaje, la fallida fue limpiada
    good_widget.send_json.assert_called_once()
    assert manager.get_connection_counts()["widgets"] == 1
