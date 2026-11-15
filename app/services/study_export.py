"""Resumen y exportación por sesión para el piloto A/B (todo local).

- `build_session_report`: duración, periodos de silencio de voz (número y duración), mensajes del
  chat y autores únicos (descriptivos), sugerencias con latencias, tiempos de transcripción y CPU/RAM.
- `export_session`: escribe en `exports/<sesion>/` un JSON completo y un CSV de sugerencias.
- `review_csv_text`: CSV para que el creador marque utilidad (1-5) y uso (usada/adaptada/no usada).
"""

import csv
import io
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import get_settings, resolve_project_path
from app.db.crud import (
    get_chat_stats,
    get_resource_samples,
    get_session,
    get_session_suggestions,
    get_silence_periods,
    get_transcript_segments,
)
from app.services.silence_map import build_silence_map

SUGGESTION_COLUMNS = [
    "id", "condicion", "texto", "fuente", "proveedor", "modelo", "tokens", "umbral_silencio_s",
    "cooldown_s", "palabras_transcripcion", "mensajes_chat_contexto", "t_inicio_silencio", "t_gatillo",
    "t_solicitud_llm", "t_respuesta_llm", "t_emitida", "t_visible", "silencio_a_gatillo_ms", "llm_ms",
    "gatillo_a_emitida_ms", "gatillo_a_visible_ms", "error_llm",
]
REVIEW_COLUMNS = ["id", "hora", "texto", "utilidad_1a5", "uso_usada_adaptada_no_usada", "comentario"]


def _iso(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="milliseconds") if ts else ""


def _ms(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    return round((b - a) * 1000.0, 1)


def _describe(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"n": 0, "media": None, "mediana": None, "min": None, "max": None, "total": 0.0}
    return {
        "n": len(values),
        "media": round(statistics.fmean(values), 3),
        "mediana": round(statistics.median(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
        "total": round(sum(values), 3),
    }


def suggestion_row(s: Any) -> Dict[str, Any]:
    return {
        "id": s.id,
        "condicion": s.condicion,
        "texto": s.texto_sugerencia,
        "fuente": s.fuente,
        "proveedor": s.proveedor,
        "modelo": s.modelo,
        "tokens": s.tokens_usados,
        "umbral_silencio_s": s.umbral_silencio_s,
        "cooldown_s": s.cooldown_s,
        "palabras_transcripcion": s.palabras_transcripcion,
        "mensajes_chat_contexto": s.mensajes_chat_contexto,
        "t_inicio_silencio": _iso(s.t_inicio_silencio),
        "t_gatillo": _iso(s.t_gatillo),
        "t_solicitud_llm": _iso(s.t_solicitud_llm),
        "t_respuesta_llm": _iso(s.t_respuesta_llm),
        "t_emitida": _iso(s.t_emitida),
        "t_visible": _iso(s.t_visible),
        # Latencias derivadas (ms)
        "silencio_a_gatillo_ms": _ms(s.t_inicio_silencio, s.t_gatillo),
        "llm_ms": _ms(s.t_solicitud_llm, s.t_respuesta_llm),
        "gatillo_a_emitida_ms": _ms(s.t_gatillo, s.t_emitida),
        "gatillo_a_visible_ms": _ms(s.t_gatillo, s.t_visible),
        "error_llm": s.error_llm,
    }


async def build_session_report(session_id: str, db_path: Optional[str] = None) -> Dict[str, Any]:
    session = await get_session(session_id, db_path) or {"sesion_id": session_id}
    silences = await get_silence_periods(session_id, db_path)
    suggestions = await get_session_suggestions(session_id, db_path)
    segments = await get_transcript_segments(session_id, db_path)
    resources = await get_resource_samples(session_id, db_path)
    chat = await get_chat_stats(session_id, db_path)

    rows = [suggestion_row(s) for s in suggestions]
    visible = [r["gatillo_a_visible_ms"] for r in rows if r["gatillo_a_visible_ms"] is not None]
    emitted = [r["gatillo_a_emitida_ms"] for r in rows if r["gatillo_a_emitida_ms"] is not None]
    llm = [r["llm_ms"] for r in rows if r["llm_ms"] is not None and r["fuente"] == "llm"]
    fuentes: Dict[str, int] = {}
    for r in rows:
        fuentes[r["fuente"] or "?"] = fuentes.get(r["fuente"] or "?", 0) + 1

    return {
        "sesion": session,
        "resumen": {
            "condicion": session.get("condicion"),
            "duracion_s": session.get("duracion_s"),
            "silencios_voz": _describe([float(p["duracion_s"]) for p in silences]),
            "mensajes_chat": chat["mensajes_chat"],
            "autores_unicos_chat": chat["autores_unicos"],
            "sugerencias": len(rows),
            "sugerencias_por_fuente": fuentes,
            "latencia_gatillo_a_visible_ms": _describe(visible),
            "latencia_gatillo_a_emitida_ms": _describe(emitted),
            "latencia_llm_ms": _describe(llm),
            "transcripcion_ms_por_segmento": _describe([float(s["tiempo_transcripcion_ms"]) for s in segments]),
            "segundos_de_audio_transcritos": round(sum(float(s["duracion_audio_s"]) for s in segments), 1),
            "cpu_pct": _describe([float(r["cpu_pct"]) for r in resources if r["cpu_pct"] is not None]),
            "ram_mb": _describe([float(r["ram_mb"]) for r in resources if r["ram_mb"] is not None]),
        },
        "periodos_silencio": silences,
        # Derivado local para el informe de cierre (no cambia lo registrado)
        "momentos_sin_conversacion": build_silence_map(session, silences, segments, suggestions),
        "sugerencias": rows,
        "transcripcion": segments,
        "recursos": resources,
    }


def suggestions_csv_text(rows: List[Dict[str, Any]]) -> str:
    buffer = io.StringIO()
    columns = list(rows[0].keys()) if rows else SUGGESTION_COLUMNS
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def review_csv_text(rows: List[Dict[str, Any]]) -> str:
    """CSV de revisión posterior: hora y texto, con columnas vacías para que el creador las marque."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(REVIEW_COLUMNS)
    for row in rows:
        hora = row.get("t_visible") or row.get("t_emitida") or row.get("t_gatillo") or ""
        writer.writerow([row["id"], hora, row["texto"], "", "", ""])
    return buffer.getvalue()


def exports_dir() -> Path:
    return Path(resolve_project_path(get_settings().exports_dir))


async def export_session(session_id: str, db_path: Optional[str] = None,
                         base_dir: Optional[Path] = None) -> Dict[str, str]:
    """Escribe JSON + CSV (y el CSV de revisión si es condición B). Devuelve las rutas."""
    report = await build_session_report(session_id, db_path)
    folder = (base_dir or exports_dir()) / session_id
    folder.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, str] = {}
    json_path = folder / f"{session_id}.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    paths["json"] = str(json_path)
    csv_path = folder / f"{session_id}_sugerencias.csv"
    # utf-8-sig: Excel en Windows abre bien las tildes
    csv_path.write_text(suggestions_csv_text(report["sugerencias"]), encoding="utf-8-sig")
    paths["csv_sugerencias"] = str(csv_path)
    if (report["sesion"].get("condicion") or "") == "B":
        review_path = folder / f"{session_id}_revision.csv"
        review_path.write_text(review_csv_text(report["sugerencias"]), encoding="utf-8-sig")
        paths["csv_revision"] = str(review_path)
    return paths
