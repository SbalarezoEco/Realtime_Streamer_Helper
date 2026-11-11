"""Correspondencia estimada: compara la sugerencia con lo que el creador dijo después.

Usa la transcripción local que ya produce el pipeline de voz (no vuelve a transcribir audio) y
una medida LÉXICA (`compute_estimated_correspondence`). No mide si la sugerencia se usó: el uso
real lo marca el creador en la revisión posterior (CSV de revisión de la sesión).
"""

import asyncio
import time
from typing import Any, Optional

from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.crud import save_validation
from app.services.llm_service import LLMService

ESTADO_ALTA = "Correspondencia alta"
ESTADO_BAJA = "Correspondencia baja"


class ValidatorService:
    def __init__(
        self,
        state_manager: AppStateManager,
        audio_service: Any = None,
        whisper_service: Any = None,
        llm_service: Optional[LLMService] = None,
        ws_manager: Optional[Any] = None,
        validation_window_seconds: int = 30,
        similarity_threshold: float = 0.65,
        db_path: Optional[str] = None,
        speech_pipeline: Any = None,
    ):
        self.state = state_manager
        self.llm_service = llm_service or LLMService(providers=[])
        self._ws_manager = ws_manager
        self.validation_window_seconds = validation_window_seconds
        self.similarity_threshold = similarity_threshold
        self.db_path = db_path
        self.speech_pipeline = speech_pipeline
        self._current_task: Optional[asyncio.Task] = None

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    def start_validation(self, suggestion_id: int, suggestion_text: str,
                         start_wall: Optional[float] = None) -> asyncio.Task:
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()
        self._current_task = asyncio.create_task(
            self._evaluation_loop(suggestion_id, suggestion_text, start_wall or time.time())
        )
        return self._current_task

    async def _evaluation_loop(self, suggestion_id: int, suggestion_text: str, start_wall: float) -> None:
        try:
            await asyncio.sleep(self.validation_window_seconds)
            if not self.state.is_session_active:
                return
            # Que lo último que se dijo dentro de la ventana termine de transcribirse
            if self.speech_pipeline is not None:
                try:
                    await asyncio.wait_for(self.speech_pipeline.flush(), timeout=10)
                except Exception:
                    pass
            spoken = self.state.get_transcript_between(start_wall, start_wall + self.validation_window_seconds)
            score = 0.0
            if spoken.strip():
                score = await self.llm_service.compute_estimated_correspondence(suggestion_text, spoken)
            estado = ESTADO_ALTA if score >= self.similarity_threshold else ESTADO_BAJA
            logger.info(f"Correspondencia estimada #{suggestion_id}: {score:.3f} ({estado}).")
            if suggestion_id:
                try:
                    await save_validation(
                        sugerencia_id=suggestion_id, texto_transcrito=spoken,
                        score_similitud=round(score, 3), estado=estado, db_path=self.db_path,
                    )
                except Exception as db_err:
                    logger.error(f"Error al guardar la correspondencia estimada: {db_err}")
            await self.state.record_validation_completed()
            if self.ws_manager:
                await self.ws_manager.broadcast_to_dashboards({
                    "event": "correspondencia_estimada",
                    "sugerencia_id": suggestion_id,
                    "score": round(score, 3),
                    "estado": estado,
                    "texto_transcrito": spoken,
                })
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error(f"Error calculando la correspondencia estimada #{suggestion_id}: {exc}")
            await self.state.record_validation_completed()
