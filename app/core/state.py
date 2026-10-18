"""Centralized in-memory Application State Manager."""

import time
import asyncio
from collections import deque
from typing import Optional, Dict, Any, List
from app.core.logging_config import logger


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

        # Salvaguarda de Cuota y Resiliencia (Circuit Breaker & Buffer Dinámico)
        self.circuit_breaker_status: str = "CLOSED"  # CLOSED, OPEN, HALF_OPEN
        self.quota_exhausted: bool = False
        self.circuit_cooldown_until: float = 0.0
        self.circuit_failure_count: int = 0
        self.stream_category: str = "gaming_general"
        self.stream_title: str = ""
        self._suggestion_buffer: Dict[str, deque[str]] = {
            "ancla_narrativa": deque(),
            "rompehielos": deque()
        }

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
    # Métodos de Resiliencia, Buffer Dinámico y Circuit Breaker
    # ==========================================================================

    def is_circuit_open(self) -> bool:
        """Determina si el Circuit Breaker está abierto impidiendo llamadas remotas."""
        if self.circuit_breaker_status == "OPEN":
            # Si el tiempo de enfriamiento ya transcurrió, pasamos a HALF_OPEN
            if time.monotonic() >= self.circuit_cooldown_until:
                self.circuit_breaker_status = "HALF_OPEN"
                logger.info("Circuit Breaker pasó a estado HALF_OPEN (probando recuperación).")
                return False
            return True
        return False

    def trip_circuit_breaker(self, is_429: bool = False, cooldown_seconds: float = 1800.0) -> None:
        """Abre el Circuit Breaker al detectar errores de cuota (429) o indisponibilidad (503)."""
        self.circuit_failure_count += 1
        self.circuit_breaker_status = "OPEN"
        self.circuit_cooldown_until = time.monotonic() + cooldown_seconds
        if is_429:
            self.quota_exhausted = True
            logger.warning(
                f"Circuit Breaker ABIERTO por agotamiento de cuota (429). "
                f"Modo Salvaguarda Local activado por {int(cooldown_seconds)}s."
            )
        else:
            logger.warning(
                f"Circuit Breaker ABIERTO por fallo del servicio LLM (consecutivos: {self.circuit_failure_count}). "
                f"Modo Salvaguarda Local activado por {int(cooldown_seconds)}s."
            )

    def reset_circuit_breaker(self) -> None:
        """Restablece el Circuit Breaker a estado CLOSED tras una llamada exitosa."""
        self.circuit_breaker_status = "CLOSED"
        self.quota_exhausted = False
        self.circuit_failure_count = 0
        self.circuit_cooldown_until = 0.0

    def add_buffered_suggestions(self, suggestion_type: str, items: List[str]) -> None:
        """Agrega sugerencias generadas en lote al búfer en memoria."""
        key = "rompehielos" if "rompe" in suggestion_type.lower() else "ancla_narrativa"
        buffer_deque = self._suggestion_buffer.setdefault(key, deque())
        for text in items:
            clean = text.strip()
            if clean and clean not in buffer_deque:
                buffer_deque.append(clean)
        logger.info(f"Búfer de {key} actualizado. Total en cola: {len(buffer_deque)}")

    def pop_buffered_suggestion(self, suggestion_type: str) -> Optional[str]:
        """Extrae la siguiente sugerencia del búfer si está disponible."""
        key = "rompehielos" if "rompe" in suggestion_type.lower() else "ancla_narrativa"
        buffer_deque = self._suggestion_buffer.get(key)
        if buffer_deque and len(buffer_deque) > 0:
            return buffer_deque.popleft()
        return None

    def get_buffer_counts(self) -> Dict[str, int]:
        """Retorna el número de sugerencias disponibles en cada búfer."""
        return {
            "ancla_narrativa": len(self._suggestion_buffer.get("ancla_narrativa", [])),
            "rompehielos": len(self._suggestion_buffer.get("rompehielos", []))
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
            "circuit_breaker_status": self.circuit_breaker_status,
            "quota_exhausted": self.quota_exhausted,
            "stream_category": self.stream_category,
            "buffer_counts": self.get_buffer_counts()
        }
