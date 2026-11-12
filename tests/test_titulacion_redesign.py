"""Pruebas de la redefinición del piloto (secciones 2.1 a 2.9).

Todo con mocks: el proveedor de IA se simula con `tests/llm_fakes.py` (sin red) y el audio con
arreglos numpy sintéticos (sin micrófono). Silero VAD sí se ejecuta de verdad (ONNX en CPU, viene
dentro de faster-whisper) porque es pequeño y rápido; faster-whisper se sustituye por un modelo
falso para no descargar modelos en las pruebas.
"""

import asyncio
import csv
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.llm_catalog import DEFAULT_ORDER, PROVIDERS
from app.core.privacy import pseudonymize
from app.core.state import AppStateManager
from app.db import crud
from app.db.database import get_db_connection, init_db
from app.services import llm_providers as lp
from app.services.chat_service import CHAT_CAIDO, YouTubeChatService
from app.services.llm_service import LLMService
from app.services.resource_monitor import ResourceMonitor
from app.services.speech_pipeline import SpeechPipeline
from app.services.study_export import REVIEW_COLUMNS, export_session
from app.services.trigger_service import TriggerService
from app.services.vad_service import RMS, RMS_FALLBACK, SILERO, VoiceActivityDetector
from app.services.validator_service import ValidatorService
from app.services.whisper_service import AcousticTranscriptionService
from tests.llm_fakes import FakeProviders, error, make_router, ok

SR = 16000
SUGGESTION_JSON = json.dumps({"sugerencia": "Cuenta qué te pasó la primera vez que llegaste a este jefe."})


# --------------------------------------------------------------------------- utilidades
class FakeWhisperModel:
    """Sustituto de faster_whisper.WhisperModel: registra los argumentos y devuelve un texto fijo."""

    def __init__(self, text="hola esto es una prueba", delay=0.0):
        self.text = text
        self.delay = delay
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append({"samples": len(audio), **kwargs})
        if self.delay:
            time.sleep(self.delay)
        return iter([SimpleNamespace(text=f" {self.text} ")]), SimpleNamespace(language="es")


def fake_transcriber(model=None, size="base"):
    model = model or FakeWhisperModel()
    return AcousticTranscriptionService(model_size=size, model_factory=lambda *a, **k: model), model


class FakeVAD:
    """VAD controlado: decide «voz» si el bloque tiene amplitud > 0.05."""

    requested = SILERO
    allow_rms_fallback = True
    rms_threshold = 0.015

    def warm_up(self):
        return SILERO

    def is_speech(self, chunk):
        return float(np.max(np.abs(chunk))) > 0.05 if len(chunk) else False


def voice(seconds, amp=0.3):
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * SR), dtype=np.float32)


def ws_mock():
    ws = MagicMock()
    ws.broadcast_to_widgets = AsyncMock()
    ws.broadcast_to_dashboards = AsyncMock()
    return ws


@pytest.fixture
def db_file(tmp_path):
    settings = get_settings()
    original_db, original_exports = settings.database_path, settings.exports_dir
    settings.database_path = str(tmp_path / "piloto.db")
    settings.exports_dir = str(tmp_path / "exports")
    yield settings.database_path
    settings.database_path, settings.exports_dir = original_db, original_exports


def _trigger(state, llm, db_file, ws=None):
    validator = MagicMock(spec=ValidatorService)
    trigger = TriggerService(state_manager=state, llm_service=llm, validator_service=validator,
                             ws_manager=ws or ws_mock(), db_path=db_file)
    return trigger


