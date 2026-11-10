"""Stream, chat, audio and session control API routes."""

import asyncio
import time
from typing import Optional
from pydantic import BaseModel, Field
from fastapi import APIRouter, Request, HTTPException

from app.core.state import AppStateManager
from app.services.chat_service import YouTubeChatService
from app.services.audio_service import AudioService
from app.services.trigger_service import TriggerService
from app.services.post_stream_service import PostStreamService
from app.api.websockets import ws_manager
from app.db.crud import get_user_config, get_latest_session_id, save_chat_message
from app.core.logging_config import logger

router = APIRouter(prefix="/api/stream", tags=["Stream & Chat"])


# ==============================================================================
# Modelos de Petición (Request Payloads)
# ==============================================================================

class ConnectChatRequest(BaseModel):
    url_or_id: str = Field(
        ...,
        description="URL completa o ID de 11 caracteres de la transmisión en vivo de YouTube"
    )


class TestWidgetRequest(BaseModel):
    texto: Optional[str] = Field(
        default="¡Esta es una sugerencia de prueba! Verifica que sea legible en OBS Studio.",
        description="Texto simulado para probar el widget de OBS"
    )
    tipo: Optional[str] = Field(
        default="rompehielos",
        description="Tipo de sugerencia (rompehielos, ancla_narrativa, trivia)"
    )
    timeout: Optional[int] = Field(
        default=15,
        ge=5,
        le=60,
        description="Tiempo en segundos antes de auto-ocultarse"
    )


class StartAudioRequest(BaseModel):
    device_id: Optional[str] = Field(None, description="ID o índice del dispositivo de entrada")
    threshold: Optional[float] = Field(None, ge=0.0001, le=1.0, description="Umbral RMS de ruido")


class AnalyzeSessionRequest(BaseModel):
    session_id: Optional[str] = Field(None, description="ID de sesión a analizar (por defecto la activa o última)")


class SimulateChatPayload(BaseModel):
    author: Optional[str] = Field(default="Viewer_Demo", description="Nombre del autor simulado")
    text: Optional[str] = Field(default="¡Hola streamer! Buen directo.", description="Mensaje simulado")


class SimulateAudioPayload(BaseModel):
    rms: Optional[float] = Field(default=0.045, ge=0.0, le=1.0, description="Nivel RMS simulado")
    is_speech: Optional[bool] = Field(default=True, description="Indicador si se considera voz activa")


# ==============================================================================
# Endpoints de Control de Chat de YouTube
# ==============================================================================

