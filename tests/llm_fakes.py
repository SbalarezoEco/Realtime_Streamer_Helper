"""Simulador HTTP de Gemini, Claude, Groq y ChatGPT para las pruebas (sin red)."""

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional, Union

import httpx

HOSTS = {
    "generativelanguage.googleapis.com": "gemini",
    "api.anthropic.com": "claude",
    "api.groq.com": "groq",
    "api.openai.com": "openai",
}

DEFAULT_BATCH = {
    "anclas": [
        "Pensando en voz alta: conviene guardar recursos antes del jefe.",
        "Me acuerdo de la primera vez que llegué a esta zona, fue un caos.",
    ],
    "rompehielos": [
        "¿Ustedes qué arma elegirían para este jefe y por qué?",
        "Trivia rápida: ¿en qué año salió la primera entrega de esta saga?",
    ],
}


def success_body(provider: str, text: str) -> Dict[str, Any]:
    if provider == "gemini":
        return {"candidates": [{"content": {"parts": [{"text": text}]}}], "usageMetadata": {"totalTokenCount": 50}}
    if provider == "claude":
        return {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 10, "output_tokens": 40},
                "stop_reason": "end_turn"}
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"total_tokens": 50}}


def ok(provider: str, batch: Optional[Dict[str, Any]] = None, text: Optional[str] = None) -> httpx.Response:
    payload = text if text is not None else json.dumps(batch or DEFAULT_BATCH, ensure_ascii=False)
    return httpx.Response(200, json=success_body(provider, payload))


def error(status: int, message: str, headers: Optional[Dict[str, str]] = None,
          code: str = "", details: Optional[List[Dict[str, Any]]] = None) -> httpx.Response:
    body: Dict[str, Any] = {"error": {"message": message}}
    if code:
        body["error"]["code"] = code
    if details:
        body["error"]["details"] = details
    return httpx.Response(status, json=body, headers=headers or {})


Behavior = Union[httpx.Response, Callable[[httpx.Request], Any], Exception]


class FakeProviders:
    """Transporte httpx que responde según el proveedor (host) de cada petición.

    `behaviors[proveedor]` puede ser una respuesta fija, una lista (una por llamada; se repite
    la última), una excepción a lanzar o una función async/sync que recibe la petición.
    """

    def __init__(self, behaviors: Optional[Dict[str, Any]] = None):
        self.behaviors: Dict[str, Any] = behaviors or {}
        self.calls: List[str] = []
        self.requests: List[httpx.Request] = []

    def calls_to(self, provider: str) -> int:
        return self.calls.count(provider)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        provider = HOSTS.get(request.url.host, "desconocido")
        self.calls.append(provider)
        self.requests.append(request)
        behavior = self.behaviors.get(provider)
        if isinstance(behavior, list):
            index = min(self.calls_to(provider) - 1, len(behavior) - 1)
            behavior = behavior[index]
        if behavior is None:
            return ok(provider)
        if isinstance(behavior, Exception):
            raise behavior
        if callable(behavior):
            result = behavior(request)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        return behavior

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)


def make_router(order: List[str], keys: Optional[Dict[str, str]] = None, fake: Optional[FakeProviders] = None,
                enabled: Optional[Dict[str, bool]] = None, clock=None):
    """LLMService con la cola indicada y claves de prueba."""
    from app.core.llm_catalog import PROVIDERS
    from app.services.llm_service import LLMService, ProviderSettings

    keys = keys if keys is not None else {pid: f"test-key-{pid}-1234567890" for pid in order}
    enabled = enabled or {}
    providers = [
        ProviderSettings(id=pid, position=index, enabled=enabled.get(pid, True),
                         api_key=keys.get(pid, ""), model=PROVIDERS[pid].modelo_por_defecto)
        for index, pid in enumerate(order)
    ]
    kwargs = {"providers": providers, "transport": (fake or FakeProviders()).transport()}
    if clock is not None:
        kwargs["clock"] = clock
    return LLMService(**kwargs)


class FakeClock:
    """Reloj controlable para probar pausas sin esperar."""

    def __init__(self, start: float = 1_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
