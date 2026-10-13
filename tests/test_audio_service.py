"""Pruebas unitarias para el servicio de captura acústica y cálculo de RMS VAD."""

import pytest
import numpy as np
from unittest.mock import MagicMock, patch
from app.core.state import AppStateManager
from app.services.audio_service import AudioService, get_input_devices


def test_get_input_devices_enumeration():
    """Valida la enumeración y filtrado de dispositivos de audio de entrada."""
    mock_devices = [
        {"name": "Micrófono USB HyperX", "max_input_channels": 2, "default_samplerate": 48000},
        {"name": "Altavoces Realtek", "max_input_channels": 0, "default_samplerate": 48000},
        {"name": "Cable Virtual Voicemeeter", "max_input_channels": 1, "default_samplerate": 44100},
    ]

    with patch("sounddevice.query_devices", return_value=mock_devices):
        with patch("sounddevice.default.device", [0, 1]):
            devices = get_input_devices()
            assert len(devices) == 2
            assert devices[0]["name"] == "Micrófono USB HyperX"
            assert devices[0]["channels"] == 2
            assert devices[0]["is_default"] is True
            assert devices[1]["name"] == "Cable Virtual Voicemeeter"


@pytest.mark.asyncio
async def test_audio_service_rms_energy_and_buffer():
    """Valida el cálculo matemático de energía RMS y el almacenamiento en el ring buffer."""
    state = AppStateManager()
    service = AudioService(state_manager=state, sample_rate=16000, buffer_duration_seconds=5)

    # 1. Simular bloque de silencio (ceros)
    silent_block = np.zeros((1600, 1), dtype=np.float32)
    service._audio_callback(silent_block, 1600, None, MagicMock())

    assert state.current_audio_rms == 0.0
    buffered = service.get_buffered_audio()
    assert len(buffered) == 1600
    assert np.all(buffered == 0.0)

    # 2. Simular bloque con señal senoidal (voz activa)
    # Una onda senoidal con amplitud 0.5 tiene RMS = 0.5 / sqrt(2) ≈ 0.353
    t = np.linspace(0, 0.1, 1600, endpoint=False)
    sine_block = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32).reshape(-1, 1)

    service._audio_callback(sine_block, 1600, None, MagicMock())

    assert state.current_audio_rms > 0.30
    assert state.current_audio_rms > service.noise_threshold
    # El buffer debe contener ambas lecturas (1600 + 1600 = 3200)
    assert len(service.get_buffered_audio()) == 3200


@pytest.mark.asyncio
async def test_audio_service_start_and_stop_mocked():
    """Valida el ciclo de vida del stream de sounddevice con mocks."""
    state = AppStateManager()
    service = AudioService(state_manager=state)

    mock_stream = MagicMock()
    mock_stream.active = True

    with patch("sounddevice.InputStream", return_value=mock_stream):
        start_res = await service.start(device_id=1, threshold=0.02)
        assert start_res["success"] is True
        assert service.is_running is True
        assert state.is_mic_active is True

        stop_res = await service.stop()
        assert stop_res["success"] is True
        assert service.is_running is False
        assert state.is_mic_active is False
