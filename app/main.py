"""FastAPI application entrypoint, lifespan and WebSockets management."""

from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.database import init_db
from app.services.chat_service import YouTubeChatService
from app.api.websockets import ws_manager
from app.api.routes_stream import router as stream_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Ciclo de vida de FastAPI para inicialización y cierre elegante de recursos."""
    logger.info("Iniciando Realtime Streamer Helper...")
    settings = get_settings()

    # 1. Inicializar base de datos SQLite y tablas
    await init_db(settings.database_path)

    # 2. Inicializar el gestor de estado en memoria si no está presente
    if not hasattr(app.state, "manager") or app.state.manager is None:
        app.state.manager = AppStateManager()

    # 3. Inicializar servicio de chat de YouTube
    if not hasattr(app.state, "chat_service") or app.state.chat_service is None:
        app.state.chat_service = YouTubeChatService(app.state.manager)

    logger.info("Servicios y estado inyectados en el ciclo de vida.")

    yield

    # 4. Limpieza en el apagado
    logger.info("Cerrando Realtime Streamer Helper...")
    if hasattr(app.state, "chat_service") and app.state.chat_service.is_running:
        await app.state.chat_service.stop()

    if hasattr(app.state, "manager") and app.state.manager.is_session_active:
        await app.state.manager.stop_session()

    logger.info("Recursos liberados correctamente.")


def create_app() -> FastAPI:
    """Fábrica para crear y configurar la aplicación FastAPI."""
    settings = get_settings()
    app = FastAPI(
        title="Realtime Streamer Helper",
        description="Asistente conversacional inteligente para micro-streamers en YouTube Live y OBS Studio.",
        version="0.1.0",
        lifespan=lifespan,
        debug=settings.debug
    )

    # Inicializar estado y servicios base
    app.state.manager = AppStateManager()
    app.state.chat_service = YouTubeChatService(app.state.manager)

    # Middleware CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Montar routers REST
    app.include_router(stream_router)

    # ==========================================================================
    # Endpoints de WebSockets Segmentados
    # ==========================================================================

    @app.websocket("/ws/widget")
    async def websocket_widget_endpoint(websocket: WebSocket):
        """Canal exclusivo para el Browser Source de OBS Studio.
        
        Solo recibe eventos de nuevas sugerencias. Cero sobrecarga de telemetría.
        """
        await ws_manager.connect_widget(websocket)
        try:
            while True:
                # Mantener conexión activa escuchando posibles pings del cliente
                _ = await websocket.receive_text()
        except WebSocketDisconnect:
            await ws_manager.disconnect_widget(websocket)
        except Exception as exc:
            logger.debug(f"Excepción en websocket widget: {exc}")
            await ws_manager.disconnect_widget(websocket)

    @app.websocket("/ws/dashboard")
    async def websocket_dashboard_endpoint(websocket: WebSocket):
        """Canal de control y telemetría para el panel de usuario.
        
        Transmite mensajes de chat, nivel de audio del VU-meter y estado de sesión.
        """
        await ws_manager.connect_dashboard(websocket)
        try:
            # Enviar estado inicial inmediato al dashboard tras conectarse
            initial_state = app.state.manager.get_status_summary()
            await websocket.send_json({
                "event": "initial_state",
                "state": initial_state,
                "video_id": app.state.manager.youtube_video_id
            })

            while True:
                # Escuchar comandos o pings del dashboard
                _ = await websocket.receive_text()
        except WebSocketDisconnect:
            await ws_manager.disconnect_dashboard(websocket)
        except Exception as exc:
            logger.debug(f"Excepción en websocket dashboard: {exc}")
            await ws_manager.disconnect_dashboard(websocket)

    # Endpoint de diagnóstico y salud
    @app.get("/api/health")
    async def health_check(request: Request):
        state: AppStateManager = request.app.state.manager
        chat_service: YouTubeChatService = request.app.state.chat_service
        return {
            "status": "healthy",
            "version": "0.1.0",
            "state": state.get_status_summary(),
            "chat": {
                "is_running": chat_service.is_running,
                "video_id": chat_service.video_id
            },
            "websockets": ws_manager.get_connection_counts()
        }

    # Manejador global de excepciones
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        logger.error(f"Error inesperado en {request.url.path}: {exc}", exc_info=True)
        return JSONResponse(
            status_code=500,
            content={
                "error": True,
                "mensaje": "Ocurrió un error interno en el asistente.",
                "detalle": str(exc) if settings.debug else "Consulta los registros del servidor."
            }
        )

    return app


app = create_app()
