"""Stream, chat, audio and session control API routes."""

import asyncio
import time
from typing import Optional
from pydantic import BaseModel, Field
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import PlainTextResponse

from app.core.state import AppStateManager
from app.services.chat_service import YouTubeChatService
from app.services.audio_service import AudioService
from app.services.trigger_service import TriggerService
from app.services.post_stream_service import PostStreamService
from app.api.websockets import ws_manager
from app.db.crud import (
    get_user_config,
    get_latest_session_id,
    save_chat_message,
    create_session,
    update_session,
    finish_session,
    get_session,
    list_sessions,
    delete_session_data,
)
from app.core.privacy import pseudonymize
from app.services.study_export import build_session_report, export_session, review_csv_text, suggestions_csv_text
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


class StartSessionRequest(BaseModel):
    condicion: str = Field(
        default="B",
        pattern="^[ABab]$",
        description="A = sin asistencia (solo registro). B = con sugerencias.",
    )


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

async def _start_voice_capture(app, config) -> str:
    """Arranca micrófono, pipeline de voz (VAD + transcripción local) y monitor de recursos."""
    state: AppStateManager = app.state.manager
    audio_service = getattr(app.state, "audio_service", None)
    if audio_service is not None and not audio_service.is_running:
        await audio_service.start(device_id=config.audio_device_id, threshold=config.umbral_ruido)
    detector = config.detector_voz
    pipeline = getattr(app.state, "speech_pipeline", None)
    if pipeline is not None:
        pipeline.vad.requested = config.detector_voz
        pipeline.vad.allow_rms_fallback = config.vad_respaldo_rms
        pipeline.vad.rms_threshold = config.umbral_ruido
        pipeline.transcriber.set_model_size(config.whisper_modelo)
        detector = await pipeline.start()
        # Cargar faster-whisper en segundo plano (la primera vez puede descargar el modelo)
        asyncio.create_task(asyncio.to_thread(pipeline.transcriber.warm_up))
    else:
        state.voice_detector = config.detector_voz
    monitor = getattr(app.state, "resource_monitor", None)
    if monitor is not None:
        await monitor.start()
    return detector


async def _stop_voice_capture(app) -> None:
    pipeline = getattr(app.state, "speech_pipeline", None)
    if pipeline is not None and pipeline.is_running:
        try:
            await asyncio.wait_for(pipeline.flush(), timeout=15)
        except Exception:
            pass
        await pipeline.stop()
    monitor = getattr(app.state, "resource_monitor", None)
    if monitor is not None:
        await monitor.stop()
    audio_service = getattr(app.state, "audio_service", None)
    if audio_service is not None and audio_service.is_running:
        await audio_service.stop()


@router.post("/session/start")
async def start_session(request: Request, payload: Optional[StartSessionRequest] = None):
    """Inicia una sesión del piloto. Condición A: solo registro. Condición B: con sugerencias."""
    state: AppStateManager = request.app.state.manager
    condicion = (payload.condicion if payload else "B").upper()
    if state.is_session_active:
        return {
            "success": True,
            "message": f"La sesión ya está activa ({state.session_id}).",
            "session_id": state.session_id,
            "condicion": state.session_condition,
        }

    config = await get_user_config()
    state.silence_threshold_seconds = float(config.tiempo_inactividad_voz)
    state.transcript_buffer_seconds = float(config.buffer_transcripcion_segundos)
    state.stream_category = config.categoria_stream or "gaming_general"
    state.stream_title = config.titulo_stream or ""
    session_id = await state.start_session(condition=condicion)
    state.chat_drop_count = 0  # caídas del chat contadas por sesión

    llm_service = request.app.state.llm_service
    llm_service.apply_generation_settings(
        single_provider=config.llm_un_solo_proveedor,
        temperature=config.llm_temperatura,
        max_tokens=config.llm_max_tokens,
    )
    primary = llm_service.primary_provider() if condicion == "B" else None
    try:
        await create_session(
            session_id, condicion,
            inicio=state.session_start_time,
            umbral_silencio_s=float(config.tiempo_inactividad_voz),
            cooldown_s=float(config.cooldown_segundos),
            detector_voz=config.detector_voz,
            whisper_modelo=config.whisper_modelo,
            buffer_transcripcion_s=int(config.buffer_transcripcion_segundos),
            chat_contexto_n=int(config.chat_contexto_n),
            proveedor=primary.id if primary else "",
            modelo=primary.model if primary else "",
            llm_temperatura=float(config.llm_temperatura),
            llm_max_tokens=int(config.llm_max_tokens),
            categoria=state.stream_category,
            titulo=state.stream_title,
        )
        await update_session(session_id, chat_estado=state.chat_status, chat_caidas=state.chat_drop_count)
    except Exception as db_err:
        logger.error(f"No se pudo registrar la sesión: {db_err}")

    detector = await _start_voice_capture(request.app, config)
    try:
        await update_session(session_id, detector_voz=detector)
    except Exception:
        pass
    logger.info(
        f"Sesión {session_id} (condición {condicion}): umbral de silencio {config.tiempo_inactividad_voz} s, "
        f"cooldown {config.cooldown_segundos} s, detector {detector}, whisper {config.whisper_modelo}."
    )

    # El gatillo corre en A y B: en A solo registra silencios, en B además sugiere
    if hasattr(request.app.state, "trigger_service") and not request.app.state.trigger_service.is_running:
        await request.app.state.trigger_service.start()

    await ws_manager.broadcast_to_dashboards({
        "event": "session_started",
        "session_id": session_id,
        "condicion": condicion,
        "detector_voz": detector,
    })

    return {
        "success": True,
        "message": (
            "Sesión B iniciada: se mostrarán sugerencias cuando te quedes en silencio."
            if condicion == "B" else
            "Sesión A iniciada (sin asistencia): solo se registran silencios de voz y chat."
        ),
        "session_id": session_id,
        "condicion": condicion,
        "detector_voz": detector,
    }


