"""Mapa de «momentos sin conversación» para el informe de cierre (local, sin IA).

A partir de lo que ya se registra (`Periodos_Silencio`, `Transcripcion_Segmentos` y las
sugerencias), indica en qué minuto de la transmisión empezó cada silencio de voz, cuánto duró,
si hubo sugerencia en ese periodo (condición B) y de qué venía hablando el creador justo antes.

También prepara el extracto acotado de la transcripción que puede enviarse al proveedor para
pedir los temas tratados (`transcript_excerpt`).
"""

from typing import Any, Dict, List, Optional, Sequence, Tuple

CONTEXT_SECONDS = 20.0      # transcripción previa a cada silencio («de qué venías hablando»)
CONTEXT_MAX_WORDS = 30
TOP_N = 10                  # si hay más, se muestran los más largos
EXCERPT_BUCKETS = 10        # tramos de la sesión entre los que se reparte el extracto


def mmss(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _words(text: str) -> List[str]:
    return [w for w in (text or "").split() if w]


def _context_before(start: float, segments: Sequence[Dict[str, Any]],
                    window_s: float = CONTEXT_SECONDS, max_words: int = CONTEXT_MAX_WORDS) -> str:
    """Últimas ~`window_s` s de transcripción antes de `start`, recortadas a `max_words` palabras."""
    texts = [
        str(s.get("texto") or "")
        for s in segments
        if float(s.get("t_fin") or 0) > start - window_s and float(s.get("t_inicio") or 0) < start + 0.5
    ]
    words = _words(" ".join(texts))
    if len(words) > max_words:
        return "… " + " ".join(words[-max_words:])
    return " ".join(words)


def _suggestions_in(period: Dict[str, Any], suggestions: Sequence[Any]) -> int:
    t0, t1 = float(period["t_inicio"]), float(period["t_fin"])
    count = 0
    for s in suggestions:
        t = getattr(s, "t_gatillo", None)
        if t is None and isinstance(s, dict):
            t = s.get("t_gatillo")
        if t is not None and t0 - 0.5 <= float(t) <= t1 + 1.0:
            count += 1
    return count


def build_silence_map(
    session: Optional[Dict[str, Any]],
    silences: Sequence[Dict[str, Any]],
    segments: Sequence[Dict[str, Any]],
    suggestions: Sequence[Any] = (),
    top_n: int = TOP_N,
) -> Dict[str, Any]:
    """Devuelve resumen + momentos (los `top_n` más largos, en orden cronológico)."""
    session = session or {}
    condition = (session.get("condicion") or "").upper()
    starts = [float(p["t_inicio"]) for p in silences] + [float(s["t_inicio"]) for s in segments]
    origin = session.get("inicio")
    origin = float(origin) if origin else (min(starts) if starts else 0.0)

    moments = []
    for p in silences:
        start = float(p["t_inicio"])
        n_sug = _suggestions_in(p, suggestions) if condition == "B" else None
        moments.append({
            "minuto": mmss(start - origin),
            "inicio_s": round(start - origin, 1),
            "duracion_s": round(float(p["duracion_s"]), 1),
            "hubo_sugerencia": (n_sug > 0) if n_sug is not None else None,
            "sugerencias": n_sug,
            "venias_hablando": _context_before(start, segments),
        })

    durations = [m["duracion_s"] for m in moments]
    longest = max(moments, key=lambda m: m["duracion_s"]) if moments else None
    shown = sorted(sorted(moments, key=lambda m: m["duracion_s"], reverse=True)[:top_n],
                   key=lambda m: m["inicio_s"])
    return {
        "condicion": condition or None,
        "resumen": {
            "silencios": len(moments),
            "duracion_total_s": round(sum(durations), 1),
            "duracion_media_s": round(sum(durations) / len(durations), 1) if durations else None,
            "mas_largo_s": longest["duracion_s"] if longest else None,
            "mas_largo_minuto": longest["minuto"] if longest else None,
        },
        "mostrados": len(shown),
        "momentos": shown,
    }


def silence_map_markdown(silence_map: Dict[str, Any]) -> str:
    r = silence_map["resumen"]
    lines = ["## Momentos sin conversación", ""]
    if not r["silencios"]:
        lines.append("No se registraron periodos de silencio de voz en esta sesión.")
        return "\n".join(lines) + "\n"
    lines += [
        f"- **Silencios de voz:** {r['silencios']}",
        f"- **Duración total:** {r['duracion_total_s']} s",
        f"- **Duración media:** {r['duracion_media_s']} s",
        f"- **El más largo:** {r['mas_largo_s']} s (minuto {r['mas_largo_minuto']})",
        "",
    ]
    if silence_map["mostrados"] < r["silencios"]:
        lines += [f"Se muestran los {silence_map['mostrados']} más largos de {r['silencios']}.", ""]
    is_b = silence_map.get("condicion") == "B"
    for m in silence_map["momentos"]:
        head = f"- **{m['minuto']}** · {m['duracion_s']} s"
        if is_b:
            head += " · con sugerencia" if m["hubo_sugerencia"] else " · sin sugerencia"
        lines.append(head)
        lines.append(f"  - De qué venías hablando: {m['venias_hablando'] or '(sin transcripción previa)'}")
    return "\n".join(lines) + "\n"


def transcript_excerpt(segments: Sequence[Dict[str, Any]], max_words: int,
                       buckets: int = EXCERPT_BUCKETS) -> Tuple[str, int]:
    """Extracto de la transcripción de hasta `max_words` palabras, repartido a lo largo de la sesión.

    Si la transcripción completa cabe, se envía entera. Si no, la sesión se divide en `buckets`
    tramos de igual duración y de cada uno se toman las primeras palabras de su cupo.
    Devuelve (texto, número de palabras).
    """
    if max_words <= 0 or not segments:
        return "", 0
    all_words = _words(" ".join(str(s.get("texto") or "") for s in segments))
    if len(all_words) <= max_words:
        return " ".join(all_words), len(all_words)

    t0 = min(float(s["t_inicio"]) for s in segments)
    t1 = max(float(s.get("t_fin") or s["t_inicio"]) for s in segments)
    span = max(t1 - t0, 1e-6)
    groups: List[List[str]] = [[] for _ in range(buckets)]
    for s in segments:
        index = min(int((float(s["t_inicio"]) - t0) / span * buckets), buckets - 1)
        groups[index].extend(_words(str(s.get("texto") or "")))
    non_empty = [g for g in groups if g]
    quota = max_words // len(non_empty)
    spare = max_words - quota * len(non_empty)
    parts: List[str] = []
    used = 0
    for g in non_empty:
        take = quota + (1 if spare > 0 else 0)
        spare -= 1 if spare > 0 else 0
        chunk = g[:take]
        used += len(chunk)
        parts.append(" ".join(chunk))
    return " … ".join(parts), used
