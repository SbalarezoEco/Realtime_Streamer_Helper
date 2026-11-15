"""Configuration, AI provider queue and Audio Devices API routes."""

import asyncio
from typing import Literal, Optional, List, Dict, Any
from pydantic import BaseModel, Field, field_validator
from fastapi import APIRouter, Request, HTTPException

from app.core.llm_catalog import PROVIDERS, is_valid_model
from app.db.crud import (
    get_user_config,
    update_user_config,
    get_provider_configs,
    save_provider_order,
    update_provider_config,
)
from app.services.audio_service import get_input_devices, is_audio_backend_available, PORTAUDIO_HELP
from app.core.privacy import DATA_NEVER_SENT, DATA_SENT_TO_PROVIDER, REPORT_TRANSCRIPT_SENT
from app.core.config import get_settings
from app.core.logging_config import logger

router = APIRouter(prefix="/api/config", tags=["Configuration"])


def _provider_lock(request: Request) -> asyncio.Lock:
    """Bloqueo de la cola de IA de esta app: serializa escrituras y recargas desde SQLite.

    Vive en `app.state` (uno por app y bucle de eventos) en lugar de ser global del módulo.
    """
    lock = getattr(request.app.state, "provider_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.provider_lock = lock
    return lock


# Campos que nunca se devuelven al navegador
SECRET_FIELDS = {"api_key", "sal_seudonimo"}


def _public_config(config) -> Dict[str, Any]:
    data = config.model_dump()
    for key in SECRET_FIELDS:
        data.pop(key, None)
    return data


def _clean_key(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("La clave no puede tener espacios en medio. Cópiala de nuevo.")
    if cleaned and not 10 <= len(cleaned) <= 300:
        raise ValueError("La clave no tiene un largo válido. Cópiala de nuevo.")
    return cleaned


class UpdateConfigRequest(BaseModel):
    api_key: Optional[str] = Field(None, description="(Compatibilidad) Clave API de Google Gemini")
    tiempo_inactividad_chat: Optional[int] = Field(None, ge=5, le=3600)
    tiempo_inactividad_voz: Optional[int] = Field(None, ge=3, le=600)
    cooldown_segundos: Optional[int] = Field(None, ge=10, le=1800)
    modelo_llm: Optional[str] = None
    modo_audio: Optional[str] = None
    audio_device_id: Optional[str] = None
    umbral_ruido: Optional[float] = Field(None, ge=0.0001, le=1.0)
    idioma: Optional[str] = None
    categoria_stream: Optional[str] = None
    auto_finalizar_stream: Optional[bool] = None
    sonido_notificacion: Optional[bool] = None
    titulo_stream: Optional[str] = Field(None, max_length=200)
    detector_voz: Optional[Literal["silero", "rms"]] = None
    vad_respaldo_rms: Optional[bool] = None
    whisper_modelo: Optional[Literal["base", "small"]] = None
    buffer_transcripcion_segundos: Optional[int] = Field(None, ge=30, le=900)
    chat_contexto_n: Optional[int] = Field(None, ge=0, le=50)
    llm_temperatura: Optional[float] = Field(None, ge=0.0, le=2.0)
    llm_max_tokens: Optional[int] = Field(None, ge=32, le=4096)
    llm_un_solo_proveedor: Optional[bool] = None
    informe_enviar_transcripcion: Optional[bool] = None

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, v):
        return _clean_key(v)


class ProviderOrderRequest(BaseModel):
    orden: List[str] = Field(..., description="Los 4 proveedores en el orden deseado, sin repetir")


class ProviderUpdateRequest(BaseModel):
    habilitado: Optional[bool] = None
    modelo: Optional[str] = None
    api_key: Optional[str] = Field(None, description="Nueva clave (se guarda, nunca se devuelve)")
    borrar_clave: Optional[bool] = False

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, v):
        return _clean_key(v)


async def _reload_router_locked(request: Request) -> None:
    """Recarga la cola de IA en memoria desde SQLite. Exige tener `_provider_lock(request)`.

    La lectura y la aplicación ocurren dentro del mismo bloqueo que las escrituras de
    configuración (este) y que los cambios de salud con su persistencia (el del servicio, en
    `reload_saved_configs`): así una lectura lenta nunca puede aplicar una instantánea anterior
    encima de un cambio ya hecho (una clave sustituida, el orden viejo o una pausa ya quitada).
    """
    llm_service = getattr(request.app.state, "llm_service", None)
    if llm_service is None:
        return
    try:
        # Se busca el nombre en cada llamada para que las pruebas puedan interceptar la lectura
        await llm_service.reload_saved_configs(lambda: get_provider_configs())
    except Exception as exc:
        logger.warning(f"No se pudo leer la cola de IA desde SQLite: {exc}")


async def _sync_router(request: Request) -> None:
    """Recarga la cola de IA serializada con las escrituras (para endpoints de solo lectura)."""
    async with _provider_lock(request):
        await _reload_router_locked(request)


