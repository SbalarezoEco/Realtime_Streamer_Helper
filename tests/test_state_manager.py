"""Pruebas unitarias para el gestor de estado en memoria (AppStateManager)."""

import time
import pytest
from app.core.state import AppStateManager


@pytest.mark.asyncio
async def test_session_lifecycle():
    """Valida el inicio y detención de sesiones en AppStateManager."""
    manager = AppStateManager()
    assert manager.is_session_active is False
    assert manager.session_id is None

    session_id = await manager.start_session("stream_test_123")
    assert session_id == "stream_test_123"
    assert manager.is_session_active is True
    assert manager.session_id == "stream_test_123"

    ended_id = await manager.stop_session()
    assert ended_id == "stream_test_123"
    assert manager.is_session_active is False


@pytest.mark.asyncio
async def test_sliding_window_bound():
    """Comprueba que la ventana deslizante descarte mensajes viejos al superar el límite."""
    manager = AppStateManager(max_chat_buffer=5)
    await manager.start_session()

    for i in range(10):
        await manager.add_chat_message(f"User_{i}", f"Texto {i}")

    context = await manager.get_recent_chat_context()
    assert len(context) == 5
    # Los 5 mensajes retenidos deben ser los últimos (5 al 9)
    assert context[0]["autor"] == "User_5"
    assert context[-1]["autor"] == "User_9"


@pytest.mark.asyncio
async def test_dual_trigger_logic():
    """Valida minuciosamente las condiciones del Gatillo Dual."""
    manager = AppStateManager()
    await manager.start_session()

    # Condiciones: 10s inactividad chat, 5s silencio voz, 15s cooldown
    chat_timeout = 10
    voice_timeout = 5
    cooldown = 15

    # 1. Ambos activos recientemente -> NO disparar
    now = time.monotonic()
    manager.last_chat_timestamp = now
    manager.last_voice_timestamp = now
    assert await manager.can_fire_trigger(chat_timeout, voice_timeout, cooldown) is False

    # 2. Solo chat en silencio, pero streamer hablando -> NO disparar
    manager.last_chat_timestamp = now - 20  # Chat inactivo hace 20s
    manager.last_voice_timestamp = now      # Voz activa ahora
    assert await manager.can_fire_trigger(chat_timeout, voice_timeout, cooldown) is False

    # 3. Solo streamer en silencio, pero chat activo -> NO disparar
    manager.last_chat_timestamp = now       # Chat activo ahora
    manager.last_voice_timestamp = now - 10 # Voz inactiva hace 10s
    assert await manager.can_fire_trigger(chat_timeout, voice_timeout, cooldown) is False

    # 4. Ambos en silencio y cooldown cumplido -> SÍ disparar
    manager.last_chat_timestamp = now - 20
    manager.last_voice_timestamp = now - 10
    manager.last_suggestion_timestamp = 0.0
    assert await manager.can_fire_trigger(chat_timeout, voice_timeout, cooldown) is True

    # 5. Cooldown aún activo tras sugerencia -> NO disparar
    manager.last_suggestion_timestamp = now - 5  # Emitida hace 5s (menor que cooldown de 15s)
    assert await manager.can_fire_trigger(chat_timeout, voice_timeout, cooldown) is False


@pytest.mark.asyncio
async def test_smart_backoff_on_ignored_suggestions():
    """Comprueba que ignorar 3 sugerencias duplique el tiempo de enfriamiento."""
    manager = AppStateManager()
    await manager.start_session()

    now = time.monotonic()
    manager.last_chat_timestamp = now - 60
    manager.last_voice_timestamp = now - 60

    # Simular 3 sugerencias ignoradas
    for _ in range(3):
        await manager.record_suggestion_emitted(1, "Sugerencia", "rompehielos", 0)
        await manager.record_validation_completed(is_accepted=False)

    assert manager.consecutive_ignored_suggestions == 3

    # Con cooldown base de 20s, ahora el cooldown efectivo debe ser 40s
    manager.last_suggestion_timestamp = now - 25  # Pasaron 25s (> 20s base pero < 40s duplicado)
    assert await manager.can_fire_trigger(10, 5, 20) is False

    manager.last_suggestion_timestamp = now - 45  # Pasaron 45s (> 40s duplicado)
    assert await manager.can_fire_trigger(10, 5, 20) is True

    # Si el streamer habla, el contador decrece
    await manager.update_audio_level(rms=0.08, is_speech=True)
    assert manager.consecutive_ignored_suggestions < 3
