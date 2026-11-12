"""Catálogo fijo de proveedores de IA y sus modelos permitidos.

El usuario no escribe nombres: solo ordena estas opciones, las activa o desactiva y elige
uno de los modelos de la lista. El backend rechaza cualquier proveedor o modelo que no esté aquí.
"""

from dataclasses import dataclass
from typing import Dict, List, Tuple


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    nombre: str
    empresa: str
    modelos: Tuple[str, ...]
    modelo_por_defecto: str
    url_clave: str
    variable_entorno: str
    prefijo_clave: str


PROVIDERS: Dict[str, ProviderSpec] = {
    "gemini": ProviderSpec(
        id="gemini",
        nombre="Gemini",
        empresa="Google",
        modelos=("gemini-3.6-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"),
        modelo_por_defecto="gemini-3.6-flash",
        url_clave="https://aistudio.google.com/app/apikey",
        variable_entorno="GEMINI_API_KEY",
        prefijo_clave="AIza",
    ),
    "groq": ProviderSpec(
        id="groq",
        nombre="Groq",
        empresa="Groq",
        modelos=("openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile"),
        # Modelo del piloto: llama-3.3-70b-versatile ya no está en la cuenta (nov-2026); gpt-oss razona en «low»
        modelo_por_defecto="openai/gpt-oss-120b",
        url_clave="https://console.groq.com/keys",
        variable_entorno="GROQ_API_KEY",
        prefijo_clave="gsk_",
    ),
    "claude": ProviderSpec(
        id="claude",
        nombre="Claude",
        empresa="Anthropic",
        modelos=("claude-haiku-5-5", "claude-sonnet-5-5"),
        modelo_por_defecto="claude-haiku-5-5",
        url_clave="https://console.anthropic.com/settings/keys",
        variable_entorno="ANTHROPIC_API_KEY",
        prefijo_clave="sk-ant-",
    ),
    "openai": ProviderSpec(
        id="openai",
        nombre="ChatGPT",
        empresa="OpenAI",
        modelos=("gpt-5-mini", "gpt-5.4"),
        modelo_por_defecto="gpt-5-mini",
        url_clave="https://platform.openai.com/api-keys",
        variable_entorno="OPENAI_API_KEY",
        prefijo_clave="sk-",
    ),
}

# Orden inicial: Groq es el proveedor por defecto y el del piloto; los demás son opcionales.
DEFAULT_ORDER: List[str] = ["groq", "gemini", "claude", "openai"]


def is_valid_provider(provider_id: str) -> bool:
    return provider_id in PROVIDERS


def is_valid_model(provider_id: str, model: str) -> bool:
    spec = PROVIDERS.get(provider_id)
    return bool(spec and model in spec.modelos)


def normalize_order(order: List[str]) -> List[str]:
    """Devuelve un orden completo: conserva los conocidos sin duplicados y agrega al final los que falten."""
    seen: List[str] = []
    for provider_id in order:
        if provider_id in PROVIDERS and provider_id not in seen:
            seen.append(provider_id)
    for provider_id in DEFAULT_ORDER:
        if provider_id not in seen:
            seen.append(provider_id)
    return seen


def validate_full_order(order: List[str]) -> List[str]:
    """Valida que el orden recibido contenga exactamente los 4 proveedores, sin duplicados."""
    if len(order) != len(set(order)):
        raise ValueError("El orden tiene proveedores repetidos.")
    unknown = [p for p in order if p not in PROVIDERS]
    if unknown:
        raise ValueError(f"Proveedor desconocido: {', '.join(unknown)}.")
    missing = [p for p in PROVIDERS if p not in order]
    if missing:
        raise ValueError(f"Faltan proveedores en el orden: {', '.join(missing)}.")
    return list(order)