def _providers_payload(request: Request) -> Dict[str, Any]:
    llm_service = request.app.state.llm_service
    return {
        "proveedores": llm_service.provider_status(),
        "orden": llm_service.get_order(),
        "resumen": llm_service.summary(),
    }


@router.get("")
async def get_configuration(request: Request):
    """Obtiene la configuración activa del usuario (sin claves)."""
    config = await get_user_config()
    providers = await get_provider_configs()
    return {
        "config": _public_config(config),
        "has_api_key": any(p.api_key for p in providers),
        "proveedores_con_clave": [p.proveedor for p in providers if p.api_key],
    }


@router.put("")
async def update_configuration(payload: UpdateConfigRequest, request: Request):
    """Actualiza la configuración del usuario y sincroniza los servicios activos."""
    updates = {k: v for k, v in payload.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        return {"success": True, "message": "Sin cambios que aplicar."}

    # Compatibilidad: api_key suelta = clave de Gemini, guardada en la cola de proveedores
    legacy_key = updates.pop("api_key", None)
    if legacy_key:  # vacío = sin cambios (para borrar una clave está «Quitar clave»)
        async with _provider_lock(request):
            await update_provider_config("gemini", {"api_key": legacy_key})
            await _reload_router_locked(request)

    previous = await get_user_config()

    # 1. Actualizar en SQLite
    updated_config = await update_user_config(updates) if updates else previous

    # 2. Si cambió la categoría o el idioma, el búfer de IA ya no aplica: se vacía y los lotes
    #    que se estén generando con el contexto anterior se descartarán al llegar.
    state = getattr(request.app.state, "manager", None)
    if state is not None:
        changed = updated_config.categoria_stream != previous.categoria_stream or updated_config.idioma != previous.idioma
        if not state.set_suggestion_context(updated_config.categoria_stream, updated_config.idioma) and changed:
            state.clear_suggestion_buffer()

    # 2b. Parámetros de generación y contexto
    llm_service = getattr(request.app.state, "llm_service", None)
    if llm_service is not None:
        llm_service.apply_generation_settings(
            single_provider=updated_config.llm_un_solo_proveedor,
            temperature=updated_config.llm_temperatura,
            max_tokens=updated_config.llm_max_tokens,
        )
    if state is not None:
        state.stream_title = updated_config.titulo_stream or ""
        state.transcript_buffer_seconds = float(updated_config.buffer_transcripcion_segundos)
        if not state.is_session_active:
            state.silence_threshold_seconds = float(updated_config.tiempo_inactividad_voz)
    pipeline = getattr(request.app.state, "speech_pipeline", None)
    if pipeline is not None and not (state is not None and state.is_session_active):
        # El detector y el modelo se fijan al iniciar cada sesión (quedan registrados en ella)
        pipeline.vad.requested = updated_config.detector_voz
        pipeline.vad.allow_rms_fallback = updated_config.vad_respaldo_rms
        pipeline.transcriber.set_model_size(updated_config.whisper_modelo)

    # 3. Sincronizar dispositivo y umbral de audio si cambiaron
    if hasattr(request.app.state, "audio_service"):
        audio_service = request.app.state.audio_service
        if "umbral_ruido" in updates:
            audio_service.noise_threshold = updates["umbral_ruido"]
            if pipeline is not None:
                pipeline.vad.rms_threshold = updates["umbral_ruido"]
        if "audio_device_id" in updates and audio_service.is_running:
            await audio_service.start(
                device_id=updates["audio_device_id"],
                threshold=audio_service.noise_threshold
            )

    logger.info("Configuración actualizada y servicios sincronizados.")
    return {
        "success": True,
        "message": "Configuración guardada exitosamente.",
        "config": _public_config(updated_config)
    }


# ==============================================================================
# Cola de proveedores de IA
# ==============================================================================

@router.get("/providers")
async def list_providers(request: Request):
    """Proveedores en orden, con su estado (listo, sin clave, desactivado, en pausa). Sin claves."""
    await _sync_router(request)
    return _providers_payload(request)


@router.put("/providers/order")
async def update_provider_order(payload: ProviderOrderRequest, request: Request):
    """Guarda el nuevo orden de la cola (los 4 proveedores, sin repetir) de forma atómica."""
    async with _provider_lock(request):
        try:
            await save_provider_order(payload.orden)
        except ValueError as err:
            raise HTTPException(status_code=422, detail=str(err))
        await _reload_router_locked(request)
    logger.info(f"Nuevo orden de IA: {' → '.join(payload.orden)}")
    return {"success": True, **_providers_payload(request)}


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: str, payload: ProviderUpdateRequest, request: Request):
    """Cambia clave, modelo o interruptor de un proveedor."""
    if provider_id not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Proveedor desconocido.")
    updates: Dict[str, Any] = {}
    if payload.habilitado is not None:
        updates["habilitado"] = payload.habilitado
    if payload.modelo is not None:
        if not is_valid_model(provider_id, payload.modelo):
            raise HTTPException(status_code=422, detail=f"Modelo no permitido para {PROVIDERS[provider_id].nombre}.")
        updates["modelo"] = payload.modelo
    if payload.borrar_clave:
        updates["api_key"] = ""
    elif payload.api_key:
        updates["api_key"] = payload.api_key
    if not updates:
        return {"success": True, "message": "Sin cambios que aplicar.", **_providers_payload(request)}

    async with _provider_lock(request):
        await update_provider_config(provider_id, updates)
        await _reload_router_locked(request)

    changed = ", ".join("clave" if k == "api_key" else k for k in updates)
    logger.info(f"Proveedor {PROVIDERS[provider_id].nombre} actualizado ({changed}).")
    return {"success": True, "message": "Proveedor actualizado.", **_providers_payload(request)}


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: str, request: Request):
    """Comprueba la clave y el modelo del proveedor sin generar texto (no gasta cuota)."""
    if provider_id not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Proveedor desconocido.")
    await _sync_router(request)
    result = await request.app.state.llm_service.check_provider(provider_id)
    return {**result, **_providers_payload(request)}


