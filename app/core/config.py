"""Application configuration module using Pydantic Settings (Pydantic v2)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Carpeta raíz del proyecto (la que contiene run.py). Todas las rutas relativas del .env
# se resuelven desde aquí para que no dependan de la carpeta desde la que se arranca la app.
BASE_DIR = Path(__file__).resolve().parents[2]


def resolve_project_path(path: str) -> str:
    """Convierte una ruta relativa en absoluta respecto a la raíz del proyecto (Windows y Linux).

    Las rutas absolutas y la base de datos en memoria (':memory:') se devuelven tal cual.
    """
    if not path or path == ":memory:" or path.startswith("file:"):
        return path
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    return str(BASE_DIR / candidate)


class Settings(BaseSettings):
    """Configuración global de la aplicación con validaciones de usuario no técnico."""
    
    # Servidor
    host: str = Field(default="127.0.0.1", description="Dirección host del servidor local")
    port: int = Field(default=8000, ge=1024, le=65535, description="Puerto de escucha de la aplicación")
    debug: bool = Field(default=False, description="Modo debug")

    # Base de datos
    database_path: str = Field(default="streamer_helper.db", description="Ruta al archivo SQLite")

    # Claves de IA (opcionales: también se pueden guardar desde /config, que tiene prioridad).
    # Solo se usan para rellenar una clave vacía la primera vez que arranca la app.
    gemini_api_key: str = Field(default="", description="API Key de Google Gemini")
    anthropic_api_key: str = Field(default="", description="API Key de Anthropic (Claude)")
    groq_api_key: str = Field(default="", description="API Key de Groq")
    openai_api_key: str = Field(default="", description="API Key de OpenAI (ChatGPT)")

    # Parámetros por defecto para el Gatillo Dual (en segundos)
    default_chat_inactivity_seconds: int = Field(
        default=45, ge=5, le=3600,
        description="Tiempo mínimo de inactividad de chat antes de sugerir"
    )
    default_voice_inactivity_seconds: int = Field(
        default=15, ge=3, le=600,
        description="Tiempo mínimo de silencio del streamer antes de sugerir"
    )
    default_cooldown_seconds: int = Field(
        default=75, ge=10, le=1800,
        description="Tiempo de enfriamiento obligatorio entre sugerencias"
    )
    default_language: str = Field(
        default="es",
        description="Idioma predeterminado para las sugerencias e inferencia acústica"
    )

    # Modo de audio: "performance" (VAD ligero + Whisper en ventana 30s) o "transcription" (Whisper continuo)
    default_audio_mode: Literal["performance", "transcription"] = Field(
        default="performance",
        description="Estrategia de uso de CPU para la captura acústica"
    )
    default_noise_threshold: float = Field(
        default=0.015, ge=0.0001, le=1.0,
        description="Umbral RMS de energía para distinguir voz de silencio/ruido ambiente"
    )

    # YouTube / OBS
    default_youtube_url: str = Field(default="", description="URL o Video ID inicial de YouTube")
    auto_stop_session: bool = Field(default=False, description="Autofinalizar sesión al detener transmisión")

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @field_validator("gemini_api_key", "anthropic_api_key", "groq_api_key", "openai_api_key", mode="before")
    @classmethod
    def clean_api_key(cls, v):
        """Limpia espacios en blanco accidentales que usuarios no técnicos suelen copiar."""
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("default_language", mode="before")
    @classmethod
    def normalize_language(cls, v):
        """Normaliza códigos de idioma ingresados por el usuario."""
        if not v:
            return "es"
        cleaned = str(v).strip().lower()
        if cleaned in ("es", "español", "spanish"):
            return "es"
        if cleaned in ("en", "english", "inglés", "ingles"):
            return "en"
        return cleaned[:2]


@lru_cache()
def get_settings() -> Settings:
    """Retorna una instancia singleton cacheada de Settings."""
    return Settings()
