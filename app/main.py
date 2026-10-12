"""FastAPI application entrypoint and lifespan management."""

from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.database import init_db


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Ciclo de vida de FastAPI para inicialización y cierre elegante de recursos."""
    logger.info("Iniciando Realtime Streamer Helper...")
    settings = get_settings()

    # 1. Inicializar base de datos SQLite y tablas
    await init_db(settings.database_path)

    # 2. Inicializar el gestor de estado en memoria
    if not hasattr(app.state, "manager") or app.state.manager is None:
        app.state.manager = AppStateManager()
    logger.info("AppStateManager listo en el ciclo de vida.")

    yield

    # 3. Limpieza en el apagado
    logger.info("Cerrando Realtime Streamer Helper...")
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

    # Asegurar que el estado esté siempre presente, incluso en entornos de test ASGI
    app.state.manager = AppStateManager()

    # Configuración de CORS para permitir conexiones desde OBS Browser Source y Frontend
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Endpoint de salud y diagnóstico
    @app.get("/api/health")
    async def health_check(request: Request):
        state: AppStateManager = request.app.state.manager
        return {
            "status": "healthy",
            "version": "0.1.0",
            "state": state.get_status_summary()
        }

    # Manejador global de excepciones para respuestas amigables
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
