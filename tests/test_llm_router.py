"""Pruebas de la cola de respaldo de IA: orden, salto por fallo y pausas por tipo de error."""

import asyncio
import logging

import httpx
import pytest

from app.services import llm_providers as lp
from app.services.llm_service import compute_pause
from tests.llm_fakes import FakeClock, FakeProviders, error, make_router, ok

ALL = ["gemini", "claude", "groq", "openai"]
HOUR = 3600


@pytest.mark.asyncio
async def test_groq_first_then_gemini_when_groq_fails():
    """Escenario del plan: Groq primero y Gemini segundo; si Groq falla responde Gemini."""
    fake = FakeProviders({"groq": error(503, "Service Unavailable")})
    router = make_router(["groq", "gemini"], fake=fake)

    result = await router.generate_suggestion_batch()

    assert fake.calls == ["groq", "gemini"]
    assert result["proveedor"] == "gemini"
    assert result["modelo"] == "gemini-3.6-flash"
    assert router.last_response["proveedor"] == "gemini"
    assert router.summary()["proveedor_activo"] == "gemini"  # Groq quedó en pausa


@pytest.mark.asyncio
async def test_order_is_respected_and_only_first_available_is_called():
    fake = FakeProviders()
    router = make_router(["openai", "claude", "gemini", "groq"], fake=fake)
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "openai"
    assert fake.calls == ["openai"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ALL)
async def test_high_traffic_short_pause_for_each_provider(provider):
    """Tráfico elevado (503/529): pausa de minutos y salto al siguiente."""
    clock = FakeClock()
    status = 529 if provider == "claude" else 503
    fake = FakeProviders({provider: error(status, "Overloaded, try later")})
    backup = next(p for p in ALL if p != provider)
    router = make_router([provider, backup], fake=fake, clock=clock)

    result = await router.generate_suggestion_batch()

    assert result["proveedor"] == backup
    pause = {p["id"]: p for p in router.provider_status()}[provider]["pausa"]
    assert pause["tipo"] == lp.SATURADO
    assert pause["etiqueta"] == "Tráfico elevado"
    assert 60 <= pause["segundos_restantes"] <= 15 * 60


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ALL)
async def test_five_hour_quota_uses_provider_wait(provider):
    """Cuota de 5 h: se respeta la espera que indica el proveedor (horas) y se etiqueta."""
    fake = FakeProviders({provider: error(429, "You have reached your 5-hour usage limit.",
                                          headers={"retry-after": str(3 * HOUR)})})
    backup = next(p for p in ALL if p != provider)
    router = make_router([provider, backup], fake=fake, clock=FakeClock())

    result = await router.generate_suggestion_batch()

    assert result["proveedor"] == backup
    pause = {p["id"]: p for p in router.provider_status()}[provider]["pausa"]
    assert pause["tipo"] == "limite_5h"
    assert pause["etiqueta"] == "Cuota de 5 h agotada"
    assert pause["segundos_restantes"] == 3 * HOUR


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ALL)
async def test_weekly_quota_uses_provider_wait(provider):
    """Cuota semanal: espera de días solo porque el proveedor la indicó."""
    fake = FakeProviders({provider: error(429, "Weekly limit reached. Please try again in 50h0m0s.")})
    backup = next(p for p in ALL if p != provider)
    router = make_router([provider, backup], fake=fake, clock=FakeClock())

    await router.generate_suggestion_batch()

    pause = {p["id"]: p for p in router.provider_status()}[provider]["pausa"]
    assert pause["tipo"] == "limite_semanal"
    assert pause["segundos_restantes"] == 50 * HOUR


@pytest.mark.asyncio
async def test_gemini_daily_quota_from_retry_info_and_quota_id():
    details = [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7200s"},
    ]
    fake = FakeProviders({"gemini": error(429, "You exceeded your current quota.", code="RESOURCE_EXHAUSTED",
                                          details=details)})
    router = make_router(["gemini", "groq"], fake=fake, clock=FakeClock())
    await router.generate_suggestion_batch()
    pause = {p["id"]: p for p in router.provider_status()}["gemini"]["pausa"]
    assert pause["tipo"] == "limite_diaria"
    assert pause["segundos_restantes"] == 7200


