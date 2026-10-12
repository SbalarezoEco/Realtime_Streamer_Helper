"""Stream, chat and session control API routes."""

from typing import Optional
from pydantic import BaseModel, Field
from fastapi import APIRouter, Request, HTTPException

from app.core.state import AppStateManager
from app.services.chat_service import YouTubeChatService
from app.api.websockets import ws_manager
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


# ==============================================================================
# Endpoints de Control de Chat de YouTube
# ==============================================================================

@router.post("/chat/connect")
async def connect_chat(payload: ConnectChatRequest, request: Request):
    """Conecta el asistente al chat en vivo del video de YouTube especificado."""
    chat_service: YouTubeChatService = request.app.state.chat_service
    try:
        result = await chat_service.start(payload.url_or_id)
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
    result = await chat_service.stop()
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
        "recent_messages": recent_messages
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
    await ws_manager.broadcast_to_dashboards({
        "event": "session_stopped",
        "session_id": ended_id
    })

    return {
        "success": True,
        "message": f"Sesión {ended_id} finalizada.",
        "session_id": ended_id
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

    # Notificar también al dashboard para que el streamer sepa que se emitió la prueba
    await ws_manager.broadcast_to_dashboards({
        "event": "widget_test_emitted",
        "data": test_event
    })

    return {
        "success": True,
        "message": "Sugerencia de prueba enviada a OBS Studio.",
        "event": test_event
    }
