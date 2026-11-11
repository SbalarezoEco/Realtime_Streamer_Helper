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
