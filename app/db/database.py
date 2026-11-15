"""Async SQLite database engine and schema initializer using aiosqlite."""

import os
import secrets
from contextlib import asynccontextmanager
from typing import AsyncGenerator
import aiosqlite

from app.core.config import get_settings, resolve_project_path
from app.core.llm_catalog import PROVIDERS, DEFAULT_ORDER
from app.core.logging_config import logger
from app.db.models import ALL_TABLE_STATEMENTS, SUGERENCIAS_STUDY_COLUMNS


def get_db_path() -> str:
    """Retorna la ruta absoluta a la base de datos (las relativas parten de la raíz del proyecto)."""
    settings = get_settings()
    return resolve_project_path(settings.database_path)


@asynccontextmanager
async def get_db_connection(db_path: str | None = None) -> AsyncGenerator[aiosqlite.Connection, None]:
    """Context manager asíncrono para obtener una conexión a la base de datos SQLite.
    
    Aplica modo WAL (Write-Ahead Logging) y claves foráneas para rendimiento concurrente.
    """
    path = resolve_project_path(db_path) if db_path else get_db_path()

    # Asegurar que el directorio contenedor exista
    db_dir = os.path.dirname(path) if path != ":memory:" else ""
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
    path = resolve_project_path(db_path) if db_path else get_db_path()
    logger.info(f"Inicializando base de datos SQLite en: {path}")

    async with get_db_connection(path) as db:
        # Ejecutar todas las sentencias DDL
        for statement in ALL_TABLE_STATEMENTS:
            await db.execute(statement)
        await db.commit()

        # Migración suave para columnas nuevas en tablas preexistentes
        await _add_column_if_missing(db, "Configuracion_Usuario", "categoria_stream", "TEXT DEFAULT 'gaming_general'")
        await _add_column_if_missing(db, "Registro_Sugerencias_LLM", "fuente", "TEXT DEFAULT ''")
        await _add_column_if_missing(db, "Registro_Sugerencias_LLM", "proveedor", "TEXT DEFAULT ''")
        await _add_column_if_missing(db, "Registro_Sugerencias_LLM", "modelo", "TEXT DEFAULT ''")
        await _add_column_if_missing(db, "Proveedores_IA", "clave_borrada", "INTEGER DEFAULT 0")
        settings = get_settings()
        for column, definition in (
            ("titulo_stream", "TEXT DEFAULT ''"),
            ("detector_voz", f"TEXT DEFAULT '{settings.default_voice_detector}'"),
            ("vad_respaldo_rms", f"INTEGER DEFAULT {1 if settings.default_vad_rms_fallback else 0}"),
            ("whisper_modelo", f"TEXT DEFAULT '{settings.default_whisper_model}'"),
            ("buffer_transcripcion_segundos", f"INTEGER DEFAULT {settings.default_transcript_buffer_seconds}"),
            ("chat_contexto_n", f"INTEGER DEFAULT {settings.default_chat_context_messages}"),
            ("llm_temperatura", f"REAL DEFAULT {settings.default_llm_temperature}"),
            ("llm_max_tokens", f"INTEGER DEFAULT {settings.default_llm_max_tokens}"),
            ("llm_un_solo_proveedor", f"INTEGER DEFAULT {1 if settings.default_llm_single_provider else 0}"),
            ("informe_enviar_transcripcion", "INTEGER DEFAULT 1"),
            ("sal_seudonimo", "TEXT DEFAULT ''"),
        ):
            await _add_column_if_missing(db, "Configuracion_Usuario", column, definition)
        for column, definition in SUGERENCIAS_STUDY_COLUMNS:
            await _add_column_if_missing(db, "Registro_Sugerencias_LLM", column, definition)

        # La similitud léxica ya no se llama «aceptación»: se renombran los estados antiguos
        await db.execute(
            "UPDATE Validacion_Desempeno_IA SET estado = 'Correspondencia alta' WHERE estado = 'Aceptada';"
        )
        await db.execute(
            "UPDATE Validacion_Desempeno_IA SET estado = 'Correspondencia baja' WHERE estado = 'Ignorada';"
        )
        await db.commit()

        # Comprobar si ya existe una configuración de usuario
        async with db.execute("SELECT COUNT(*) AS total FROM Configuracion_Usuario") as cursor:
            row = await cursor.fetchone()
            count = row["total"] if row else 0

        # Crear configuración inicial por defecto si la tabla está vacía
        if count == 0:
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
                    "",  # Las claves de IA viven en Proveedores_IA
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

        # Sal local para seudonimizar autores del chat (se crea una vez y nunca sale del equipo)
        await db.execute(
            "UPDATE Configuracion_Usuario SET sal_seudonimo = ? "
            "WHERE COALESCE(sal_seudonimo, '') = '';",
            (secrets.token_hex(16),),
        )
        await db.commit()

        # Proveedores de IA: crear los que falten y mover la clave antigua de Gemini a su fila
        await _seed_providers(db)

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