@router.post("/session/stop")
async def stop_session(request: Request):
    """Finaliza la sesión, guarda su resumen y exporta JSON/CSV (y el CSV de revisión en B)."""
    state: AppStateManager = request.app.state.manager
    if not state.is_session_active:
        return {
            "success": False,
            "message": "No hay ninguna sesión activa para detener."
        }

    # Lo que se dijo al final todavía cuenta: se transcribe antes de cerrar
    pipeline = getattr(request.app.state, "speech_pipeline", None)
    if pipeline is not None and pipeline.is_running:
        try:
            await asyncio.wait_for(pipeline.flush(), timeout=15)
        except Exception:
            pass

    ended_id = await state.stop_session()

    if hasattr(request.app.state, "trigger_service"):
        await request.app.state.trigger_service.stop()
        await request.app.state.trigger_service.flush_silence_periods(ended_id)

    await _stop_voice_capture(request.app)

    exports = {}
    try:
        await finish_session(ended_id)
        await update_session(ended_id, chat_estado=state.chat_status, chat_caidas=state.chat_drop_count)
        exports = await export_session(ended_id)
    except Exception as exp_err:
        logger.error(f"No se pudo exportar la sesión {ended_id}: {exp_err}")

    await ws_manager.broadcast_to_dashboards({
        "event": "session_stopped",
        "session_id": ended_id,
        "exportaciones": exports,
    })

    return {
        "success": True,
        "message": f"Sesión {ended_id} finalizada.",
        "session_id": ended_id,
        "exportaciones": exports,
    }


@router.get("/sessions")
async def get_sessions():
    """Sesiones registradas (más recientes primero)."""
    return {"sesiones": await list_sessions()}


@router.get("/session/{session_id}/report")
async def get_session_report(session_id: str):
    """Resumen completo de la sesión (JSON)."""
    if not await get_session(session_id):
        raise HTTPException(status_code=404, detail="Sesión no encontrada.")
    return await build_session_report(session_id)


@router.get("/session/{session_id}/export.csv", response_class=PlainTextResponse)
async def get_session_csv(session_id: str):
    """CSV con todas las sugerencias de la sesión y sus marcas de tiempo."""
    if not await get_session(session_id):
        raise HTTPException(status_code=404, detail="Sesión no encontrada.")
    report = await build_session_report(session_id)
    return PlainTextResponse(
        suggestions_csv_text(report["sugerencias"]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{session_id}_sugerencias.csv"'},
    )


@router.get("/session/{session_id}/review.csv", response_class=PlainTextResponse)
async def get_review_csv(session_id: str):
    """CSV de revisión: el creador marca utilidad (1-5) y uso (usada / adaptada / no usada)."""
    session = await get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesión no encontrada.")
    report = await build_session_report(session_id)
    return PlainTextResponse(
        review_csv_text(report["sugerencias"]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{session_id}_revision.csv"'},
    )


@router.delete("/session/{session_id}")
async def delete_session(session_id: str, request: Request):
    """Borra todos los datos guardados de una sesión (no se puede deshacer)."""
    state: AppStateManager = request.app.state.manager
    if state.is_session_active and state.session_id == session_id:
        raise HTTPException(status_code=409, detail="Detén la sesión antes de borrar sus datos.")
    deleted = await delete_session_data(session_id)
    # Los archivos exportados de esa sesión también se borran
    try:
        from app.services.study_export import exports_dir
        import shutil
        folder = exports_dir() / session_id
        if folder.is_dir() and folder.resolve().parent == exports_dir().resolve():
            shutil.rmtree(folder)
    except Exception as fs_err:
        logger.debug(f"No se pudieron borrar las exportaciones de {session_id}: {fs_err}")
    return {"success": True, "session_id": session_id, "filas_borradas": deleted}


@router.post("/session/trigger-now")
async def trigger_suggestion_now(request: Request):
    """Fuerza la generación de una sugerencia inmediata a demanda (botón manual del streamer)."""
    state: AppStateManager = request.app.state.manager
    if not state.is_session_active:
        raise HTTPException(
            status_code=400,
            detail="Debes iniciar la sesión de streaming antes de solicitar sugerencias."
        )

    if state.session_condition != "B":
        raise HTTPException(
            status_code=409,
            detail="La sesión está en condición A (sin asistencia): no se generan sugerencias."
        )
    trigger_service: TriggerService = request.app.state.trigger_service
    result = await trigger_service.fire_trigger(is_manual=True)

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
    analysis_result = await post_stream_service.generate_analysis(target_id, save=True)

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

    try:
        salt = (await get_user_config()).sal_seudonimo
    except Exception:
        salt = ""
    pseudo = pseudonymize(author, salt)
    await state.add_chat_message(pseudo, text)

    if state.is_session_active and state.session_id:
        try:
            await save_chat_message(
                sesion_id=state.session_id,
                autor=pseudo,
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
        state.mark_voice()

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

