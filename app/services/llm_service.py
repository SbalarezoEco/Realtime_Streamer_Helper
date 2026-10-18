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
            err_msg = str(exc)
            logger.error(f"Error al llamar a Gemini Flash: {err_msg}")
            is_429 = "429" in err_msg or "ResourceExhausted" in err_msg or "quota" in err_msg.lower()

            from app.core.seed_bank import get_random_seed_suggestion
            fallback_text = get_random_seed_suggestion("gaming_general", is_solo=is_solo)

            return {
                "texto": fallback_text,
                "tipo": suggestion_type,
                "tokens_usados": 0,
                "espectadores": viewers,
                "error": err_msg,
                "is_429": is_429
            }

    async def generate_suggestion_batch(
        self,
        category: str = "gaming_general",
        stream_title: str = "",
        language: str = "es"
    ) -> Dict[str, Any]:
        """Genera un lote completo de anclas narrativas y rompehielos (Batch Prompting).
        
        Permite obtener 10-14 sugerencias de alta calidad con exactamente 1 llamada (1 RPD).
        """
        if not self._client:
            logger.info("Sin API Key activa para lote Gemini. Devolviendo lote vacío para uso de banco semilla.")
            return {"anclas": [], "rompehielos": [], "error": "No API Key", "is_429": False}

        prompt = f"""Genera un conjunto de sugerencias de conversación para un streamer en vivo.
Contexto:
- Categoría / Tipo de contenido: {category}
- Título del stream o juego: {stream_title or 'Transmisión en vivo'}
- Idioma: {"Español" if language.startswith("es") else "English"}

Requisitos:
1. "anclas": 5 anclas narrativas breves (1-2 oraciones) para cuando el streamer está solo o con 0-1 espectadores (pensar en voz alta, estrategias, reflexiones personales, SIN preguntas al chat).
2. "rompehielos": 5 preguntas o trivias interactivas (1-2 oraciones) para cuando hay 2 o más espectadores y se desea reactivar el chat.

Responde ÚNICAMENTE con un objeto JSON válido con esta estructura exacta:
{{
  "anclas": ["...", "...", "...", "...", "..."],
  "rompehielos": ["...", "...", "...", "...", "..."]
}}
"""
        try:
            response = await asyncio.to_thread(
                self._client.models.generate_content,
                model="gemini-2.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.7,
                    max_output_tokens=600,
                    response_mime_type="application/json"
                )
            )
            raw_text = response.text.strip() if response and response.text else "{}"
            if raw_text.startswith("```"):
                lines = raw_text.splitlines()
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                raw_text = "\n".join(lines).strip()

            import json
            data = json.loads(raw_text)
            anclas = [str(x).strip() for x in data.get("anclas", []) if str(x).strip()]
            rompehielos = [str(x).strip() for x in data.get("rompehielos", []) if str(x).strip()]
            logger.info(f"Lote Gemini generado con éxito: {len(anclas)} anclas, {len(rompehielos)} rompehielos.")
            return {"anclas": anclas, "rompehielos": rompehielos, "is_429": False}
        except Exception as exc:
            err_msg = str(exc)
            logger.error(f"Error al generar lote con Gemini Flash: {err_msg}")
            is_429 = "429" in err_msg or "ResourceExhausted" in err_msg or "quota" in err_msg.lower()
            return {"anclas": [], "rompehielos": [], "error": err_msg, "is_429": is_429}

    async def compute_similarity(self, text1: str, text2: str) -> float:
        """Calcula la similitud semántica y léxica de manera 100% local y determinista.
        
        No realiza llamadas de red ni consume cuota de API, garantizando 0 RPD en validación.
        Combina correspondencia difusa de secuencias (Gestalt), solapamiento de tokens (Jaccard)
        y coeficientes de n-gramas de caracteres.
        """
        t1 = text1.strip().lower()
        t2 = text2.strip().lower()

        if not t1 or not t2:
            return 0.0

        if t1 == t2:
            return 1.0

        # 1. Correspondencia difusa de secuencias (SequenceMatcher)
        matcher = SequenceMatcher(None, t1, t2)
        ratio = matcher.ratio()

        # 2. Solapamiento de palabras clave (Jaccard token overlap)
        stopwords = {
            "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "a",
            "en", "para", "por", "con", "que", "qué", "y", "o", "u", "al", "se", "es",
            "si", "no", "te", "me", "tu", "su", "mi", "the", "a", "an", "in", "on", "to"
        }
        tokens1 = {w for w in t1.split() if len(w) > 2 and w not in stopwords}
        tokens2 = {w for w in t2.split() if len(w) > 2 and w not in stopwords}

        token_overlap = 0.0
        if tokens1 and tokens2:
            intersection = len(tokens1 & tokens2)
            token_overlap = intersection / min(len(tokens1), len(tokens2))

        # 3. Similitud por 3-gramas de caracteres (subpalabras / raíces)
        def get_trigrams(text: str) -> set:
            clean = "".join(c for c in text if c.isalnum())
            return {clean[i:i+3] for i in range(len(clean) - 2)} if len(clean) >= 3 else set()

        tri1 = get_trigrams(t1)
        tri2 = get_trigrams(t2)
        tri_overlap = 0.0
        if tri1 and tri2:
            tri_overlap = (2.0 * len(tri1 & tri2)) / (len(tri1) + len(tri2))

        # Ponderación combinada
        final_score = max(ratio, (token_overlap * 0.6) + (tri_overlap * 0.4))
        return round(float(min(1.0, max(0.0, final_score))), 3)
