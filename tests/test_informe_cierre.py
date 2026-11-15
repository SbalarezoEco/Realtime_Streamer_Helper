"""Informe de cierre: «Momentos sin conversación» (local) y temas tratados (con IA, extracto acotado)."""

import json
import re

import pytest

from app.db import crud
from app.db.database import init_db
from app.services.llm_service import LLMService
from app.services.post_stream_service import (
    TOPICS_DISABLED, TOPICS_NO_AI, PostStreamService,
)
from app.services.silence_map import build_silence_map, transcript_excerpt
from app.services.study_export import build_session_report
from tests.llm_fakes import FakeProviders, make_router, ok

T0 = 1_800_000_000.0  # inicio de la sesión (epoch)


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "informe.db")


def words(n, prefix="palabra"):
    return " ".join(f"{prefix}{i}" for i in range(n))


async def seed_session(db, sid="s_informe", condicion="B", with_suggestion=True):
    """Sesión sintética: 2 tramos de voz, un silencio de 20 s (con sugerencia en B) y otro de 12 s."""
    await init_db(db)
    await crud.create_session(sid, condicion, inicio=T0, db_path=db)
    await crud.save_transcript_segment(sid, T0 + 0, T0 + 10, "hola a todos hoy jugamos el nivel del castillo", db_path=db)
    await crud.save_transcript_segment(sid, T0 + 12, T0 + 25, words(40, "jefe"), db_path=db)
    await crud.save_transcript_segment(sid, T0 + 47, T0 + 60, "vuelvo a hablar del puente y del fuego", db_path=db)
    await crud.save_silence_periods(sid, [
        {"t_inicio": T0 + 26, "t_fin": T0 + 46, "detector": "silero", "umbral_s": 10},
        {"t_inicio": T0 + 61, "t_fin": T0 + 73, "detector": "silero", "umbral_s": 10},
    ], db_path=db)
    if with_suggestion and condicion == "B":
        await crud.save_suggestion(
            sesion_id=sid, texto_sugerencia="Cuenta qué cambiarías contra el jefe.", espectadores=0,
            tokens_usados=10, tipo_sugerencia="continuar_hablando", db_path=db,
            fuente="llm", condicion="B", t_inicio_silencio=T0 + 26, t_gatillo=T0 + 37,
        )
    return sid


def no_ai():
    return LLMService(api_key="")


# ------------------------------------------------------------------ 1. mapa de silencios
@pytest.mark.asyncio
async def test_silence_map_minutes_durations_and_previous_context(db):
    sid = await seed_session(db)
    report = await PostStreamService(no_ai()).generate_analysis(sid, db)
    smap = report["momentos_sin_conversacion"]

    assert smap["resumen"] == {
        "silencios": 2, "duracion_total_s": 32.0, "duracion_media_s": 16.0,
        "mas_largo_s": 20.0, "mas_largo_minuto": "00:26",
    }
    first, second = smap["momentos"]
    assert (first["minuto"], first["duracion_s"], first["hubo_sugerencia"]) == ("00:26", 20.0, True)
    assert (second["minuto"], second["duracion_s"], second["hubo_sugerencia"]) == ("01:01", 12.0, False)
    # De qué venía hablando: últimas ~20 s antes del silencio, recortadas a 30 palabras
    ctx = first["venias_hablando"].split()
    assert ctx[0] == "…" and len(ctx) == 31 and ctx[-1] == "jefe39"
    assert "puente y del fuego" in second["venias_hablando"]

    md = report["markdown_completo"]
    assert "## Momentos sin conversación" in md
    assert "**00:26** · 20.0 s · con sugerencia" in md
    assert "**01:01** · 12.0 s · sin sugerencia" in md
    assert "De qué venías hablando:" in md


