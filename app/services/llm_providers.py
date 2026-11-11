"""Capa de proveedores de IA con interfaz común (Groq por defecto; Gemini, OpenAI y Anthropic opcionales).

Todas las llamadas usan httpx asíncrono con tiempo máximo propio, así que nunca bloquean el
bucle de eventos ni el widget de OBS. Cada fallo se traduce a un `ProviderError` con:
- `kind`: qué pasó (tráfico, límite de uso, sin saldo, clave inválida, respuesta rota, red...).
- `retry_after`: segundos de espera que indicó el proveedor (None si no lo dijo).
- `window`: ventana de cuota mencionada por el proveedor ("minuto", "5h", "diaria", "semanal").
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

import httpx

# --------------------------------------------------------------------------- tipos de fallo
SATURADO = "saturado"                  # 5xx / 529 / capacidad: tráfico elevado
LIMITE = "limite"                      # 429: límite de uso o cuota
SIN_SALDO = "sin_saldo"                # sin créditos / facturación
CLAVE_INVALIDA = "clave_invalida"      # 401 / 403 / clave rechazada
MODELO = "modelo_no_disponible"        # 404 del modelo
RECHAZADA = "peticion_rechazada"       # 400 que no encaja en lo anterior
RESPUESTA_INVALIDA = "respuesta_invalida"  # respuesta vacía, cortada o sin JSON válido
RED = "sin_conexion"                   # timeout, DNS, conexión cortada

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_BASE = "https://api.anthropic.com/v1"
OPENAI_BASE = "https://api.openai.com/v1"
GROQ_BASE = "https://api.groq.com/openai/v1"
ANTHROPIC_VERSION = "2023-06-01"


class ProviderError(Exception):
    """Fallo de un proveedor, ya clasificado."""

    def __init__(
        self,
        kind: str,
        message: str,
        retry_after: Optional[float] = None,
        window: Optional[str] = None,
        status: Optional[int] = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after = retry_after
        self.window = window
        self.status = status


@dataclass
class ProviderReply:
    text: str
    tokens: int = 0


# --------------------------------------------------------------------------- utilidades
def sanitize(text: str, secret: str = "") -> str:
    """Quita la clave de cualquier texto que vaya a logs o al panel y lo recorta."""
    clean = str(text or "")
    if secret:
        clean = clean.replace(secret, "***")
    clean = re.sub(r"(AIza[0-9A-Za-z_\-]{10,}|sk-[0-9A-Za-z_\-]{10,}|gsk_[0-9A-Za-z]{10,})", "***", clean)
    clean = " ".join(clean.split())
    return clean[:300]


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def parse_duration(value: str) -> Optional[float]:
    """'2m59.56s' -> 179.56 ; '53s' -> 53 ; '120ms' -> 0.12 ; '7' -> 7. None si no se entiende."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        return max(float(text), 0.0)
    except ValueError:
        pass
    parts = _DURATION_PART.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text.replace(" ", ""):
        return None
    factors = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(number) * factors[unit] for number, unit in parts)


def parse_retry_after_header(value: str) -> Optional[float]:
    """Cabecera Retry-After: segundos o fecha HTTP."""
    if not value:
        return None
    seconds = parse_duration(value)
    if seconds is not None:
        return seconds
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)
    except (TypeError, ValueError):
        return None


def parse_rfc3339_reset(value: str) -> Optional[float]:
    """Cabeceras anthropic-ratelimit-*-reset (fecha RFC 3339) -> segundos hasta esa hora."""
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)
    except ValueError:
        return None


_RETRY_IN_TEXT = re.compile(
    r"(?:retry|try again|resets?|available again)\s+(?:in|after)\s+((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s)\s*)+)",
    re.IGNORECASE,
)


def retry_from_text(text: str) -> Optional[float]:
    """'Please try again in 7m12.5s' / 'retry in 22h28m46s' -> segundos."""
    match = _RETRY_IN_TEXT.search(text or "")
    if not match:
        return None
    return parse_duration(match.group(1).replace(" ", "").lower())