# =========================================================================== 2.1 Transcripción local
def test_no_cloud_recognizer_in_code():
    """recognize_google y SpeechRecognition ya no están en el flujo (el audio no sale del equipo)."""
    root = Path(__file__).resolve().parents[1]
    for path in (root / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "recognize_google" not in text, path
        assert "import speech_recognition" not in text, path
    assert "SpeechRecognition" not in (root / "requirements.txt").read_text(encoding="utf-8")
    assert "faster-whisper" in (root / "requirements.txt").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_faster_whisper_local_spanish_vad_and_timing():
    model = FakeWhisperModel("estaba contando lo del jefe", delay=0.02)
    transcriber, _ = fake_transcriber(model, size="small")
    result = await transcriber.transcribe_segment(voice(2.0), SR)
    assert result.texto == "estaba contando lo del jefe"
    assert result.duracion_audio_s == pytest.approx(2.0)
    assert result.tiempo_transcripcion_ms >= 15
    call = model.calls[0]
    assert call["language"] == "es" and call["vad_filter"] is True
    assert transcriber.model_label == "faster-whisper:small:int8:cpu"


def test_whisper_model_is_configurable_but_limited():
    t = AcousticTranscriptionService(model_size="large-v3")
    assert t.model_size == "base"
    t.set_model_size("small")
    assert t.model_size == "small"


def test_transcript_buffer_keeps_only_recent_window():
    state = AppStateManager()
    state.transcript_buffer_seconds = 120
    now = 10_000.0
    state.add_transcript_segment(now - 300, now - 290, "muy viejo")
    state.add_transcript_segment(now - 100, now - 90, "reciente")
    state.add_transcript_segment(now - 5, now - 1, "ahora mismo")
    assert state.get_recent_transcript(now) == "reciente ahora mismo"


@pytest.mark.asyncio
async def test_pipeline_saves_text_segments_and_never_audio(db_file, tmp_path, monkeypatch):
    await init_db(db_file)
    monkeypatch.chdir(tmp_path)
    state = AppStateManager()
    await state.start_session("s_audio", condition="A")
    transcriber, model = fake_transcriber(FakeWhisperModel("hablando del nivel tres"))
    audio = MagicMock()
    audio.drain_new_audio.return_value = []
    pipeline = SpeechPipeline(state, audio, transcriber, vad=FakeVAD(), db_path=db_file, ws_manager=ws_mock())
    await pipeline.start()
    t0 = time.time()
    blocks = []
    for i, chunk in enumerate([voice(0.5), voice(0.5), voice(0.5), silence(0.5), silence(0.5)]):
        blocks.append((t0 + 0.5 * (i + 1), chunk))
    for block in blocks:
        await pipeline.process_blocks([block])
    await asyncio.wait_for(pipeline.flush(), 5)
    await pipeline.stop()

    segments = await crud.get_transcript_segments("s_audio", db_file)
    assert len(segments) == 1
    assert segments[0]["texto"] == "hablando del nivel tres"
    assert segments[0]["tiempo_transcripcion_ms"] >= 0
    assert segments[0]["modelo"].startswith("faster-whisper:base")
    assert "hablando del nivel tres" in state.get_recent_transcript()
    # Ningún archivo de audio en disco y ninguna columna de audio en la base
    audio_files = [p for p in tmp_path.rglob("*") if p.suffix.lower() in (".wav", ".flac", ".mp3", ".npy", ".ogg")]
    assert audio_files == []
    async with get_db_connection(db_file) as db:
        async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
            tables = [r["name"] for r in await cur.fetchall()]
        for table in tables:
            async with db.execute(f"PRAGMA table_info({table})") as cur:
                for col in await cur.fetchall():
                    assert col["type"].upper() != "BLOB", (table, col["name"])


@pytest.mark.asyncio
async def test_pipeline_keeps_phrases_whole_and_includes_preroll(db_file):
    """Una pausa corta (1 s) no parte la frase y el tramo incluye la ventana anterior a la voz."""
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_frase", condition="B")
    model = FakeWhisperModel("frase completa")
    transcriber, _ = fake_transcriber(model)
    audio = MagicMock()
    audio.drain_new_audio.return_value = []
    pipeline = SpeechPipeline(state, audio, transcriber, vad=FakeVAD(), db_path=db_file, ws_manager=ws_mock())
    await pipeline.start()
    t0 = time.time()
    chunks = [silence(0.5), voice(0.5), voice(0.5), silence(0.5), silence(0.5), voice(0.5),
              silence(0.5), silence(0.5), silence(0.5), silence(0.5), silence(0.5)]
    for i, chunk in enumerate(chunks):
        await pipeline.process_blocks([(t0 + 0.5 * (i + 1), chunk)])
    await asyncio.wait_for(pipeline.flush(), 5)
    await pipeline.stop()

    segments = await crud.get_transcript_segments("s_frase", db_file)
    assert len(segments) == 1                      # la pausa de 1 s no la cortó en dos
    assert len(model.calls) == 1
    # 0,5 s previos + 1 s voz + 1 s pausa + 0,5 s voz + cola hasta el corte (>= 2 s sin voz)
    assert segments[0]["duracion_audio_s"] >= 3.0 + 0.5


@pytest.mark.asyncio
async def test_resource_monitor_samples_cpu_and_ram(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_res", condition="A")
    proc = MagicMock()
    proc.cpu_percent.return_value = 3.5
    proc.memory_info.return_value = SimpleNamespace(rss=200 * 1024 * 1024)
    monitor = ResourceMonitor(state, interval_seconds=0.05, db_path=db_file, process=proc)
    await monitor.start()
    await asyncio.sleep(0.2)
    await monitor.stop()
    samples = await crud.get_resource_samples("s_res", db_file)
    assert samples and samples[0]["cpu_pct"] == 3.5 and samples[0]["ram_mb"] == 200.0


# =========================================================================== 2.2 Detección de voz
def test_silero_ignores_noise_and_music_that_rms_counts_as_speech():
    rng = np.random.default_rng(0)
    noise = (rng.standard_normal(SR) * 0.1).astype(np.float32)
    tone = voice(1.0, amp=0.3)  # tono puro, como una nota musical
    silero = VoiceActivityDetector(detector=SILERO)
    rms = VoiceActivityDetector(detector=RMS, rms_threshold=0.015)
    assert silero.warm_up() == SILERO
    assert silero.is_speech(noise) is False
    assert silero.is_speech(tone) is False
    assert rms.is_speech(noise) is True     # RMS mide volumen: el ruido «es habla»
    assert rms.is_speech(tone) is True
    assert rms.effective_detector == RMS


def test_vad_falls_back_to_rms_and_records_it(monkeypatch):
    import faster_whisper.vad as fvad
    vad = VoiceActivityDetector(detector=SILERO, allow_rms_fallback=True)
    monkeypatch.setattr(fvad, "get_vad_model", MagicMock(side_effect=RuntimeError("onnx roto")))
    assert vad.warm_up() == RMS_FALLBACK
    assert vad.is_speech(voice(1.0)) is True
    strict = VoiceActivityDetector(detector=SILERO, allow_rms_fallback=False)
    assert strict.warm_up() == "ninguno"
    assert strict.is_speech(voice(1.0)) is False


@pytest.mark.asyncio
async def test_silence_periods_are_recorded_with_detector_and_threshold():
    state = AppStateManager()
    await state.start_session("s_sil", condition="A")
    state.silence_threshold_seconds = 8
    state.voice_detector = SILERO
    base = state.last_voice_wall
    state.mark_voice(wall_time=base + 3)     # 3 s: no llega al umbral
    state.mark_voice(wall_time=base + 13)    # 10 s de silencio: cuenta
    state.mark_voice(wall_time=base + 14)
    await state.stop_session()               # el silencio abierto al cerrar también cuenta si supera el umbral
    periods = state.drain_silence_periods()
    assert len(periods) >= 1
    first = periods[0]
    assert first["duracion_s"] == pytest.approx(10)
    assert first["detector"] == SILERO and first["umbral_s"] == 8


# =========================================================================== 2.3 Gatillo
@pytest.mark.asyncio
async def test_trigger_fires_on_voice_silence_with_empty_chat(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_gat", condition="B")
    trigger = _trigger(state, make_router(["groq"], fake=FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})), db_file)
    trigger.check_interval_seconds = 0.05
    await crud.update_user_config({"tiempo_inactividad_voz": 3, "cooldown_segundos": 600}, db_file)
    state.last_voice_timestamp = time.monotonic() - 10   # 10 s callado; chat vacío
    await trigger.start()
    await asyncio.sleep(0.4)
    await trigger.stop()
    suggestions = await crud.get_session_suggestions("s_gat", db_file)
    assert len(suggestions) == 1                          # cooldown de 600 s: solo una
    assert suggestions[0].umbral_silencio_s == 3 and suggestions[0].cooldown_s == 600


@pytest.mark.asyncio
async def test_condition_a_logs_silences_but_never_suggests(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_a", condition="A")
    fake = FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})
    ws = ws_mock()
    trigger = _trigger(state, make_router(["groq"], fake=fake), db_file, ws)
    trigger.check_interval_seconds = 0.05
    await crud.update_user_config({"tiempo_inactividad_voz": 3}, db_file)
    state.last_voice_wall = time.time() - 20
    state.last_voice_timestamp = time.monotonic() - 20
    await trigger.start()
    await asyncio.sleep(0.2)
    state.mark_voice()                                    # vuelve a hablar: se cierra el silencio
    await asyncio.sleep(0.2)
    assert await trigger.fire_trigger(is_manual=True) is None
    await trigger.stop()
    assert fake.calls == []
    ws.broadcast_to_widgets.assert_not_called()
    assert await crud.get_session_suggestions("s_a", db_file) == []
    periods = await crud.get_silence_periods("s_a", db_file)
    assert len(periods) == 1 and periods[0]["duracion_s"] >= 19


