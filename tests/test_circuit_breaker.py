"""Pruebas de las pausas por proveedor (sustituyen al Circuit Breaker global) y del búfer dinámico."""

import pytest
from app.core.state import AppStateManager
from tests.llm_fakes import FakeProviders, FakeClock, make_router, error


@pytest.mark.asyncio
async def test_provider_pause_lifecycle_only_affects_failing_provider():
    """Un 429 pausa solo a ese proveedor; un éxito posterior lo deja listo otra vez."""
    clock = FakeClock()
    fake = FakeProviders({"gemini": [error(429, "Quota exceeded", headers={"retry-after": "600"}), None]})
    router = make_router(["gemini", "groq"], fake=fake, clock=clock)

    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "groq"

    status = {p["id"]: p for p in router.provider_status()}
    assert status["gemini"]["estado"] == "en_pausa"
    assert status["gemini"]["pausa"]["segundos_restantes"] == 600
    assert status["groq"]["estado"] == "listo"

    # 2. Cuando vence la pausa, Gemini vuelve a estar disponible y un éxito limpia su estado
    clock.advance(601)
    assert [p.id for p in router.available_providers()] == ["gemini", "groq"]
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "gemini"
    assert {p["id"]: p for p in router.provider_status()}["gemini"]["pausa"] is None


@pytest.mark.asyncio
async def test_provider_pause_expires_without_retrying_before_time():
    """Mientras dura la pausa no se llama al proveedor; al expirar se vuelve a probar."""
    clock = FakeClock()
    fake = FakeProviders({"gemini": error(503, "The model is overloaded")})
    router = make_router(["gemini"], fake=fake, clock=clock)

    await router.generate_suggestion_batch()
    assert fake.calls_to("gemini") == 1
    assert not router.has_available_provider()

    await router.generate_suggestion_batch()
    assert fake.calls_to("gemini") == 1  # en pausa: no se gasta otra llamada

    clock.advance(121)
    assert router.has_available_provider()


def test_dynamic_buffer_push_pop_and_summary():
    """Valida las operaciones de extracción y recarga del búfer dinámico en memoria."""
    state = AppStateManager()
    counts = state.get_buffer_counts()
    assert counts["ancla_narrativa"] == 0
    assert counts["rompehielos"] == 0

    # Agregar sugerencias en lote (con el proveedor y modelo que las generó)
    state.add_buffered_suggestions("ancla_narrativa", ["Ancla 1", "Ancla 2", "Ancla 3"],
                                   proveedor="groq", modelo="openai/gpt-oss-120b")
    state.add_buffered_suggestions("rompehielos", ["Rompehielos 1", "Rompehielos 2"])

    assert state.get_buffer_counts()["ancla_narrativa"] == 3
    assert state.get_buffer_counts()["rompehielos"] == 2

    # Extraer en orden FIFO conservando el origen
    first_ancla = state.pop_buffered_item("ancla_narrativa")
    assert first_ancla == {"texto": "Ancla 1", "proveedor": "groq", "modelo": "openai/gpt-oss-120b"}
    assert state.get_buffer_counts()["ancla_narrativa"] == 2

    first_rompe = state.pop_buffered_suggestion("rompehielos")
    assert first_rompe == "Rompehielos 1"
    assert state.get_buffer_counts()["rompehielos"] == 1

    # Verificar que el status summary refleje el estado del búfer
    summary = state.get_status_summary()
    assert "circuit_breaker_status" not in summary
    assert summary["buffer_counts"]["ancla_narrativa"] == 2
    assert summary["buffer_counts"]["rompehielos"] == 1
