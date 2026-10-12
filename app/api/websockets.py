"""Segmented WebSockets Connection Manager for OBS Studio Widget and Control Dashboard."""

import asyncio
from typing import List, Dict, Any
from fastapi import WebSocket, WebSocketDisconnect
from app.core.logging_config import logger


class ConnectionManager:
    """Gestor de conexiones WebSockets segmentado por tipo de cliente.
    
    Separa el canal de OBS Studio (/ws/widget) del canal del Dashboard (/ws/dashboard)
    para evitar enviar eventos frecuentes de telemetría y VU-meter al navegador de OBS.
    """

    def __init__(self):
        self._widget_connections: List[WebSocket] = []
        self._dashboard_connections: List[WebSocket] = []
        self._lock = asyncio.Lock()

    # --------------------------------------------------------------------------
    # Gestión de Clientes Widget (OBS Studio)
    # --------------------------------------------------------------------------

    async def connect_widget(self, websocket: WebSocket) -> None:
        """Acepta y registra una nueva conexión desde el Browser Source de OBS."""
        await websocket.accept()
        async with self._lock:
            self._widget_connections.append(websocket)
        logger.info(f"Widget OBS conectado. Total widgets activos: {len(self._widget_connections)}")

    async def disconnect_widget(self, websocket: WebSocket) -> None:
        """Remueve una conexión desconectada de OBS."""
        async with self._lock:
            if websocket in self._widget_connections:
                self._widget_connections.remove(websocket)
        logger.info(f"Widget OBS desconectado. Total widgets activos: {len(self._widget_connections)}")

    # --------------------------------------------------------------------------
    # Gestión de Clientes Dashboard (Panel de Control)
    # --------------------------------------------------------------------------

    async def connect_dashboard(self, websocket: WebSocket) -> None:
        """Acepta y registra una nueva conexión desde el panel de control web."""
        await websocket.accept()
        async with self._lock:
            self._dashboard_connections.append(websocket)
        logger.info(f"Dashboard conectado. Total dashboards activos: {len(self._dashboard_connections)}")

    async def disconnect_dashboard(self, websocket: WebSocket) -> None:
        """Remueve una conexión desconectada del dashboard."""
        async with self._lock:
            if websocket in self._dashboard_connections:
                self._dashboard_connections.remove(websocket)
        logger.info(f"Dashboard desconectado. Total dashboards activos: {len(self._dashboard_connections)}")

    # --------------------------------------------------------------------------
    # Métodos de Difusión (Broadcast) Seguros
    # --------------------------------------------------------------------------

    async def broadcast_to_widgets(self, message: Dict[str, Any]) -> None:
        """Envía un mensaje exclusivamente a los widgets de OBS (ej. nueva sugerencia)."""
        async with self._lock:
            targets = list(self._widget_connections)

        dead_connections: List[WebSocket] = []
        for connection in targets:
            try:
                await connection.send_json(message)
            except Exception as exc:
                logger.warning(f"Fallo al emitir hacia widget OBS: {exc}")
                dead_connections.append(connection)

        if dead_connections:
            async with self._lock:
                for dead in dead_connections:
                    if dead in self._widget_connections:
                        self._widget_connections.remove(dead)

    async def broadcast_to_dashboards(self, message: Dict[str, Any]) -> None:
        """Envía un mensaje exclusivamente al panel web (telemetría, chat, VU-meter)."""
        async with self._lock:
            targets = list(self._dashboard_connections)

        dead_connections: List[WebSocket] = []
        for connection in targets:
            try:
                await connection.send_json(message)
            except Exception as exc:
                logger.warning(f"Fallo al emitir hacia dashboard: {exc}")
                dead_connections.append(connection)

        if dead_connections:
            async with self._lock:
                for dead in dead_connections:
                    if dead in self._dashboard_connections:
                        self._dashboard_connections.remove(dead)

    async def broadcast_all(self, message: Dict[str, Any]) -> None:
        """Emisión global a todos los clientes conectados."""
        await asyncio.gather(
            self.broadcast_to_widgets(message),
            self.broadcast_to_dashboards(message),
            return_exceptions=True
        )

    def get_connection_counts(self) -> Dict[str, int]:
        """Retorna el conteo de clientes activos por tipo."""
        return {
            "widgets": len(self._widget_connections),
            "dashboards": len(self._dashboard_connections),
            "total": len(self._widget_connections) + len(self._dashboard_connections)
        }


# Instancia singleton inyectable
ws_manager = ConnectionManager()