def test_viewers_no_longer_decide_anything():
    import inspect
    from app.services import trigger_service
    assert "concurrent_viewers" not in inspect.getsource(trigger_service)


# =========================================================================== 2.4 Generación contextual
@pytest.mark.asyncio
async def test_one_contextual_call_per_trigger_with_full_context(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_ctx", condition="B")
    state.stream_category, state.stream_title = "gaming_rpg", "Primera vez en Elden Ring"
    state.add_transcript_segment(time.time() - 30, time.time() - 25, "estoy intentando pasar al jefe del puente")
    await state.add_chat_message("esp_aaaa", "usa el escudo")
    await state.add_chat_message("esp_bbbb", "ese jefe es durísimo")
    await state.add_chat_message("creador", "gracias chat", es_creador=True)
    state.recent_suggestions.extend(["vieja 1", "vieja 2", "vieja 3", "vieja 4"])
    fake = FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})
    llm = make_router(["groq"], fake=fake)
    trigger = _trigger(state, llm, db_file)
    trigger.chat_context_n = 10

    payload = await trigger.fire_trigger()

    assert fake.calls == ["groq"]                         # una sola llamada por disparo
    body = json.loads(fake.requests[0].content)
    prompt = body["messages"][1]["content"]
    assert "estoy intentando pasar al jefe del puente" in prompt
    assert "esp_aaaa: usa el escudo" in prompt and "esp_bbbb: ese jefe es durísimo" in prompt
    assert "gracias chat" not in prompt                   # mensajes del creador fuera del contexto
    assert "gaming_rpg" in prompt and "Primera vez en Elden Ring" in prompt
    assert "vieja 2" in prompt and "vieja 4" in prompt and "vieja 1" not in prompt  # últimas 3
    assert "No le pidas que active el chat" in prompt
    assert payload["fuente"] == "llm" and payload["proveedor"] == "groq"

    row = (await crud.get_session_suggestions("s_ctx", db_file))[0]
    assert row.fuente == "llm" and row.proveedor == "groq" and row.modelo == PROVIDERS["groq"].modelo_por_defecto
    assert row.tokens_usados == 50
    assert row.palabras_transcripcion == 7 and row.mensajes_chat_contexto == 2
    assert row.t_inicio_silencio <= row.t_gatillo <= row.t_solicitud_llm <= row.t_respuesta_llm <= row.t_emitida
    assert row.condicion == "B"


