"""Async SQLite database engine and schema initializer using aiosqlite."""

import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator
import aiosqlite

from app.core.config import get_settings
from app.core.logging_config import logger
from app.db.models import ALL_TABLE_STATEMENTS


def get_db_path() -> str:
    """Retorna la ruta absoluta o relativa a la base de datos."""
    settings = get_settings()
    return settings.database_path


@asynccontextmanager
async def get_db_connection(db_path: str | None = None) -> AsyncGenerator[aiosqlite.Connection, None]:
    """Context manager asíncrono para obtener una conexión a la base de datos SQLite.
    
    Aplica modo WAL (Write-Ahead Logging) y claves foráneas para rendimiento concurrente.
    """
    path = db_path or get_db_path()
    
    # Asegurar que el directorio contenedor exista
    db_dir = os.path.dirname(path)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON;")
        await db.execute("PRAGMA journal_mode = WAL;")
        await db.execute("PRAGMA synchronous = NORMAL;")
        yield db


async def init_db(db_path: str | None = None) -> None:
    """Inicializa la base de datos SQLite, creando tablas, índices y registro por defecto."""
    path = db_path or get_db_path()
    logger.info(f"Inicializando base de datos SQLite en: {path}")

    async with get_db_connection(path) as db:
        # Ejecutar todas las sentencias DDL
        for statement in ALL_TABLE_STATEMENTS:
            await db.execute(statement)
        await db.commit()

        # Comprobar si ya existe una configuración de usuario
        async with db.execute("SELECT COUNT(*) AS total FROM Configuracion_Usuario") as cursor:
            row = await cursor.fetchone()
            count = row["total"] if row else 0

        # Crear configuración inicial por defecto si la tabla está vacía
        if count == 0:
            settings = get_settings()
            insert_sql = """
            INSERT INTO Configuracion_Usuario (
                api_key, tiempo_inactividad_chat, tiempo_inactividad_voz,
                modelo_llm, modo_audio, audio_device_id, umbral_ruido,
                cooldown_segundos, idioma, auto_finalizar_stream, sonido_notificacion
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """
            await db.execute(
                insert_sql,
                (
                    settings.gemini_api_key,
                    settings.default_chat_inactivity_seconds,
                    settings.default_voice_inactivity_seconds,
                    "gemini-2.5-flash",
                    settings.default_audio_mode,
                    "",
                    settings.default_noise_threshold,
                    settings.default_cooldown_seconds,
                    settings.default_language,
                    1 if settings.auto_stop_session else 0,
                    1
                )
            )
            await db.commit()
            logger.info("Registro de configuración inicial creado exitosamente.")

    logger.info("Base de datos SQLite inicializada y lista.")
