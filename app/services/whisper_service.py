"""Transcripción LOCAL con faster-whisper (CTranslate2, int8 en CPU por defecto).

- El audio nunca sale del equipo: no hay ningún reconocedor en la nube en este módulo.
- El audio crudo vive solo en memoria; aquí se recibe un arreglo numpy y se devuelve texto.
- Idioma fijo (español por defecto). Modelo configurable: "base" o "small".
- Cada llamada mide su tiempo de transcripción para el registro del estudio.
"""

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np

from app.core.logging_config import logger

ALLOWED_MODELS = ("base", "small")


@dataclass
class TranscriptionResult:
    texto: str
    duracion_audio_s: float
    tiempo_transcripcion_ms: float
    modelo: str


class AcousticTranscriptionService:
    """Transcriptor local no bloqueante (la inferencia corre en un hilo aparte).

    `model_factory` permite inyectar un modelo falso en las pruebas; por defecto crea
    `faster_whisper.WhisperModel(model, device, compute_type)` la primera vez que se usa.
    """

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "es",
        model_factory: Optional[Callable[..., Any]] = None,
        cpu_threads: int = 2,
    ):
        self.model_size = model_size if model_size in ALLOWED_MODELS else "base"
        self.device = device
        self.compute_type = compute_type
        self.language = language or "es"
        self.cpu_threads = cpu_threads
        self._factory = model_factory
        self._model: Any = None
        self._model_key: Optional[tuple] = None
        self._load_lock = threading.Lock()
        # Una sola inferencia a la vez: evita picos de CPU que afecten a la transmisión
        self._infer_lock = threading.Lock()
        self.load_error: str = ""

    @property
    def model_label(self) -> str:
        return f"faster-whisper:{self.model_size}:{self.compute_type}:{self.device}"

    def set_model_size(self, model_size: str) -> None:
        if model_size in ALLOWED_MODELS and model_size != self.model_size:
            self.model_size = model_size
            # Se recarga en la siguiente transcripción

    def _get_model(self) -> Any:
        key = (self.model_size, self.device, self.compute_type)
        with self._load_lock:
            if self._model is not None and self._model_key == key:
                return self._model
            started = time.perf_counter()
            if self._factory is not None:
                model = self._factory(self.model_size, device=self.device, compute_type=self.compute_type)
            else:
                from faster_whisper import WhisperModel
                model = WhisperModel(
                    self.model_size, device=self.device, compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                )
            self._model, self._model_key = model, key
            logger.info(
                f"Modelo {self.model_label} cargado en {time.perf_counter() - started:.1f} s."
            )
            return model

    def warm_up(self) -> bool:
        """Carga el modelo (descarga la primera vez desde Hugging Face si no está en caché)."""
        try:
            self._get_model()
            self.load_error = ""
            return True
        except Exception as exc:
            self.load_error = str(exc)
            logger.error(f"No se pudo cargar faster-whisper ({self.model_label}): {exc}")
            return False

    def _transcribe_sync(self, audio_data: np.ndarray, sample_rate: int = 16000) -> TranscriptionResult:
        duration = float(len(audio_data)) / float(sample_rate or 16000)
        if audio_data is None or len(audio_data) < sample_rate * 0.3:
            return TranscriptionResult("", duration, 0.0, self.model_label)
        audio = np.ascontiguousarray(audio_data, dtype=np.float32)
        with self._infer_lock:
            model = self._get_model()
            started = time.perf_counter()
            segments, _info = model.transcribe(
                audio,
                language=self.language,
                task="transcribe",
                beam_size=1,
                vad_filter=True,             # Silero dentro de faster-whisper: descarta tramos sin voz
                condition_on_previous_text=False,
                without_timestamps=True,
            )
            text = " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip())
            elapsed_ms = (time.perf_counter() - started) * 1000.0
        return TranscriptionResult(text.strip(), duration, round(elapsed_ms, 1), self.model_label)

    async def transcribe_segment(self, audio_data: np.ndarray, sample_rate: int = 16000) -> TranscriptionResult:
        """Transcribe un segmento y devuelve texto + tiempos. Nunca lanza excepción."""
        if audio_data is None or len(audio_data) == 0:
            return TranscriptionResult("", 0.0, 0.0, self.model_label)
        try:
            return await asyncio.to_thread(self._transcribe_sync, audio_data, sample_rate)
        except Exception as exc:
            logger.error(f"Error en la transcripción local: {exc}")
            return TranscriptionResult("", float(len(audio_data)) / sample_rate, 0.0, self.model_label)

    async def transcribe_audio(self, audio_data: np.ndarray, sample_rate: int = 16000, language: str = "es") -> str:
        """Compatibilidad: devuelve solo el texto."""
        return (await self.transcribe_segment(audio_data, sample_rate)).texto
