"""Configuration and Audio Devices API routes."""

from typing import Optional, Dict, Any
from pydantic import BaseModel, Field
from fastapi import APIRouter, Request, HTTPException

from app.db.crud import get_user_config, update_user_config
from app.services.audio_service import get_input_devices
from app.core.logging_config import logger

router = APIRouter(prefix="/api/config", tags=["Configuration"])


class UpdateConfigRequest(BaseModel):
    api_key: Optional[str] = Field(None, description="Clave API de Google Gemini")
    tiempo_inactividad_chat: Optional[int] = Field(None, ge=5, le=3600)
    tiempo_inactividad_voz: Optional[int] = Field(None, ge=3, le=600)
    cooldown_segundos: Optional[int] = Field(None, ge=10, le=1800)
    modelo_llm: Optional[str] = None
    modo_audio: Optional[str] = None
    audio_device_id: Optional[str] = None
    umbral_ruido: Optional[float] = Field(None, ge=0.0001, le=1.0)
    idioma: Optional[str] = None
    auto_finalizar_stream: Optional[bool] = None
    sonido_notificacion: Optional[bool] = None


@router.get("")
async def get_configuration():
    """Obtiene la configuración activa del usuario."""
    config = await get_user_config()
    # Enmascarar la API key por seguridad en la visualización
    masked_key = ""
    if config.api_key:
        masked_key = config.api_key[:4] + "..." + config.api_key[-4:] if len(config.api_key) > 8 else "***"

    return {
        "config": config.model_dump() if hasattr(config, "model_dump") else config.dict(),
        "masked_api_key": masked_key,
        "has_api_key": bool(config.api_key)
    }


@router.put("")
async def update_configuration(payload: UpdateConfigRequest, request: Request):
    """Actualiza la configuración del usuario y sincroniza los servicios activos."""
    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        return {"success": True, "message": "Sin cambios que aplicar."}

    # 1. Actualizar en SQLite
    updated_config = await update_user_config(updates)

    # 2. Sincronizar API Key en LLMService si se proporcionó
    if "api_key" in updates and hasattr(request.app.state, "llm_service"):
        request.app.state.llm_service.update_api_key(updates["api_key"])

    # 3. Sincronizar dispositivo y umbral de audio si cambiaron
    if hasattr(request.app.state, "audio_service"):
        audio_service = request.app.state.audio_service
        if "umbral_ruido" in updates:
            audio_service.noise_threshold = updates["umbral_ruido"]
        if "audio_device_id" in updates and audio_service.is_running:
            await audio_service.start(
                device_id=updates["audio_device_id"],
                threshold=audio_service.noise_threshold
            )

    logger.info("Configuración actualizada y servicios sincronizados.")
    return {
        "success": True,
        "message": "Configuración guardada exitosamente.",
        "config": updated_config.model_dump() if hasattr(updated_config, "model_dump") else updated_config.dict()
    }


@router.get("/audio-devices")
async def list_audio_devices():
    """Enumera todos los micrófonos físicos y virtuales detectados por el sistema."""
    devices = get_input_devices()
    return {
        "devices": devices,
        "total": len(devices)
    }


@router.get("/fuel-meter")
async def calculate_fuel_meter(request: Request):
    """Calcula el Medidor de Combustible proyectando horas restantes de asistencia y estado de salvaguarda.
    
    Basado en el modo de generación por lotes (Batch Prompting) y la salvaguarda de 5 capas.
    """
    config = await get_user_config()
    chat_sec = config.tiempo_inactividad_chat
    voice_sec = config.tiempo_inactividad_voz
    cooldown_sec = config.cooldown_segundos

    intervalo_minimo_segundos = max(chat_sec, voice_sec) + cooldown_sec
    disparos_por_hora_max = 3600 / max(intervalo_minimo_segundos, 15)

    limite_diario_requests = 1500
    # Con generación por lote (1 llamada = ~10 sugerencias), cada llamada rinde 10x
    factor_lote = 10
    horas_asistencia_estimadas = round((limite_diario_requests * factor_lote) / max(disparos_por_hora_max, 1), 1)

    state: Optional[AppStateManager] = None
    if hasattr(request.app, "state") and hasattr(request.app.state, "manager"):
        state = request.app.state.manager

    circuit_status = state.circuit_breaker_status if state else "CLOSED"
    quota_exhausted = state.quota_exhausted if state else False
    buffer_counts = state.get_buffer_counts() if state else {"ancla_narrativa": 0, "rompehielos": 0}

    modo_salvaguarda = "IA Conectada (Modo Lote 1 RPD = 10x)"
    if quota_exhausted or circuit_status == "OPEN":
        modo_salvaguarda = "Salvaguarda Offline Activa (Cero Cuota / Búfer y Semilla)"
    elif circuit_status == "HALF_OPEN":
        modo_salvaguarda = "Probando Reconexión con Gemini..."

    return {
        "intervalo_minimo_entre_sugerencias_segundos": intervalo_minimo_segundos,
        "max_sugerencias_por_hora": round(disparos_por_hora_max, 1),
        "limite_diario_solicitudes": limite_diario_requests,
        "horas_asistencia_diaria_estimadas": horas_asistencia_estimadas,
        "estado_combustible": "Excelente (100% Gratuito)" if horas_asistencia_estimadas > 10 else "Moderado",
        "circuit_breaker_status": circuit_status,
        "quota_exhausted": quota_exhausted,
        "buffer_counts": buffer_counts,
        "modo_salvaguarda": modo_salvaguarda
    }
