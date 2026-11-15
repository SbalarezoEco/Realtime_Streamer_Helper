"""Async CRUD operations for Realtime Streamer Helper SQLite database."""

import time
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
            "SELECT * FROM Configuracion_Usuario ORDER BY id ASC LIMIT 1;"
        ) as cursor:
            row = await cursor.fetchone()
    if not row:
        # Si por alguna anomalía no existe, retornar valores por defecto
        return UserConfigModel()

    keys = set(row.keys())

    def col(name: str, default: Any) -> Any:
        if name not in keys or row[name] is None or row[name] == "":
            return default
        return row[name]

    defaults = UserConfigModel()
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
        categoria_stream=col("categoria_stream", "gaming_general"),
        titulo_stream=col("titulo_stream", ""),
        detector_voz=col("detector_voz", defaults.detector_voz),
        vad_respaldo_rms=bool(col("vad_respaldo_rms", 1)),
        whisper_modelo=col("whisper_modelo", defaults.whisper_modelo),
        buffer_transcripcion_segundos=int(col("buffer_transcripcion_segundos", defaults.buffer_transcripcion_segundos)),
        chat_contexto_n=int(col("chat_contexto_n", defaults.chat_contexto_n)),
        llm_temperatura=float(col("llm_temperatura", defaults.llm_temperatura)),
        llm_max_tokens=int(col("llm_max_tokens", defaults.llm_max_tokens)),
        llm_un_solo_proveedor=bool(col("llm_un_solo_proveedor", 1)),
        informe_enviar_transcripcion=bool(col("informe_enviar_transcripcion", 1)),
        sal_seudonimo=col("sal_seudonimo", ""),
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
        "categoria_stream", "titulo_stream", "detector_voz", "vad_respaldo_rms", "whisper_modelo",
        "buffer_transcripcion_segundos", "chat_contexto_n", "llm_temperatura", "llm_max_tokens",
        "llm_un_solo_proveedor", "informe_enviar_transcripcion",
    }
    filtered_updates = {k: v for k, v in updates.items() if k in allowed_fields}

    if not filtered_updates:
        return await get_user_config(db_path)

    # Conversión de booleanos a enteros para SQLite
    if "auto_finalizar_stream" in filtered_updates:
        filtered_updates["auto_finalizar_stream"] = 1 if filtered_updates["auto_finalizar_stream"] else 0
    for bool_field in ("sonido_notificacion", "vad_respaldo_rms", "llm_un_solo_proveedor",
                       "informe_enviar_transcripcion"):
        if bool_field in filtered_updates:
            filtered_updates[bool_field] = 1 if filtered_updates[bool_field] else 0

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

STUDY_FIELDS = (
    "condicion", "t_inicio_silencio", "t_gatillo", "t_solicitud_llm", "t_respuesta_llm",
    "t_emitida", "t_visible", "umbral_silencio_s", "cooldown_s", "palabras_transcripcion",
    "mensajes_chat_contexto", "error_llm",
)


async def save_suggestion(
    sesion_id: str,
    texto_sugerencia: str,
    espectadores: int = 0,
    tokens_usados: int = 0,
    tipo_sugerencia: str = "continuar_hablando",
    db_path: str | None = None,
    fuente: str = "",
    proveedor: str = "",
    modelo: str = "",
    **study: Any,
) -> int:
    """Registra una sugerencia con su origen (llm, cache, semilla) y los datos del estudio.

    `study` acepta las columnas de STUDY_FIELDS (marcas de tiempo, umbrales y tamaño del contexto).
    """
    extra = {k: v for k, v in study.items() if k in STUDY_FIELDS}
    columns = ["sesion_id", "espectadores", "texto_sugerencia", "tokens_usados", "tipo_sugerencia",
               "fuente", "proveedor", "modelo", *extra.keys()]
    values = [sesion_id, espectadores, texto_sugerencia, tokens_usados, tipo_sugerencia,
              fuente or "", proveedor or "", modelo or "", *extra.values()]
    sql = (
        f"INSERT INTO Registro_Sugerencias_LLM ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)});"
    )
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(sql, values)
        await db.commit()
        return cursor.lastrowid or 0


