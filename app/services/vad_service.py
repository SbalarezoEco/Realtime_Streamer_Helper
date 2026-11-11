"""Detección de VOZ (no de volumen) con Silero VAD, el que trae faster-whisper.

La energía RMS mide volumen: el sonido del juego o la música cuentan como «habla». Silero es un
modelo pequeño (ONNX, CPU) entrenado para distinguir voz humana. RMS queda como respaldo
configurable y el detector realmente usado se expone en `effective_detector` para registrarlo.
"""

from typing import Optional

import numpy as np

from app.core.logging_config import logger

SILERO = "silero"
RMS = "rms"
RMS_FALLBACK = "rms_respaldo"   # se pidió Silero pero no cargó y se usó RMS


class VoiceActivityDetector:
    """Decide si un bloque de audio mono float32 a 16 kHz contiene voz."""

    def __init__(
        self,
        detector: str = SILERO,
        rms_threshold: float = 0.015,
        allow_rms_fallback: bool = True,
        silero_threshold: float = 0.5,
        sample_rate: int = 16000,
    ):
        self.requested = detector if detector in (SILERO, RMS) else SILERO
        self.rms_threshold = rms_threshold
        self.allow_rms_fallback = allow_rms_fallback
        self.silero_threshold = silero_threshold
        self.sample_rate = sample_rate
        self._silero_ready: Optional[bool] = None
        self.load_error: str = ""

    # ------------------------------------------------------------------ carga
    def _ensure_silero(self) -> bool:
        if self._silero_ready is not None:
            return self._silero_ready
        try:
            from faster_whisper.vad import get_vad_model
            get_vad_model()  # carga el ONNX una sola vez (queda en caché del módulo)
            self._silero_ready = True
        except Exception as exc:  # paquete ausente, ONNX roto, etc.
            self._silero_ready = False
            self.load_error = str(exc)
            logger.warning(f"Silero VAD no disponible: {exc}")
        return self._silero_ready

    def warm_up(self) -> str:
        """Carga el modelo antes de la sesión y devuelve el detector que se usará."""
        if self.requested == SILERO:
            self._ensure_silero()
        return self.effective_detector

    @property
    def effective_detector(self) -> str:
        if self.requested == RMS:
            return RMS
        if self._silero_ready is False:
            return RMS_FALLBACK if self.allow_rms_fallback else "ninguno"
        return SILERO

    # ------------------------------------------------------------------ decisión
    @staticmethod
    def rms(chunk: np.ndarray) -> float:
        return float(np.sqrt(np.mean(np.square(chunk)))) if len(chunk) else 0.0

    def _silero_is_speech(self, chunk: np.ndarray) -> bool:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        options = VadOptions(
            threshold=self.silero_threshold,
            min_speech_duration_ms=120,
            min_silence_duration_ms=100,
            speech_pad_ms=0,
        )
        return bool(get_speech_timestamps(chunk.astype(np.float32, copy=False), options, self.sample_rate))

    def is_speech(self, chunk: np.ndarray) -> bool:
        """Bloqueante (ONNX en CPU, ~2 ms por segundo de audio): llamar fuera del bucle de eventos."""
        if chunk is None or len(chunk) < 512:
            return False
        detector = self.effective_detector if self.requested == RMS else (
            SILERO if self._ensure_silero() else self.effective_detector
        )
        if detector == SILERO:
            try:
                return self._silero_is_speech(chunk)
            except Exception as exc:
                logger.warning(f"Fallo de Silero VAD en un bloque: {exc}")
                if not self.allow_rms_fallback:
                    return False
                self._silero_ready = False
                self.load_error = str(exc)
                detector = RMS_FALLBACK
        if detector in (RMS, RMS_FALLBACK):
            return self.rms(chunk) >= self.rms_threshold
        return False