@pytest.mark.asyncio
async def test_chat_context_respects_n_and_works_without_chat(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_n", condition="B")
    for i in range(15):
        await state.add_chat_message(f"esp_{i}", f"mensaje {i}")
    trigger = _trigger(state, make_router(["groq"]), db_file)
    trigger.chat_context_n = 10
    context = trigger.build_chat_context()
    assert len(context) == 10 and context[0]["texto"] == "mensaje 5"

    prompt = LLMService.build_suggestion_prompt("", [], "just_chatting", "", [])
    assert "(sin mensajes del chat)" in prompt and "no hay transcripción reciente" in prompt


@pytest.mark.asyncio
async def test_fallback_records_source_cache_then_seed(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_fb", condition="B")
    fake = FakeProviders({"groq": error(429, "Rate limit reached", headers={"retry-after": "120"})})
    llm = make_router(["groq"], fake=fake)
    trigger = _trigger(state, llm, db_file)

    first = await trigger.fire_trigger()                  # 429 -> pausa (circuit breaker) + semilla
    assert first["fuente"] == "semilla"
    assert not llm.has_available_provider()

    await crud.save_cached_suggestions([{"categoria": "gaming_general", "tipo_sugerencia": "continuar_hablando",
                                         "texto": "Retoma la historia del primer jefe.", "fuente": "llm:groq:x"}],
                                       db_path=db_file)
    second = await trigger.fire_trigger()
    assert second["fuente"] == "cache" and second["texto"] == "Retoma la historia del primer jefe."
    assert fake.calls == ["groq"]                         # en pausa: no se vuelve a llamar
    rows = await crud.get_session_suggestions("s_fb", db_file)
    assert [r.fuente for r in rows] == ["semilla", "cache"]
    assert "proveedores" in rows[0].error_llm or rows[0].error_llm


# =========================================================================== 2.5 Proveedores
def test_provider_layer_common_interface_and_groq_default():
    assert DEFAULT_ORDER[0] == "groq"
    assert set(lp.PROVIDER_REGISTRY) == {"groq", "gemini", "openai", "claude"}
    for provider in lp.PROVIDER_REGISTRY.values():
        assert isinstance(provider, lp.LLMProvider)
        assert hasattr(provider, "generate") and hasattr(provider, "check")


@pytest.mark.asyncio
async def test_temperature_and_max_tokens_are_sent():
    fake = FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})
    llm = make_router(["groq"], fake=fake)
    llm.apply_generation_settings(temperature=0.3, max_tokens=150)
    await llm.generate_contextual_suggestion("hola", [], "cat", "tit", [])
    body = json.loads(fake.requests[0].content)
    # Modelo por defecto openai/gpt-oss-*: el razonamiento cuenta aparte (+512 tokens)
    extra = 512 if body["model"].startswith("openai/gpt-oss") else 0
    assert body["temperature"] == 0.3 and body["max_completion_tokens"] == 150 + extra


