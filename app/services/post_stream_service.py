"""Informe post-stream. Usa la misma capa de proveedores que las sugerencias (`LLMService`),
con el mismo proveedor y modelo del piloto; si no hay IA, genera un informe local.

La «correspondencia estimada» es léxica y no mide si una sugerencia se usó; el uso real sale de
la revisión del creador (CSV de revisión).
"""

import json
from typing import Dict, Any

from app.core.llm_catalog import PROVIDERS
from app.core.logging_config import logger
from app.services.llm_service import LLMService
from app.db.crud import (
    get_session_metrics,
    get_session_suggestions,
    get_chat_message_count,
    get_validation_by_suggestion_id
)


class PostStreamService:
    """Genera un análisis exhaustivo y estructurado de la sesión al finalizar la transmisión."""

    def __init__(self, llm_service: LLMService):
        self.llm_service = llm_service

    async def generate_analysis(self, session_id: str, db_path: str | None = None) -> Dict[str, Any]:
        """Extrae la información histórica de la sesión en SQLite y pide el análisis a la cola de IA."""
        # 1. Extraer datos agregados de SQLite
        metrics = await get_session_metrics(session_id, db_path)
        suggestions = await get_session_suggestions(session_id, db_path)
        total_chat_messages = await get_chat_message_count(session_id, db_path)

        # Si no hubo actividad en la sesión
        if metrics["total_sugerencias"] == 0 and total_chat_messages == 0:
            return {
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
                    "No se registraron mensajes de chat ni sugerencias durante esta sesión."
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

        prompt_text = (
            f"Analiza la siguiente sesión de streaming:\n"
            f"```json\n{json.dumps(prompt_datos, ensure_ascii=False, indent=2)}\n```\n"
            "Responde ÚNICAMENTE con el objeto JSON válido."
        )

        # 4. Llamada a la cola de IA (mismo orden y pausas que las sugerencias) o fallback local
        if self.llm_service.has_available_provider():
            try:
                result = await self.llm_service.generate_report(system_instruction, prompt_text)
                if result.ok and result.data:
                    parsed_json = dict(result.data)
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
                    return parsed_json
                logger.warning(f"Informe post-stream sin IA ({result.error}). Se genera el informe local.")
            except Exception as exc:
                logger.error(f"Error al generar reporte post-stream con IA: {exc}")

        # Fallback analítico local garantizado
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
            f"- Revisa el CSV de revisión para marcar qué sugerencias te sirvieron de verdad.\n"
        )

        return {
            "session_id": session_id,
            "generado_por": None,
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
