"""Async CRUD operations for Realtime Streamer Helper SQLite database."""

from typing import Optional, List, Dict, Any
from app.db.database import get_db_connection
from app.core.llm_catalog import PROVIDERS, validate_full_order
from app.db.models import (
    UserConfigModel,
    ChatMessageModel,
    SuggestionModel,
    ValidationModel,
    ProviderConfigModel,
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
                   sonido_notificacion, categoria_stream, updated_at
            FROM Configuracion_Usuario
            ORDER BY id ASC
            LIMIT 1;
            """
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                # Si por alguna anomalía no existe, retornar valores por defecto
                return UserConfigModel()

            categoria = "gaming_general"
            if "categoria_stream" in row.keys() and row["categoria_stream"]:
                categoria = row["categoria_stream"]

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
                categoria_stream=categoria,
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
        "cooldown_segundos", "idioma", "auto_finalizar_stream", "sonido_notificacion",
        "categoria_stream"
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
    db_path: str | None = None,
    fuente: str = "",
    proveedor: str = "",
    modelo: str = ""
) -> int:
    """Registra una sugerencia emitida hacia OBS junto con su origen (IA, caché o semilla)."""
    sql = """
    INSERT INTO Registro_Sugerencias_LLM (
        sesion_id, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia,
        fuente, proveedor, modelo
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
    """
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(
            sql,
            (sesion_id, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia,
             fuente or "", proveedor or "", modelo or "")
        )
        await db.commit()
        return cursor.lastrowid or 0


async def delete_suggestion(suggestion_id: int, db_path: str | None = None) -> None:
    """Borra del registro una sugerencia guardada que finalmente no se emitió."""
    if not suggestion_id:
        return
    async with get_db_connection(db_path) as db:
        await db.execute("DELETE FROM Registro_Sugerencias_LLM WHERE id = ?;", (suggestion_id,))
        await db.commit()


async def get_session_suggestions(
    sesion_id: str,
    db_path: str | None = None
) -> List[SuggestionModel]:
    """Obtiene todas las sugerencias generadas en una sesión."""
    sql = """
    SELECT id, sesion_id, timestamp, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia,
           fuente, proveedor, modelo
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
                    tipo_sugerencia=row["tipo_sugerencia"],
                    fuente=row["fuente"] or "",
                    proveedor=row["proveedor"] or "",
                    modelo=row["modelo"] or ""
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


# ==============================================================================
# Operaciones CRUD para el Banco y Caché Local de Sugerencias (Salvaguarda Offline)
# ==============================================================================

async def save_cached_suggestions(
    items: List[Dict[str, str]],
    db_path: str | None = None
) -> int:
    """Guarda un lote de sugerencias en la caché local SQLite evitando duplicados."""
    if not items:
        return 0
    sql = """
    INSERT OR IGNORE INTO Sugerencias_Cache_Local (
        categoria, tipo_sugerencia, texto, fuente
    ) VALUES (?, ?, ?, ?);
    """
    params = [
        (
            item.get("categoria", "gaming_general"),
            item.get("tipo_sugerencia", "ancla_narrativa"),
            item.get("texto", "").strip(),
            item.get("fuente", "gemini_batch")
        )
        for item in items if item.get("texto", "").strip()
    ]
    async with get_db_connection(db_path) as db:
        await db.executemany(sql, params)
        await db.commit()
        return len(params)


async def get_next_cached_suggestion(
    categoria: str,
    tipo_sugerencia: str,
    exclude_texts: Optional[List[str]] = None,
    db_path: str | None = None
) -> Optional[str]:
    """Obtiene una sugerencia de la caché local priorizando las menos utilizadas."""
    excludes = exclude_texts or []
    placeholders = ",".join("?" for _ in excludes) if excludes else ""
    not_in_clause = f"AND texto NOT IN ({placeholders})" if placeholders else ""

    sql = f"""
    SELECT texto FROM Sugerencias_Cache_Local
    WHERE (categoria = ? OR categoria = 'gaming_general')
      AND tipo_sugerencia = ?
      {not_in_clause}
    ORDER BY veces_usada ASC, RANDOM()
    LIMIT 1;
    """
    params: list = [categoria, tipo_sugerencia]
    if excludes:
        params.extend(excludes)

    async with get_db_connection(db_path) as db:
        async with db.execute(sql, tuple(params)) as cursor:
            row = await cursor.fetchone()
            if row:
                return row["texto"]

    # Si se excluyeron todas o no hubo coincidencia, intentar sin exclusión
    fallback_sql = """
    SELECT texto FROM Sugerencias_Cache_Local
    WHERE tipo_sugerencia = ?
    ORDER BY veces_usada ASC, RANDOM()
    LIMIT 1;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(fallback_sql, (tipo_sugerencia,)) as cursor:
            row = await cursor.fetchone()
            return row["texto"] if row else None


async def record_cached_suggestion_used(
    texto: str,
    db_path: str | None = None
) -> None:
    """Incrementa el contador de uso y actualiza el timestamp de una sugerencia en caché."""
    sql = """
    UPDATE Sugerencias_Cache_Local
    SET veces_usada = veces_usada + 1,
        ultimo_uso = CURRENT_TIMESTAMP
    WHERE texto = ?;
    """
    async with get_db_connection(db_path) as db:
        await db.execute(sql, (texto,))
        await db.commit()



# ==============================================================================
# Operaciones para Proveedores_IA (cola de respaldo de IA)
# ==============================================================================

def _row_to_provider(row) -> ProviderConfigModel:
    return ProviderConfigModel(
        proveedor=row["proveedor"],
        posicion=row["posicion"],
        habilitado=bool(row["habilitado"]),
        api_key=row["api_key"] or "",
        modelo=row["modelo"] or "",
        pausa_hasta=float(row["pausa_hasta"] or 0.0),
        pausa_tipo=row["pausa_tipo"] or "",
        pausa_detalle=row["pausa_detalle"] or "",
    )


async def get_provider_configs(db_path: str | None = None) -> List[ProviderConfigModel]:
    """Lista los proveedores conocidos en el orden de la cola."""
    async with get_db_connection(db_path) as db:
        async with db.execute(
            """
            SELECT proveedor, posicion, habilitado, api_key, modelo,
                   pausa_hasta, pausa_tipo, pausa_detalle
            FROM Proveedores_IA
            ORDER BY posicion ASC, proveedor ASC;
            """
        ) as cursor:
            rows = await cursor.fetchall()
    return [_row_to_provider(row) for row in rows if row["proveedor"] in PROVIDERS]


async def save_provider_order(order: List[str], db_path: str | None = None) -> List[ProviderConfigModel]:
    """Guarda el orden completo de la cola en una sola transacción (todo o nada)."""
    validated = validate_full_order(order)
    async with get_db_connection(db_path) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            for position, provider_id in enumerate(validated):
                await db.execute(
                    "UPDATE Proveedores_IA SET posicion = ?, updated_at = CURRENT_TIMESTAMP WHERE proveedor = ?;",
                    (position, provider_id),
                )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return await get_provider_configs(db_path)


def _effective_model(provider_id: str, modelo: Optional[str]) -> str:
    """Modelo que usará de verdad la cola (el mismo criterio que `LLMService._normalize`)."""
    spec = PROVIDERS.get(provider_id)
    if spec is None:
        return modelo or ""
    return modelo if modelo in spec.modelos else spec.modelo_por_defecto


async def update_provider_config(
    provider_id: str,
    updates: Dict[str, Any],
    db_path: str | None = None
) -> List[ProviderConfigModel]:
    """Actualiza clave, modelo o interruptor de un proveedor.

    Cambiar de verdad la clave o el modelo borra la pausa guardada: la causa del fallo pudo haber
    sido esa. Volver a guardar los mismos valores la conserva, igual que hace la memoria
    (`LLMService.apply_saved_configs` solo reinicia la salud si la clave o el modelo cambian);
    si no, reiniciar tras un guardado idéntico liberaría antes de tiempo una pausa de horas.
    """
    allowed = {"habilitado", "api_key", "modelo"}
    filtered = {k: v for k, v in updates.items() if k in allowed}
    if not filtered:
        return await get_provider_configs(db_path)
    if "habilitado" in filtered:
        filtered["habilitado"] = 1 if filtered["habilitado"] else 0
    if "api_key" in filtered:
        filtered["api_key"] = (filtered["api_key"] or "").strip()

    async with get_db_connection(db_path) as db:
        # Lectura y escritura en la misma transacción: nadie cambia la fila entre la comparación y el UPDATE
        await db.execute("BEGIN IMMEDIATE;")
        try:
            async with db.execute(
                "SELECT api_key, modelo FROM Proveedores_IA WHERE proveedor = ?;", (provider_id,)
            ) as cursor:
                row = await cursor.fetchone()
            config_changed = False
            if row is not None:
                if "api_key" in filtered and (row["api_key"] or "").strip() != filtered["api_key"]:
                    config_changed = True
                if "modelo" in filtered and (
                    _effective_model(provider_id, row["modelo"]) != _effective_model(provider_id, filtered["modelo"])
                ):
                    config_changed = True

            set_clauses = [f"{field} = ?" for field in filtered]
            if "api_key" in filtered:
                # Clave vacía = «Quitar clave»: el arranque ya no la rellenará desde el .env
                set_clauses.append(f"clave_borrada = {0 if filtered['api_key'] else 1}")
            if config_changed:
                set_clauses += ["pausa_hasta = 0", "pausa_tipo = ''", "pausa_detalle = ''"]
            set_clauses.append("updated_at = CURRENT_TIMESTAMP")
            await db.execute(
                f"UPDATE Proveedores_IA SET {', '.join(set_clauses)} WHERE proveedor = ?;",
                (*filtered.values(), provider_id),
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return await get_provider_configs(db_path)


async def save_provider_pause(
    provider_id: str,
    pausa_hasta: float,
    pausa_tipo: str,
    pausa_detalle: str,
    db_path: str | None = None,
    *,
    api_key: Optional[str] = None,
    modelo: Optional[str] = None,
) -> None:
    """Persiste la pausa de un proveedor (hora de reloj en epoch) para respetarla tras reiniciar.

    Con `api_key`/`modelo` solo se escribe si la fila sigue teniendo esa clave y ese modelo: el
    resultado de una petición que salió con la clave anterior no pausa la que se acaba de guardar.
    """
    sql = "UPDATE Proveedores_IA SET pausa_hasta = ?, pausa_tipo = ?, pausa_detalle = ? WHERE proveedor = ?"
    params: list = [float(pausa_hasta), pausa_tipo or "", (pausa_detalle or "")[:300], provider_id]
    if api_key is not None:
        sql += " AND COALESCE(api_key, '') = ?"
        params.append(api_key)
    if modelo is not None:
        sql += " AND COALESCE(modelo, '') = ?"
        params.append(modelo)
    async with get_db_connection(db_path) as db:
        await db.execute(sql + ";", params)
        await db.commit()
