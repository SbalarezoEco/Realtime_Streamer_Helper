"""Performance validation service monitoring streamer speech for 30 seconds post-suggestion."""

import asyncio
from typing import Optional, Any
from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.services.audio_service import AudioService
from app.services.whisper_service import AcousticTranscriptionService
from app.services.llm_service import LLMService
from app.db.crud import save_validation


class ValidatorService:
    """Gestiona la ventana de validación de 30 segundos tras la emisión de una sugerencia."""

    def __init__(
        self,
        state_manager: AppStateManager,
        audio_service: AudioService,
        whisper_service: AcousticTranscriptionService,
        llm_service: LLMService,
        ws_manager: Optional[Any] = None,
        validation_window_seconds: int = 30,
        similarity_threshold: float = 0.65,
        db_path: Optional[str] = None
    ):
        self.state = state_manager
        self.audio_service = audio_service
        self.whisper_service = whisper_service
        self.llm_service = llm_service
        self._ws_manager = ws_manager
        self.validation_window_seconds = validation_window_seconds
        self.similarity_threshold = similarity_threshold
        self.db_path = db_path
        self._current_task: Optional[asyncio.Task] = None

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    def start_validation(self, suggestion_id: int, suggestion_text: str) -> asyncio.Task:
        """Inicia en segundo plano la tarea de evaluación de la sugerencia."""
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()

        self._current_task = asyncio.create_task(
            self._evaluation_loop(suggestion_id, suggestion_text)
        )
        return self._current_task

    async def _evaluation_loop(self, suggestion_id: int, suggestion_text: str) -> None:
        """Bucle que espera la ventana de escucha, transcribe lo dicho y evalúa similitud."""
        logger.info(
            f"Iniciando ventana de evaluación de {self.validation_window_seconds}s "
            f"para la sugerencia #{suggestion_id}."
        )

        try:
            # Esperar la ventana de escucha (30s)
            await asyncio.sleep(self.validation_window_seconds)

            if not self.state.is_session_active:
                logger.info("Sesión detenida durante la ventana de evaluación. Cancelando.")
                return

            # 1. Obtener audio capturado durante los últimos 30 segundos
            audio_samples = self.audio_service.get_buffered_audio(
                duration_seconds=self.validation_window_seconds
            )

            # 2. Transcribir de forma no bloqueante
            transcribed_text = ""
            if len(audio_samples) > 0:
                transcribed_text = await self.whisper_service.transcribe_audio(
                    audio_samples,
                    sample_rate=self.audio_service.sample_rate
                )

            # 3. Calcular score de similitud semántica
            score = 0.0
            if transcribed_text.strip():
                score = await self.llm_service.compute_similarity(
                    suggestion_text,
                    transcribed_text
                )

            is_accepted = score >= self.similarity_threshold
            estado = "Aceptada" if is_accepted else "Ignorada"

            logger.info(
                f"Evaluación #{suggestion_id}: Score={score:.3f} -> Estado={estado} "
                f"(Transcrito: '{transcribed_text}')"
            )

            # 4. Guardar en SQLite
            try:
                await save_validation(
                    sugerencia_id=suggestion_id,
                    texto_transcrito=transcribed_text,
                    score_similitud=round(score, 3),
                    estado=estado,
                    db_path=self.db_path
                )
            except Exception as db_err:
                logger.error(f"Error al guardar validación en SQLite: {db_err}")

            # 5. Notificar al gestor de estado (ajusta racha de ignoradas)
            await self.state.record_validation_completed(is_accepted)

            # 6. Notificar al panel web por WebSockets
            if self.ws_manager:
                await self.ws_manager.broadcast_to_dashboards({
                    "event": "validacion_resultado",
                    "sugerencia_id": suggestion_id,
                    "score": round(score, 3),
                    "estado": estado,
                    "texto_transcrito": transcribed_text
                })

        except asyncio.CancelledError:
            logger.info(f"Ventana de evaluación #{suggestion_id} cancelada.")
        except Exception as exc:
            logger.error(f"Error en la ventana de evaluación #{suggestion_id}: {exc}")
            await self.state.record_validation_completed(is_accepted=False)
