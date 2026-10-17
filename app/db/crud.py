"""Async CRUD operations for Realtime Streamer Helper SQLite database."""

from typing import Optional, List, Dict, Any
from app.db.database import get_db_connection
from app.db.models import (
    UserConfigModel,
    ChatMessageModel,
    SuggestionModel,
    ValidationModel,
)
from app.core.logging_config import logger


# ==============================================================================
# Operaciones para Configuracion_Usuario
# ==============================================================================

async def get_user_config(db_path: str | None = None) -> UserConfigModel:
    """Obtiene la configuración activa del usuario (primer registro)."""
    async with get_db_connection(db_path) as db:
        async with db.execute(
            """
            SELECT id, api_key, tiempo_inactividad_chat, tiempo_inactividad_voz,
                   modelo_llm, modo_audio, audio_device_id, umbral_ruido,
                   cooldown_segundos, idioma, auto_finalizar_stream,
                   sonido_notificacion, updated_at
            FROM Configuracion_Usuario
            ORDER BY id ASC
            LIMIT 1;
            """
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                # Si por alguna anomalía no existe, retornar valores por defecto
                return UserConfigModel()

            return UserConfigModel(
                id=row["id"],
                api_key=row["api_key"] or "",
                tiempo_inactividad_chat=row["tiempo_inactividad_chat"],
                tiempo_inactividad_voz=row["tiempo_inactividad_voz"],
                modelo_llm=row["modelo_llm"] or "gemini-2.5-flash",
                modo_audio=row["modo_audio"] or "performance",
                audio_device_id=row["audio_device_id"] or "",
                umbral_ruido=row["umbral_ruido"],
                cooldown_segundos=row["cooldown_segundos"],
                idioma=row["idioma"] or "es",
                auto_finalizar_stream=bool(row["auto_finalizar_stream"]),
                sonido_notificacion=bool(row["sonido_notificacion"]),
                updated_at=row["updated_at"]
            )


async def update_user_config(
    updates: Dict[str, Any],
    db_path: str | None = None
) -> UserConfigModel:
    """Actualiza campos específicos de la configuración del usuario."""
    allowed_fields = {
        "api_key", "tiempo_inactividad_chat", "tiempo_inactividad_voz",
        "modelo_llm", "modo_audio", "audio_device_id", "umbral_ruido",
        "cooldown_segundos", "idioma", "auto_finalizar_stream", "sonido_notificacion"
    }
    filtered_updates = {k: v for k, v in updates.items() if k in allowed_fields}

    if not filtered_updates:
        return await get_user_config(db_path)

    # Conversión de booleanos a enteros para SQLite
    if "auto_finalizar_stream" in filtered_updates:
        filtered_updates["auto_finalizar_stream"] = 1 if filtered_updates["auto_finalizar_stream"] else 0
    if "sonido_notificacion" in filtered_updates:
        filtered_updates["sonido_notificacion"] = 1 if filtered_updates["sonido_notificacion"] else 0

    set_clauses = [f"{field} = ?" for field in filtered_updates.keys()]
    set_clauses.append("updated_at = CURRENT_TIMESTAMP")
    values = list(filtered_updates.values())

    sql = f"""
    UPDATE Configuracion_Usuario
    SET {', '.join(set_clauses)}
    WHERE id = (SELECT id FROM Configuracion_Usuario ORDER BY id ASC LIMIT 1);
    """

    async with get_db_connection(db_path) as db:
        await db.execute(sql, values)
        await db.commit()

    logger.info("Configuración de usuario actualizada correctamente.")
    return await get_user_config(db_path)


# ==============================================================================
# Operaciones para Log_Chat
# ==============================================================================

async def save_chat_message(
    sesion_id: str,
    autor: str,
    texto: str,
    db_path: str | None = None
) -> int:
    """Guarda un mensaje interceptado del chat en vivo."""
    sql = """
    INSERT INTO Log_Chat (sesion_id, autor, texto)
    VALUES (?, ?, ?);
    """
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(sql, (sesion_id, autor, texto))
        await db.commit()
        return cursor.lastrowid or 0


async def get_recent_chat_messages(
    sesion_id: str,
    limit: int = 20,
    db_path: str | None = None
) -> List[ChatMessageModel]:
    """Obtiene los últimos N mensajes de una sesión (Ventana deslizante de contexto)."""
    sql = """
    SELECT id, sesion_id, timestamp, autor, texto
    FROM Log_Chat
    WHERE sesion_id = ?
    ORDER BY timestamp DESC, id DESC
    LIMIT ?;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (sesion_id, limit)) as cursor:
            rows = await cursor.fetchall()
            messages = [
                ChatMessageModel(
                    id=row["id"],
                    sesion_id=row["sesion_id"],
                    timestamp=row["timestamp"],
                    autor=row["autor"],
                    texto=row["texto"]
                )
                for row in reversed(rows)  # Retornar en orden cronológico ascendente
            ]
            return messages


async def get_chat_message_count(
    sesion_id: str,
    db_path: str | None = None
) -> int:
    """Retorna el total de mensajes registrados para una sesión."""
    sql = "SELECT COUNT(*) AS total FROM Log_Chat WHERE sesion_id = ?;"
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (sesion_id,)) as cursor:
            row = await cursor.fetchone()
            return row["total"] if row else 0


# ==============================================================================
# Operaciones para Registro_Sugerencias_LLM
# ==============================================================================

async def save_suggestion(
    sesion_id: str,
    texto_sugerencia: str,
    espectadores: int = 0,
    tokens_usados: int = 0,
    tipo_sugerencia: str = "ancla_narrativa",
    db_path: str | None = None
) -> int:
    """Registra una sugerencia emitida por el LLM hacia OBS."""
    sql = """
    INSERT INTO Registro_Sugerencias_LLM (
        sesion_id, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia
    ) VALUES (?, ?, ?, ?, ?);
    """
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(
            sql,
            (sesion_id, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia)
        )
        await db.commit()
        return cursor.lastrowid or 0


async def get_session_suggestions(
    sesion_id: str,
    db_path: str | None = None
) -> List[SuggestionModel]:
    """Obtiene todas las sugerencias generadas en una sesión."""
    sql = """
    SELECT id, sesion_id, timestamp, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia
    FROM Registro_Sugerencias_LLM
    WHERE sesion_id = ?
    ORDER BY timestamp ASC;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (sesion_id,)) as cursor:
            rows = await cursor.fetchall()
            return [
                SuggestionModel(
                    id=row["id"],
                    sesion_id=row["sesion_id"],
                    timestamp=row["timestamp"],
                    espectadores=row["espectadores"],
                    texto_sugerencia=row["texto_sugerencia"],
                    tokens_usados=row["tokens_usados"],
                    tipo_sugerencia=row["tipo_sugerencia"]
                )
                for row in rows
            ]


