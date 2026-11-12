"""Captura del micrófono en memoria.

El audio crudo NUNCA se escribe en disco: vive en un búfer circular en RAM y en una cola de
bloques nuevos que consume `SpeechPipeline` (VAD Silero + transcripción local). Con el detector
"rms" (respaldo) la voz se decide aquí mismo por energía; con "silero" la decide el pipeline.
"""

import time
import asyncio
import threading
from typing import Optional, List, Dict, Any
from collections import deque
import numpy as np

from app.core.logging_config import logger
from app.core.state import AppStateManager

# sounddevice necesita la librería nativa PortAudio. En Windows viene incluida en el paquete;
# en Linux hay que instalarla (sudo apt install libportaudio2). Si falta, la app arranca igual
# y el panel explica qué instalar en vez de cerrarse.
try:
    import sounddevice as sd
    AUDIO_IMPORT_ERROR: Optional[str] = None
except (OSError, ImportError) as _audio_exc:
    sd = None
    AUDIO_IMPORT_ERROR = str(_audio_exc)

PORTAUDIO_HELP = (
    "No se encontró PortAudio, necesario para leer el micrófono. "
    "En Linux instálalo con: sudo apt install libportaudio2. "
    "En Windows reinstala las dependencias con: pip install -r requirements.txt"
)


def is_audio_backend_available() -> bool:
    return sd is not None


def get_input_devices() -> List[Dict[str, Any]]:
    """Enumera todos los dispositivos de entrada de audio (micrófonos físicos y virtuales)."""
    devices_list: List[Dict[str, Any]] = []
    if sd is None:
        logger.warning(f"{PORTAUDIO_HELP} (detalle: {AUDIO_IMPORT_ERROR})")
        return devices_list
    try:
        devices = sd.query_devices()
        default_input = sd.default.device[0]

        for idx, dev in enumerate(devices):
            # Filtrar solo dispositivos con al menos 1 canal de entrada
            if dev.get("max_input_channels", 0) > 0:
                devices_list.append({
                    "id": idx,
                    "name": dev.get("name", f"Dispositivo {idx}"),
                    "channels": dev.get("max_input_channels", 1),
                    "default_samplerate": int(dev.get("default_samplerate", 16000)),
                    "is_default": idx == default_input
                })
    except Exception as exc:
        logger.warning(f"No se pudieron enumerar los dispositivos de audio: {exc}")

    return devices_list