async def _add_column_if_missing(db: aiosqlite.Connection, table: str, column: str, definition: str) -> None:
    """Agrega una columna a una tabla existente solo si todavía no está."""
    async with db.execute(f"PRAGMA table_info({table});") as cursor:
        existing = {row["name"] for row in await cursor.fetchall()}
    if column not in existing:
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition};")
        await db.commit()


async def _seed_providers(db: aiosqlite.Connection) -> None:
    """Crea las filas de los 4 proveedores y migra claves existentes (una sola transacción).

    - La clave de Gemini guardada en la versión anterior (Configuracion_Usuario.api_key) pasa a la
      fila de Gemini y se borra de la tabla antigua para que el secreto no quede duplicado.
    - Las claves del .env solo rellenan proveedores que todavía no tienen clave guardada y cuya
      clave no se quitó a propósito desde el panel («Quitar clave» marca `clave_borrada = 1`).
      Sin esa marca, cada reinicio resucitaría la clave del .env y volvería a gastar cuota sin que
      el usuario lo pidiera. Guardar una clave nueva quita la marca.
    """
    settings = get_settings()
    env_keys = {
        "gemini": settings.gemini_api_key,
        "claude": settings.anthropic_api_key,
        "groq": settings.groq_api_key,
        "openai": settings.openai_api_key,
    }

    async with db.execute("SELECT proveedor, posicion, api_key, clave_borrada FROM Proveedores_IA;") as cursor:
        rows = await cursor.fetchall()
    existing = {row["proveedor"]: row for row in rows}
    next_position = max((row["posicion"] for row in rows), default=-1) + 1

    async with db.execute(
        "SELECT api_key FROM Configuracion_Usuario ORDER BY id ASC LIMIT 1;"
    ) as cursor:
        legacy_row = await cursor.fetchone()
    legacy_gemini_key = (legacy_row["api_key"] or "").strip() if legacy_row else ""

    await db.execute("BEGIN IMMEDIATE;")
    try:
        for provider_id in DEFAULT_ORDER:
            spec = PROVIDERS[provider_id]
            if provider_id not in existing:
                await db.execute(
                    "INSERT INTO Proveedores_IA (proveedor, posicion, habilitado, api_key, modelo) "
                    "VALUES (?, ?, 1, '', ?);",
                    (provider_id, next_position, spec.modelo_por_defecto),
                )
                next_position += 1
                current_key = ""
                key_removed = False
            else:
                current_key = (existing[provider_id]["api_key"] or "").strip()
                key_removed = bool(existing[provider_id]["clave_borrada"])

            seed_key = ""
            if provider_id == "gemini" and legacy_gemini_key:
                seed_key = legacy_gemini_key
            elif env_keys.get(provider_id):
                seed_key = env_keys[provider_id]
            if seed_key and not current_key and not key_removed:
                await db.execute(
                    "UPDATE Proveedores_IA SET api_key = ?, updated_at = CURRENT_TIMESTAMP WHERE proveedor = ?;",
                    (seed_key, provider_id),
                )

        if legacy_gemini_key:
            await db.execute("UPDATE Configuracion_Usuario SET api_key = '';")
            logger.info("Clave de Gemini de la versión anterior migrada a la tabla de proveedores.")

        # Modelos que ya no están en el catálogo vuelven al modelo por defecto
        for provider_id, spec in PROVIDERS.items():
            placeholders = ",".join("?" for _ in spec.modelos)
            await db.execute(
                f"UPDATE Proveedores_IA SET modelo = ? WHERE proveedor = ? AND modelo NOT IN ({placeholders});",
                (spec.modelo_por_defecto, provider_id, *spec.modelos),
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