async def update_suggestion_times(
    suggestion_id: int,
    db_path: str | None = None,
    only_if_empty: bool = True,
    **times: Optional[float],
) -> bool:
    """Completa marcas de tiempo de una sugerencia ya guardada (p. ej. `t_visible` al confirmar OBS).

    Con `only_if_empty` no se sobrescribe una marca ya registrada (la primera confirmación manda).
    """
    allowed = {"t_emitida", "t_visible"}
    fields = {k: v for k, v in times.items() if k in allowed and v is not None}
    if not suggestion_id or not fields:
        return False
    async with get_db_connection(db_path) as db:
        changed = 0
        for name, value in fields.items():
            guard = f" AND {name} IS NULL" if only_if_empty else ""
            cursor = await db.execute(
                f"UPDATE Registro_Sugerencias_LLM SET {name} = ? WHERE id = ?{guard};",
                (float(value), suggestion_id),
            )
            changed += cursor.rowcount or 0
        await db.commit()
    return changed > 0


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
    """Obtiene todas las sugerencias de una sesión (con los datos del estudio)."""
    sql = """
    SELECT * FROM Registro_Sugerencias_LLM
    WHERE sesion_id = ?
    ORDER BY id ASC;
    """
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (sesion_id,)) as cursor:
            rows = await cursor.fetchall()
    result = []
    for row in rows:
        data = dict(row)
        model_fields = set(SuggestionModel.model_fields)
        clean = {k: v for k, v in data.items() if k in model_fields}
        for text_field in ("fuente", "proveedor", "modelo", "condicion", "error_llm"):
            clean[text_field] = clean.get(text_field) or ""
        for int_field in ("palabras_transcripcion", "mensajes_chat_contexto"):
            clean[int_field] = int(clean.get(int_field) or 0)
        result.append(SuggestionModel(**clean))
    return result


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
        COUNT(CASE WHEN v.estado = 'Correspondencia alta' THEN 1 END) AS total_corr_alta,
        COUNT(CASE WHEN v.estado = 'Correspondencia baja' THEN 1 END) AS total_corr_baja,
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
                    "total_correspondencia_alta": 0,
                    "total_correspondencia_baja": 0,
                    "total_pendientes": 0,
                    "correspondencia_estimada_alta_pct": 0.0,
                    "promedio_correspondencia_estimada": 0.0
                }

            total_sug = row["total_sugerencias"]
            altas = row["total_corr_alta"]
            tasa = round((altas / total_sug) * 100, 2) if total_sug > 0 else 0.0

            # «Correspondencia estimada» es léxica (no semántica) y NO mide si la sugerencia se usó:
            # el uso real sale de la revisión del creador (CSV de revisión).
            return {
                "total_sugerencias": total_sug,
                "total_tokens": row["total_tokens"],
                "total_correspondencia_alta": altas,
                "total_correspondencia_baja": row["total_corr_baja"],
                "total_pendientes": row["total_pendientes"],
                "correspondencia_estimada_alta_pct": tasa,
                "promedio_correspondencia_estimada": round(float(row["promedio_similitud"]), 3)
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


# ==============================================================================
# Registro del estudio: sesiones (condición A/B), transcripción, silencios y recursos
# ==============================================================================

SESSION_SNAPSHOT_FIELDS = (
    "umbral_silencio_s", "cooldown_s", "detector_voz", "whisper_modelo", "buffer_transcripcion_s",
    "chat_contexto_n", "proveedor", "modelo", "llm_temperatura", "llm_max_tokens", "categoria", "titulo",
)


async def create_session(
    sesion_id: str,
    condicion: str,
    inicio: Optional[float] = None,
    db_path: str | None = None,
    **snapshot: Any,
) -> None:
    """Crea la fila de la sesión con su condición (A o B) y los parámetros vigentes."""
    if condicion not in ("A", "B"):
        raise ValueError("La condición de la sesión debe ser 'A' o 'B'.")
    extra = {k: v for k, v in snapshot.items() if k in SESSION_SNAPSHOT_FIELDS}
    columns = ["sesion_id", "condicion", "inicio", *extra.keys()]
    values = [sesion_id, condicion, float(inicio if inicio is not None else time.time()), *extra.values()]
    placeholders = ", ".join("?" for _ in columns)
    async with get_db_connection(db_path) as db:
        await db.execute(
            f"INSERT OR REPLACE INTO Sesiones ({', '.join(columns)}) VALUES ({placeholders});",
            values,
        )
        await db.commit()


async def update_session(sesion_id: str, db_path: str | None = None, **fields: Any) -> None:
    """Actualiza campos de la sesión (detector efectivo, estado del chat, fin...)."""
    allowed = set(SESSION_SNAPSHOT_FIELDS) | {"fin", "duracion_s", "chat_estado", "chat_caidas"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return
    assignments = ", ".join(f"{k} = ?" for k in clean)
    async with get_db_connection(db_path) as db:
        await db.execute(
            f"UPDATE Sesiones SET {assignments} WHERE sesion_id = ?;",
            (*clean.values(), sesion_id),
        )
        await db.commit()


async def finish_session(sesion_id: str, fin: Optional[float] = None, db_path: str | None = None) -> None:
    """Cierra la sesión y guarda su duración."""
    end = float(fin if fin is not None else time.time())
    async with get_db_connection(db_path) as db:
        await db.execute(
            "UPDATE Sesiones SET fin = ?, duracion_s = ROUND(? - inicio, 3) WHERE sesion_id = ?;",
            (end, end, sesion_id),
        )
        await db.commit()


async def get_session(sesion_id: str, db_path: str | None = None) -> Optional[Dict[str, Any]]:
    async with get_db_connection(db_path) as db:
        async with db.execute("SELECT * FROM Sesiones WHERE sesion_id = ?;", (sesion_id,)) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def list_sessions(db_path: str | None = None, limit: int = 100) -> List[Dict[str, Any]]:
    async with get_db_connection(db_path) as db:
        async with db.execute("SELECT * FROM Sesiones ORDER BY inicio DESC LIMIT ?;", (limit,)) as cursor:
            rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def save_transcript_segment(
    sesion_id: str,
    t_inicio: float,
    t_fin: float,
    texto: str,
    duracion_audio_s: float = 0.0,
    tiempo_transcripcion_ms: float = 0.0,
    modelo: str = "",
    db_path: str | None = None,
) -> int:
    """Guarda un segmento de TEXTO transcrito con marca de tiempo (nunca audio)."""
    async with get_db_connection(db_path) as db:
        cursor = await db.execute(
            "INSERT INTO Transcripcion_Segmentos "
            "(sesion_id, t_inicio, t_fin, texto, duracion_audio_s, tiempo_transcripcion_ms, modelo) "
            "VALUES (?, ?, ?, ?, ?, ?, ?);",
            (sesion_id, float(t_inicio), float(t_fin), texto, float(duracion_audio_s),
             float(tiempo_transcripcion_ms), modelo),
        )
        await db.commit()
        return cursor.lastrowid or 0


async def get_transcript_segments(sesion_id: str, db_path: str | None = None) -> List[Dict[str, Any]]:
    async with get_db_connection(db_path) as db:
        async with db.execute(
            "SELECT * FROM Transcripcion_Segmentos WHERE sesion_id = ? ORDER BY t_inicio ASC, id ASC;",
            (sesion_id,),
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def save_silence_periods(
    sesion_id: str, periods: List[Dict[str, Any]], db_path: str | None = None
) -> int:
    """Guarda periodos de silencio de voz: dicts con t_inicio, t_fin, detector y umbral_s."""
    rows = [
        (sesion_id, float(p["t_inicio"]), float(p["t_fin"]),
         round(float(p["t_fin"]) - float(p["t_inicio"]), 3), p.get("detector", ""), p.get("umbral_s"))
        for p in periods if float(p["t_fin"]) >= float(p["t_inicio"])
    ]
    if not rows:
        return 0
    async with get_db_connection(db_path) as db:
        await db.executemany(
            "INSERT INTO Periodos_Silencio (sesion_id, t_inicio, t_fin, duracion_s, detector, umbral_s) "
            "VALUES (?, ?, ?, ?, ?, ?);",
            rows,
        )
        await db.commit()
    return len(rows)


async def get_silence_periods(sesion_id: str, db_path: str | None = None) -> List[Dict[str, Any]]:
    async with get_db_connection(db_path) as db:
        async with db.execute(
            "SELECT * FROM Periodos_Silencio WHERE sesion_id = ? ORDER BY t_inicio ASC;", (sesion_id,)
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def save_resource_sample(
    sesion_id: str, timestamp: float, cpu_pct: float, ram_mb: float, db_path: str | None = None
) -> None:
    async with get_db_connection(db_path) as db:
        await db.execute(
            "INSERT INTO Metricas_Recursos (sesion_id, timestamp, cpu_pct, ram_mb) VALUES (?, ?, ?, ?);",
            (sesion_id, float(timestamp), float(cpu_pct), float(ram_mb)),
        )
        await db.commit()


async def get_resource_samples(sesion_id: str, db_path: str | None = None) -> List[Dict[str, Any]]:
    async with get_db_connection(db_path) as db:
        async with db.execute(
            "SELECT * FROM Metricas_Recursos WHERE sesion_id = ? ORDER BY timestamp ASC;", (sesion_id,)
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def get_chat_stats(sesion_id: str, db_path: str | None = None) -> Dict[str, int]:
    """Mensajes del chat y autores únicos (seudónimos) de una sesión."""
    async with get_db_connection(db_path) as db:
        async with db.execute(
            "SELECT COUNT(*) AS total, COUNT(DISTINCT autor) AS autores FROM Log_Chat WHERE sesion_id = ?;",
            (sesion_id,),
        ) as cursor:
            row = await cursor.fetchone()
    return {"mensajes_chat": int(row["total"] or 0), "autores_unicos": int(row["autores"] or 0)}


async def delete_session_data(sesion_id: str, db_path: str | None = None) -> Dict[str, int]:
    """Borra todos los datos de una sesión (chat, transcripción, silencios, sugerencias, recursos)."""
    deleted: Dict[str, int] = {}
    async with get_db_connection(db_path) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            cursor = await db.execute(
                "DELETE FROM Validacion_Desempeno_IA WHERE sugerencia_id IN "
                "(SELECT id FROM Registro_Sugerencias_LLM WHERE sesion_id = ?);",
                (sesion_id,),
            )
            deleted["Validacion_Desempeno_IA"] = cursor.rowcount or 0
            for table in ("Registro_Sugerencias_LLM", "Log_Chat", "Transcripcion_Segmentos",
                          "Periodos_Silencio", "Metricas_Recursos", "Sesiones"):
                cursor = await db.execute(f"DELETE FROM {table} WHERE sesion_id = ?;", (sesion_id,))
                deleted[table] = cursor.rowcount or 0
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return deleted


async def get_cached_llm_suggestion(
    categoria: str, exclude_texts: Optional[List[str]] = None, db_path: str | None = None
) -> Optional[str]:
    """Respaldo «cache»: una sugerencia generada antes por el LLM (no del banco semilla)."""
    excludes = [t for t in (exclude_texts or []) if t]
    not_in = f"AND texto NOT IN ({', '.join('?' for _ in excludes)})" if excludes else ""
    sql = (
        "SELECT texto FROM Sugerencias_Cache_Local "
        "WHERE fuente <> 'semilla' AND tipo_sugerencia = 'continuar_hablando' "
        f"AND (categoria = ? OR categoria = 'gaming_general') {not_in} "
        "ORDER BY veces_usada ASC, RANDOM() LIMIT 1;"
    )
    async with get_db_connection(db_path) as db:
        async with db.execute(sql, (categoria, *excludes)) as cursor:
            row = await cursor.fetchone()
    return row["texto"] if row else None
