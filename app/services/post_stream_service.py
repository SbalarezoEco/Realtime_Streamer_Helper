"""Informe post-stream. Usa la misma capa de proveedores que las sugerencias (`LLMService`),
con el mismo proveedor y modelo del piloto; si no hay IA, genera un informe local.

La «correspondencia estimada» es léxica y no mide si una sugerencia se usó; el uso real sale de
la revisión del creador (CSV de revisión).

Siempre (condiciones A y B, con o sin IA) incluye «Momentos sin conversación»: cuándo se quedó en
silencio el creador y de qué venía hablando (`silence_map`, local). Con IA disponible, en la misma
llamada pide además los temas tratados y las ideas para retomar a partir de un EXTRACTO ACOTADO
de la transcripción (`report_transcript_max_words`; se puede desactivar en la configuración).
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import get_settings
from app.core.llm_catalog import PROVIDERS
from app.core.logging_config import logger
from app.services.llm_service import LLMService
from app.services.silence_map import build_silence_map, silence_map_markdown, transcript_excerpt
from app.db.crud import (
    get_session,
    get_session_metrics,
    get_session_suggestions,
    get_chat_message_count,
    get_silence_periods,
    get_transcript_segments,
    get_user_config,
    get_validation_by_suggestion_id
)

TOPICS_NO_AI = "Temas no disponibles sin proveedor de IA."
TOPICS_DISABLED = "Temas no disponibles: el envío de la transcripción para el informe está desactivado."
TOPICS_NO_TRANSCRIPT = "Temas no disponibles: no hay transcripción en esta sesión."
TOPICS_EMPTY = "El proveedor no devolvió temas."
TOPICS_AI_FAILED = "Temas no disponibles: el proveedor de IA no respondió."


def _clean_list(value: Any, limit: int) -> List[str]:
    """Lista de textos cortos a partir de lo que devuelva el modelo (strings o dicts)."""
    if not isinstance(value, list):
        return []
    items = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("tema") or item.get("idea") or item.get("texto") or ""
        text = " ".join(str(item or "").split())
        if text:
            items.append(text[:300])
    return items[:limit]


def topics_markdown(topics: List[str], ideas: List[str], status: Optional[str], words_sent: int) -> str:
    lines = ["## Temas tratados", ""]
    if status:
        lines.append(status)
    else:
        lines += [f"- {t}" for t in topics]
        lines += ["", "## Ideas para retomar en la próxima transmisión", ""]
        lines += [f"- {i}" for i in ideas] if ideas else ["(el proveedor no devolvió ideas)"]
    lines += ["", f"_Palabras de transcripción enviadas al proveedor para este informe: {words_sent}._"]
    return "\n".join(lines) + "\n"


class PostStreamService:
    """Genera un análisis exhaustivo y estructurado de la sesión al finalizar la transmisión."""

    def __init__(self, llm_service: LLMService, exports_base: Optional[Path] = None):
        self.llm_service = llm_service
        self.exports_base = exports_base

    @staticmethod
    async def _transcript_allowed(db_path: str | None) -> bool:
        try:
            return bool((await get_user_config(db_path)).informe_enviar_transcripcion)
        except Exception:
            return True

    def _save(self, session_id: str, report: Dict[str, Any]) -> Dict[str, str]:
        """Guarda el informe en exports/<sesion>/ (JSON con todo y el Markdown del panel)."""
        from app.services.study_export import exports_dir
        folder = (self.exports_base or exports_dir()) / session_id
        folder.mkdir(parents=True, exist_ok=True)
        json_path = folder / f"{session_id}_informe.json"
        md_path = folder / f"{session_id}_informe.md"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        md_path.write_text(report.get("markdown_completo", ""), encoding="utf-8")
        return {"json": str(json_path), "markdown": str(md_path)}

    async def generate_analysis(self, session_id: str, db_path: str | None = None,
                                save: bool = False) -> Dict[str, Any]:
        """Informe de cierre de la sesión. Con `save=True` lo guarda también en exports/<sesion>/."""
        report = await self._build(session_id, db_path)
        if save:
            try:
                report["archivos"] = self._save(session_id, report)
            except Exception as exc:
                logger.error(f"No se pudo guardar el informe de {session_id}: {exc}")
        return report

    async def _build(self, session_id: str, db_path: str | None = None) -> Dict[str, Any]:
        """Extrae la información de la sesión en SQLite y pide el análisis a la cola de IA."""
        # 1. Extraer datos agregados de SQLite
        metrics = await get_session_metrics(session_id, db_path)
        suggestions = await get_session_suggestions(session_id, db_path)
        total_chat_messages = await get_chat_message_count(session_id, db_path)
        session = await get_session(session_id, db_path)
        silences = await get_silence_periods(session_id, db_path)
        segments = await get_transcript_segments(session_id, db_path)

        # Momentos sin conversación (local, sin IA; condiciones A y B)
        silence_map = build_silence_map(session, silences, segments, suggestions)
        silence_md = silence_map_markdown(silence_map)

        # Extracto acotado de la transcripción para pedir los temas (si está permitido)
        transcript_allowed = await self._transcript_allowed(db_path)
        excerpt, excerpt_words = ("", 0)
        if transcript_allowed:
            excerpt, excerpt_words = transcript_excerpt(segments, get_settings().report_transcript_max_words)
        local_topics_status = TOPICS_NO_AI
        topics_block = {
            "temas_tratados": [],
            "ideas_para_retomar": [],
            "temas_estado": local_topics_status,
            "palabras_transcripcion_enviadas": 0,
        }

        # Si no hubo actividad en la sesión
        if (metrics["total_sugerencias"] == 0 and total_chat_messages == 0
                and not silences and not segments):
            return {
                "momentos_sin_conversacion": silence_map,
                **topics_block,
                "session_id": session_id,
                "resumen_ejecutivo": "Sesión breve sin actividad registrada de chat ni sugerencias.",
                "metricas_clave": {
                    "total_chat_mensajes": 0,
                    "total_sugerencias": 0,
                    "correspondencia_estimada_alta_pct": 0.0,
                    "promedio_correspondencia_estimada": 0.0,
                    "total_tokens": 0
                },
                "consejos_retencion": ["Si te quedas sin tema, retoma en voz alta lo último que estabas contando."],
                "areas_mejora": ["Monitorea que el micrófono y el chat de YouTube estén conectados antes de comenzar."],
                "markdown_completo": (
                    f"# Reporte Post-Stream: {session_id}\n\n"
                    "No se registraron mensajes de chat ni sugerencias durante esta sesión.\n\n"
                    + silence_md + "\n" + topics_markdown([], [], local_topics_status, 0)
                )
            }

        # 2. Compilar detalles de sugerencias y validaciones
        detalles_sugerencias = []
        for sug in suggestions:
            val = await get_validation_by_suggestion_id(sug.id, db_path)
            detalles_sugerencias.append({
                "texto": sug.texto_sugerencia,
                "correspondencia_estimada": val.estado if val else "Pendiente",
                "valor_correspondencia_estimada": val.score_similitud if val else 0.0,
                "lo_que_dijo_el_creador_despues": val.texto_transcrito if val else "",
                "fuente": sug.fuente or "local",
                "origen": PROVIDERS[sug.proveedor].nombre if sug.proveedor in PROVIDERS else (sug.fuente or "local")
            })

        # 3. Preparar el prompt analítico
        prompt_datos = {
            "session_id": session_id,
            "metricas": metrics,
            "total_chat_mensajes": total_chat_messages,
            "sugerencias_detalle": detalles_sugerencias
        }
        if excerpt:
            prompt_datos["extracto_transcripcion"] = excerpt

        system_instruction = (
            "Eres un analista que ayuda a microstreamers de YouTube Live a no quedarse sin qué decir. "
            "Se te proporciona el registro de una transmisión: volumen de chat, las sugerencias que el sistema "
            "mostró al creador para que siguiera hablando y una 'correspondencia estimada' LÉXICA entre cada "
            "sugerencia y lo que el creador dijo después (no prueba que la haya usado).\n"
            "Debes generar un análisis constructivo y prudente en formato JSON estricto con las siguientes claves:\n"
            "1. 'resumen_ejecutivo': Párrafo que resume la sesión sin exagerar.\n"
            "2. 'consejos_retencion': Lista de 3 consejos prácticos para sostener la conversación en los silencios.\n"
            "3. 'areas_mejora': Lista de 3 puntos técnicos o narrativos específicos a mejorar.\n"
            "4. 'markdown_completo': Informe integral formateado en Markdown listo para descargar o leer."
        )
        if excerpt:
            system_instruction += (
                "\n5. 'temas_tratados': Lista de 3 a 6 temas concretos de los que habló el creador, según "
                "'extracto_transcripcion' (transcripción automática con posibles errores, solo un extracto).\n"
                "6. 'ideas_para_retomar': Lista de 3 ideas breves, en segunda persona, para retomar en la "
                "próxima transmisión a partir de esos temas.\n"
                "No incluyas los temas ni las ideas dentro de 'markdown_completo': se añaden aparte."
            )

        prompt_text = (
            f"Analiza la siguiente sesión de streaming:\n"
            f"```json\n{json.dumps(prompt_datos, ensure_ascii=False, indent=2)}\n```\n"
            "Responde ÚNICAMENTE con el objeto JSON válido."
        )

        # 4. Llamada a la cola de IA (mismo orden y pausas que las sugerencias) o fallback local
        if self.llm_service.has_available_provider():
            # El extracto sale del equipo en cuanto se intenta la llamada (aunque luego falle)
            topics_block["palabras_transcripcion_enviadas"] = excerpt_words
            try:
                result = await self.llm_service.generate_report(system_instruction, prompt_text)
                if result.ok and result.data:
                    parsed_json = dict(result.data)
                    topics = _clean_list(parsed_json.pop("temas_tratados", None), 6)
                    ideas = _clean_list(parsed_json.pop("ideas_para_retomar", None), 3)
                    if excerpt:
                        status = None if topics else TOPICS_EMPTY
                    else:
                        status = TOPICS_DISABLED if not transcript_allowed else TOPICS_NO_TRANSCRIPT
                        topics, ideas = [], []
                    topics_block.update(temas_tratados=topics, ideas_para_retomar=ideas, temas_estado=status)
                    parsed_json["session_id"] = session_id
                    parsed_json["metricas_clave"] = {
                        "total_chat_mensajes": total_chat_messages,
                        **metrics
                    }
                    parsed_json["generado_por"] = {
                        "proveedor": result.provider,
                        "nombre": PROVIDERS[result.provider].nombre,
                        "modelo": result.model,
                    }
                    if not isinstance(parsed_json.get("markdown_completo"), str) or not parsed_json["markdown_completo"].strip():
                        parsed_json["markdown_completo"] = (
                            f"# 📊 Reporte Post-Stream: {session_id}\n\n"
                            f"{parsed_json.get('resumen_ejecutivo', '')}"
                        )
                    parsed_json["markdown_completo"] = (
                        parsed_json["markdown_completo"].rstrip() + "\n\n" + silence_md + "\n"
                        + topics_markdown(topics, ideas, status, excerpt_words)
                    )
                    parsed_json["momentos_sin_conversacion"] = silence_map
                    parsed_json.update(topics_block)
                    return parsed_json
                logger.warning(f"Informe post-stream sin IA ({result.error}). Se genera el informe local.")
            except Exception as exc:
                logger.error(f"Error al generar reporte post-stream con IA: {exc}")
            topics_block["temas_estado"] = TOPICS_AI_FAILED

        # Informe local (sin IA)
        tasa = metrics["correspondencia_estimada_alta_pct"]
        resumen = (
            f"Sesión completada con {total_chat_messages} mensajes de chat y {metrics['total_sugerencias']} "
            f"sugerencias mostradas. Correspondencia estimada alta en el {tasa}% (medida léxica; "
            f"el uso real se revisa en el CSV de revisión)."
        )
        markdown = (
            f"# 📊 Reporte Post-Stream: {session_id}\n\n"
            f"## 📈 Métricas Generales\n"
            f"- **Mensajes de Chat:** {total_chat_messages}\n"
            f"- **Sugerencias mostradas:** {metrics['total_sugerencias']}\n"
            f"- **Con correspondencia estimada alta:** {metrics['total_correspondencia_alta']}\n"
            f"- **Correspondencia estimada alta (léxica):** {tasa}%\n"
            f"- **Tokens Consumidos:** {metrics['total_tokens']}\n\n"
            f"## 💡 Resumen\n{resumen}\n\n"
            f"## 🎯 Recomendaciones\n"
            f"- Cuando te quedes en blanco, retoma lo último que estabas contando o una anécdota relacionada.\n"
            f"- Revisa el CSV de revisión para marcar qué sugerencias te sirvieron de verdad.\n\n"
            + silence_md + "\n"
            + topics_markdown([], [], topics_block["temas_estado"], topics_block["palabras_transcripcion_enviadas"])
        )

        return {
            "session_id": session_id,
            "generado_por": None,
            "momentos_sin_conversacion": silence_map,
            **topics_block,
            "resumen_ejecutivo": resumen,
            "metricas_clave": {
                "total_chat_mensajes": total_chat_messages,
                **metrics
            },
            "consejos_retencion": [
                "Aprovecha las pantallas de carga para contar qué planeas hacer a continuación.",
                "Ten a mano dos o tres temas relacionados con el juego o la categoría del directo.",
                "Mantén el monólogo fluido aunque el chat esté en silencio: hablas para quien llegue."
            ],
            "areas_mejora": [
                "Reducir los periodos de silencio prolongado a menos de 20 segundos.",
                "Comprobar en el panel que el detector de voz es Silero y no el respaldo RMS.",
                "Revisar en el CSV qué tipo de sugerencia resultó más útil."
            ],
            "markdown_completo": markdown
        }
