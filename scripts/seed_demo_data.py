"""Script para sembrar datos de prueba realistas en SQLite (streamer_helper.db).

Permite demostrar el funcionamiento del producto en grabaciones de video,
mostrando el panel de control, el medidor de combustible, el historial de chat,
las sugerencias generadas y el análisis post-stream con métricas completas.
"""

import sys
import os
import asyncio
from pathlib import Path

# Añadir el directorio raíz al path para importar módulos de app
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

# Configurar stdout para soportar UTF-8 en terminales de Windows
if sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from app.db.database import init_db
from app.db.crud import (
    update_user_config,
    save_chat_message,
    save_suggestion,
    save_validation,
    get_user_config,
    get_session_metrics,
)

DEMO_SESSION_ID = "stream_demo_gaming_live"
DEMO_DB_PATH = "streamer_helper.db"

DEMO_CHAT_MESSAGES = [
    ("GamerPro_99", "¡Buenas tardes a todos! ¿Qué juego tenemos hoy en el canal?"),
    ("Valkyria_88", "¡Ese jefe de ayer estuvo durísimo jajaja! Casi rompes el teclado"),
    ("PixelCat", "Llegué justo a tiempo. ¿En qué nivel vamos?"),
    ("NekoChan_", "¡Hola streamer y gente del chat! Saludos desde México 💖"),
    ("SpeedyGonzales", "Asegúrate de llevar pociones de curación antes de entrar a esa cueva"),
    ("Dev_Lucas", "Se ve súper nítida la transmisión hoy, buen bitrate 👍"),
    ("ShadowGamer", "¡Vamos por la victoria en esta partida! 🔥"),
    ("Elena_Stream", "¿Cuál de las armas nuevas vas a probar primero?"),
    ("Carlos_R", "La espada de fuego hace un daño crítico brutal con el combo ligero"),
    ("RetroBoy", "Pregunta rápida, ¿mañana habrá stream a la misma hora?"),
    ("Alex_Gaming", "¡Buena jugada esa última esquivada!"),
    ("Valkyria_88", "Siii, estuvo muy cerca jaja"),
    ("PixelCat", "Apuesto 500 puntos a que pasamos la mazmorra sin morir"),
    ("GamerPro_99", "Ojo con la trampa del piso a la derecha ⚠️"),
]

DEMO_SUGGESTIONS = [
    {
        "texto": "¿En el chat alguno ya probó la espada de fuego o recomiendan seguir con el arco largo?",
        "tipo": "rompehielos",
        "espectadores": 18,
        "tokens": 28,
        "transcrito": "Oigan chicos en el chat, cuéntenme si alguno ya probó la espada de fuego o seguimos con el arco",
        "score": 0.88,
        "estado": "Aceptada"
    },
    {
        "texto": "Pensando en voz alta: deberíamos mejorar la resistencia antes de cruzar el puente colgante.",
        "tipo": "ancla_narrativa",
        "espectadores": 1,
        "tokens": 24,
        "transcrito": "Voy a subirle un par de puntos a la resistencia para no caerme en el puente colgante",
        "score": 0.81,
        "estado": "Aceptada"
    },
    {
        "texto": "Trivia para el chat: ¿alguien recuerda el nombre del primer NPC que rescatamos?",
        "tipo": "trivia",
        "espectadores": 22,
        "tokens": 31,
        "transcrito": "Uff, qué susto con ese enemigo que salió de la nada...",
        "score": 0.15,
        "estado": "Ignorada"
    },
    {
        "texto": "¿Cuál ha sido su momento favorito de la partida de hoy? Cuéntenme en los comentarios.",
        "tipo": "rompehielos",
        "espectadores": 25,
        "tokens": 29,
        "transcrito": "A ver gente, ¿cuál ha sido el momento que más les ha gustado del directo de hoy?",
        "score": 0.92,
        "estado": "Aceptada"
    }
]


async def seed_data():
    print("=" * 65)
    print("🌱 Sembrando datos de demostración para Realtime Streamer Helper")
    print(f"📁 Base de datos: {DEMO_DB_PATH}")
    print("=" * 65)

    # 1. Inicializar la base de datos y esquemas de tablas
    await init_db(DEMO_DB_PATH)
    print("✓ Tablas de base de datos verificadas / inicializadas.")

    # 2. Configurar usuario con parámetros óptimos de demostración
    config_updates = {
        "api_key": "AIzaSy_DEMO_VERIFIED_KEY_PRECONFIGURED",
        "tiempo_inactividad_chat": 30,
        "tiempo_inactividad_voz": 10,
        "cooldown_segundos": 45,
        "umbral_ruido": 0.018,
        "idioma": "es",
        "sonido_notificacion": True,
        "audio_device_id": ""
    }
    await update_user_config(config_updates, db_path=DEMO_DB_PATH)
    print("✓ Configuración de demostración establecida (Gatillo: 30s/10s, Cooldown: 45s, Clave lista).")

    # 3. Insertar mensajes de chat
    for autor, texto in DEMO_CHAT_MESSAGES:
        await save_chat_message(DEMO_SESSION_ID, autor, texto, db_path=DEMO_DB_PATH)
    print(f"✓ {len(DEMO_CHAT_MESSAGES)} mensajes de chat realistas insertados.")

    # 4. Insertar sugerencias y validaciones
    for sug in DEMO_SUGGESTIONS:
        sug_id = await save_suggestion(
            sesion_id=DEMO_SESSION_ID,
            texto_sugerencia=sug["texto"],
            espectadores=sug["espectadores"],
            tokens_usados=sug["tokens"],
            tipo_sugerencia=sug["tipo"],
            db_path=DEMO_DB_PATH
        )
        await save_validation(
            sugerencia_id=sug_id,
            texto_transcrito=sug["transcrito"],
            score_similitud=sug["score"],
            estado=sug["estado"],
            db_path=DEMO_DB_PATH
        )
    print(f"✓ {len(DEMO_SUGGESTIONS)} sugerencias con validaciones acústicas insertadas.")

    # 5. Resumen de métricas
    metrics = await get_session_metrics(DEMO_SESSION_ID, db_path=DEMO_DB_PATH)
    cfg = await get_user_config(DEMO_DB_PATH)

    print("\n" + "=" * 65)
    print("📊 RESUMEN DE DATOS DISPONIBLES PARA TU VIDEO:")
    print(f"  • ID de Sesión:            {DEMO_SESSION_ID}")
    print(f"  • Mensajes de Chat:        {len(DEMO_CHAT_MESSAGES)}")
    print(f"  • Sugerencias Totales:     {metrics['total_sugerencias']}")
    print(f"  • Sugerencias Aceptadas:   {metrics['total_aceptadas']} ({metrics['tasa_aceptacion_pct']}%)")
    print(f"  • Sugerencias Ignoradas:   {metrics['total_ignoradas']}")
    print(f"  • Score Promedio:          {metrics['promedio_similitud']}")
    print(f"  • Clave Configurada:       {'Sí' if cfg.api_key else 'No'}")
    print("=" * 65)
    print("\n🚀 ¡Todo listo! Al iniciar la app con 'python run.py':")
    print("  1. Abre http://localhost:8000/config para ver el Dashboard con los datos cargados.")
    print("  2. En el panel, presiona '📊 Analizar Sesión Post-Stream' para mostrar el informe generado.")
    print("  3. Abre http://localhost:8000/widget en OBS Studio para ver el Browser Source transparente.")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    asyncio.run(seed_data())
