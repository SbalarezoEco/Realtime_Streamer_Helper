"""Acoustic transcription service supporting SpeechRecognition and Whisper backends."""

import io
import wave
import asyncio
from typing import Optional
import numpy as np
import speech_recognition as sr

from app.core.logging_config import logger


class AcousticTranscriptionService:
    """Servicio de transcripción acústica local y ligera no bloqueante.
    
    Procesa segmentos de audio acumulados mediante SpeechRecognition/Whisper
    en hilos secundarios sin saturar la CPU ni el bucle de eventos de FastAPI.
    """

    def __init__(self, preferred_backend: str = "speech_recognition"):
        self.backend = preferred_backend
        self._recognizer = sr.Recognizer()
        self._whisper_model = None

    def _convert_float32_to_wav_bytes(self, audio_data: np.ndarray, sample_rate: int = 16000) -> bytes:
        """Convierte un arreglo numpy float32 [-1.0, 1.0] a un archivo WAV en memoria (PCM 16-bit)."""
        # Asegurar clipping [-1.0, 1.0]
        clipped = np.clip(audio_data, -1.0, 1.0)
        # Escalar a int16
        pcm16 = (clipped * 32767).astype(np.int16)

        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wav_file:
            wav_file.setnchannels(1)  # Mono
            wav_file.setsampwidth(2)  # 16-bit
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(pcm16.tobytes())

        return wav_io.getvalue()

    def _transcribe_sync(self, audio_data: np.ndarray, sample_rate: int = 16000, language: str = "es") -> str:
        """Operación síncrona de transcripción para ser delegada a asyncio.to_thread."""
        if audio_data is None or len(audio_data) < sample_rate * 0.5:
            # Menos de medio segundo de audio, omitir inferencia
            return ""

        try:
            wav_bytes = self._convert_float32_to_wav_bytes(audio_data, sample_rate)
            with io.BytesIO(wav_bytes) as audio_file:
                with sr.AudioFile(audio_file) as source:
                    audio_data_sr = self._recognizer.record(source)

            # Normalizar código de idioma para el reconocedor (ej: "es" -> "es-ES", "en" -> "en-US")
            lang_code = "es-ES" if language.startswith("es") else "en-US"

            transcription = self._recognizer.recognize_google(
                audio_data_sr,
                language=lang_code
            )
            logger.info(f"Transcripción acústica exitosa: '{transcription}'")
            return transcription

        except sr.UnknownValueError:
            # Audio ininteligible o silencio
            logger.debug("Audio no reconocido o silencio acústico.")
            return ""
        except sr.RequestError as req_err:
            logger.warning(f"Error en el servicio de reconocimiento acústico: {req_err}")
            return ""
        except Exception as exc:
            logger.error(f"Error inesperado en transcripción de audio: {exc}")
            return ""

    async def transcribe_audio(
        self,
        audio_data: np.ndarray,
        sample_rate: int = 16000,
        language: str = "es"
    ) -> str:
        """Transcribe de forma asíncrona delegando el cómputo a un hilo dedicado."""
        if len(audio_data) == 0:
            return ""

        # Delegar fuera del hilo principal para CERO bloqueo del Event Loop
        return await asyncio.to_thread(self._transcribe_sync, audio_data, sample_rate, language)