@pytest.mark.asyncio
async def test_groq_rate_limit_headers_are_used():
    headers = {"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "7m12.5s"}
    fake = FakeProviders({"groq": error(429, "Rate limit reached on tokens per minute (TPM)", headers=headers)})
    router = make_router(["groq", "gemini"], fake=fake, clock=FakeClock())
    await router.generate_suggestion_batch()
    pause = {p["id"]: p for p in router.provider_status()}["groq"]["pausa"]
    assert pause["tipo"] == "limite_minuto"
    assert pause["segundos_restantes"] == 432


@pytest.mark.asyncio
async def test_429_without_hint_never_assumes_hours():
    """Sin pista del proveedor la pausa es corta y crece con fallos seguidos (tope 15 min)."""
    clock = FakeClock()
    fake = FakeProviders({"openai": error(429, "Rate limit exceeded")})
    router = make_router(["openai"], fake=fake, clock=clock)

    pauses = []
    for _ in range(6):
        await router.generate_suggestion_batch()
        pause = router.provider_status()[0]["pausa"]
        pauses.append(pause["segundos_restantes"])
        clock.advance(pause["segundos_restantes"] + 1)

    assert pauses[0] == 60
    assert pauses == sorted(pauses)
    assert max(pauses) <= 15 * 60


@pytest.mark.asyncio
async def test_no_balance_and_invalid_key_are_distinguished():
    fake = FakeProviders({
        "openai": error(429, "You exceeded your current quota, please check your plan and billing details.",
                        code="insufficient_quota"),
        "claude": error(401, "invalid x-api-key", code="authentication_error"),
    })
    router = make_router(["openai", "claude", "groq"], fake=fake, clock=FakeClock())
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "groq"
    status = {p["id"]: p for p in router.provider_status()}
    assert status["openai"]["pausa"]["tipo"] == lp.SIN_SALDO
    assert status["claude"]["pausa"]["tipo"] == lp.CLAVE_INVALIDA


@pytest.mark.asyncio
async def test_malformed_response_short_pause_and_next_provider():
    fake = FakeProviders({"gemini": ok("gemini", text="Claro, aquí tienes algunas ideas sin JSON")})
    router = make_router(["gemini", "claude"], fake=fake, clock=FakeClock())
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "claude"
    pause = {p["id"]: p for p in router.provider_status()}["gemini"]["pausa"]
    assert pause["tipo"] == lp.RESPUESTA_INVALIDA
    assert pause["segundos_restantes"] == 60


@pytest.mark.asyncio
async def test_json_inside_code_fence_is_accepted():
    fenced = '```json\n{"anclas": ["Hoy toca planear la ruta con calma."], "rompehielos": []}\n```'
    router = make_router(["claude"], fake=FakeProviders({"claude": ok("claude", text=fenced)}))
    result = await router.generate_suggestion_batch()
    assert result["anclas"] == ["Hoy toca planear la ruta con calma."]


@pytest.mark.asyncio
async def test_timeout_moves_to_next_provider_within_budget():
    async def slow(request):
        await asyncio.sleep(5)
        return ok("gemini")

    fake = FakeProviders({"gemini": slow})
    router = make_router(["gemini", "groq"], fake=fake, clock=FakeClock())
    router.BATCH_CALL_TIMEOUT = 0.2

    async def timeout_then(request):  # httpx.MockTransport no aplica timeouts: los simulamos
        raise httpx.ReadTimeout("timeout", request=request)

    fake.behaviors["gemini"] = timeout_then
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "groq"
    assert {p["id"]: p for p in router.provider_status()}["gemini"]["pausa"]["tipo"] == lp.RED


@pytest.mark.asyncio
async def test_dripping_response_is_cut_by_total_deadline():
    """Un servidor que entrega bytes antes de cada vencimiento de httpx no puede alargar la llamada."""
    import time

    async def drip():
        yield b'{"candidates": ['
        while True:  # nunca termina, pero nunca deja pasar 0.2 s sin enviar algo
            await asyncio.sleep(0.05)
            yield b" "

    fake = FakeProviders({"gemini": lambda request: httpx.Response(200, content=drip())})
    router = make_router(["gemini", "groq"], fake=fake, clock=FakeClock())
    router.BATCH_CALL_TIMEOUT = 0.3

    started = time.monotonic()
    result = await asyncio.wait_for(router.generate_suggestion_batch(), timeout=5)
    assert time.monotonic() - started < 2
    assert result["proveedor"] == "groq"
    assert fake.calls == ["gemini", "groq"]
    assert {p["id"]: p for p in router.provider_status()}["gemini"]["pausa"]["tipo"] == lp.RED


@pytest.mark.asyncio
async def test_test_button_is_cut_by_total_deadline():
    async def drip():
        while True:
            await asyncio.sleep(0.05)
            yield b" "

    fake = FakeProviders({"claude": lambda request: httpx.Response(200, content=drip())})
    router = make_router(["claude"], fake=fake, clock=FakeClock())
    router.CHECK_TIMEOUT = 0.3
    result = await asyncio.wait_for(router.check_provider("claude"), timeout=5)
    assert result["ok"] is False
    assert result["tipo"] == lp.RED


@pytest.mark.asyncio
async def test_each_provider_tried_at_most_once_per_chain_and_all_fail():
    fake = FakeProviders({pid: error(503, "down") for pid in ALL})
    router = make_router(ALL, fake=fake)
    result = await router.generate_suggestion_batch()
    assert result["error"]
    assert sorted(fake.calls) == sorted(ALL)
    assert not router.has_available_provider()
    assert router.summary()["modo"] == "respaldo_local"


@pytest.mark.asyncio
async def test_disabled_and_keyless_providers_are_skipped():
    fake = FakeProviders()
    router = make_router(["gemini", "claude", "groq"], keys={"claude": "test-key-claude-1234567890",
                                                            "groq": "test-key-groq-1234567890"},
                         enabled={"claude": False}, fake=fake)
    result = await router.generate_suggestion_batch()
    assert result["proveedor"] == "groq"
    assert fake.calls == ["groq"]
    status = {p["id"]: p["estado"] for p in router.provider_status()}
    assert status["gemini"] == "sin_clave"
    assert status["claude"] == "desactivado"


@pytest.mark.asyncio
async def test_all_disabled_means_no_calls():
    fake = FakeProviders()
    router = make_router(ALL, fake=fake, enabled={pid: False for pid in ALL})
    result = await router.generate_suggestion_batch()
    assert result["anclas"] == [] and result["error"]
    assert fake.calls == []
    assert router.summary()["modo"] == "sin_ia"


@pytest.mark.asyncio
async def test_key_never_appears_in_logs_or_status(caplog):
    secret = "AIzaSyREALLYSECRET1234567890"
    fake = FakeProviders({"gemini": error(400, f"API key not valid: {secret}", code="INVALID_ARGUMENT")})
    router = make_router(["gemini"], keys={"gemini": secret}, fake=fake)
    with caplog.at_level(logging.DEBUG, logger="streamer_helper"):
        caplog.handler.setLevel(logging.DEBUG)
        logging.getLogger("streamer_helper").addHandler(caplog.handler)
        try:
            await router.generate_suggestion_batch()
        finally:
            logging.getLogger("streamer_helper").removeHandler(caplog.handler)
    assert secret not in caplog.text
    assert secret not in str(router.provider_status())
    assert router.provider_status()[0]["pausa"]["tipo"] == lp.CLAVE_INVALIDA
    # Las claves viajan en cabeceras, nunca en la URL
    assert secret not in str(fake.requests[0].url)


@pytest.mark.asyncio
async def test_check_provider_does_not_generate_text():
    fake = FakeProviders({"openai": httpx.Response(200, json={"data": [{"id": "gpt-5-mini"}]})})
    router = make_router(["openai"], fake=fake)
    result = await router.check_provider("openai")
    assert result["ok"] is True
    assert fake.requests[0].method == "GET"
    assert fake.requests[0].url.path == "/v1/models"


@pytest.mark.asyncio
async def test_check_provider_reports_missing_model():
    fake = FakeProviders({"groq": httpx.Response(200, json={"data": [{"id": "otro-modelo"}]})})
    router = make_router(["groq"], fake=fake)
    result = await router.check_provider("groq")
    assert result["ok"] is False
    assert result["tipo"] == lp.MODELO


@pytest.mark.asyncio
async def test_successful_check_clears_invalid_key_pause():
    clock = FakeClock()
    fake = FakeProviders({"claude": [error(401, "invalid x-api-key"), httpx.Response(200, json={"id": "claude-haiku-5-5"})]})
    router = make_router(["claude"], fake=fake, clock=clock)
    await router.generate_suggestion_batch()
    assert not router.has_available_provider()
    result = await router.check_provider("claude")
    assert result["ok"] is True
    assert router.has_available_provider()


def test_compute_pause_caps():
    weekly = lp.ProviderError(lp.LIMITE, "x", retry_after=30 * 24 * HOUR, window="semanal")
    assert compute_pause(weekly, 1) == 8 * 24 * HOUR
    tiny = lp.ProviderError(lp.LIMITE, "x", retry_after=1)
    assert compute_pause(tiny, 1) == 15
    network = lp.ProviderError(lp.RED, "x")
    assert compute_pause(network, 10) == 300


def test_duration_and_window_parsing():
    assert lp.parse_duration("2m59.56s") == pytest.approx(179.56)
    assert lp.parse_duration("120ms") == pytest.approx(0.12)
    assert lp.parse_duration("abc") is None
    assert lp.retry_from_text("Please try again in 1h2m3s.") == 3723
    assert lp.detect_window("tokens per day (TPD)") == "diaria"
    assert lp.detect_window("weekly limit") == "semanal"
    assert lp.detect_window("5-hour window") == "5h"
    assert lp.detect_window("server busy") is None
