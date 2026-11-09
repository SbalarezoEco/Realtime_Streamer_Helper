"""OBS nunca se queda sin sugerencia: respaldo inmediato, búfer con origen, informe y espectadores."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.state import AppStateManager
from app.db.crud import get_session_suggestions, save_chat_message, save_suggestion
from app.db.database import init_db
from app.services.post_stream_service import PostStreamService
from app.services.trigger_service import TriggerService
from app.services.validator_service import ValidatorService
from app.services.viewer_service import ViewerCountService, parse_viewer_payload
from tests.llm_fakes import FakeProviders, error, make_router, ok


def _trigger(state, llm, db_file, wait=3.0):
    validator = MagicMock(spec=ValidatorService)
    return TriggerService(
        state_manager=state, llm_service=llm, validator_service=validator,
        ws_manager=AsyncMock(), db_path=db_file, ai_wait_seconds=wait,
    )


@pytest.mark.asyncio
async def test_slow_ai_serves_local_immediately_then_fills_buffer(tmp_path):
    db_file = str(tmp_path / "slow.db")
    await init_db(db_file)
    release = asyncio.Event()

    async def slow_groq(request):
        await release.wait()
        return ok("groq")

    llm = make_router(["groq"], fake=FakeProviders({"groq": slow_groq}))
    state = AppStateManager()
    await state.start_session("s_slow")
    trigger = _trigger(state, llm, db_file, wait=0.2)

    started = time.monotonic()
    event = await trigger.fire_trigger()
    assert time.monotonic() - started < 2.0
    assert event["fuente"] in ("sqlite_cache", "seed_bank_offline")
    assert event["proveedor"] is None
    assert trigger.is_refilling

    release.set()
    await asyncio.wait_for(trigger._refill_task, timeout=2)
    item = state.pop_buffered_item("ancla_narrativa")
    assert item["proveedor"] == "groq"
    assert item["modelo"] == "openai/gpt-oss-120b"
    await trigger.stop()


@pytest.mark.asyncio
async def test_buffered_ai_suggestion_reports_provider_and_is_saved(tmp_path):
    db_file = str(tmp_path / "origin.db")
    await init_db(db_file)
    llm = make_router(["groq", "gemini"], fake=FakeProviders({"groq": error(503, "busy")}))
    state = AppStateManager()
    await state.start_session("s_origin")
    state.concurrent_viewers = 4
    trigger = _trigger(state, llm, db_file)

    event = await trigger.fire_trigger()
    assert event["fuente"] == "gemini_batch"
    assert event["proveedor"] == "gemini"
    assert event["proveedor_nombre"] == "Gemini"

    # El widget de OBS recibe solo lo necesario para mostrar la sugerencia
    widget_payload = trigger.ws_manager.broadcast_to_widgets.call_args[0][0]
    assert "proveedor" not in widget_payload and widget_payload["texto"] == event["texto"]

    saved = await get_session_suggestions("s_origin", db_file)
    assert saved[0].proveedor == "gemini"
    assert saved[0].fuente == "gemini_batch"


@pytest.mark.asyncio
async def test_all_providers_failing_still_gives_obs_a_suggestion(tmp_path):
    db_file = str(tmp_path / "allfail.db")
    await init_db(db_file)
    fake = FakeProviders({pid: error(429, "quota") for pid in ("gemini", "claude", "groq", "openai")})
    llm = make_router(["gemini", "claude", "groq", "openai"], fake=fake)
    state = AppStateManager()
    await state.start_session("s_fail")
    trigger = _trigger(state, llm, db_file)

    for _ in range(3):
        event = await trigger.fire_trigger()
        assert event["texto"]
        assert event["fuente"] in ("sqlite_cache", "seed_bank_offline")
    # Tras el primer fallo de todos, no se vuelve a llamar a nadie mientras dure la pausa
    assert len(fake.calls) == 4


@pytest.mark.asyncio
async def test_post_stream_report_uses_same_queue(tmp_path):
    db_file = str(tmp_path / "report.db")
    await init_db(db_file)
    await save_chat_message("s_report", "Viewer", "hola", db_file)
    await save_suggestion("s_report", "¿Qué build usarían?", 3, 0, "rompehielos", db_file,
                          fuente="groq_batch", proveedor="groq", modelo="openai/gpt-oss-120b")
    report_json = (
        '{"resumen_ejecutivo": "Buena sesión.", "consejos_retencion": ["a", "b", "c"], '
        '"areas_mejora": ["x", "y", "z"], "markdown_completo": "# Informe"}'
    )
    fake = FakeProviders({"claude": error(529, "overloaded"), "openai": ok("openai", text=report_json)})
    llm = make_router(["claude", "openai"], fake=fake)

    report = await PostStreamService(llm).generate_analysis("s_report", db_file)

    assert report["generado_por"]["proveedor"] == "openai"
    assert report["resumen_ejecutivo"] == "Buena sesión."
    assert report["metricas_clave"]["total_sugerencias"] == 1
    assert fake.calls == ["claude", "openai"]


# ------------------------------------------------------------------ espectadores
LIVE = {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
    "isLive": True, "originalViewCount": "37", "viewCount": {"simpleText": "37 usuarios viéndolo ahora"}}}}}]}
HIDDEN = {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {"isLive": True}}}}]}
ENDED = {"actions": [{"updateViewershipAction": {"viewCount": {"videoViewCountRenderer": {
    "originalViewCount": "651847116", "viewCount": {"simpleText": "651.847.116 visualizaciones"}}}}}]}


def test_parse_viewer_payload_cases():
    assert parse_viewer_payload(LIVE) == (37, "ok", "")
    count, status, _ = parse_viewer_payload(HIDDEN)
    assert (count, status) == (None, "oculto")
    count, status, _ = parse_viewer_payload(ENDED)
    assert (count, status) == (None, "terminado")  # el total de visualizaciones NO se usa
    count, status, _ = parse_viewer_payload({"responseContext": {}})
    assert (count, status) == (None, "no_disponible")


@pytest.mark.asyncio
async def test_viewer_poll_keeps_last_value_on_error_and_resets_on_video_change():
    state = AppStateManager()
    responses = [LIVE, RuntimeError("sin red"), LIVE]

    async def fetch(video_id):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    service = ViewerCountService(state, ws_manager=AsyncMock(), fetcher=fetch)
    service.video_id = "AAAAAAAAAAA"

    summary = await service.poll_once("AAAAAAAAAAA")
    assert summary["espectadores"] == 37 and summary["modo"] == "comunidad"

    summary = await service.poll_once("AAAAAAAAAAA")
    assert summary["estado"] == "error"
    assert summary["espectadores"] == 37  # se mantiene el último valor del mismo directo

    # Dato antiguo: más viejo que el umbral
    state.viewers_updated_at -= 1000
    assert state.get_viewers_summary()["dato_antiguo"] is True

    # Otro directo: no se reutiliza el número del anterior
    responses.insert(0, HIDDEN)
    await service.start("BBBBBBBBBBB")
    await asyncio.sleep(0.05)
    summary = state.get_viewers_summary()
    assert summary["video_id"] == "BBBBBBBBBBB"
    assert summary["espectadores"] == 0
    assert summary["estado"] == "oculto"
    assert summary["modo"] == "solo"
    await service.stop()
    assert state.get_viewers_summary()["estado"] == "sin_video"


@pytest.mark.asyncio
async def test_viewers_drive_suggestion_type(tmp_path):
    db_file = str(tmp_path / "viewers.db")
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_viewers")
    llm = make_router(["gemini"], keys={})
    trigger = _trigger(state, llm, db_file)

    async def fetch(video_id):
        return LIVE

    service = ViewerCountService(state, ws_manager=AsyncMock(), fetcher=fetch)
    service.video_id = "CCCCCCCCCCC"
    await service.poll_once("CCCCCCCCCCC")
    event = await trigger.fire_trigger()
    assert event["tipo"] == "rompehielos"
    assert event["espectadores"] == 37
