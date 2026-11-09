"""Post-stream session analysis service generating executive insights with the AI provider queue."""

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
                    "tasa_aceptacion_pct": 0.0,
                    "promedio_similitud": 0.0,
                    "total_tokens": 0
                },
                "consejos_retencion": ["Inicia la transmisión hablando en voz alta de tus planes para romper el hielo."],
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
                "tipo": sug.tipo_sugerencia,
                "espectadores": sug.espectadores,
                "estado": val.estado if val else "Pendiente",
                "score_similitud": val.score_similitud if val else 0.0,
                "lo_que_dijo_el_streamer": val.texto_transcrito if val else "",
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
            "Eres un analista senior de producción y retención para streamers de YouTube Live y Twitch. "
            "Se te proporciona el registro completo de una transmisión en vivo, incluyendo el volumen de chat, "
            "las sugerencias de interacción propuestas por la IA y si el streamer las aceptó o ignoró.\n"
            "Debes generar un análisis constructivo, profesional y motivador en formato JSON estricto con las siguientes claves:\n"
            "1. 'resumen_ejecutivo': Párrafo que resume el tono y la interacción de la sesión.\n"
            "2. 'consejos_retencion': Lista de 3 consejos prácticos basados en la respuesta de la audiencia y silencios.\n"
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
        tasa = metrics["tasa_aceptacion_pct"]
        resumen = (
            f"Sesión completada con {total_chat_messages} mensajes de chat y {metrics['total_sugerencias']} "
            f"sugerencias emitidas. El streamer tuvo una tasa de aceptación del {tasa}%."
        )
        markdown = (
            f"# 📊 Reporte Post-Stream: {session_id}\n\n"
            f"## 📈 Métricas Generales\n"
            f"- **Mensajes de Chat:** {total_chat_messages}\n"
            f"- **Sugerencias Generadas:** {metrics['total_sugerencias']}\n"
            f"- **Sugerencias Aceptadas:** {metrics['total_aceptadas']}\n"
            f"- **Tasa de Aceptación:** {tasa}%\n"
            f"- **Tokens Consumidos:** {metrics['total_tokens']}\n\n"
            f"## 💡 Resumen\n{resumen}\n\n"
            f"## 🎯 Recomendaciones\n"
            f"- Continúa dinamizando la conversación cuando el chat entre en pausas prolongadas.\n"
            f"- Fomenta momentos de opinión directa donde los espectadores puedan comentar sus preferencias.\n"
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
                "Aprovecha los momentos de carga o pausas de juego para lanzar preguntas abiertas.",
                "Haz pausas intencionales tras hacer una pregunta para dar tiempo al delay del chat.",
                "Mantén el monólogo fluido incluso cuando sientas que nadie responde de inmediato."
            ],
            "areas_mejora": [
                "Reducir los periodos de silencio prolongado a menos de 20 segundos.",
                "Revisar el umbral del micrófono para asegurar que el VAD no registre ruido como voz.",
                "Integrar más trivias o dilemas durante los picos de espectadores."
            ],
            "markdown_completo": markdown
        }
