"""Gatillo por silencio de VOZ del creador y generación contextual (una llamada por disparo).

- Se dispara cuando el creador lleva en silencio de voz el umbral configurado y pasó el
  cooldown. El chat no es condición: con chat vacío estaría siempre inactivo; solo es contexto.
- Condición A (sin asistencia): modo registro. Se detectan y guardan los silencios, pero nunca
  se genera ni se muestra nada.
- Condición B: en cada disparo se pide UNA sugerencia al proveedor con la transcripción reciente,
  los últimos N mensajes del chat (seudonimizados, sin los del propio creador), categoría y título.
  Si la API falla, se usa respaldo: caché de sugerencias anteriores del LLM y, por último, el
  banco semilla. Cada sugerencia registra su fuente (llm, cache, semilla) y sus marcas de tiempo.
- Nada se publica en el chat: la sugerencia solo llega al widget que ve el creador.
"""

import asyncio
import time
from typing import Any, Dict, List, Optional

from app.core.llm_catalog import PROVIDERS
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.crud import (
    get_cached_llm_suggestion,
    get_user_config,
    record_cached_suggestion_used,
    save_cached_suggestions,
    save_silence_periods,
    save_suggestion,
    update_suggestion_times,
)
from app.services.llm_service import LLMService
from app.services.validator_service import ValidatorService

SUGGESTION_TYPE = "continuar_hablando"
FUENTE_LLM = "llm"
FUENTE_CACHE = "cache"
FUENTE_SEMILLA = "semilla"


