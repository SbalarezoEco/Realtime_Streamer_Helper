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

        # Migración suave para columnas nuevas en tablas preexistentes
        try:
            await db.execute("ALTER TABLE Configuracion_Usuario ADD COLUMN categoria_stream TEXT DEFAULT 'gaming_general';")
            await db.commit()
        except Exception:
            pass  # Columna ya existente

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

        # Inicializar el Banco Semilla Offline en la tabla de caché si está vacía
        async with db.execute("SELECT COUNT(*) AS total FROM Sugerencias_Cache_Local") as cursor:
            cache_row = await cursor.fetchone()
            cache_count = cache_row["total"] if cache_row else 0

        if cache_count == 0:
            try:
                from app.core.seed_bank import SEED_BANK
                seed_entries = []
                for category, types_dict in SEED_BANK.items():
                    for tipo, texts in types_dict.items():
                        for text in texts:
                            seed_entries.append((category, tipo, text, "semilla"))

                await db.executemany(
                    """
                    INSERT OR IGNORE INTO Sugerencias_Cache_Local 
                    (categoria, tipo_sugerencia, texto, fuente) 
                    VALUES (?, ?, ?, ?);
                    """,
                    seed_entries
                )
                await db.commit()
                logger.info(f"Banco Semilla Offline inicializado con {len(seed_entries)} sugerencias locales.")
            except Exception as seed_err:
                logger.warning(f"No se pudo sembrar el banco local: {seed_err}")

    logger.info("Base de datos SQLite inicializada y lista.")