@router.get("/privacy")
async def privacy_summary(request: Request):
    """Qué se envía al proveedor de IA en cada disparo y qué no sale nunca del equipo."""
    llm_service = request.app.state.llm_service
    primary = llm_service.primary_provider()
    try:
        report_enabled = bool((await get_user_config()).informe_enviar_transcripcion)
    except Exception:
        report_enabled = True
    report_line = REPORT_TRANSCRIPT_SENT.format(
        max_words=get_settings().report_transcript_max_words,
        estado=("Activado (se puede desactivar en la configuración)." if report_enabled
                else "Desactivado: el informe no envía transcripción."),
    )
    return {
        "proveedor": PROVIDERS[primary.id].nombre if primary else None,
        "modelo": primary.model if primary else None,
        "se_envia": [*DATA_SENT_TO_PROVIDER, report_line],
        "informe_enviar_transcripcion": report_enabled,
        "nunca_se_envia": DATA_NEVER_SENT,
        "recomendacion": (
            "Si usas Groq, activa Zero Data Retention en la consola de Groq (Settings → Data Controls) "
            "para que no conserve las peticiones."
        ),
    }


@router.get("/audio-devices")
async def list_audio_devices():
    """Enumera todos los micrófonos físicos y virtuales detectados por el sistema."""
    devices = get_input_devices()
    return {
        "devices": devices,
        "total": len(devices),
        "audio_disponible": is_audio_backend_available(),
        "mensaje": "" if is_audio_backend_available() else PORTAUDIO_HELP,
    }


@router.get("/fuel-meter")
async def calculate_fuel_meter(request: Request):
    """Medidor de combustible: ritmo de uso de la IA y estado de la cola de respaldo.

    No asume ninguna cuota fija: cada proveedor informa sus límites al fallar y la app
    pausa solo a ese proveedor. Con todos en pausa sigue funcionando con caché y semilla.
    """
    config = await get_user_config()
    voice_sec = config.tiempo_inactividad_voz
    cooldown_sec = config.cooldown_segundos

    # Una llamada por disparo; entre disparos pasan como mínimo el cooldown y el umbral de silencio
    intervalo_minimo_segundos = max(voice_sec, cooldown_sec)
    disparos_por_hora_max = 3600 / max(intervalo_minimo_segundos, 15)
    factor_lote = 1
    llamadas_por_hora = round(disparos_por_hora_max, 2)

    state = getattr(request.app.state, "manager", None)
    buffer_counts = state.get_buffer_counts() if state else {"ancla_narrativa": 0, "rompehielos": 0}
    llm_service = request.app.state.llm_service
    resumen = llm_service.summary()
    proveedores = llm_service.provider_status()
    en_pausa = [p for p in proveedores if p["estado"] == "en_pausa"]

    if resumen["modo"] == "ia":
        estado = "IA conectada"
    elif resumen["modo"] == "respaldo_local":
        estado = "IA en pausa: respaldo local activo"
    else:
        estado = "Sin claves de IA: respaldo local activo"

    return {
        "intervalo_minimo_entre_sugerencias_segundos": intervalo_minimo_segundos,
        "max_sugerencias_por_hora": round(disparos_por_hora_max, 1),
        "llamadas_ia_por_hora_estimadas": llamadas_por_hora,
        "sugerencias_por_llamada": factor_lote,
        "estado_combustible": estado,
        "modo_salvaguarda": resumen["texto"],
        "proveedor_activo": resumen["proveedor_activo"],
        "modelo_activo": resumen["modelo_activo"],
        "proveedores_disponibles": resumen["disponibles"],
        "proveedores_configurados": resumen["configurados"],
        "proveedores_en_pausa": [
            {"id": p["id"], "nombre": p["nombre"], **(p["pausa"] or {})} for p in en_pausa
        ],
        # Dos orígenes distintos: lo último que vio OBS (puede venir de caché o semilla) y lo
        # último que generó la IA (un lote del búfer o el informe post-stream).
        "ultima_sugerencia": getattr(state, "last_emitted_origin", None) if state else None,
        "ultima_generacion": resumen["ultima_respuesta"],
        "buffer_counts": buffer_counts,
    }