class AudioService:
    """Servicio de captura de audio en streaming (solo memoria)."""

    # Límite para abrir el micrófono (algunos controladores se cuelgan en Pa_OpenStream)
    OPEN_TIMEOUT_SECONDS = 8.0

    def __init__(
        self,
        state_manager: AppStateManager,
        ws_manager: Optional[Any] = None,
        sample_rate: int = 16000,
        buffer_duration_seconds: int = 30
    ):
        self.state = state_manager
        self._ws_manager = ws_manager
        self.sample_rate = sample_rate
        self.buffer_duration_seconds = buffer_duration_seconds
        self.noise_threshold: float = 0.015
        self.device_id: Optional[int] = None
        # "silero": la voz la decide SpeechPipeline. "rms": la decide este callback por energía.
        self.voice_detector: str = "silero"
        # Bloques nuevos aún no procesados por el pipeline (máx. ~10 s si nadie los consume)
        self._new_blocks: deque = deque(maxlen=100)

        self._stream: Optional[Any] = None
        self._running: bool = False
        self._last_ws_emit_time: float = 0.0

        # Ring buffer para almacenar los últimos N segundos de audio a 16kHz
        # Tamaño máximo: sample_rate * buffer_duration_seconds muestras
        max_samples = sample_rate * buffer_duration_seconds
        self._audio_buffer: deque = deque(maxlen=max_samples)
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._running and self._stream is not None and self._stream.active

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        """Callback ejecutado en el hilo de audio de PortAudio por cada bloque capturado."""
        if status:
            logger.debug(f"Estado de audio: {status}")

        # Convertir a mono y aplanado
        if indata.ndim > 1:
            channel_data = indata[:, 0]
        else:
            channel_data = indata.flatten()

        # Calcular energía RMS (Root Mean Square)
        # RMS = sqrt(mean(x^2))
        energy = float(np.sqrt(np.mean(channel_data**2))) if len(channel_data) > 0 else 0.0
        # Solo indicativo para el VU-meter; con Silero la decisión de voz la toma el pipeline
        is_speech = energy >= self.noise_threshold

        # Guardar muestras en memoria (búfer circular + cola para el pipeline)
        self._audio_buffer.extend(channel_data.tolist())
        self._new_blocks.append((time.time(), np.array(channel_data, dtype=np.float32, copy=True)))

        # Actualizar estado de la aplicación
        self.state.current_audio_rms = energy
        if is_speech and self.voice_detector == "rms":
            self.state.mark_voice()

        # Emitir telemetría para el VU-meter del dashboard (~10 Hz para no saturar WebSockets)
        now = time.monotonic()
        if now - self._last_ws_emit_time >= 0.1:
            self._last_ws_emit_time = now
            if self.ws_manager and self._loop and not self._loop.is_closed():
                try:
                    asyncio.run_coroutine_threadsafe(
                        self.ws_manager.broadcast_to_dashboards({
                            "event": "vu_meter",
                            "rms": round(energy, 4),
                            "is_speech": is_speech,
                            "threshold": self.noise_threshold
                        }),
                        self._loop
                    )
                except Exception:
                    pass

    async def start(
        self,
        device_id: Optional[int | str] = None,
        threshold: Optional[float] = None
    ) -> Dict[str, Any]:
        """Inicia la captura de audio en segundo plano."""
        if threshold is not None:
            self.noise_threshold = max(0.001, min(1.0, threshold))

        # Resolver dispositivo
        resolved_device: Optional[int] = None
        if device_id is not None and str(device_id).strip() != "":
            try:
                resolved_device = int(device_id)
            except ValueError:
                resolved_device = None

        self.device_id = resolved_device

        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        if sd is None:
            self._running = False
            self.state.is_mic_active = False
            logger.error(f"{PORTAUDIO_HELP} (detalle: {AUDIO_IMPORT_ERROR})")
            return {
                "success": False,
                "message": PORTAUDIO_HELP,
                "device_id": self.device_id,
                "threshold": self.noise_threshold
            }

        try:
            if self.is_running:
                await self.stop()

            # Abrir stream con sounddevice (16kHz, mono, float32). Pa_OpenStream es bloqueante y
            # algunos controladores de Windows se cuelgan al abrir: se hace en un hilo con límite
            # de tiempo para no congelar el servidor (panel, widget y gatillo).
            def _open_stream():
                stream = sd.InputStream(
                    device=self.device_id,
                    channels=1,
                    samplerate=self.sample_rate,
                    dtype="float32",
                    blocksize=1600,  # ~100ms de audio por bloque
                    callback=self._audio_callback
                )
                stream.start()
                return stream

            # Hilo daemon propio (no el pool por defecto): si el controlador se queda colgado,
            # el hilo no impide cerrar el servidor.
            loop = asyncio.get_running_loop()
            opened: asyncio.Future = loop.create_future()

            def _runner():
                try:
                    result = _open_stream()
                except BaseException as err:  # noqa: BLE001 - se reenvía al bucle
                    loop.call_soon_threadsafe(lambda: opened.done() or opened.set_exception(err))
                    return
                def _deliver():
                    if opened.done():  # llegó tarde: ya se informó el error, se cierra
                        try:
                            result.stop()
                            result.close()
                        except Exception:
                            pass
                    else:
                        opened.set_result(result)
                loop.call_soon_threadsafe(_deliver)

            threading.Thread(target=_runner, name="abrir-microfono", daemon=True).start()
            try:
                self._stream = await asyncio.wait_for(
                    asyncio.shield(opened), timeout=self.OPEN_TIMEOUT_SECONDS
                )
            except asyncio.TimeoutError:
                opened.cancel()
                raise RuntimeError(
                    f"el dispositivo {self.device_id if self.device_id is not None else 'predeterminado'} "
                    f"no respondió en {self.OPEN_TIMEOUT_SECONDS:.0f} s; elige otro micrófono en el panel"
                )
            self._running = True
            self.state.is_mic_active = True

            logger.info(
                f"AudioService iniciado (Dispositivo: {self.device_id or 'Default'}, "
                f"Umbral RMS: {self.noise_threshold})"
            )

            return {
                "success": True,
                "message": "Micrófono conectado y capturando audio.",
                "device_id": self.device_id,
                "threshold": self.noise_threshold
            }

        except Exception as exc:
            logger.error(f"Error al iniciar captura de micrófono: {exc}")
            self._running = False
            self.state.is_mic_active = False
            return {
                "success": False,
                "message": f"No se pudo conectar el micrófono: {str(exc)}",
                "device_id": self.device_id,
                "threshold": self.noise_threshold
            }

    async def stop(self) -> Dict[str, Any]:
        """Detiene la captura de audio y limpia el stream."""
        self._running = False
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception as e:
                logger.debug(f"Error al cerrar stream de audio: {e}")
            self._stream = None

        self._loop = None
        self.state.is_mic_active = False
        self.state.current_audio_rms = 0.0
        logger.info("AudioService detenido.")

        return {"success": True, "message": "Captura de micrófono detenida."}

    def get_buffered_audio(self, duration_seconds: Optional[int] = None) -> np.ndarray:
        """Retorna el audio acumulado en el buffer como un arreglo numpy 1D float32 a 16kHz."""
        if not self._audio_buffer:
            return np.zeros(0, dtype=np.float32)

        data = np.array(list(self._audio_buffer), dtype=np.float32)
        if duration_seconds is not None:
            samples_requested = duration_seconds * self.sample_rate
            if len(data) > samples_requested:
                data = data[-samples_requested:]

        return data

    def drain_new_audio(self) -> List[tuple]:
        """Entrega (y vacía) los bloques capturados desde la última llamada: [(epoch_fin, muestras)]."""
        blocks = []
        while self._new_blocks:
            try:
                blocks.append(self._new_blocks.popleft())
            except IndexError:
                break
        return blocks

    def clear_buffer(self) -> None:
        """Limpia el buffer de audio acumulado."""
        self._audio_buffer.clear()
        self._new_blocks.clear()
