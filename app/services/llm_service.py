"""Google Gemini LLM service with audience-aware prompt engineering and semantic embeddings."""

import math
import asyncio
from typing import List, Dict, Any, Optional
from difflib import SequenceMatcher
from google import genai
from google.genai import types

from app.core.logging_config import logger
from app.core.config import get_settings


class LLMService:
    """Servicio para interacción con la API de Google Gemini (Flash y Embeddings)."""

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or get_settings().gemini_api_key
        self._client: Optional[genai.Client] = None
        self._init_client()

    def _init_client(self) -> None:
        """Inicializa el cliente de Google GenAI si la API Key está presente."""
        clean_key = (self.api_key or "").strip()
        if clean_key:
            try:
                self._client = genai.Client(api_key=clean_key)
                logger.info("Cliente de Google GenAI inicializado correctamente.")
            except Exception as exc:
                logger.warning(f"No se pudo inicializar cliente GenAI: {exc}")
                self._client = None
        else:
            self._client = None

    def update_api_key(self, new_key: str) -> None:
        """Actualiza la clave API dinámicamente desde el panel de configuración."""
        self.api_key = (new_key or "").strip()
        self._init_client()

    async def generate_suggestion(
        self,
        viewers: int,
        recent_chat: List[Dict[str, Any]],
        language: str = "es"
    ) -> Dict[str, Any]:
        """Genera una sugerencia contextual adaptada al tamaño de la audiencia en vivo."""
        is_solo = viewers <= 1
        suggestion_type = "ancla_narrativa" if is_solo else "rompehielos"

        # Construir contexto del chat reciente
        chat_context_lines = []
        for msg in recent_chat[-5:]:
            autor = msg.get("autor", "Espectador")
            texto = msg.get("texto", "")
            if texto:
                chat_context_lines.append(f"{autor}: {texto}")
        chat_context_str = "\n".join(chat_context_lines) if chat_context_lines else "(Sin mensajes recientes)"

        # Prompts conscientes de la audiencia
        if is_solo:
            system_instruction = (
                "Eres un copiloto y director de streaming para un creador de contenido en vivo. "
                "Actualmente el streamer está transmitiendo solo o casi sin espectadores (0 a 1 espectadores) y tanto el chat como el streamer llevan un momento en silencio.\n"
                "Tu objetivo es proponerle un 'ANCLA NARRATIVA': un tema para pensar en voz alta, una reflexión sobre su partida/estrategia actual, o una anécdota personal corta.\n"
                "REGLAS ESTRICTAS:\n"
                "1. NO le pidas que pregunte nada al chat, ya que no hay audiencia activa y eso genera incomodidad.\n"
                "2. Debe ser directo, natural y breve (máximo 1 o 2 oraciones impactantes).\n"
                "3. Idioma: " + ("Español" if language.startswith("es") else "English") + "."
            )
            prompt = (
                f"Contexto del stream:\n"
                f"- Espectadores concurrentes: {viewers}\n"
                f"- Últimos mensajes: {chat_context_str}\n\n"
                "Genera un ancla narrativa para que el streamer hable solo y rompa el silencio con soltura."
            )
        else:
            system_instruction = (
                "Eres un copiloto de streaming en vivo para un creador de contenido. "
                f"Actualmente hay {viewers} espectadores concurrentes pero el chat ha quedado en silencio.\n"
                "Tu objetivo es proponer un 'ROMPEHIELOS' o trivia interactiva para activar el chat de inmediato.\n"
                "REGLAS ESTRICTAS:\n"
                "1. Haz una pregunta atractiva, divertida o un dilema rápido para que los espectadores escriban en el chat.\n"
                "2. Máximo 1 o 2 oraciones claras y enérgicas.\n"
                "3. Idioma: " + ("Español" if language.startswith("es") else "English") + "."
            )
            prompt = (
                f"Contexto del stream:\n"
                f"- Espectadores concurrentes: {viewers}\n"
                f"- Últimos mensajes del chat:\n{chat_context_str}\n\n"
                "Genera un rompehielos dinámico para activar la participación de la audiencia."
            )

        # Si no hay cliente activo o clave configurada, usar plantillas preconfiguradas de contingencia
        if not self._client:
            logger.info("Sin API Key de Gemini configurada. Utilizando sugerencia predeterminada de contingencia.")
            if is_solo:
                fallback_text = (
                    "Comenta en voz alta cuál es tu objetivo en este momento del juego y qué estrategia vas a seguir."
                )
            else:
                fallback_text = (
                    "Oigan en el chat, ¿alguno de ustedes ya había jugado esta parte antes o es primera vez que la ven?"
                )
            return {
                "texto": fallback_text,
                "tipo": suggestion_type,
                "tokens_usados": 0,
                "espectadores": viewers
            }

        try:
            # Llamada oficial con google-genai SDK
            response = await asyncio.to_thread(
                self._client.models.generate_content,
                model="gemini-2.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.7,
                    max_output_tokens=120,
                )
            )

            result_text = response.text.strip() if response and response.text else ""
            result_text = result_text.strip('"\'')

            tokens_count = 0
            if hasattr(response, "usage_metadata") and response.usage_metadata:
                tokens_count = response.usage_metadata.total_token_count or 0

            return {
                "texto": result_text,
                "tipo": suggestion_type,
                "tokens_usados": tokens_count,
                "espectadores": viewers
            }

        except Exception as exc:
            logger.error(f"Error al llamar a Gemini Flash: {exc}")
            fallback_text = (
                "Cuéntale al stream qué opinas de este nivel o comparte qué juego planeas probar después."
                if is_solo else
                "Pregunta al chat qué decisión tomarían ellos en tu situación actual."
            )
            return {
                "texto": fallback_text,
                "tipo": suggestion_type,
                "tokens_usados": 0,
                "espectadores": viewers
            }

    async def compute_similarity(self, text1: str, text2: str) -> float:
        """Calcula la similitud semántica coseno entre dos textos.
        
        Utiliza Google Gemini Embeddings (text-embedding-004) si la clave está disponible,
        o SequenceMatcher local si no hay conexión o no hay API Key.
        """
        t1 = text1.strip()
        t2 = text2.strip()

        if not t1 or not t2:
            return 0.0

        if self._client:
            try:
                response = await asyncio.to_thread(
                    self._client.models.embed_content,
                    model="text-embedding-004",
                    contents=[t1, t2]
                )

                if response and hasattr(response, "embeddings") and len(response.embeddings) >= 2:
                    v1 = response.embeddings[0].values
                    v2 = response.embeddings[1].values

                    dot_product = sum(a * b for a, b in zip(v1, v2))
                    norm1 = math.sqrt(sum(a * a for a in v1))
                    norm2 = math.sqrt(sum(b * b for b in v2))

                    if norm1 > 0 and norm2 > 0:
                        score = dot_product / (norm1 * norm2)
                        return max(0.0, min(1.0, float(score)))

            except Exception as exc:
                logger.warning(f"Error en Gemini Embeddings ({exc}), utilizando comparador local de contingencia.")

        # Algoritmo de contingencia local basado en correspondencia de secuencias y solapamiento
        matcher = SequenceMatcher(None, t1.lower(), t2.lower())
        ratio = matcher.ratio()

        words1 = set(t1.lower().split())
        words2 = set(t2.lower().split())
        overlap = len(words1 & words2) / max(len(words1), 1)

        final_score = max(ratio, overlap)
        return round(float(final_score), 3)
