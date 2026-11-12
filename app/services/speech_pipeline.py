"""Pipeline de voz en vivo: VAD (Silero) + segmentación + transcripción local continua.

Mientras dura la sesión:
1. Cada ~0,25 s toma los bloques nuevos del micrófono (solo memoria).
2. Con Silero decide si hay VOZ (no volumen) y avisa al estado (`mark_voice`), que mide
   el silencio de voz del creador y registra los periodos de silencio.
3. Agrupa la voz en segmentos (corta tras ~2 s sin voz o a los 15 s; incluye la ventana previa
   al inicio de la voz para no perder la primera sílaba) y los transcribe en
   local con faster-whisper, uno a la vez, en un hilo aparte.
4. Guarda en memoria (búfer de los últimos minutos) y en SQLite solo el TEXTO con su marca de
   tiempo y el tiempo que tardó la transcripción. El audio se descarta tras transcribirlo.
"""

import asyncio
import time
from typing import Any, List, Optional

import numpy as np

from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.services.vad_service import RMS, VoiceActivityDetector
from app.services.whisper_service import AcousticTranscriptionService


class SpeechPipeline:
    def __init__(
        self,
        state_manager: AppStateManager,
        audio_service: Any,
        transcriber: AcousticTranscriptionService,
        vad: Optional[VoiceActivityDetector] = None,
        db_path: Optional[str] = None,
        tick_seconds: float = 0.25,
        vad_window_seconds: float = 0.5,
        # 0,8 s partía las frases en trozos de 1-3 s que Whisper transcribía mal (prueba con voz
        # real, nov-2026); con 2 s los segmentos son frases completas.
        end_of_segment_silence: float = 2.0,
        max_segment_seconds: float = 15.0,
        sample_rate: int = 16000,
        ws_manager: Optional[Any] = None,
    ):
        self.state = state_manager
        self.audio = audio_service
        self.transcriber = transcriber
        self.vad = vad or VoiceActivityDetector()
        self.db_path = db_path
        self.tick_seconds = tick_seconds
        self.vad_window_samples = int(vad_window_seconds * sample_rate)
        self.end_of_segment_silence = end_of_segment_silence
        self.max_segment_samples = int(max_segment_seconds * sample_rate)
        self.sample_rate = sample_rate
        self._ws_manager = ws_manager

        self._task: Optional[asyncio.Task] = None
        self._worker: Optional[asyncio.Task] = None
        self._queue: "asyncio.Queue[Optional[tuple]]" = asyncio.Queue()
        self._running = False

        self._pending: List[np.ndarray] = []      # audio aún no evaluado por el VAD
        self._pending_end_wall: float = 0.0
        self._segment: List[np.ndarray] = []      # audio del segmento de voz en curso
        self._segment_start_wall: float = 0.0
        self._segment_samples = 0
        self._last_speech_wall: float = 0.0
        self._preroll: Optional[np.ndarray] = None  # última ventana sin voz (inicio de la frase)

        # Estadísticas para el panel y las pruebas
        self.segments_transcribed = 0
        self.last_transcription_ms: Optional[float] = None

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    # ------------------------------------------------------------------ ciclo de vida
    async def start(self) -> str:
        """Arranca el pipeline y devuelve el detector realmente usado (queda registrado)."""
        if self.is_running:
            return self.state.voice_detector
        detector = await asyncio.to_thread(self.vad.warm_up)
        self.state.voice_detector = detector
        # Con RMS la voz la decide el callback del micrófono; con Silero, este pipeline
        self.audio.voice_detector = RMS if detector != "silero" else "silero"
        self.audio.drain_new_audio()  # descartar audio anterior al inicio
        self._reset_segment()
        self._running = True
        self._task = asyncio.create_task(self._loop())
        self._worker = asyncio.create_task(self._transcription_worker())
        logger.info(f"Pipeline de voz iniciado (detector: {detector}, modelo: {self.transcriber.model_label}).")
        return detector

    async def stop(self) -> None:
        self._running = False
        for task in (self._task, self._worker):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._task = None
        self._worker = None
        self._queue = asyncio.Queue()
        self._pending = []
        self._reset_segment()

    def _reset_segment(self) -> None:
        self._segment = []
        self._segment_samples = 0
        self._segment_start_wall = 0.0
        self._preroll = None

    # ------------------------------------------------------------------ bucle principal
    async def _loop(self) -> None:
        try:
            while self._running:
                await asyncio.sleep(self.tick_seconds)
                await self.process_blocks(self.audio.drain_new_audio())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error(f"Error en el pipeline de voz: {exc}")

    async def process_blocks(self, blocks: List[tuple], now_wall: Optional[float] = None) -> None:
        """Procesa bloques [(epoch_fin, muestras)]. Público para poder probarlo sin micrófono."""
        for end_wall, samples in blocks:
            self._pending.append(samples)
            self._pending_end_wall = end_wall
        pending_samples = sum(len(b) for b in self._pending)
        if pending_samples < self.vad_window_samples:
            await self._maybe_close_segment(now_wall or self._pending_end_wall or time.time())
            return
        window = np.concatenate(self._pending) if self._pending else np.zeros(0, dtype=np.float32)
        end_wall = self._pending_end_wall or time.time()
        self._pending = []
        start_wall = end_wall - len(window) / self.sample_rate

        speech = await asyncio.to_thread(self.vad.is_speech, window)
        if speech:
            self.state.mark_voice(wall_time=end_wall)
            self._last_speech_wall = end_wall
            if not self._segment:
                self._segment_start_wall = start_wall
                if self._preroll is not None:
                    # La voz suele empezar al final de la ventana anterior: se incluye
                    self._segment.append(self._preroll)
                    self._segment_samples += len(self._preroll)
                    self._segment_start_wall = start_wall - len(self._preroll) / self.sample_rate
                    self._preroll = None
            self._segment.append(window)
            self._segment_samples += len(window)
            if self._segment_samples >= self.max_segment_samples:
                self._close_segment(end_wall)
        else:
            if self._segment:
                self._segment.append(window)  # cola breve para no cortar la última palabra
                self._segment_samples += len(window)
            else:
                self._preroll = window
            await self._maybe_close_segment(end_wall)

    async def _maybe_close_segment(self, now_wall: float) -> None:
        if self._segment and now_wall - self._last_speech_wall >= self.end_of_segment_silence:
            self._close_segment(now_wall)

    def _close_segment(self, end_wall: float) -> None:
        audio = np.concatenate(self._segment) if self._segment else np.zeros(0, dtype=np.float32)
        start = self._segment_start_wall or (end_wall - len(audio) / self.sample_rate)
        self._reset_segment()
        if len(audio):
            self._queue.put_nowait((start, end_wall, audio))

    async def flush(self) -> None:
        """Cierra el segmento en curso y espera a que se transcriba todo lo pendiente."""
        if self._segment:
            self._close_segment(time.time())
        await self._queue.join()

    # ------------------------------------------------------------------ transcripción
    async def _transcription_worker(self) -> None:
        try:
            while True:
                item = await self._queue.get()
                try:
                    if item is not None:
                        await self._transcribe_item(*item)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            pass

    async def _transcribe_item(self, t_start: float, t_end: float, audio: np.ndarray) -> None:
        result = await self.transcriber.transcribe_segment(audio, self.sample_rate)
        del audio  # el audio crudo no se conserva
        self.last_transcription_ms = result.tiempo_transcripcion_ms
        logger.info(
            f"Transcripción local: {result.duracion_audio_s:.1f} s de audio en "
            f"{result.tiempo_transcripcion_ms:.0f} ms ({result.modelo}); {len(result.texto.split())} palabras."
        )
        if not result.texto:
            return
        self.segments_transcribed += 1
        self.state.add_transcript_segment(t_start, t_end, result.texto)
        if self.state.is_session_active and self.state.session_id:
            try:
                from app.db.crud import save_transcript_segment
                await save_transcript_segment(
                    self.state.session_id, t_start, t_end, result.texto,
                    duracion_audio_s=result.duracion_audio_s,
                    tiempo_transcripcion_ms=result.tiempo_transcripcion_ms,
                    modelo=result.modelo, db_path=self.db_path,
                )
            except Exception as db_err:
                logger.error(f"No se pudo guardar el segmento transcrito: {db_err}")
        try:
            await self.ws_manager.broadcast_to_dashboards({
                "event": "transcripcion",
                "texto": result.texto,
                "t_inicio": round(t_start, 2),
                "t_fin": round(t_end, 2),
                "tiempo_ms": result.tiempo_transcripcion_ms,
            })
        except Exception:
            pass
