"""FastAPI application entrypoint, lifespan and WebSockets management."""

import asyncio
from pathlib import Path
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.database import init_db
from app.services.chat_service import YouTubeChatService
from app.services.audio_service import AudioService
from app.services.whisper_service import AcousticTranscriptionService
from app.services.llm_service import LLMService
from app.services.validator_service import ValidatorService
from app.services.trigger_service import TriggerService
from app.services.post_stream_service import PostStreamService
from app.services.viewer_service import ViewerCountService
from app.services.speech_pipeline import SpeechPipeline
from app.services.vad_service import VoiceActivityDetector
from app.services.resource_monitor import ResourceMonitor
from app.api.websockets import ws_manager
from app.api.routes_stream import router as stream_router, stream_lifecycle_lock
from app.api.routes_config import router as config_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Ciclo de vida de FastAPI para inicialización y cierre elegante de recursos."""
    logger.info("Iniciando Realtime Streamer Helper...")
    settings = get_settings()

    # 1. Inicializar base de datos SQLite y tablas (incluye migración de claves de IA)
    await init_db(settings.database_path)

    # 2. Inicializar el gestor de estado en memoria si no está presente
    if not hasattr(app.state, "manager") or app.state.manager is None:
        app.state.manager = AppStateManager()

    # 3. Inicializar servicios de IA, Audio y Streaming
    if not hasattr(app.state, "chat_service") or app.state.chat_service is None:
        app.state.chat_service = YouTubeChatService(app.state.manager)

    if not hasattr(app.state, "audio_service") or app.state.audio_service is None:
        app.state.audio_service = AudioService(app.state.manager)

    if not hasattr(app.state, "whisper_service") or app.state.whisper_service is None:
        app.state.whisper_service = _make_transcriber(settings)

    if not hasattr(app.state, "llm_service") or app.state.llm_service is None:
        app.state.llm_service = LLMService()

    # Cargar la cola de IA guardada (orden, claves, modelos y pausas vigentes) y persistir pausas
    try:
        from app.db.crud import get_provider_configs, save_provider_pause
        app.state.llm_service.apply_saved_configs(await get_provider_configs(), restore_pauses=True)
        app.state.llm_service.set_pause_persistence(
            lambda pid, until, kind, detail, **guard: save_provider_pause(pid, until, kind, detail, **guard)
        )
        logger.info(f"Cola de IA cargada: {app.state.llm_service.summary()['texto']}")
    except Exception as llm_err:
        logger.warning(f"No se pudo cargar la cola de IA guardada: {llm_err}")

    if not hasattr(app.state, "validator_service") or app.state.validator_service is None:
        app.state.validator_service = ValidatorService(
            state_manager=app.state.manager,
            audio_service=app.state.audio_service,
            whisper_service=app.state.whisper_service,
            llm_service=app.state.llm_service
        )

    if not hasattr(app.state, "trigger_service") or app.state.trigger_service is None:
        app.state.trigger_service = TriggerService(
            state_manager=app.state.manager,
            llm_service=app.state.llm_service,
            validator_service=app.state.validator_service
        )

    if not hasattr(app.state, "post_stream_service") or app.state.post_stream_service is None:
        app.state.post_stream_service = PostStreamService(app.state.llm_service)

    if not hasattr(app.state, "viewer_service") or app.state.viewer_service is None:
        app.state.viewer_service = ViewerCountService(app.state.manager)

    # 4. Parámetros de generación guardados (proveedor único del piloto, temperatura, máx. tokens)
    try:
        from app.db.crud import get_user_config
        cfg = await get_user_config()
        app.state.llm_service.apply_generation_settings(
            single_provider=cfg.llm_un_solo_proveedor, temperature=cfg.llm_temperatura,
            max_tokens=cfg.llm_max_tokens,
        )
    except Exception as cfg_err:
        logger.debug(f"No se pudieron aplicar los parámetros de generación: {cfg_err}")

    # El contexto del chat es solo el de la sesión en curso: no se precargan sesiones anteriores.

    logger.info("Todos los servicios del asistente han sido inyectados en el ciclo de vida.")

    yield

    # 4. Limpieza ordenada en el apagado
    logger.info("Cerrando Realtime Streamer Helper...")
    if hasattr(app.state, "trigger_service") and app.state.trigger_service.is_running:
        await app.state.trigger_service.stop()

    if getattr(app.state, "speech_pipeline", None) is not None:
        await app.state.speech_pipeline.stop()
    if getattr(app.state, "resource_monitor", None) is not None:
        await app.state.resource_monitor.stop()

    if hasattr(app.state, "audio_service") and app.state.audio_service.is_running:
        await app.state.audio_service.stop()

    # Mismo candado que /chat/connect y /chat/disconnect: una conexión en curso no
    # puede reactivar el chat o el contador después de este apagado.
    async with stream_lifecycle_lock(app):
        if hasattr(app.state, "chat_service") and app.state.chat_service.is_running:
            await app.state.chat_service.stop()

        if hasattr(app.state, "viewer_service") and app.state.viewer_service.is_running:
            await app.state.viewer_service.stop()

    if hasattr(app.state, "llm_service"):
        await app.state.llm_service.aclose()

    if hasattr(app.state, "manager") and app.state.manager.is_session_active:
        await app.state.manager.stop_session()

    logger.info("Recursos liberados correctamente.")


def _make_transcriber(settings) -> AcousticTranscriptionService:
    return AcousticTranscriptionService(
        model_size=settings.default_whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
        language=settings.whisper_language,
    )


def redact_validation_errors(errors) -> list:
    """Deja de cada error de validación solo `type`, `loc` y `msg` (nunca el valor recibido)."""
    safe = []
    for err in errors:
        safe.append({
            "type": str(err.get("type", "")),
            "loc": [part if isinstance(part, (str, int)) else str(part) for part in err.get("loc", ())],
            "msg": str(err.get("msg", "")),
        })
    return safe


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

    # Inicializar estado y dependencias en la fábrica para entornos ASGI y de test
    app.state.manager = AppStateManager()
    app.state.chat_service = YouTubeChatService(app.state.manager)
    app.state.audio_service = AudioService(app.state.manager)
    app.state.whisper_service = _make_transcriber(settings)
    app.state.llm_service = LLMService()
    app.state.speech_pipeline = SpeechPipeline(
        state_manager=app.state.manager,
        audio_service=app.state.audio_service,
        transcriber=app.state.whisper_service,
        vad=VoiceActivityDetector(
            detector=settings.default_voice_detector,
            rms_threshold=settings.default_noise_threshold,
            allow_rms_fallback=settings.default_vad_rms_fallback,
        ),
    )
    app.state.resource_monitor = ResourceMonitor(
        app.state.manager, interval_seconds=settings.resource_sample_seconds
    )
    app.state.validator_service = ValidatorService(
        state_manager=app.state.manager,
        audio_service=app.state.audio_service,
        whisper_service=app.state.whisper_service,
        llm_service=app.state.llm_service,
        speech_pipeline=app.state.speech_pipeline,
    )
    app.state.trigger_service = TriggerService(
        state_manager=app.state.manager,
        llm_service=app.state.llm_service,
        validator_service=app.state.validator_service
    )
    app.state.post_stream_service = PostStreamService(app.state.llm_service)
    app.state.viewer_service = ViewerCountService(app.state.manager)
    # Serializa conectar/desconectar (chat + espectadores) como una sola transición
    app.state.stream_lifecycle_lock = asyncio.Lock()

    # Middleware CORS: el panel y el widget usan el mismo origen y no lo necesitan. Solo se
    # aceptan orígenes locales para que una web externa no pueda cambiar o borrar claves.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # El navegador (y la fuente de navegador de OBS) debe revalidar el panel, el widget y sus
    # archivos estáticos: sin esto seguían mostrando versiones viejas tras actualizar el código.
    @app.middleware("http")
    async def no_stale_frontend(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/static/") or path in ("/config", "/widget"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # Montar routers REST
    app.include_router(stream_router)
    app.include_router(config_router)

    # Montar archivos estáticos y rutas de interfaz web (Vanilla HTML5/CSS3/JS)
    base_dir = Path(__file__).resolve().parent
    static_dir = base_dir / "static"
    templates_dir = base_dir / "templates"

    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/config", include_in_schema=False)
    async def serve_config_page():
        return FileResponse(templates_dir / "config.html")

    @app.get("/widget", include_in_schema=False)
    async def serve_widget_page():
        return FileResponse(templates_dir / "widget.html")

    @app.get("/", include_in_schema=False)
    async def root_redirect():
        return RedirectResponse(url="/config")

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
                raw = await websocket.receive_text()
                # El widget confirma cuándo la sugerencia ya es visible: marca t_visible (latencia)
                try:
                    import json as _json
                    message = _json.loads(raw)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("event") == "sugerencia_visible":
                    try:
                        suggestion_id = int(message.get("id") or 0)
                    except (TypeError, ValueError):
                        suggestion_id = 0
                    if suggestion_id > 0:
                        await app.state.trigger_service.mark_visible(suggestion_id)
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
            # Enviar snapshot inicial del estado
            initial_state = app.state.manager.get_status_summary()
            await websocket.send_json({
                "event": "initial_state",
                "state": initial_state,
                "video_id": app.state.manager.youtube_video_id,
                "recent_messages": app.state.manager.get_sliding_window(),
                "ia": app.state.llm_service.summary()
            })

            while True:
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
        audio_service: AudioService = request.app.state.audio_service
        return {
            "status": "healthy",
            "version": "0.1.0",
            "state": state.get_status_summary(),
            "chat": {
                "is_running": chat_service.is_running,
                "video_id": chat_service.video_id
            },
            "audio": {
                "is_running": audio_service.is_running,
                "is_mic_active": state.is_mic_active
            },
            "websockets": ws_manager.get_connection_counts(),
            "ia": request.app.state.llm_service.summary(),
            "transcripcion": {
                "modelo": request.app.state.whisper_service.model_label,
                "pipeline_activo": request.app.state.speech_pipeline.is_running,
                "segmentos": request.app.state.speech_pipeline.segments_transcribed,
                "ultimo_ms": request.app.state.speech_pipeline.last_transcription_ms,
                "error_carga": request.app.state.whisper_service.load_error or None,
            }
        }

    # Errores de validación (422) sin eco de lo recibido. El manejador predeterminado de FastAPI
    # devuelve `detail[].input` (y `ctx`), que incluiría una clave API rechazada por tener un
    # salto de línea o un largo inválido. Solo se devuelve qué campo falló y por qué.
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": redact_validation_errors(exc.errors())})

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