@pytest.mark.asyncio
async def test_single_provider_mode_never_jumps_to_other_provider():
    fake = FakeProviders({"groq": error(503, "overloaded"), "gemini": ok("gemini", text=SUGGESTION_JSON)})
    llm = make_router(["groq", "gemini"], fake=fake)
    llm.apply_generation_settings(single_provider=True)
    result = await llm.generate_contextual_suggestion("hola", [], "c", "t", [])
    assert result["ok"] is False
    assert fake.calls == ["groq"]
    assert llm.summary()["modo"] == "respaldo_local"     # groq en pausa: no se usa gemini
    llm.apply_generation_settings(single_provider=False)
    assert (await llm.generate_contextual_suggestion("hola", [], "c", "t", []))["proveedor"] == "gemini"


# =========================================================================== 2.6 Chat
def test_pseudonym_is_stable_salted_and_not_the_name():
    a = pseudonymize("Juan Pérez", "sal1")
    assert a == pseudonymize("Juan Pérez", "sal1")
    assert a != pseudonymize("Juan Pérez", "sal2")
    assert "Juan" not in a and a.startswith("esp_")


@pytest.mark.asyncio
async def test_chat_owner_excluded_and_author_pseudonymized(db_file):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_chat", condition="B")
    service = YouTubeChatService(state, ws_manager=ws_mock())
    service._salt = "sal"
    owner = SimpleNamespace(author=SimpleNamespace(name="ElCreador", isChatOwner=True), message="hola gente")
    viewer = SimpleNamespace(author=SimpleNamespace(name="Ana", isChatOwner=False), message="buen directo")
    assert await service.handle_item(owner) is None
    saved = await service.handle_item(viewer)
    assert saved["autor"] == pseudonymize("Ana", "sal")
    window = state.get_sliding_window()
    assert [m["texto"] for m in window] == ["buen directo"]