class TriggerService:
    """Orquesta la detección de silencio de voz y la emisión de sugerencias."""

    def __init__(
        self,
        state_manager: AppStateManager,
        llm_service: LLMService,
        validator_service: ValidatorService,
        ws_manager: Optional[Any] = None,
        check_interval_seconds: float = 1.0,
        db_path: Optional[str] = None,
        clock=time.time,
    ):
        self.state = state_manager
        self.llm_service = llm_service
        self.validator_service = validator_service
        self._ws_manager = ws_manager
        self.check_interval_seconds = check_interval_seconds
        self.db_path = db_path
        self._clock = clock
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._fire_lock = asyncio.Lock()
        # Valores vigentes (se registran en cada sugerencia)
        self.voice_timeout_seconds: float = 15.0
        self.cooldown_seconds: float = 75.0
        self.chat_context_n: int = 10

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    async def _load_config(self) -> Any:
        config = await get_user_config(self.db_path)
        self.voice_timeout_seconds = float(config.tiempo_inactividad_voz)
        self.cooldown_seconds = float(config.cooldown_segundos)
        self.chat_context_n = int(config.chat_contexto_n)
        self.state.silence_threshold_seconds = self.voice_timeout_seconds
        self.state.transcript_buffer_seconds = float(config.buffer_transcripcion_segundos)
        self.state.stream_category = config.categoria_stream or "gaming_general"
        self.state.stream_title = config.titulo_stream or ""
        self.llm_service.apply_generation_settings(
            single_provider=config.llm_un_solo_proveedor,
            temperature=config.llm_temperatura,
            max_tokens=config.llm_max_tokens,
        )
        return config

    async def start(self) -> None:
        if self.is_running:
            return
        try:
            await self._load_config()
        except Exception as cfg_err:
            logger.debug(f"No se pudo leer la configuración al iniciar el gatillo: {cfg_err}")
        self._running = True
        self._task = asyncio.create_task(self._monitor_loop())
        logger.info("Gatillo por silencio de voz iniciado.")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        await self.flush_silence_periods()
        logger.info("Gatillo detenido.")

    async def flush_silence_periods(self, session_id: Optional[str] = None) -> int:
        """Guarda en SQLite los periodos de silencio cerrados (condiciones A y B)."""
        periods = self.state.drain_silence_periods()
        target = session_id or self.state.session_id
        if not periods or not target:
            return 0
        try:
            return await save_silence_periods(target, periods, db_path=self.db_path)
        except Exception as db_err:
            logger.error(f"No se pudieron guardar los periodos de silencio: {db_err}")
            return 0

    async def _monitor_loop(self) -> None:
        try:
            while self._running:
                await asyncio.sleep(self.check_interval_seconds)
                if not self.state.is_session_active:
                    continue
                try:
                    await self._load_config()
                except Exception as cfg_err:
                    logger.debug(f"Configuración no disponible en este ciclo: {cfg_err}")
                await self.flush_silence_periods()
                should_fire = await self.state.can_fire_trigger(
                    voice_timeout_seconds=self.voice_timeout_seconds,
                    cooldown_seconds=self.cooldown_seconds,
                )
                if should_fire:
                    logger.info(
                        f"Gatillo activado: {self.state.voice_silence_seconds():.1f} s de silencio de voz "
                        f"(umbral {self.voice_timeout_seconds:.0f} s)."
                    )
                    await self.fire_trigger()
        except asyncio.CancelledError:
            logger.info("Bucle del gatillo cancelado.")
        except Exception as exc:
            logger.error(f"Error inesperado en el bucle del gatillo: {exc}")

    # ------------------------------------------------------------------ contexto
    def build_chat_context(self) -> List[Dict[str, Any]]:
        """Últimos N mensajes del chat (ya seudonimizados y sin los del creador)."""
        if self.chat_context_n <= 0:
            return []
        messages = [m for m in self.state.get_sliding_window() if not m.get("es_creador")]
        return [{"autor": m.get("autor", ""), "texto": m.get("texto", "")} for m in messages[-self.chat_context_n:]]

    async def _fallback(self, category: str, avoid: List[str]) -> Dict[str, Any]:
        try:
            cached = await get_cached_llm_suggestion(category, exclude_texts=avoid, db_path=self.db_path)
            if cached:
                return {"texto": cached, "fuente": FUENTE_CACHE}
        except Exception as cache_err:
            logger.debug(f"Error consultando la caché: {cache_err}")
        from app.core.seed_bank import get_random_seed_suggestion
        text = get_random_seed_suggestion(category=category, is_solo=True)
        for _ in range(5):
            if text not in avoid:
                break
            text = get_random_seed_suggestion(category=category, is_solo=True)
        return {"texto": text, "fuente": FUENTE_SEMILLA}

    # ------------------------------------------------------------------ disparo
    async def fire_trigger(self, language: Optional[str] = None, is_manual: bool = False) -> Optional[Dict[str, Any]]:
        """Genera y muestra una sugerencia (solo en condición B). `language` se ignora: español fijo."""
        if not self.state.is_session_active:
            logger.warning("Intento de disparar sugerencia sin una sesión activa.")
            return None
        if self.state.session_condition != "B":
            logger.info("Sesión en condición A (sin asistencia): no se generan sugerencias.")
            return None
        if self._fire_lock.locked():
            return None
        async with self._fire_lock:
            return await self._fire(is_manual)

    async def _fire(self, is_manual: bool) -> Optional[Dict[str, Any]]:
        clock = self._clock
        t_gatillo = clock()
        t_inicio_silencio = self.state.last_voice_wall
        # El cooldown cuenta desde el disparo: no se vuelve a disparar mientras se genera
        self.state.last_suggestion_timestamp = time.monotonic()

        category = self.state.stream_category or "gaming_general"
        title = self.state.stream_title or ""
        transcript = self.state.get_recent_transcript(t_gatillo)
        chat_messages = self.build_chat_context()
        avoid = list(self.state.recent_suggestions)[-3:]

        result = await self.llm_service.generate_contextual_suggestion(
            transcript=transcript, chat_messages=chat_messages, category=category,
            stream_title=title, avoid=avoid, clock=clock,
        )
        tokens = 0
        proveedor = modelo = ""
        error_llm = ""
        if result.get("ok") and result.get("texto"):
            texto, fuente = result["texto"], FUENTE_LLM
            proveedor, modelo = result.get("proveedor") or "", result.get("modelo") or ""
            tokens = int(result.get("tokens_usados") or 0)
        else:
            error_llm = str(result.get("error") or "")
            logger.info(f"Sin respuesta del proveedor ({error_llm or 'error'}): se usa respaldo local.")
            chosen = await self._fallback(category, avoid)
            texto, fuente = chosen["texto"], chosen["fuente"]

        if not self.state.is_session_active or self.state.session_condition != "B":
            logger.info("La sesión terminó mientras se generaba la sugerencia: no se muestra.")
            return None

        sug_id = 0
        try:
            sug_id = await save_suggestion(
                sesion_id=self.state.session_id or "sesion_default",
                texto_sugerencia=texto,
                espectadores=0,
                tokens_usados=tokens,
                tipo_sugerencia=SUGGESTION_TYPE,
                db_path=self.db_path,
                fuente=fuente,
                proveedor=proveedor,
                modelo=modelo,
                condicion="B",
                t_inicio_silencio=t_inicio_silencio,
                t_gatillo=t_gatillo,
                t_solicitud_llm=result.get("t_solicitud"),
                t_respuesta_llm=result.get("t_respuesta"),
                umbral_silencio_s=self.voice_timeout_seconds,
                cooldown_s=self.cooldown_seconds,
                palabras_transcripcion=len(transcript.split()),
                mensajes_chat_contexto=len(chat_messages),
                error_llm=error_llm[:300],
            )
        except Exception as db_err:
            logger.error(f"Error al guardar la sugerencia en SQLite: {db_err}")

        if fuente == FUENTE_LLM:
            try:
                await save_cached_suggestions([{
                    "categoria": category, "tipo_sugerencia": SUGGESTION_TYPE, "texto": texto,
                    "fuente": f"llm:{proveedor}:{modelo}",
                }], db_path=self.db_path)
            except Exception as cache_err:
                logger.debug(f"No se pudo guardar la sugerencia en la caché: {cache_err}")
        elif fuente == FUENTE_CACHE:
            try:
                await record_cached_suggestion_used(texto, db_path=self.db_path)
            except Exception:
                pass

        self.state.recent_suggestions.append(texto)
        await self.state.record_suggestion_emitted(
            suggestion_id=sug_id, text=texto, suggestion_type=SUGGESTION_TYPE, viewers=0
        )

        event_payload = {
            "event": "nueva_sugerencia",
            "id": sug_id,
            "texto": texto,
            "tipo": SUGGESTION_TYPE,
            "timeout": 15,
            "is_manual": is_manual,
            "fuente": fuente,
            "proveedor": proveedor or None,
            "proveedor_nombre": PROVIDERS[proveedor].nombre if proveedor in PROVIDERS else None,
            "modelo": modelo or None,
            "t_gatillo": t_gatillo,
        }
        self.state.last_emitted_origin = {
            "fuente": fuente,
            "proveedor": proveedor or None,
            "nombre": event_payload["proveedor_nombre"],
            "modelo": modelo or None,
            "hora": round(time.time(), 1),
        }

        if self.ws_manager:
            await self.ws_manager.broadcast_to_widgets({
                key: event_payload[key] for key in ("event", "id", "texto", "tipo", "timeout", "is_manual")
            })
        t_emitida = clock()
        event_payload["t_emitida"] = t_emitida
        if sug_id:
            try:
                await update_suggestion_times(sug_id, db_path=self.db_path, t_emitida=t_emitida)
            except Exception as db_err:
                logger.debug(f"No se pudo registrar t_emitida: {db_err}")
        if self.ws_manager:
            await self.ws_manager.broadcast_to_dashboards(event_payload)

        logger.info(
            f"Sugerencia #{sug_id} ({fuente}) mostrada en {1000 * (t_emitida - t_gatillo):.0f} ms desde el gatillo."
        )
        self.validator_service.start_validation(
            suggestion_id=sug_id, suggestion_text=texto, start_wall=t_emitida
        )
        return event_payload

    async def mark_visible(self, suggestion_id: int, t_visible: Optional[float] = None) -> bool:
        """El widget confirmó que la sugerencia ya está en pantalla."""
        t_visible = t_visible if t_visible is not None else self._clock()
        try:
            changed = await update_suggestion_times(suggestion_id, db_path=self.db_path, t_visible=t_visible)
        except Exception as db_err:
            logger.debug(f"No se pudo registrar t_visible: {db_err}")
            return False
        if changed and self.ws_manager:
            await self.ws_manager.broadcast_to_dashboards({
                "event": "sugerencia_visible", "id": suggestion_id, "t_visible": t_visible,
            })
        return changed
