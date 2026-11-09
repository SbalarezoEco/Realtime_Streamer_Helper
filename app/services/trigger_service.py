"""Dual Trigger Service monitoring chat and vocal silence to fire LLM suggestions."""

import asyncio
import time
from typing import Optional, Dict, Any, Set, Tuple
from app.core.logging_config import logger
from app.core.llm_catalog import PROVIDERS
from app.core.state import AppStateManager
from app.services.llm_service import LLMService
from app.services.validator_service import ValidatorService
from app.db.crud import (
    get_user_config,
    save_suggestion,
    delete_suggestion,
    get_next_cached_suggestion,
    record_cached_suggestion_used,
    save_cached_suggestions
)


class TriggerService:
    """Servicio del Gatillo Dual que orquesta la detección de inactividad y emisión de sugerencias."""

    # Si el búfer está vacío, se espera a la IA como mucho esto antes de usar el respaldo local
    DEFAULT_AI_WAIT_SECONDS = 3.0
    # Por debajo de esta cantidad en el búfer se pide un lote nuevo en segundo plano
    LOW_BUFFER_WATERMARK = 2

    def __init__(
        self,
        state_manager: AppStateManager,
        llm_service: LLMService,
        validator_service: ValidatorService,
        ws_manager: Optional[Any] = None,
        check_interval_seconds: float = 1.5,
        db_path: Optional[str] = None,
        ai_wait_seconds: float = DEFAULT_AI_WAIT_SECONDS
    ):
        self.state = state_manager
        self.llm_service = llm_service
        self.validator_service = validator_service
        self._ws_manager = ws_manager
        self.check_interval_seconds = check_interval_seconds
        self.db_path = db_path
        self.ai_wait_seconds = ai_wait_seconds
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._refill_task: Optional[asyncio.Task] = None
        # (generación, categoría, idioma) con los que se pidió el lote en curso
        self._refill_context: Optional[Tuple[int, str, str]] = None
        # Lotes pedidos con un contexto anterior: siguen hasta terminar, pero su resultado se descarta
        self._stale_refills: Set[asyncio.Task] = set()

    @property
    def language(self) -> str:
        return self.state.suggestion_language

    @language.setter
    def language(self, value: str) -> None:
        self.state.set_suggestion_context(None, value)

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
        # Precalentar el búfer con IA sin bloquear el arranque de la sesión
        try:
            config = await get_user_config(self.db_path)
            self.state.set_suggestion_context(config.categoria_stream, config.idioma)
        except Exception as cfg_err:
            logger.debug(f"No se pudo leer la configuración al iniciar el gatillo: {cfg_err}")
        self.ensure_refill()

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
        if self._refill_task and not self._refill_task.done():
            self._refill_task.cancel()
            try:
                await self._refill_task
            except (asyncio.CancelledError, Exception):
                pass
        self._refill_task = None
        self._refill_context = None
        for stale in list(self._stale_refills):
            stale.cancel()
        self._stale_refills.clear()
        logger.info("TriggerService detenido.")

    # ------------------------------------------------------------------ búfer de IA
    @property
    def is_refilling(self) -> bool:
        return self._refill_task is not None and not self._refill_task.done()

    def _current_context(self) -> Tuple[int, str, str]:
        return (
            self.state.buffer_generation,
            self.state.stream_category or "gaming_general",
            self.state.suggestion_language,
        )

    def ensure_refill(self) -> Optional[asyncio.Task]:
        """Pide un lote nuevo en segundo plano si hay IA disponible y no hay otro vigente en curso.

        Si el lote en curso se pidió para otra categoría/idioma, se deja terminar (su resultado se
        descartará) y se pide otro con el contexto actual.
        """
        context = self._current_context()
        if self.is_refilling:
            if self._refill_context == context:
                return self._refill_task
            stale = self._refill_task
            self._stale_refills.add(stale)
            stale.add_done_callback(self._stale_refills.discard)
            self._refill_task = None
        if not self.llm_service.has_available_provider():
            return None
        generation, category, language = context
        self._refill_context = context
        self._refill_task = asyncio.create_task(self._refill_buffer(
            category=category,
            stream_title=self.state.stream_title,
            language=language,
            generation=generation,
        ))
        return self._refill_task

    async def _refill_buffer(
        self, category: str, stream_title: str, language: str, generation: Optional[int] = None
    ) -> bool:
        """Pide un lote a la cola de IA y lo guarda en el búfer y en la caché SQLite.

        Si mientras se generaba cambió la categoría o el idioma, el lote se descarta entero
        (ni búfer ni caché): OBS no debe recibir sugerencias del contexto anterior.
        """
        if generation is None:
            generation = self.state.buffer_generation
        try:
            recent_chat = self.state.get_sliding_window()
            batch = await self.llm_service.generate_suggestion_batch(
                category=category,
                stream_title=stream_title,
                language=language,
                recent_chat=recent_chat
            )
            anclas = batch.get("anclas") or []
            rompehielos = batch.get("rompehielos") or []
            if batch.get("error") or not (anclas or rompehielos):
                logger.info(f"Lote de IA no disponible ({batch.get('error') or 'vacío'}). Se usa el respaldo local.")
                return False
            if not self.state.is_buffer_context_current(generation, category, language):
                logger.info(
                    f"Lote de IA descartado: se pidió para «{category}» en «{language}» y la categoría "
                    f"o el idioma cambiaron mientras se generaba."
                )
                await self._notify_ai_status()
                return False

            proveedor = batch.get("proveedor") or ""
            modelo = batch.get("modelo") or ""
            self.state.add_buffered_suggestions("ancla_narrativa", anclas, proveedor=proveedor, modelo=modelo)
            self.state.add_buffered_suggestions("rompehielos", rompehielos, proveedor=proveedor, modelo=modelo)

            fuente_cache = f"{proveedor}:{modelo}" if proveedor else "ia"
            cache_items = [
                {"categoria": category, "tipo_sugerencia": "ancla_narrativa", "texto": t, "fuente": fuente_cache}
                for t in anclas
            ] + [
                {"categoria": category, "tipo_sugerencia": "rompehielos", "texto": t, "fuente": fuente_cache}
                for t in rompehielos
            ]
            try:
                await save_cached_suggestions(cache_items, db_path=self.db_path)
            except Exception as cache_err:
                logger.debug(f"No se pudo guardar el lote en la caché SQLite: {cache_err}")
            await self._notify_ai_status()
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Error inesperado rellenando el búfer de IA: {exc}")
            return False

    async def _notify_ai_status(self) -> None:
        """Avisa al panel del estado de la cola de IA (quién responde y quién está en pausa)."""
        if not self.ws_manager:
            return
        try:
            await self.ws_manager.broadcast_to_dashboards({
                "event": "ia_estado",
                "resumen": self.llm_service.summary(),
                "proveedores": self.llm_service.provider_status(),
            })
        except Exception as ws_err:
            logger.debug(f"No se pudo notificar el estado de IA: {ws_err}")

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
                    self.state.set_suggestion_context(config.categoria_stream, config.idioma)
                    await self.fire_trigger(language=config.idioma)

        except asyncio.CancelledError:
            logger.info("Bucle de monitoreo de gatillo cancelado.")
        except Exception as exc:
            logger.error(f"Error inesperado en el bucle del gatillo: {exc}")

    # Si la categoría o el idioma cambian mientras se elige la sugerencia, se vuelve a elegir
    # como mucho estas veces; si siguen cambiando, no se emite nada (nunca contenido caducado).
    MAX_CONTEXT_RETRIES = 3

    async def _select_suggestion(self, suggestion_type: str, category: str, is_solo: bool) -> Dict[str, Any]:
        """Elige texto y origen por capas: búfer, cola de IA, caché SQLite y banco semilla.

        No emite nada: el llamador comprueba después que el contexto con el que se eligió
        (categoría, idioma y generación del búfer) sigue vigente.
        """
        fuente = ""
        # CAPA 1: Búfer dinámico precargado en memoria (0 ms / 0 llamadas)
        item = self.state.pop_buffered_item(suggestion_type)
        if item:
            fuente = "buffer_dinamico"
            logger.info(f"Sugerencia servida desde el búfer dinámico: '{item['texto'][:45]}...'")

        # CAPA 2: Cola de IA (1 llamada = ~10 sugerencias). Se espera como mucho unos segundos;
        # si tarda más, el lote sigue llegando en segundo plano y ahora se usa el respaldo local.
        elif self.llm_service.has_available_provider() or self.is_refilling:
            refill = self.ensure_refill()
            if refill is not None and self.ai_wait_seconds > 0:
                try:
                    await asyncio.wait_for(asyncio.shield(refill), timeout=self.ai_wait_seconds)
                except asyncio.TimeoutError:
                    logger.info("La IA tarda: se usa el respaldo local mientras se rellena el búfer.")
                except Exception as refill_err:
                    logger.debug(f"Relleno de búfer falló: {refill_err}")
                item = self.state.pop_buffered_item(suggestion_type)
                if item:
                    fuente = f"{item.get('proveedor') or 'ia'}_batch"

        if item:
            return {
                "texto": item["texto"],
                "fuente": fuente,
                "proveedor": item.get("proveedor") or None,
                "modelo": item.get("modelo") or None,
                "item": item,
            }

        # CAPA 3: Caché persistente en SQLite (prioriza sugerencias históricas menos usadas)
        try:
            cached_text = await get_next_cached_suggestion(
                categoria=category,
                tipo_sugerencia=suggestion_type,
                db_path=self.db_path
            )
            if cached_text:
                logger.info(f"Sugerencia servida desde SQLite Caché: '{cached_text[:45]}...'")
                return {"texto": cached_text, "fuente": "sqlite_cache", "proveedor": None, "modelo": None}
        except Exception as cache_err:
            logger.debug(f"Error consultando caché SQLite: {cache_err}")

        # CAPA 4: Banco Semilla Frío en memoria (100% garantizado en t=0)
        from app.core.seed_bank import get_random_seed_suggestion
        seed_text = get_random_seed_suggestion(category=category, is_solo=is_solo)
        logger.info(f"Sugerencia servida desde Banco Semilla Frío: '{seed_text[:45]}...'")
        return {"texto": seed_text, "fuente": "seed_bank_offline", "proveedor": None, "modelo": None}

    async def fire_trigger(
        self,
        language: Optional[str] = None,
        is_manual: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Ejecuta la generación y emisión de una sugerencia hacia OBS con salvaguarda en 5 capas.

        La categoría y el idioma se capturan junto con la generación del búfer antes de elegir.
        Elegir puede esperar a la IA, a SQLite o al bloqueo del estado; si durante cualquiera de
        esas esperas cambia el contexto, lo elegido se descarta (también su fila en el registro)
        y se vuelve a elegir con el contexto nuevo. Entre la última comprobación y el envío a OBS
        no hay ningún `await`, así que lo que se emite siempre corresponde al contexto vigente.
        """
        if not self.state.is_session_active:
            logger.warning("Intento de disparar sugerencia sin una sesión activa.")
            return None

        # Solo el idioma pedido por el llamador; en los reintentos manda lo que haya en el estado
        self.state.set_suggestion_context(None, language)
        stream_title = getattr(self.state, "stream_title", "")
        tokens_used = 0
        discarded_ids: Set[int] = set()
        selection: Optional[Dict[str, Any]] = None

        for attempt in range(1, self.MAX_CONTEXT_RETRIES + 1):
            # 1. Contexto de la sesión y audiencia en este intento
            context = self._current_context()
            _, category, _ = context
            viewers = self.state.concurrent_viewers
            is_solo = viewers <= 1
            suggestion_type = "ancla_narrativa" if is_solo else "rompehielos"

            selection = await self._select_suggestion(suggestion_type, category, is_solo)

            # 2. Guardar en SQLite en la tabla Registro_Sugerencias_LLM
            sug_id = 0
            if self.state.is_buffer_context_current(*context):
                try:
                    sug_id = await save_suggestion(
                        sesion_id=self.state.session_id or "sesion_default",
                        texto_sugerencia=selection["texto"],
                        espectadores=viewers,
                        tokens_usados=tokens_used,
                        tipo_sugerencia=suggestion_type,
                        db_path=self.db_path,
                        fuente=selection["fuente"],
                        proveedor=selection["proveedor"] or "",
                        modelo=selection["modelo"] or ""
                    )
                except Exception as db_err:
                    logger.error(f"Error al guardar sugerencia en SQLite: {db_err}")

            # 3. Actualizar estado y activar ventana de evaluación
            if self.state.is_buffer_context_current(*context):
                await self.state.record_suggestion_emitted(
                    suggestion_id=sug_id,
                    text=selection["texto"],
                    suggestion_type=suggestion_type,
                    viewers=viewers
                )
                if self.state.is_buffer_context_current(*context):
                    break  # contexto estable: desde aquí hasta OBS no hay más esperas

            # El contexto cambió durante una espera: lo elegido ya no vale
            logger.info(
                f"Sugerencia descartada antes de emitirse (intento {attempt}): se eligió para "
                f"«{category}» y la categoría o el idioma cambiaron mientras se preparaba."
            )
            discarded_ids.add(sug_id)
            try:
                await delete_suggestion(sug_id, db_path=self.db_path)
            except Exception as db_err:
                logger.debug(f"No se pudo borrar la sugerencia descartada: {db_err}")
            selection = None
        else:
            await self.state.discard_emitted_suggestion(discarded_ids)
            logger.warning(
                "No se emitió sugerencia: la categoría o el idioma cambiaron en cada uno de los "
                f"{self.MAX_CONTEXT_RETRIES} intentos. El siguiente disparo usará el contexto nuevo."
            )
            return None

        suggestion_text = selection["texto"]
        fuente = selection["fuente"]
        proveedor: Optional[str] = selection["proveedor"]
        modelo: Optional[str] = selection["modelo"]

        # Reponer el búfer en segundo plano si se está quedando vacío
        if self.state.get_buffer_counts()[suggestion_type] < self.LOW_BUFFER_WATERMARK:
            self.ensure_refill()

        event_payload = {
            "event": "nueva_sugerencia",
            "id": sug_id,
            "texto": suggestion_text,
            "tipo": suggestion_type,
            "espectadores": viewers,
            "timeout": 15,
            "is_manual": is_manual,
            "fuente": fuente,
            "proveedor": proveedor,
            "proveedor_nombre": PROVIDERS[proveedor].nombre if proveedor in PROVIDERS else None,
            "modelo": modelo
        }

        # Origen de la última sugerencia EMITIDA (el panel lo muestra aparte del último lote generado)
        self.state.last_emitted_origin = {
            "fuente": fuente,
            "proveedor": proveedor,
            "nombre": event_payload["proveedor_nombre"],
            "modelo": modelo,
            "hora": round(time.time(), 1),
        }

        # 5. Emitir al widget de OBS Studio solo lo que necesita mostrar
        if self.ws_manager:
            await self.ws_manager.broadcast_to_widgets({
                key: event_payload[key]
                for key in ("event", "id", "texto", "tipo", "espectadores", "timeout", "is_manual")
            })

            # Notificar también al panel de control
            await self.ws_manager.broadcast_to_dashboards(event_payload)

        # Contar el uso de la caché solo cuando la sugerencia se emitió de verdad
        if fuente == "sqlite_cache":
            try:
                await record_cached_suggestion_used(suggestion_text, db_path=self.db_path)
            except Exception as cache_err:
                logger.debug(f"No se pudo registrar el uso de la caché: {cache_err}")

        # 6. Lanzar la ventana de validación de 30 segundos
        self.validator_service.start_validation(
            suggestion_id=sug_id,
            suggestion_text=suggestion_text
        )

        return event_payload
