"""Configuración común de pruebas: nunca usar claves reales de IA ni llamar a la red.

Las variables de entorno tienen prioridad sobre el archivo .env, así que dejarlas vacías
garantiza que ninguna prueba use las claves del equipo donde se ejecuta.
"""

import os

for _var in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY"):
    os.environ[_var] = ""

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()
