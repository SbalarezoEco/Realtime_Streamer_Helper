"""Dual Trigger Service monitoring chat and vocal silence to fire LLM suggestions."""

import asyncio
from typing import Optional, Dict, Any
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.services.llm_service import LLMService
from app.services.validator_service import ValidatorService
from app.db.crud import (
    get_user_config,
    save_suggestion,
    get_next_cached_suggestion,
    record_cached_suggestion_used,
    save_cached_suggestions
)


class TriggerService:
    """Servicio del Gatillo Dual que orquesta la detección de inactividad y emisión de sugerencias."""

    def __init__(
        self,
        state_manager: AppStateManager,
        llm_service: LLMService,
        validator_service: ValidatorService,
        ws_manager: Optional[Any] = None,
        check_interval_seconds: float = 1.5,
        db_path: Optional[str] = None
    ):
        self.state = state_manager
        self.llm_service = llm_service
        self.validator_service = validator_service
        self._ws_manager = ws_manager
        self.check_interval_seconds = check_interval_seconds
        self.db_path = db_path
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Inicia el bucle de monitoreo del gatillo en segundo plano."""
        if self.is_running:
            return

        self._running = True
        self._task = asyncio.create_task(self._monitor_loop())
        logger.info("TriggerService (Gatillo Dual) iniciado.")

    async def stop(self) -> None:
        """Detiene el bucle de monitoreo del gatillo."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("TriggerService detenido.")

    async def _monitor_loop(self) -> None:
        """Bucle continuo de verificación de inactividad dual."""
        try:
            while self._running:
                await asyncio.sleep(self.check_interval_seconds)

                if not self.state.is_session_active:
                    continue

                # Obtener configuración actual de inactividad desde SQLite
                config = await get_user_config(self.db_path)
                chat_timeout = config.tiempo_inactividad_chat
                voice_timeout = config.tiempo_inactividad_voz
                cooldown = config.cooldown_segundos

                # Evaluar condiciones del gatillo
                should_fire = await self.state.can_fire_trigger(
                    chat_timeout_seconds=chat_timeout,
                    voice_timeout_seconds=voice_timeout,
                    cooldown_seconds=cooldown
                )

                if should_fire:
                    logger.info("¡Gatillo Dual activado! Inactividad detectada en chat y voz.")
                    await self.fire_trigger(language=config.idioma)

        except asyncio.CancelledError:
            logger.info("Bucle de monitoreo de gatillo cancelado.")
        except Exception as exc:
            logger.error(f"Error inesperado en el bucle del gatillo: {exc}")

    async def fire_trigger(
        self,
        language: str = "es",
        is_manual: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Ejecuta la generación y emisión de una sugerencia hacia OBS con salvaguarda en 5 capas."""
        if not self.state.is_session_active:
            logger.warning("Intento de disparar sugerencia sin una sesión activa.")
            return None

        # 1. Obtener contexto de la sesión y audiencia
        viewers = self.state.concurrent_viewers
        is_solo = viewers <= 1
        suggestion_type = "ancla_narrativa" if is_solo else "rompehielos"
        category = getattr(self.state, "stream_category", "gaming_general") or "gaming_general"
        stream_title = getattr(self.state, "stream_title", "")

        suggestion_text = ""
        tokens_used = 0
        fuente = "gemini_live"

        # CAPA 1: Búfer dinámico precargado en memoria (0ms / 0 RPD)
        buffered_text = self.state.pop_buffered_suggestion(suggestion_type)
        if buffered_text:
            suggestion_text = buffered_text
            fuente = "buffer_dinamico"
            logger.info(f"Sugerencia servida desde el búfer dinámico: '{suggestion_text[:45]}...'")

        # CAPA 2: Generación en Lote inteligente (1 RPD = 10 sugerencias) si circuito está cerrado
        elif not self.state.is_circuit_open() and self.llm_service._client:
            try:
                batch_data = await self.llm_service.generate_suggestion_batch(
                    category=category,
                    stream_title=stream_title,
                    language=language
                )
                if batch_data.get("is_429"):
                    self.state.trip_circuit_breaker(is_429=True)
                elif batch_data.get("error"):
                    self.state.trip_circuit_breaker(is_429=False)
                else:
                    self.state.reset_circuit_breaker()
                    anclas = batch_data.get("anclas", [])
                    rompehielos = batch_data.get("rompehielos", [])
                    self.state.add_buffered_suggestions("ancla_narrativa", anclas)
                    self.state.add_buffered_suggestions("rompehielos", rompehielos)

                    # Persistir en SQLite Sugerencias_Cache_Local
                    cache_items = [
                        {"categoria": category, "tipo_sugerencia": "ancla_narrativa", "texto": t, "fuente": "gemini_batch"}
                        for t in anclas
                    ] + [
                        {"categoria": category, "tipo_sugerencia": "rompehielos", "texto": t, "fuente": "gemini_batch"}
                        for t in rompehielos
                    ]
                    await save_cached_suggestions(cache_items, db_path=self.db_path)

                    suggestion_text = self.state.pop_buffered_suggestion(suggestion_type) or ""
                    tokens_used = 120
                    fuente = "gemini_batch"
            except Exception as batch_err:
                logger.warning(f"Error generando lote Gemini: {batch_err}")
                self.state.trip_circuit_breaker(is_429=("429" in str(batch_err)))

        # CAPA 3: Caché persistente en SQLite (prioriza sugerencias históricas menos usadas)
        if not suggestion_text:
            try:
                cached_text = await get_next_cached_suggestion(
                    categoria=category,
                    tipo_sugerencia=suggestion_type,
                    db_path=self.db_path
                )
                if cached_text:
                    suggestion_text = cached_text
                    fuente = "sqlite_cache"
                    await record_cached_suggestion_used(cached_text, db_path=self.db_path)
                    logger.info(f"Sugerencia servida desde SQLite Caché: '{suggestion_text[:45]}...'")
            except Exception as cache_err:
                logger.debug(f"Error consultando caché SQLite: {cache_err}")

        # CAPA 4: Banco Semilla Frío en memoria (100% garantizado en t=0)
        if not suggestion_text:
            from app.core.seed_bank import get_random_seed_suggestion
            suggestion_text = get_random_seed_suggestion(category=category, is_solo=is_solo)
            fuente = "seed_bank_offline"
            logger.info(f"Sugerencia servida desde Banco Semilla Frío: '{suggestion_text[:45]}...'")

        # 3. Guardar en SQLite en la tabla Registro_Sugerencias_LLM
        sug_id = 0
        try:
            sug_id = await save_suggestion(
                sesion_id=self.state.session_id or "sesion_default",
                texto_sugerencia=suggestion_text,
                espectadores=viewers,
                tokens_usados=tokens_used,
                tipo_sugerencia=suggestion_type,
                db_path=self.db_path
            )
        except Exception as db_err:
            logger.error(f"Error al guardar sugerencia en SQLite: {db_err}")

        # 4. Actualizar estado y activar ventana de evaluación
        await self.state.record_suggestion_emitted(
            suggestion_id=sug_id,
            text=suggestion_text,
            suggestion_type=suggestion_type,
            viewers=viewers
        )

        event_payload = {
            "event": "nueva_sugerencia",
            "id": sug_id,
            "texto": suggestion_text,
            "tipo": suggestion_type,
            "espectadores": viewers,
            "timeout": 15,
            "is_manual": is_manual,
            "fuente": fuente
        }

        # 5. Emitir exclusivamente al widget de OBS Studio
        if self.ws_manager:
            await self.ws_manager.broadcast_to_widgets(event_payload)

            # Notificar también al panel de control
            await self.ws_manager.broadcast_to_dashboards(event_payload)

        # 6. Lanzar la ventana de validación de 30 segundos
        self.validator_service.start_validation(
            suggestion_id=sug_id,
            suggestion_text=suggestion_text
        )

        return event_payload
