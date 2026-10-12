"""Pruebas unitarias para la configuración y validación de entradas de usuario."""

import pytest
from pydantic import ValidationError
from app.core.config import Settings


def test_default_settings_valid():
    """Verifica que la configuración por defecto sea coherente y válida."""
    settings = Settings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.default_language == "es"
    assert settings.default_audio_mode == "performance"
    assert settings.default_chat_inactivity_seconds == 45
    assert settings.default_voice_inactivity_seconds == 15
    assert settings.default_cooldown_seconds == 75


def test_user_copy_paste_spaces_in_api_key():
    """Valida que espacios accidentales copiados por usuarios no técnicos sean eliminados."""
    settings = Settings(gemini_api_key="  AIzaSyD-123456789_test_key   ")
    assert settings.gemini_api_key == "AIzaSyD-123456789_test_key"


def test_language_normalization_friendly():
    """Verifica que variaciones de idioma como 'Español' o 'English' se normalicen correctamente."""
    s1 = Settings(default_language="Español")
    assert s1.default_language == "es"

    s2 = Settings(default_language="ENGLISH")
    assert s2.default_language == "en"

    s3 = Settings(default_language="pt")
    assert s3.default_language == "pt"


def test_invalid_boundary_values_rejected():
    """Asegura que valores fuera de rango (ej. puerto inválido o tiempos negativos) arrojen error."""
    # Puerto reservado o fuera de rango
    with pytest.raises(ValidationError):
        Settings(port=80)  # Menor que 1024

    with pytest.raises(ValidationError):
        Settings(port=70000)  # Mayor que 65535

    # Tiempo de inactividad de chat absurdo
    with pytest.raises(ValidationError):
        Settings(default_chat_inactivity_seconds=1)  # Mínimo es 5s para evitar sobrecarga