@pytest.mark.asyncio
async def test_chat_failure_sets_chat_caido_and_suggestions_continue(db_file, monkeypatch):
    await init_db(db_file)
    state = AppStateManager()
    await state.start_session("s_drop", condition="B")
    await crud.create_session("s_drop", "B", db_path=None)
    import pytchat
    monkeypatch.setattr(pytchat, "create", MagicMock(side_effect=RuntimeError("pytchat roto")))
    service = YouTubeChatService(state, ws_manager=ws_mock())
    await service.start("dQw4w9WgXcQ")
    await asyncio.sleep(0.2)
    assert state.chat_status == CHAT_CAIDO and state.chat_drop_count == 1
    assert (await crud.get_session("s_drop"))["chat_estado"] == CHAT_CAIDO
    trigger = _trigger(state, make_router(["groq"], fake=FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})), db_file)
    assert (await trigger.fire_trigger())["fuente"] == "llm"


# =========================================================================== 2.7 Registro del estudio
def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_session_condition_export_review_and_delete(db_file, tmp_path):
    from app.main import create_app
    await init_db(db_file)
    await crud.update_provider_config("groq", {"api_key": "gsk_TEST_1234567890abcdef"}, db_file)
    app = create_app()
    app.state.llm_service.apply_saved_configs(await crud.get_provider_configs(db_file))
    fake = FakeProviders({"groq": ok("groq", text=SUGGESTION_JSON)})
    app.state.llm_service._transport = fake.transport()
    app.state.audio_service.start = AsyncMock(return_value={"success": False})
    app.state.speech_pipeline.vad = FakeVAD()
    app.state.whisper_service._factory = lambda *a, **k: FakeWhisperModel()

    async with _client(app) as client:
        res = await client.post("/api/stream/session/start", json={"condicion": "C"})
        assert res.status_code == 422
        res = (await client.post("/api/stream/session/start", json={"condicion": "B"})).json()
        sid = res["session_id"]
        assert res["condicion"] == "B" and res["detector_voz"] == SILERO
        session = await crud.get_session(sid)
        assert session["condicion"] == "B" and session["umbral_silencio_s"] == 15
        assert session["proveedor"] == "groq" and session["whisper_modelo"] == "base"

        sug = (await client.post("/api/stream/session/trigger-now")).json()["sugerencia"]
        # El widget confirma que ya es visible (latencia hasta pantalla)
        assert await app.state.trigger_service.mark_visible(sug["id"]) is True
        assert await app.state.trigger_service.mark_visible(sug["id"]) is False  # la primera manda

        stop = (await client.post("/api/stream/session/stop")).json()
        exports = stop["exportaciones"]
        assert set(exports) == {"json", "csv_sugerencias", "csv_revision"}
        report = json.loads(Path(exports["json"]).read_text(encoding="utf-8"))
        assert report["resumen"]["condicion"] == "B"
        assert report["resumen"]["sugerencias"] == 1
        assert report["resumen"]["latencia_gatillo_a_visible_ms"]["n"] == 1
        row = report["sugerencias"][0]
        assert row["fuente"] == "llm" and row["gatillo_a_visible_ms"] >= 0

        review = (await client.get(f"/api/stream/session/{sid}/review.csv")).text
        rows = list(csv.reader(io.StringIO(review)))
        assert rows[0] == REVIEW_COLUMNS
        assert rows[1][2] == sug["texto"] and rows[1][3] == "" and rows[1][4] == ""

        deleted = (await client.delete(f"/api/stream/session/{sid}")).json()
        assert deleted["filas_borradas"]["Registro_Sugerencias_LLM"] == 1
        assert await crud.get_session(sid) is None
        assert not Path(exports["json"]).exists()