def test_silence_map_shows_ten_longest_of_many():
    silences = [{"t_inicio": T0 + i * 100, "t_fin": T0 + i * 100 + 10 + i, "duracion_s": 10 + i}
                for i in range(15)]
    smap = build_silence_map({"inicio": T0, "condicion": "A"}, silences, [])
    assert smap["resumen"]["silencios"] == 15
    assert smap["mostrados"] == 10
    assert [m["duracion_s"] for m in smap["momentos"]] == [float(d) for d in range(15, 25)]  # cronológico
    assert all(m["hubo_sugerencia"] is None for m in smap["momentos"])  # en A no aplica


# ------------------------------------------------------------------ 2. casos vacíos
@pytest.mark.asyncio
async def test_report_without_silences_does_not_fail(db):
    await init_db(db)
    await crud.create_session("s_sin_sil", "B", inicio=T0, db_path=db)
    await crud.save_transcript_segment("s_sin_sil", T0, T0 + 5, "hablé todo el rato", db_path=db)
    report = await PostStreamService(no_ai()).generate_analysis("s_sin_sil", db)
    assert report["momentos_sin_conversacion"]["resumen"]["silencios"] == 0
    assert "No se registraron periodos de silencio" in report["markdown_completo"]


@pytest.mark.asyncio
async def test_report_without_transcript_does_not_fail(db):
    await init_db(db)
    await crud.create_session("s_sin_tx", "B", inicio=T0, db_path=db)
    await crud.save_silence_periods("s_sin_tx", [{"t_inicio": T0 + 5, "t_fin": T0 + 20}], db_path=db)
    report = await PostStreamService(no_ai()).generate_analysis("s_sin_tx", db)
    momento = report["momentos_sin_conversacion"]["momentos"][0]
    assert momento["minuto"] == "00:05" and momento["venias_hablando"] == ""
    assert "(sin transcripción previa)" in report["markdown_completo"]


@pytest.mark.asyncio
async def test_report_for_unknown_empty_session_still_has_sections(db):
    await init_db(db)
    report = await PostStreamService(no_ai()).generate_analysis("s_vacia", db)
    assert report["momentos_sin_conversacion"]["resumen"]["silencios"] == 0
    assert report["temas_estado"] == TOPICS_NO_AI


# ------------------------------------------------------------------ 3. sin proveedor
@pytest.mark.asyncio
async def test_local_report_has_map_and_topics_unavailable_notice(db):
    sid = await seed_session(db)
    report = await PostStreamService(no_ai()).generate_analysis(sid, db)
    assert report["generado_por"] is None
    assert report["temas_tratados"] == [] and report["ideas_para_retomar"] == []
    assert report["temas_estado"] == TOPICS_NO_AI
    assert report["palabras_transcripcion_enviadas"] == 0
    assert "Temas no disponibles sin proveedor de IA." in report["markdown_completo"]
    assert "## Momentos sin conversación" in report["markdown_completo"]


# ------------------------------------------------------------------ 4. con proveedor simulado
REPORT_JSON = {
    "resumen_ejecutivo": "Sesión con dos silencios.",
    "consejos_retencion": ["a", "b", "c"],
    "areas_mejora": ["x", "y", "z"],
    "markdown_completo": "# Informe\n\nResumen.",
    "temas_tratados": ["El jefe del castillo", "Estrategia con escudo", "El puente con fuego"],
    "ideas_para_retomar": ["Cuenta cómo venciste al jefe.", "Compara armas.", "Repasa el puente."],
}


def sent_excerpt(fake: FakeProviders) -> str:
    body = json.loads(fake.requests[-1].content)
    user = body["messages"][-1]["content"]
    data = json.loads(re.search(r"```json\n(.*)\n```", user, re.S).group(1))
    return data.get("extracto_transcripcion", "")


