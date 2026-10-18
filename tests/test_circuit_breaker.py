"""Pruebas unitarias para el Circuit Breaker y la gestión de agotamiento de cuota (429/503)."""

import time
import pytest
from app.core.state import AppStateManager


def test_circuit_breaker_lifecycle():
    """Valida los estados CLOSED, OPEN y transición de recuperación del Circuit Breaker."""
    state = AppStateManager()
    assert state.circuit_breaker_status == "CLOSED"
    assert not state.is_circuit_open()
    assert not state.quota_exhausted

    # 1. Simular error 429 (ResourceExhausted / Cuota Diaria Agotada)
    state.trip_circuit_breaker(is_429=True, cooldown_seconds=600.0)
    assert state.circuit_breaker_status == "OPEN"
    assert state.is_circuit_open()
    assert state.quota_exhausted
    assert state.circuit_failure_count == 1

    # 2. Resetear el Circuit Breaker tras una operación exitosa
    state.reset_circuit_breaker()
    assert state.circuit_breaker_status == "CLOSED"
    assert not state.is_circuit_open()
    assert not state.quota_exhausted
    assert state.circuit_failure_count == 0


def test_circuit_breaker_half_open_transition():
    """Verifica que al expirar el tiempo de enfriamiento, el circuito pase a HALF_OPEN."""
    state = AppStateManager()
    # Cooldown inmediato (0.01 segundos)
    state.trip_circuit_breaker(is_429=False, cooldown_seconds=0.01)
    assert state.circuit_breaker_status == "OPEN"

    # Esperar que expire el cooldown
    time.sleep(0.02)
    # Al consultar si está abierto, debe pasar a HALF_OPEN y retornar False para permitir un intento de prueba
    is_open = state.is_circuit_open()
    assert not is_open
    assert state.circuit_breaker_status == "HALF_OPEN"


def test_dynamic_buffer_push_pop_and_summary():
    """Valida las operaciones de extracción y recarga del búfer dinámico en memoria."""
    state = AppStateManager()
    counts = state.get_buffer_counts()
    assert counts["ancla_narrativa"] == 0
    assert counts["rompehielos"] == 0

    # Agregar sugerencias en lote
    state.add_buffered_suggestions("ancla_narrativa", ["Ancla 1", "Ancla 2", "Ancla 3"])
    state.add_buffered_suggestions("rompehielos", ["Rompehielos 1", "Rompehielos 2"])

    assert state.get_buffer_counts()["ancla_narrativa"] == 3
    assert state.get_buffer_counts()["rompehielos"] == 2

    # Extraer en orden FIFO
    first_ancla = state.pop_buffered_suggestion("ancla_narrativa")
    assert first_ancla == "Ancla 1"
    assert state.get_buffer_counts()["ancla_narrativa"] == 2

    first_rompe = state.pop_buffered_suggestion("rompehielos")
    assert first_rompe == "Rompehielos 1"
    assert state.get_buffer_counts()["rompehielos"] == 1

    # Verificar que el status summary refleje el estado del búfer y del circuit breaker
    summary = state.get_status_summary()
    assert summary["circuit_breaker_status"] == "CLOSED"
    assert summary["buffer_counts"]["ancla_narrativa"] == 2
    assert summary["buffer_counts"]["rompehielos"] == 1
