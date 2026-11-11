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
async def test_voice_silence_trigger_logic():
    """El gatillo depende solo del silencio de VOZ y del cooldown; el chat es solo contexto."""
    manager = AppStateManager()
    await manager.start_session(condition="B")
    voice_timeout, cooldown = 5, 15
    now = time.monotonic()

    # 1. El creador habla ahora -> NO disparar (aunque el chat esté vacío desde hace mucho)
    manager.last_chat_timestamp = now - 600
    manager.last_voice_timestamp = now
    assert await manager.can_fire_trigger(voice_timeout, cooldown) is False

    # 2. Silencio de voz suficiente y chat MUY activo -> SÍ disparar (el chat ya no bloquea)
    manager.last_chat_timestamp = now
    manager.last_voice_timestamp = now - 10
    assert await manager.can_fire_trigger(voice_timeout, cooldown) is True

    # 3. Cooldown aún activo tras una sugerencia -> NO disparar
    manager.last_suggestion_timestamp = now - 5
    assert await manager.can_fire_trigger(voice_timeout, cooldown) is False
    manager.last_suggestion_timestamp = now - 20
    assert await manager.can_fire_trigger(voice_timeout, cooldown) is True


@pytest.mark.asyncio
async def test_condition_a_never_fires_and_no_backoff():
    """En condición A no se dispara nunca; en B el cooldown aplicado es siempre el configurado."""
    manager = AppStateManager()
    await manager.start_session(condition="A")
    manager.last_voice_timestamp = time.monotonic() - 600
    assert await manager.can_fire_trigger(5, 15) is False
    await manager.stop_session()

    await manager.start_session(condition="B")
    now = time.monotonic()
    manager.last_voice_timestamp = now - 60
    for _ in range(3):
        await manager.record_suggestion_emitted(1, "Sugerencia", "continuar_hablando", 0)
        await manager.record_validation_completed(is_accepted=False)
    manager.last_suggestion_timestamp = now - 25   # > 20 s configurados: sin duplicar el cooldown
    assert await manager.can_fire_trigger(5, 20) is True