# ==============================================================================
# Operaciones para Validacion_Desempeno_IA
# ==============================================================================

async def save_validation(
    sugerencia_id: int,
    texto_transcrito: str = "",
    score_similitud: float = 0.0,
    estado: str = "Pendiente",
    db_path: str | None = None
) -> int:
    """Registra la validación acústica/semántica de una sugerencia."""
    sql = """
    INSERT INTO Validacion_Desempeno_IA (
        sugerencia_id, texto_transcrito, score_similitud, estado
    ) VALUES (?, ?, ?, ?);
    """
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(
            sql,
            (sugerencia_id, texto_transcrito, score_similitud, estado)
        )
        await db.commit()
        return cursor.lastrowid or 0


async def get_validation_by_suggestion_id(
    sugerencia_id: int,
    db_path: str | None = None
) -> Optional[ValidationModel]:
    """Obtiene el resultado de validación para una sugerencia."""
    sql = """
    SELECT id, sugerencia_id, texto_transcrito, score_similitud, estado, timestamp
    FROM Validacion_Desempeno_IA
    WHERE sugerencia_id = ?
    ORDER BY id DESC
    LIMIT 1;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (sugerencia_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            return ValidationModel(
                id=row["id"],
                sugerencia_id=row["sugerencia_id"],
                texto_transcrito=row["texto_transcrito"],
                score_similitud=row["score_similitud"],
                estado=row["estado"],
                timestamp=row["timestamp"]
            )


async def get_session_metrics(
    sesion_id: str,
    db_path: str | None = None
) -> Dict[str, Any]:
    """Calcula las métricas agregadas de desempeño de la sesión para el análisis post-stream."""
    sql_totals = """
    SELECT 
        COUNT(s.id) AS total_sugerencias,
        COALESCE(SUM(s.tokens_usados), 0) AS total_tokens,
        COUNT(CASE WHEN v.estado = 'Aceptada' THEN 1 END) AS total_aceptadas,
        COUNT(CASE WHEN v.estado = 'Ignorada' THEN 1 END) AS total_ignoradas,
        COUNT(CASE WHEN v.estado = 'Pendiente' THEN 1 END) AS total_pendientes,
        COALESCE(AVG(v.score_similitud), 0.0) AS promedio_similitud
    FROM Registro_Sugerencias_LLM s
    LEFT JOIN Validacion_Desempeno_IA v ON s.id = v.sugerencia_id
    WHERE s.sesion_id = ?;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql_totals, (sesion_id,)) as cursor:
            row = await cursor.fetchone()
            if not row or row["total_sugerencias"] == 0:
                return {
                    "total_sugerencias": 0,
                    "total_tokens": 0,
                    "total_aceptadas": 0,
                    "total_ignoradas": 0,
                    "total_pendientes": 0,
                    "tasa_aceptacion_pct": 0.0,
                    "promedio_similitud": 0.0
                }

            total_sug = row["total_sugerencias"]
            aceptadas = row["total_aceptadas"]
            tasa = round((aceptadas / total_sug) * 100, 2) if total_sug > 0 else 0.0

            return {
                "total_sugerencias": total_sug,
                "total_tokens": row["total_tokens"],
                "total_aceptadas": aceptadas,
                "total_ignoradas": row["total_ignoradas"],
                "total_pendientes": row["total_pendientes"],
                "tasa_aceptacion_pct": tasa,
                "promedio_similitud": round(float(row["promedio_similitud"]), 3)
            }


async def get_latest_session_id(db_path: str | None = None) -> Optional[str]:
    """Obtiene el ID de la sesión más reciente registrada en la base de datos."""
    sql = """
    SELECT sesion_id FROM (
        SELECT sesion_id, id FROM Registro_Sugerencias_LLM
        UNION ALL
        SELECT sesion_id, id FROM Log_Chat
    ) ORDER BY id DESC LIMIT 1;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql) as cursor:
            row = await cursor.fetchone()
            return row["sesion_id"] if row else None

