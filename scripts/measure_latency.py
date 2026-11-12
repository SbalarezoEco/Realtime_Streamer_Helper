"""Mide la latencia de N disparos simulados (por defecto 20) del gatillo en condición B.

Uso:
    python scripts/measure_latency.py                 # proveedor simulado (mock, sin red)
    GROQ_API_KEY=gsk_... python scripts/measure_latency.py --real   # Groq real (gasta cuota)

Cada disparo recorre el flujo real del gatillo: contexto (transcripción + chat), llamada al
proveedor, registro en SQLite y envío al widget. Con --real se usa Groq con el modelo por defecto
del catálogo; sin --real, un transporte HTTP falso responde al instante, así que solo se mide la
sobrecarga local (no la red ni el modelo). La base de datos es temporal.

Latencias informadas (ms): gatillo -> respuesta del LLM, y gatillo -> sugerencia emitida al widget.
La marca «visible en pantalla» depende del navegador de OBS y no se mide aquí.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

try:  # mismo criterio que run.py: certificados del sistema (antivirus que inspecciona HTTPS)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.llm_catalog import PROVIDERS  # noqa: E402
from app.core.state import AppStateManager  # noqa: E402
from app.db.crud import get_session_suggestions  # noqa: E402
from app.db.database import init_db  # noqa: E402
from app.services.llm_service import LLMService, ProviderSettings  # noqa: E402
from app.services.trigger_service import TriggerService  # noqa: E402
from app.services.validator_service import ValidatorService  # noqa: E402

TRANSCRIPT = (
    "bueno ya llegamos al puente y la verdad este jefe me tiene harto, la última vez me ganó "
    "tres veces seguidas, creo que voy a probar con el escudo grande y esquivar más hacia la izquierda"
)
CHAT = [("esp_1a2b3c", "usa el arco"), ("esp_4d5e6f", "ese jefe es durísimo")]


def mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        text = json.dumps({"sugerencia": "Cuenta qué cambiarías de tu estrategia contra este jefe."})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 420},
        })
    return httpx.MockTransport(handler)


def describe(values):
    return {
        "n": len(values),
        "mediana": round(statistics.median(values), 1),
        "min": round(min(values), 1),
        "max": round(max(values), 1),
        "media": round(statistics.fmean(values), 1),
    }


async def main(n: int, real: bool, pause: float) -> None:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if real and not key:
        raise SystemExit("Falta GROQ_API_KEY en el entorno para la medición real.")
    db = str(Path(tempfile.mkdtemp()) / "latencia.db")
    await init_db(db)
    llm = LLMService(
        providers=[ProviderSettings(id="groq", position=0, api_key=key or "gsk_mock_1234567890",
                                    model=PROVIDERS["groq"].modelo_por_defecto)],
        transport=None if real else mock_transport(),
    )
    llm.apply_generation_settings(single_provider=True, temperature=0.7, max_tokens=300)
    state = AppStateManager()
    await state.start_session("medicion_latencia", condition="B")
    state.stream_category, state.stream_title = "gaming_story", "Primera vez en un souls"
    now = time.time()
    state.add_transcript_segment(now - 20, now - 5, TRANSCRIPT)
    for autor, texto in CHAT:
        await state.add_chat_message(autor, texto)
    ws = MagicMock()
    ws.broadcast_to_widgets = AsyncMock()
    ws.broadcast_to_dashboards = AsyncMock()
    trigger = TriggerService(state, llm, MagicMock(spec=ValidatorService), ws_manager=ws, db_path=db)

    for i in range(n):
        await trigger.fire_trigger()
        if pause:
            await asyncio.sleep(pause)
    await llm.aclose()

    rows = await get_session_suggestions("medicion_latencia", db)
    llm_ms = [(r.t_respuesta_llm - r.t_gatillo) * 1000 for r in rows if r.fuente == "llm"]
    emit_ms = [(r.t_emitida - r.t_gatillo) * 1000 for r in rows if r.t_emitida]
    print(json.dumps({
        "modo": "Groq real" if real else "mock (sin red; solo sobrecarga local)",
        "modelo": PROVIDERS["groq"].modelo_por_defecto,
        "disparos": len(rows),
        "fuentes": {f: sum(1 for r in rows if r.fuente == f) for f in {r.fuente for r in rows}},
        "gatillo_a_respuesta_llm_ms": describe(llm_ms) if llm_ms else None,
        "gatillo_a_emitida_ms": describe(emit_ms),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("-n", type=int, default=20)
    parser.add_argument("--real", action="store_true", help="usar Groq real (requiere GROQ_API_KEY)")
    parser.add_argument("--pause", type=float, default=2.0, help="segundos entre disparos con --real")
    args = parser.parse_args()
    asyncio.run(main(args.n, args.real, args.pause if args.real else 0.0))