@pytest.mark.asyncio
async def test_with_provider_excerpt_respects_limit_and_topics_appear(db, monkeypatch, tmp_path):
    from app.core import config
    monkeypatch.setattr(config.get_settings(), "report_transcript_max_words", 120)
    sid = await seed_session(db)
    # Mucha transcripción repartida en la sesión: no cabe entera en 120 palabras
    for i in range(30):
        await crud.save_transcript_segment(sid, T0 + 100 + i * 20, T0 + 115 + i * 20,
                                           words(25, f"t{i}_"), db_path=db)
    fake = FakeProviders({"groq": ok("groq", text=json.dumps(REPORT_JSON, ensure_ascii=False))})
    service = PostStreamService(make_router(["groq"], fake=fake), exports_base=tmp_path / "exports")
    report = await service.generate_analysis(sid, db, save=True)

    excerpt = sent_excerpt(fake)
    n = len([w for w in excerpt.split() if w != "…"])
    assert 0 < n <= 120
    assert report["palabras_transcripcion_enviadas"] == n
    # Repartido: incluye el principio de la sesión y el último tramo (t27-t29), no solo lo primero
    assert excerpt.startswith("hola a todos") and re.search(r"\bt2[7-9]_", excerpt)
    assert len(fake.requests) == 1                 # una sola llamada para todo el informe
    assert report["temas_tratados"] == REPORT_JSON["temas_tratados"]
    assert report["ideas_para_retomar"] == REPORT_JSON["ideas_para_retomar"]
    assert report["temas_estado"] is None
    md = report["markdown_completo"]
    assert "## Temas tratados" in md and "- El jefe del castillo" in md
    assert "## Ideas para retomar en la próxima transmisión" in md
    assert f"Palabras de transcripción enviadas al proveedor para este informe: {n}" in md
    assert "## Momentos sin conversación" in md
    # Guardado en exports/<sesion>/
    saved = json.loads((tmp_path / "exports" / sid / f"{sid}_informe.json").read_text(encoding="utf-8"))
    assert saved["momentos_sin_conversacion"]["resumen"]["silencios"] == 2
    assert (tmp_path / "exports" / sid / f"{sid}_informe.md").read_text(encoding="utf-8") == md


@pytest.mark.asyncio
async def test_transcript_sending_can_be_disabled(db):
    sid = await seed_session(db)
    await crud.update_user_config({"informe_enviar_transcripcion": False}, db)
    fake = FakeProviders({"groq": ok("groq", text=json.dumps(REPORT_JSON, ensure_ascii=False))})
    report = await PostStreamService(make_router(["groq"], fake=fake)).generate_analysis(sid, db)
    assert sent_excerpt(fake) == ""
    assert report["palabras_transcripcion_enviadas"] == 0
    assert report["temas_tratados"] == [] and report["temas_estado"] == TOPICS_DISABLED
    assert TOPICS_DISABLED in report["markdown_completo"]


def test_excerpt_returns_everything_when_it_fits():
    segs = [{"t_inicio": 0, "t_fin": 5, "texto": "uno dos tres"}, {"t_inicio": 6, "t_fin": 9, "texto": "cuatro"}]
    assert transcript_excerpt(segs, 1500) == ("uno dos tres cuatro", 4)
    assert transcript_excerpt(segs, 0) == ("", 0)


# ------------------------------------------------------------------ 5. condición A
@pytest.mark.asyncio
async def test_condition_a_report_is_generated_without_suggestions(db):
    sid = await seed_session(db, sid="s_cond_a", condicion="A")
    report = await PostStreamService(no_ai()).generate_analysis(sid, db)
    assert report["metricas_clave"]["total_sugerencias"] == 0
    smap = report["momentos_sin_conversacion"]
    assert smap["resumen"]["silencios"] == 2
    assert all(m["hubo_sugerencia"] is None for m in smap["momentos"])
    assert "sugerencia" not in report["markdown_completo"].split("## Momentos sin conversación")[1].split("## Temas")[0]


@pytest.mark.asyncio
async def test_study_export_json_includes_silence_map(db):
    sid = await seed_session(db)
    exported = await build_session_report(sid, db)
    assert exported["momentos_sin_conversacion"]["resumen"]["silencios"] == 2