@pytest.mark.asyncio
async def test_condition_a_session_summary_counts_silences_chat_and_authors(db_file, tmp_path):
    await init_db(db_file)
    await crud.create_session("s_sum", "A", inicio=1000.0, db_path=db_file)
    await crud.save_silence_periods("s_sum", [
        {"t_inicio": 1010, "t_fin": 1025, "detector": "silero", "umbral_s": 15},
        {"t_inicio": 1100, "t_fin": 1130, "detector": "silero", "umbral_s": 15},
    ], db_file)
    for autor, texto in (("esp_1", "hola"), ("esp_2", "qué tal"), ("esp_1", "otra vez")):
        await crud.save_chat_message("s_sum", autor, texto, db_file)
    await crud.finish_session("s_sum", fin=1600.0, db_path=db_file)
    paths = await export_session("s_sum", db_file, base_dir=tmp_path)
    assert "csv_revision" not in paths                    # sin sugerencias en A
    resumen = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))["resumen"]
    assert resumen["duracion_s"] == 600
    assert resumen["silencios_voz"]["n"] == 2 and resumen["silencios_voz"]["total"] == 45
    assert resumen["mensajes_chat"] == 3 and resumen["autores_unicos_chat"] == 2


# =========================================================================== 2.8 Correspondencia estimada
@pytest.mark.asyncio
async def test_similarity_renamed_to_estimated_correspondence(db_file):
    llm = LLMService(providers=[])
    assert not hasattr(llm, "compute_similarity")
    assert await llm.compute_estimated_correspondence("hola mundo", "hola mundo") == 1.0
    await init_db(db_file)
    metrics = await crud.get_session_metrics("nada", db_file)
    assert "correspondencia_estimada_alta_pct" in metrics
    assert not any("acept" in key for key in metrics)
    html = (Path(__file__).resolve().parents[1] / "app" / "templates" / "config.html").read_text(encoding="utf-8")
    assert "Correspondencia estimada" in html and "aceptación" not in html.lower()


# =========================================================================== 2.9 Privacidad
@pytest.mark.asyncio
async def test_privacy_endpoint_and_salt_never_exposed(db_file):
    from app.main import create_app
    await init_db(db_file)
    app = create_app()
    async with _client(app) as client:
        privacy = (await client.get("/api/config/privacy")).json()
        assert any("Transcripción reciente" in item for item in privacy["se_envia"])
        assert any("seudonimizado" in item for item in privacy["se_envia"])
        assert any("Audio" in item for item in privacy["nunca_se_envia"])
        assert "Zero Data Retention" in privacy["recomendacion"]
        config = (await client.get("/api/config")).json()["config"]
        assert "sal_seudonimo" not in config and "api_key" not in config
        assert config["detector_voz"] == "silero" and config["chat_contexto_n"] == 10