def stream_lifecycle_lock(app) -> asyncio.Lock:
    """Candado único por aplicación para conectar/desconectar chat + espectadores.

    Conectar y desconectar tocan dos servicios con awaits intermedios (p. ej. la difusión
    WebSocket de `chat_service.stop()`). El candado interno del contador solo ordena sus
    propias llamadas: sin este, una desconexión en curso podía terminar después de una
    conexión nueva y detener el contador recién iniciado. Con él, cada transición
    (chat + espectadores) se aplica completa antes de empezar la siguiente.
    """
    lock = getattr(app.state, "stream_lifecycle_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        app.state.stream_lifecycle_lock = lock
    return lock


@router.post("/chat/connect")
async def connect_chat(payload: ConnectChatRequest, request: Request):
    """Conecta el asistente al chat en vivo del video de YouTube especificado."""
    chat_service: YouTubeChatService = request.app.state.chat_service
    try:
        async with stream_lifecycle_lock(request.app):
            result = await chat_service.start(payload.url_or_id)
            viewer_service = getattr(request.app.state, "viewer_service", None)
            if viewer_service is not None and result.get("video_id"):
                await viewer_service.start(result["video_id"])
        return result
    except ValueError as val_err:
        raise HTTPException(status_code=400, detail=str(val_err))
    except Exception as exc:
        logger.error(f"Error al conectar al chat de YouTube: {exc}")
        raise HTTPException(
            status_code=500,
            detail=f"No se pudo conectar al chat de YouTube: {str(exc)}"
        )


@router.post("/chat/disconnect")
async def disconnect_chat(request: Request):
    """Desconecta el asistente del chat de YouTube."""
    chat_service: YouTubeChatService = request.app.state.chat_service
    async with stream_lifecycle_lock(request.app):
        result = await chat_service.stop()
        viewer_service = getattr(request.app.state, "viewer_service", None)
        if viewer_service is not None:
            await viewer_service.stop()
    return result


@router.get("/chat/status")
async def get_chat_status(request: Request):
    """Obtiene el estado actual de la conexión de chat y el contexto de mensajes recientes."""
    state: AppStateManager = request.app.state.manager
    chat_service: YouTubeChatService = request.app.state.chat_service
    recent_messages = await state.get_recent_chat_context()

    return {
        "is_connected": state.is_chat_connected,
        "is_service_running": chat_service.is_running,
        "video_id": state.youtube_video_id,
        "total_messages_in_window": len(recent_messages),
        "recent_messages": recent_messages,
        "viewers": state.get_viewers_summary()
    }


# ==============================================================================
# Endpoints de Captura de Micrófono y Audio
# ==============================================================================

@router.post("/audio/start")
async def start_audio_capture(payload: StartAudioRequest, request: Request):
    """Inicia la captura acústica del micrófono para VAD y telemetría de VU-meter."""
    audio_service: AudioService = request.app.state.audio_service
    config = await get_user_config()

    device = payload.device_id if payload.device_id is not None else config.audio_device_id
    threshold = payload.threshold if payload.threshold is not None else config.umbral_ruido

    res = await audio_service.start(device_id=device, threshold=threshold)
    return res


@router.post("/audio/stop")
async def stop_audio_capture(request: Request):
    """Detiene la captura de micrófono."""
    audio_service: AudioService = request.app.state.audio_service
    res = await audio_service.stop()
    return res


@router.get("/audio/status")
async def get_audio_status(request: Request):
    """Retorna el estado de captura de audio y el nivel RMS actual."""
    state: AppStateManager = request.app.state.manager
    audio_service: AudioService = request.app.state.audio_service
    return {
        "is_running": audio_service.is_running,
        "device_id": audio_service.device_id,
        "noise_threshold": audio_service.noise_threshold,
        "current_audio_rms": state.current_audio_rms,
        "is_mic_active": state.is_mic_active
    }


# ==============================================================================
# Endpoints de Ciclo de Vida de Sesión
# ==============================================================================

@router.post("/session/start")
async def start_session(request: Request):
    """Inicia una nueva sesión de streaming en vivo para asistencia y registro en SQLite."""
    state: AppStateManager = request.app.state.manager
    if state.is_session_active:
        return {
            "success": True,
            "message": f"La sesión ya está activa ({state.session_id}).",
            "session_id": state.session_id
        }

    session_id = await state.start_session()
    # Iniciar captura de audio si no está activa
    if hasattr(request.app.state, "audio_service") and not request.app.state.audio_service.is_running:
        config = await get_user_config()
        await request.app.state.audio_service.start(
            device_id=config.audio_device_id,
            threshold=config.umbral_ruido
        )

    # Iniciar bucle de monitoreo del gatillo
    if hasattr(request.app.state, "trigger_service") and not request.app.state.trigger_service.is_running:
        await request.app.state.trigger_service.start()

    await ws_manager.broadcast_to_dashboards({
        "event": "session_started",
        "session_id": session_id
    })

    return {
        "success": True,
        "message": "Sesión iniciada exitosamente. Registro de actividad activado.",
        "session_id": session_id
    }


@router.post("/session/stop")
async def stop_session(request: Request):
    """Finaliza la sesión activa."""
    state: AppStateManager = request.app.state.manager
    if not state.is_session_active:
        return {
            "success": False,
            "message": "No hay ninguna sesión activa para detener."
        }

    ended_id = await state.stop_session()

    # Detener bucle de gatillo
    if hasattr(request.app.state, "trigger_service"):
        await request.app.state.trigger_service.stop()

    # Detener captura de audio
    if hasattr(request.app.state, "audio_service") and request.app.state.audio_service.is_running:
        await request.app.state.audio_service.stop()

    await ws_manager.broadcast_to_dashboards({
        "event": "session_stopped",
        "session_id": ended_id
    })

    return {
        "success": True,
        "message": f"Sesión {ended_id} finalizada.",
        "session_id": ended_id
    }


@router.post("/session/trigger-now")
async def trigger_suggestion_now(request: Request):
    """Fuerza la generación de una sugerencia inmediata a demanda (botón manual del streamer)."""
    state: AppStateManager = request.app.state.manager
    if not state.is_session_active:
        raise HTTPException(
            status_code=400,
            detail="Debes iniciar la sesión de streaming antes de solicitar sugerencias."
        )

    trigger_service: TriggerService = request.app.state.trigger_service
    config = await get_user_config()
    state.set_suggestion_context(config.categoria_stream, config.idioma)
    result = await trigger_service.fire_trigger(language=config.idioma, is_manual=True)

    if not result:
        raise HTTPException(status_code=500, detail="No se pudo generar la sugerencia en este momento.")

    return {
        "success": True,
        "message": "Sugerencia generada a demanda y emitida a OBS Studio.",
        "sugerencia": result
    }


@router.post("/session/analyze")
async def analyze_session(payload: AnalyzeSessionRequest, request: Request):
    """Ejecuta el análisis post-stream de la sesión con la cola de IA (o el informe local)."""
    state: AppStateManager = request.app.state.manager
    target_id = payload.session_id or state.session_id

    if not target_id:
        target_id = await get_latest_session_id()

    if not target_id:
        raise HTTPException(
            status_code=400,
            detail="No se encontró ninguna sesión para analizar. Inicia o finaliza una sesión primero."
        )

    post_stream_service: PostStreamService = request.app.state.post_stream_service
    analysis_result = await post_stream_service.generate_analysis(target_id)

    return {
        "success": True,
        "data": analysis_result
    }


# ==============================================================================
# Endpoint de Prueba para el Widget de OBS Studio
# ==============================================================================

@router.post("/widget/test")
async def test_obs_widget(payload: TestWidgetRequest):
    """Envía una sugerencia sintética al canal /ws/widget para calibrar el Browser Source de OBS."""
    test_event = {
        "event": "nueva_sugerencia",
        "id": 999999,
        "texto": payload.texto,
        "tipo": payload.tipo,
        "timeout": payload.timeout
    }

    # Emitir exclusivamente a los widgets de OBS
    await ws_manager.broadcast_to_widgets(test_event)

    # Notificar también al dashboard
    await ws_manager.broadcast_to_dashboards({
        "event": "widget_test_emitted",
        "data": test_event
    })

    return {
        "success": True,
        "message": "Sugerencia de prueba enviada a OBS Studio.",
        "event": test_event
    }


# ==============================================================================
# Endpoints de Demostración en Vivo (Para grabaciones de video y pruebas interactivas)
# ==============================================================================

@router.post("/demo/simulate-chat")
async def demo_simulate_chat(payload: SimulateChatPayload, request: Request):
    """Simula un mensaje de chat entrante en tiempo real hacia el panel web."""
    state: AppStateManager = request.app.state.manager
    author = payload.author or "Espectador_Demo"
    text = payload.text or "¡Hola streamer! Buen directo."

    await state.add_chat_message(author, text)

    if state.is_session_active and state.session_id:
        try:
            await save_chat_message(
                sesion_id=state.session_id,
                autor=author,
                texto=text
            )
        except Exception as err:
            logger.debug(f"Error al persistir chat simulado: {err}")

    await ws_manager.broadcast_to_dashboards({
        "event": "chat_message",
        "author": author,
        "text": text,
        "viewers": state.concurrent_viewers,
        "timestamp": "Ahora"
    })

    return {
        "success": True,
        "author": author,
        "text": text
    }


@router.post("/demo/simulate-audio")
async def demo_simulate_audio(payload: SimulateAudioPayload, request: Request):
    """Simula una variación en el nivel RMS del micrófono para animar el VU-meter."""
    state: AppStateManager = request.app.state.manager
    rms = payload.rms if payload.rms is not None else 0.045
    is_speech = payload.is_speech if payload.is_speech is not None else True

    state.current_audio_rms = rms
    if is_speech:
        state.last_voice_timestamp = time.monotonic()

    await ws_manager.broadcast_to_dashboards({
        "event": "vu_meter",
        "rms": round(rms, 4),
        "is_speech": is_speech,
        "threshold": 0.018
    })

    return {
        "success": True,
        "rms": rms,
        "is_speech": is_speech
    }