def detect_window(text: str) -> Optional[str]:
    """Ventana de cuota que menciona el proveedor (solo si la menciona explícitamente)."""
    lowered = (text or "").lower()
    if re.search(r"week|weekly|7[- ]day|semana", lowered):
        return "semanal"
    if re.search(r"\b5[- ]?h(?:our)?s?\b|five[- ]hour", lowered):
        return "5h"
    if re.search(r"per ?day|perday|daily|\brpd\b|\btpd\b|requests per day|tokens per day", lowered):
        return "diaria"
    if re.search(r"per ?minute|perminute|\brpm\b|\btpm\b|requests per minute|tokens per minute", lowered):
        return "minuto"
    return None


def extract_json_object(text: str) -> Dict[str, Any]:
    """Extrae el primer objeto JSON de la respuesta (tolera ```json ... ``` y texto alrededor)."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("la respuesta no contiene un objeto JSON")
        data = json.loads(raw[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("la respuesta JSON no es un objeto")
    return data


def _error_body(response: httpx.Response) -> Dict[str, Any]:
    try:
        data = response.json()
        return data if isinstance(data, dict) else {}
    except (ValueError, json.JSONDecodeError):
        return {}


def _classify_http_error(provider_id: str, response: httpx.Response, api_key: str) -> ProviderError:
    """Traduce una respuesta HTTP de error a un ProviderError."""
    status = response.status_code
    body = _error_body(response)
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    message = str(error.get("message") or body.get("message") or response.text or f"HTTP {status}")
    code = str(error.get("code") or error.get("type") or error.get("status") or "")
    details = error.get("details") if isinstance(error.get("details"), list) else []
    detail_text = json.dumps(details, ensure_ascii=False) if details else ""
    headers = response.headers
    combined = f"{message} {code} {detail_text}"
    clean = sanitize(f"HTTP {status}: {message}", api_key)

    # Espera indicada por el proveedor (cabeceras primero, luego cuerpo)
    retry_after = parse_retry_after_header(headers.get("retry-after", ""))
    if retry_after is None and provider_id in ("openai", "groq"):
        candidates = []
        if headers.get("x-ratelimit-remaining-requests") == "0":
            candidates.append(parse_duration(headers.get("x-ratelimit-reset-requests", "")))
        if headers.get("x-ratelimit-remaining-tokens") == "0":
            candidates.append(parse_duration(headers.get("x-ratelimit-reset-tokens", "")))
        candidates = [c for c in candidates if c is not None]
        if candidates:
            retry_after = max(candidates)
    if retry_after is None and provider_id == "claude":
        resets = [
            parse_rfc3339_reset(value)
            for name, value in headers.items()
            if name.lower().startswith("anthropic-ratelimit-") and name.lower().endswith("-reset")
        ]
        resets = [r for r in resets if r]
        if resets and status == 429:
            retry_after = min(resets)
    if retry_after is None:
        for item in details:
            if isinstance(item, dict) and "RetryInfo" in str(item.get("@type", "")):
                retry_after = parse_duration(str(item.get("retryDelay", "")))
    if retry_after is None:
        retry_after = retry_from_text(message)

    lowered = combined.lower()
    window = detect_window(combined)

    if status == 401 or "api_key_invalid" in lowered or "api key not valid" in lowered or "invalid_api_key" in lowered:
        return ProviderError(CLAVE_INVALIDA, clean, status=status)
    if status == 402 or "insufficient_quota" in lowered or "credit balance" in lowered or "billing_hard_limit" in lowered:
        return ProviderError(SIN_SALDO, clean, status=status)
    if status == 403:
        return ProviderError(CLAVE_INVALIDA, clean, status=status)
    if status == 404 or "model_not_found" in lowered:
        return ProviderError(MODELO, clean, status=status)
    if status == 429:
        return ProviderError(LIMITE, clean, retry_after=retry_after, window=window, status=status)
    if status in (498, 500, 502, 503, 504, 529) or "overloaded" in lowered:
        return ProviderError(SATURADO, clean, retry_after=retry_after, status=status)
    if status == 400 and ("json_validate_failed" in lowered or "failed to generate json" in lowered):
        return ProviderError(RESPUESTA_INVALIDA, clean, status=status)
    if status >= 500:
        return ProviderError(SATURADO, clean, retry_after=retry_after, status=status)
    return ProviderError(RECHAZADA, clean, status=status)


async def _post(client: httpx.AsyncClient, provider_id: str, url: str, headers: Dict[str, str],
                payload: Dict[str, Any], api_key: str, timeout: float) -> Dict[str, Any]:
    try:
        response = await client.post(url, headers=headers, json=payload, timeout=timeout)
    except httpx.TimeoutException:
        raise ProviderError(RED, f"sin respuesta en {int(timeout)} s")
    except httpx.HTTPError as exc:
        raise ProviderError(RED, sanitize(f"sin conexión: {exc.__class__.__name__}", api_key))
    if response.status_code >= 400:
        raise _classify_http_error(provider_id, response, api_key)
    try:
        data = response.json()
    except (ValueError, json.JSONDecodeError):
        raise ProviderError(RESPUESTA_INVALIDA, "el proveedor devolvió algo que no es JSON")
    if not isinstance(data, dict):
        raise ProviderError(RESPUESTA_INVALIDA, "respuesta con formato inesperado")
    return data


async def _get(client: httpx.AsyncClient, provider_id: str, url: str, headers: Dict[str, str],
               api_key: str, timeout: float) -> Dict[str, Any]:
    try:
        response = await client.get(url, headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        raise ProviderError(RED, f"sin respuesta en {int(timeout)} s")
    except httpx.HTTPError as exc:
        raise ProviderError(RED, sanitize(f"sin conexión: {exc.__class__.__name__}", api_key))
    if response.status_code >= 400:
        raise _classify_http_error(provider_id, response, api_key)
    try:
        data = response.json()
    except (ValueError, json.JSONDecodeError):
        data = {}
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------------- interfaz común
class LLMProvider:
    """Interfaz común de proveedores. Cada uno traduce `generate` y `check` a su API REST.

    Todos reciben el mismo cliente httpx (inyectable en pruebas) y lanzan `ProviderError`
    clasificado, así el enrutador aplica las mismas pausas (circuit breaker por proveedor).
    """

    id: str = ""

    async def generate(
        self, client: httpx.AsyncClient, api_key: str, model: str, system: str, prompt: str, *,
        json_mode: bool = True, max_tokens: int = 300, temperature: float = 0.7, timeout: float = 20.0,
    ) -> ProviderReply:
        raise NotImplementedError

    async def check(self, client: httpx.AsyncClient, api_key: str, model: str, timeout: float = 10.0) -> None:
        raise NotImplementedError


class OpenAICompatibleProvider(LLMProvider):
    """Chat Completions (OpenAI y Groq, cuya API es compatible con OpenAI)."""

    def __init__(self, provider_id: str, base_url: str):
        self.id = provider_id
        self.base_url = base_url

    def _payload(self, model: str, system: str, prompt: str, json_mode: bool,
                 max_tokens: int, temperature: float) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "max_completion_tokens": int(max_tokens),
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.id == "groq":
            payload["temperature"] = float(temperature)
            if model.startswith("openai/gpt-oss"):
                # Modelos con razonamiento: el razonamiento cuenta en max_completion_tokens
                payload["reasoning_effort"] = "low"
                payload["max_completion_tokens"] = int(max_tokens) + 512
        elif self.id == "openai":
            # Los modelos GPT-5 razonan antes de responder y solo aceptan la temperatura por defecto
            payload["max_completion_tokens"] = max(int(max_tokens), 2048)
        return payload

    async def generate(self, client, api_key, model, system, prompt, *, json_mode=True, max_tokens=300,
                       temperature=0.7, timeout=20.0) -> ProviderReply:
        data = await _post(
            client, self.id, f"{self.base_url}/chat/completions",
            {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            self._payload(model, system, prompt, json_mode, max_tokens, temperature), api_key, timeout,
        )
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(RESPUESTA_INVALIDA, "respuesta sin 'choices'")
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        tokens = int((data.get("usage") or {}).get("total_tokens") or 0)
        return _reply(text, tokens)

    async def check(self, client, api_key, model, timeout=10.0) -> None:
        data = await _get(client, self.id, f"{self.base_url}/models",
                          {"Authorization": f"Bearer {api_key}"}, api_key, timeout)
        available: List[str] = [str(m.get("id")) for m in data.get("data") or [] if isinstance(m, dict)]
        if available and model not in available:
            raise ProviderError(MODELO, f"la clave funciona, pero el modelo {model} no está disponible en tu cuenta")


class GeminiProvider(LLMProvider):
    id = "gemini"

    async def generate(self, client, api_key, model, system, prompt, *, json_mode=True, max_tokens=300,
                       temperature=0.7, timeout=20.0) -> ProviderReply:
        # Los modelos Gemini con «thinking» gastan tokens antes del texto: margen mínimo de 1024
        generation_config: Dict[str, Any] = {
            "temperature": float(temperature), "maxOutputTokens": max(int(max_tokens), 1024),
        }
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
        data = await _post(
            client, self.id, f"{GEMINI_BASE}/models/{model}:generateContent",
            {"x-goog-api-key": api_key, "Content-Type": "application/json"},
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": generation_config,
            },
            api_key, timeout,
        )
        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "sin candidatos")
            raise ProviderError(RESPUESTA_INVALIDA, f"Gemini no devolvió texto ({reason})")
        parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        tokens = int((data.get("usageMetadata") or {}).get("totalTokenCount") or 0)
        return _reply(text, tokens)

    async def check(self, client, api_key, model, timeout=10.0) -> None:
        await _get(client, self.id, f"{GEMINI_BASE}/models/{model}", {"x-goog-api-key": api_key}, api_key, timeout)


class AnthropicProvider(LLMProvider):
    id = "claude"

    async def generate(self, client, api_key, model, system, prompt, *, json_mode=True, max_tokens=300,
                       temperature=0.7, timeout=20.0) -> ProviderReply:
        data = await _post(
            client, self.id, f"{ANTHROPIC_BASE}/messages",
            {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"},
            {
                "model": model,
                "max_tokens": int(max_tokens),
                "temperature": min(float(temperature), 1.0),
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
            api_key, timeout,
        )
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        usage = data.get("usage") or {}
        tokens = int((usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0))
        return _reply(text, tokens)

    async def check(self, client, api_key, model, timeout=10.0) -> None:
        await _get(client, self.id, f"{ANTHROPIC_BASE}/models/{model}",
                   {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION}, api_key, timeout)


def _reply(text: str, tokens: int) -> ProviderReply:
    text = (text or "").strip()
    if not text:
        raise ProviderError(RESPUESTA_INVALIDA, "respuesta vacía")
    return ProviderReply(text=text, tokens=tokens)


PROVIDER_REGISTRY: Dict[str, LLMProvider] = {
    "groq": OpenAICompatibleProvider("groq", GROQ_BASE),
    "openai": OpenAICompatibleProvider("openai", OPENAI_BASE),
    "gemini": GeminiProvider(),
    "claude": AnthropicProvider(),
}


def get_provider(provider_id: str) -> LLMProvider:
    provider = PROVIDER_REGISTRY.get(provider_id)
    if provider is None:
        raise ProviderError(RECHAZADA, f"proveedor desconocido: {provider_id}")
    return provider


# --------------------------------------------------------------------------- funciones de módulo
async def generate(
    client: httpx.AsyncClient,
    provider_id: str,
    api_key: str,
    model: str,
    system: str,
    prompt: str,
    *,
    json_mode: bool = True,
    max_tokens: int = 300,
    temperature: float = 0.7,
    timeout: float = 20.0,
) -> ProviderReply:
    """Una sola petición de texto al proveedor. Lanza ProviderError si falla."""
    return await get_provider(provider_id).generate(
        client, api_key, model, system, prompt,
        json_mode=json_mode, max_tokens=max_tokens, temperature=temperature, timeout=timeout,
    )


async def check_key(
    client: httpx.AsyncClient,
    provider_id: str,
    api_key: str,
    model: str,
    timeout: float = 10.0,
) -> None:
    """Comprueba clave y modelo consultando la ficha del modelo (no genera texto: no gasta cuota)."""
    await get_provider(provider_id).check(client, api_key, model, timeout=timeout)
