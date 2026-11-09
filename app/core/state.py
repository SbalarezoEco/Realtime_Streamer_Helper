"""Centralized in-memory Application State Manager."""

import time
import asyncio
from collections import deque
from typing import Optional, Dict, Any, List, Set
from app.core.logging_config import logger


# Lecturas sin número que NO dicen nada de la audiencia (red caída, aún leyendo): se conserva el
# último valor del mismo video. Cualquier otro estado sin número (oculto, terminado, no disponible)
# invalida la audiencia: el contador vuelve a 0 y el modo pasa a «solo».
TRANSIENT_VIEWER_STATUSES = frozenset({"error", "esperando"})


class AppStateManager:
    """Gestor de estado centralizado, thread-safe e inyectable.
    
    Controla el ciclo de vida de la sesión activa, la ventana deslizante de chat,
    los temporizadores del gatillo dual y las métricas en tiempo real.
    """

    def __init__(self, max_chat_buffer: int = 20):
        self._lock = asyncio.Lock()
        self.max_chat_buffer = max_chat_buffer

        # Estado de Sesión
        self.session_id: Optional[str] = None
        self.is_session_active: bool = False
        self.session_start_time: Optional[float] = None

        # Métricas de Transmisión
        self.concurrent_viewers: int = 0
        self.youtube_video_id: str = ""
        self.is_chat_connected: bool = False
        self.is_mic_active: bool = False

        # Inactividad y Temporizadores (Monotonic timestamps)
        now = time.monotonic()
        self.last_chat_timestamp: float = now
        self.last_voice_timestamp: float = now
        self.last_suggestion_timestamp: float = 0.0

        # Ventana deslizante de mensajes en memoria
        self._chat_window: deque[Dict[str, Any]] = deque(maxlen=max_chat_buffer)

        # Estado del Gatillo y Anti-Spam
        self.consecutive_ignored_suggestions: int = 0
        self.active_suggestion: Optional[Dict[str, Any]] = None
        self.is_evaluating_validation: bool = False

        # Nivel acústico en tiempo real (para el VU-Meter del frontend)
        self.current_audio_rms: float = 0.0

        # Búfer dinámico de sugerencias de IA (cada elemento guarda texto, proveedor y modelo).
        # Las pausas por cuota/tráfico viven en el enrutador de IA, una por proveedor.
        self.stream_category: str = "gaming_general"
        self.stream_title: str = ""
        self._suggestion_buffer: Dict[str, deque[Dict[str, Any]]] = {
            "ancla_narrativa": deque(),
            "rompehielos": deque()
        }
        # Contexto (categoría + idioma) para el que vale el búfer. Cambia -> sube la generación
        # y los lotes pedidos antes se descartan al llegar.
        self.suggestion_language: str = "es"
        self.buffer_generation: int = 0

        # Origen de la última sugerencia EMITIDA a OBS (distinto del último lote GENERADO por la IA)
        self.last_emitted_origin: Optional[Dict[str, Any]] = None

        # Espectadores reales de YouTube (lectura periódica sin cuota de Google)
        self.viewers_status: str = "sin_video"   # ok | oculto | terminado | error | sin_video | simulado
        self.viewers_updated_at: float = 0.0     # epoch de la última lectura válida
        self.viewers_video_id: str = ""          # video al que pertenece el último valor
        self.viewers_message: str = ""
        self.viewers_stale_after_seconds: float = 300.0

        # Tareas en segundo plano activas
        self._background_tasks: List[asyncio.Task] = []

    async def start_session(self, session_id: Optional[str] = None) -> str:
        """Inicia una nueva sesión de asistencia en vivo."""
        async with self._lock:
            if not session_id:
                session_id = f"stream_{int(time.time())}"
            self.session_id = session_id
            self.is_session_active = True
            self.session_start_time = time.time()
            now = time.monotonic()
            self.last_chat_timestamp = now
            self.last_voice_timestamp = now
            self.last_suggestion_timestamp = 0.0
            self.consecutive_ignored_suggestions = 0
            self.active_suggestion = None
            self.is_evaluating_validation = False
            self._chat_window.clear()
            logger.info(f"Sesión iniciada: {session_id}")
            return self.session_id

    async def stop_session(self) -> Optional[str]:
        """Finaliza la sesión activa y devuelve su ID para análisis posterior."""
        async with self._lock:
            if not self.is_session_active:
                return None
            ended_id = self.session_id
            self.is_session_active = False
            self.active_suggestion = None
            self.is_evaluating_validation = False
            logger.info(f"Sesión finalizada: {ended_id}")
            return ended_id

    async def add_chat_message(self, autor: str, texto: str) -> None:
        """Registra un mensaje en la ventana deslizante y actualiza el timestamp de chat."""
        async with self._lock:
            self.last_chat_timestamp = time.monotonic()
            self._chat_window.append({
                "autor": autor,
                "texto": texto,
                "timestamp": time.time()
            })

    async def get_recent_chat_context(self) -> List[Dict[str, Any]]:
        """Retorna una copia de la ventana deslizante de chat."""
        async with self._lock:
            return list(self._chat_window)

    def get_sliding_window(self) -> List[Dict[str, Any]]:
        """Retorna una copia inmediata de la ventana deslizante de chat."""
        return list(self._chat_window)

    async def update_audio_level(self, rms: float, is_speech: bool) -> None:
        """Actualiza el nivel de audio RMS y el temporizador de voz si hubo habla."""
        self.current_audio_rms = rms
        if is_speech:
            self.last_voice_timestamp = time.monotonic()
            # Si el streamer habla, reducimos la racha de ignoradas
            if self.consecutive_ignored_suggestions > 0:
                self.consecutive_ignored_suggestions = max(0, self.consecutive_ignored_suggestions - 1)

    async def can_fire_trigger(
        self,
        chat_timeout_seconds: int,
        voice_timeout_seconds: int,
        cooldown_seconds: int
    ) -> bool:
        """Evalúa si las condiciones del Gatillo Dual y el Smart Backoff se cumplen."""
        async with self._lock:
            if not self.is_session_active:
                return False

            # Si ya hay una sugerencia activa en evaluación, esperar a que culmine
            if self.is_evaluating_validation:
                return False

            now = time.monotonic()

            # Cálculo de Smart Backoff: Si ignoró 3 sugerencias, duplicar cooldown
            effective_cooldown = cooldown_seconds
            if self.consecutive_ignored_suggestions >= 3:
                effective_cooldown = cooldown_seconds * 2

            # Verificación de Cooldown
            if (now - self.last_suggestion_timestamp) < effective_cooldown:
                return False

            # Verificación de Silencio de Chat y Voz
            chat_silent = (now - self.last_chat_timestamp) >= chat_timeout_seconds
            voice_silent = (now - self.last_voice_timestamp) >= voice_timeout_seconds

            return chat_silent and voice_silent

    async def record_suggestion_emitted(
        self,
        suggestion_id: int,
        text: str,
        suggestion_type: str,
        viewers: int
    ) -> None:
        """Registra que se emitió una sugerencia y activa la ventana de evaluación."""
        async with self._lock:
            self.last_suggestion_timestamp = time.monotonic()
            self.active_suggestion = {
                "id": suggestion_id,
                "texto": text,
                "tipo": suggestion_type,
                "espectadores": viewers,
                "emitted_at": time.time()
            }
            self.is_evaluating_validation = True
            logger.info(f"Sugerencia #{suggestion_id} emitida hacia OBS ({suggestion_type}).")

    async def discard_emitted_suggestion(self, suggestion_ids: Set[int]) -> None:
        """Anula una emisión registrada que al final no llegó a OBS (su contexto caducó)."""
        async with self._lock:
            if self.active_suggestion and self.active_suggestion.get("id") in suggestion_ids:
                self.active_suggestion = None
                self.is_evaluating_validation = False

    async def record_validation_completed(self, is_accepted: bool) -> None:
        """Registra el fin de la ventana de evaluación y ajusta el contador anti-spam."""
        async with self._lock:
            self.is_evaluating_validation = False
            self.active_suggestion = None
            if is_accepted:
                self.consecutive_ignored_suggestions = 0
                logger.info("Sugerencia ACEPTADA por el streamer.")
            else:
                self.consecutive_ignored_suggestions += 1
                logger.info(f"Sugerencia IGNORADA. Consecutivas ignoradas: {self.consecutive_ignored_suggestions}")

    # ==========================================================================
    # Búfer dinámico de sugerencias (con origen) y espectadores
    # ==========================================================================

    @staticmethod
    def _buffer_key(suggestion_type: str) -> str:
        return "rompehielos" if "rompe" in suggestion_type.lower() else "ancla_narrativa"

    def add_buffered_suggestions(
        self,
        suggestion_type: str,
        items: List[Any],
        proveedor: Optional[str] = None,
        modelo: Optional[str] = None
    ) -> None:
        """Agrega sugerencias al búfer. Cada una conserva el proveedor y modelo que la generó."""
        key = self._buffer_key(suggestion_type)
        buffer_deque = self._suggestion_buffer.setdefault(key, deque())
        existing = {entry["texto"] for entry in buffer_deque}
        for item in items:
            if isinstance(item, dict):
                text = str(item.get("texto", "")).strip()
                entry = {
                    "texto": text,
                    "proveedor": item.get("proveedor", proveedor),
                    "modelo": item.get("modelo", modelo),
                }
            else:
                text = str(item).strip()
                entry = {"texto": text, "proveedor": proveedor, "modelo": modelo}
            if text and text not in existing:
                buffer_deque.append(entry)
                existing.add(text)
        logger.info(f"Búfer de {key} actualizado. Total en cola: {len(buffer_deque)}")

    def pop_buffered_item(self, suggestion_type: str) -> Optional[Dict[str, Any]]:
        """Extrae la siguiente sugerencia del búfer con su proveedor y modelo."""
        buffer_deque = self._suggestion_buffer.get(self._buffer_key(suggestion_type))
        if buffer_deque:
            return buffer_deque.popleft()
        return None

    def pop_buffered_suggestion(self, suggestion_type: str) -> Optional[str]:
        """Extrae solo el texto de la siguiente sugerencia del búfer."""
        item = self.pop_buffered_item(suggestion_type)
        return item["texto"] if item else None

    def clear_suggestion_buffer(self) -> None:
        """Vacía el búfer e invalida los lotes que aún se estén generando."""
        for buffer_deque in self._suggestion_buffer.values():
            buffer_deque.clear()
        self.buffer_generation += 1

    def set_suggestion_context(self, category: Optional[str], language: Optional[str]) -> bool:
        """Fija categoría e idioma del búfer. Si alguno cambia, vacía el búfer e invalida los
        lotes en curso. Devuelve True si hubo cambio."""
        category = category or self.stream_category or "gaming_general"
        language = language or self.suggestion_language or "es"
        changed = category != self.stream_category or language != self.suggestion_language
        self.stream_category = category
        self.suggestion_language = language
        if changed:
            self.clear_suggestion_buffer()
        return changed

    def is_buffer_context_current(self, generation: int, category: str, language: str) -> bool:
        """¿Un lote pedido con esta generación/categoría/idioma sigue valiendo para el búfer?"""
        return (
            generation == self.buffer_generation
            and category == (self.stream_category or "gaming_general")
            and language == self.suggestion_language
        )

    def get_buffer_counts(self) -> Dict[str, int]:
        """Retorna el número de sugerencias disponibles en cada búfer."""
        return {
            "ancla_narrativa": len(self._suggestion_buffer.get("ancla_narrativa", [])),
            "rompehielos": len(self._suggestion_buffer.get("rompehielos", []))
        }

    def set_viewers(self, video_id: str, count: Optional[int], status: str, message: str = "") -> None:
        """Registra una lectura de espectadores.

        - Con número válido: se guarda junto a su hora y su video.
        - Sin número por un fallo transitorio (error de red, aún leyendo): se conserva el último
          valor solo si es del mismo video; si el video cambió, se descarta para no mezclar directos.
        - Sin número porque el estado invalida la audiencia (contador oculto, directo terminado,
          video no disponible): el contador vuelve a 0 aunque sea el mismo video.
        """
        if video_id != self.viewers_video_id:
            self.concurrent_viewers = 0
            self.viewers_updated_at = 0.0
            self.viewers_video_id = video_id
        if count is not None and count >= 0:
            self.concurrent_viewers = int(count)
            self.viewers_updated_at = time.time()
        elif status not in TRANSIENT_VIEWER_STATUSES:
            self.concurrent_viewers = 0
            self.viewers_updated_at = 0.0
        self.viewers_status = status
        self.viewers_message = message

    def reset_viewers(self) -> None:
        """Olvida los espectadores (al desconectar o cambiar de directo)."""
        self.concurrent_viewers = 0
        self.viewers_status = "sin_video"
        self.viewers_updated_at = 0.0
        self.viewers_video_id = ""
        self.viewers_message = ""

    def get_viewers_summary(self) -> Dict[str, Any]:
        """Espectadores, antigüedad del dato y modo de audiencia (solo / comunidad)."""
        now = time.time()
        age = round(now - self.viewers_updated_at, 1) if self.viewers_updated_at else None
        is_stale = age is not None and age > self.viewers_stale_after_seconds
        return {
            "espectadores": self.concurrent_viewers,
            "estado": self.viewers_status,
            "mensaje": self.viewers_message,
            "video_id": self.viewers_video_id,
            "actualizado_en": round(self.viewers_updated_at, 1) if self.viewers_updated_at else None,
            "antiguedad_segundos": age,
            "dato_antiguo": is_stale,
            "modo": "solo" if self.concurrent_viewers <= 1 else "comunidad",
        }

    def get_status_summary(self) -> Dict[str, Any]:
        """Genera un reporte instantáneo del estado de la aplicación."""
        now = time.monotonic()
        chat_elapsed = round(now - self.last_chat_timestamp, 1)
        voice_elapsed = round(now - self.last_voice_timestamp, 1)
        cooldown_elapsed = round(now - self.last_suggestion_timestamp, 1)

        return {
            "is_session_active": self.is_session_active,
            "session_id": self.session_id,
            "concurrent_viewers": self.concurrent_viewers,
            "is_chat_connected": self.is_chat_connected,
            "is_mic_active": self.is_mic_active,
            "chat_silent_seconds": chat_elapsed,
            "voice_silent_seconds": voice_elapsed,
            "cooldown_elapsed_seconds": cooldown_elapsed,
            "consecutive_ignored_suggestions": self.consecutive_ignored_suggestions,
            "is_evaluating_validation": self.is_evaluating_validation,
            "current_audio_rms": round(self.current_audio_rms, 4),
            "messages_in_window": len(self._chat_window),
            "stream_category": self.stream_category,
            "buffer_counts": self.get_buffer_counts(),
            "viewers": self.get_viewers_summary()
        }
