"""SQL DDL definitions and Pydantic representations for database entities."""

from datetime import datetime
from typing import Optional, Literal
from pydantic import BaseModel, Field


# ==============================================================================
# Definiciones DDL (Data Definition Language) para SQLite
# ==============================================================================

CREATE_TABLE_CONFIGURACION = """
CREATE TABLE IF NOT EXISTS Configuracion_Usuario (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    api_key TEXT DEFAULT '',
    tiempo_inactividad_chat INTEGER DEFAULT 45,
    tiempo_inactividad_voz INTEGER DEFAULT 15,
    modelo_llm TEXT DEFAULT 'gemini-2.5-flash',
    modo_audio TEXT DEFAULT 'performance',
    audio_device_id TEXT DEFAULT '',
    umbral_ruido REAL DEFAULT 0.015,
    cooldown_segundos INTEGER DEFAULT 75,
    idioma TEXT DEFAULT 'es',
    auto_finalizar_stream INTEGER DEFAULT 0,
    sonido_notificacion INTEGER DEFAULT 1,
    categoria_stream TEXT DEFAULT 'gaming_general',
    titulo_stream TEXT DEFAULT '',
    detector_voz TEXT DEFAULT 'silero',
    vad_respaldo_rms INTEGER DEFAULT 1,
    whisper_modelo TEXT DEFAULT 'base',
    buffer_transcripcion_segundos INTEGER DEFAULT 150,
    chat_contexto_n INTEGER DEFAULT 10,
    llm_temperatura REAL DEFAULT 0.7,
    llm_max_tokens INTEGER DEFAULT 300,
    llm_un_solo_proveedor INTEGER DEFAULT 1,
    informe_enviar_transcripcion INTEGER DEFAULT 1,
    sal_seudonimo TEXT DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_TABLE_LOG_CHAT = """
CREATE TABLE IF NOT EXISTS Log_Chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sesion_id TEXT NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    autor TEXT NOT NULL,
    texto TEXT NOT NULL
);
"""

CREATE_INDEX_LOG_CHAT_SESION = """
CREATE INDEX IF NOT EXISTS idx_log_chat_sesion ON Log_Chat (sesion_id, timestamp);
"""

CREATE_TABLE_SUGERENCIAS = """
CREATE TABLE IF NOT EXISTS Registro_Sugerencias_LLM (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sesion_id TEXT NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    espectadores INTEGER DEFAULT 0,
    texto_sugerencia TEXT NOT NULL,
    tokens_usados INTEGER DEFAULT 0,
    tipo_sugerencia TEXT DEFAULT 'ancla_narrativa',
    fuente TEXT DEFAULT '',
    proveedor TEXT DEFAULT '',
    modelo TEXT DEFAULT ''
);
"""

# Columnas de registro del estudio que se agregan a Registro_Sugerencias_LLM (también por migración).
# Las marcas de tiempo son epoch en segundos (reloj de pared, con decimales).
SUGERENCIAS_STUDY_COLUMNS = [
    ("condicion", "TEXT DEFAULT ''"),
    ("t_inicio_silencio", "REAL"),
    ("t_gatillo", "REAL"),
    ("t_solicitud_llm", "REAL"),
    ("t_respuesta_llm", "REAL"),
    ("t_emitida", "REAL"),
    ("t_visible", "REAL"),
    ("umbral_silencio_s", "REAL"),
    ("cooldown_s", "REAL"),
    ("palabras_transcripcion", "INTEGER DEFAULT 0"),
    ("mensajes_chat_contexto", "INTEGER DEFAULT 0"),
    ("error_llm", "TEXT DEFAULT ''"),
]

CREATE_INDEX_SUGERENCIAS_SESION = """
CREATE INDEX IF NOT EXISTS idx_sugerencias_sesion ON Registro_Sugerencias_LLM (sesion_id, timestamp);
"""

CREATE_TABLE_VALIDACIONES = """
CREATE TABLE IF NOT EXISTS Validacion_Desempeno_IA (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sugerencia_id INTEGER NOT NULL,
    texto_transcrito TEXT DEFAULT '',
    score_similitud REAL DEFAULT 0.0,
    estado TEXT DEFAULT 'Pendiente',
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(sugerencia_id) REFERENCES Registro_Sugerencias_LLM(id) ON DELETE CASCADE
);
"""

CREATE_INDEX_VALIDACIONES_SUGERENCIA = """
CREATE INDEX IF NOT EXISTS idx_validaciones_sugerencia ON Validacion_Desempeno_IA (sugerencia_id);
"""

CREATE_TABLE_CACHE_SUGERENCIAS = """
CREATE TABLE IF NOT EXISTS Sugerencias_Cache_Local (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    categoria TEXT DEFAULT 'gaming_general',
    tipo_sugerencia TEXT NOT NULL,
    texto TEXT NOT NULL UNIQUE,
    fuente TEXT DEFAULT 'semilla',
    veces_usada INTEGER DEFAULT 0,
    ultimo_uso TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_INDEX_CACHE_CATEGORIA_TIPO = """
CREATE INDEX IF NOT EXISTS idx_cache_categoria_tipo ON Sugerencias_Cache_Local (categoria, tipo_sugerencia);
"""

CREATE_TABLE_PROVEEDORES_IA = """
CREATE TABLE IF NOT EXISTS Proveedores_IA (
    proveedor TEXT PRIMARY KEY,
    posicion INTEGER NOT NULL,
    habilitado INTEGER DEFAULT 1,
    api_key TEXT DEFAULT '',
    modelo TEXT DEFAULT '',
    pausa_hasta REAL DEFAULT 0,
    pausa_tipo TEXT DEFAULT '',
    pausa_detalle TEXT DEFAULT '',
    clave_borrada INTEGER DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_TABLE_SESIONES = """
CREATE TABLE IF NOT EXISTS Sesiones (
    sesion_id TEXT PRIMARY KEY,
    condicion TEXT NOT NULL CHECK (condicion IN ('A', 'B')),
    inicio REAL NOT NULL,
    fin REAL,
    duracion_s REAL,
    umbral_silencio_s REAL,
    cooldown_s REAL,
    detector_voz TEXT DEFAULT '',
    whisper_modelo TEXT DEFAULT '',
    buffer_transcripcion_s INTEGER,
    chat_contexto_n INTEGER,
    proveedor TEXT DEFAULT '',
    modelo TEXT DEFAULT '',
    llm_temperatura REAL,
    llm_max_tokens INTEGER,
    categoria TEXT DEFAULT '',
    titulo TEXT DEFAULT '',
    chat_estado TEXT DEFAULT 'sin_chat',
    chat_caidas INTEGER DEFAULT 0
);
"""

CREATE_TABLE_TRANSCRIPCION = """
CREATE TABLE IF NOT EXISTS Transcripcion_Segmentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sesion_id TEXT NOT NULL,
    t_inicio REAL NOT NULL,
    t_fin REAL NOT NULL,
    texto TEXT NOT NULL,
    duracion_audio_s REAL DEFAULT 0,
    tiempo_transcripcion_ms REAL DEFAULT 0,
    modelo TEXT DEFAULT ''
);
"""

CREATE_INDEX_TRANSCRIPCION_SESION = """
CREATE INDEX IF NOT EXISTS idx_transcripcion_sesion ON Transcripcion_Segmentos (sesion_id, t_inicio);
"""

CREATE_TABLE_SILENCIOS = """
CREATE TABLE IF NOT EXISTS Periodos_Silencio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sesion_id TEXT NOT NULL,
    t_inicio REAL NOT NULL,
    t_fin REAL NOT NULL,
    duracion_s REAL NOT NULL,
    detector TEXT DEFAULT '',
    umbral_s REAL
);
"""

CREATE_INDEX_SILENCIOS_SESION = """
CREATE INDEX IF NOT EXISTS idx_silencios_sesion ON Periodos_Silencio (sesion_id, t_inicio);
"""

CREATE_TABLE_RECURSOS = """
CREATE TABLE IF NOT EXISTS Metricas_Recursos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sesion_id TEXT NOT NULL,
    timestamp REAL NOT NULL,
    cpu_pct REAL,
    ram_mb REAL
);
"""

CREATE_INDEX_RECURSOS_SESION = """
CREATE INDEX IF NOT EXISTS idx_recursos_sesion ON Metricas_Recursos (sesion_id, timestamp);
"""

ALL_TABLE_STATEMENTS = [
    CREATE_TABLE_CONFIGURACION,
    CREATE_TABLE_LOG_CHAT,
    CREATE_INDEX_LOG_CHAT_SESION,
    CREATE_TABLE_SUGERENCIAS,
    CREATE_INDEX_SUGERENCIAS_SESION,
    CREATE_TABLE_VALIDACIONES,
    CREATE_INDEX_VALIDACIONES_SUGERENCIA,
    CREATE_TABLE_CACHE_SUGERENCIAS,
    CREATE_INDEX_CACHE_CATEGORIA_TIPO,
    CREATE_TABLE_PROVEEDORES_IA,
    CREATE_TABLE_SESIONES,
    CREATE_TABLE_TRANSCRIPCION,
    CREATE_INDEX_TRANSCRIPCION_SESION,
    CREATE_TABLE_SILENCIOS,
    CREATE_INDEX_SILENCIOS_SESION,
    CREATE_TABLE_RECURSOS,
    CREATE_INDEX_RECURSOS_SESION,
]


# ==============================================================================
# Modelos Pydantic para tipado estricto en la aplicación
# ==============================================================================

class UserConfigModel(BaseModel):
    """Modelo de datos para la configuración del usuario."""
    id: Optional[int] = None
    api_key: str = ""
    tiempo_inactividad_chat: int = 45
    tiempo_inactividad_voz: int = 15
    modelo_llm: str = "gemini-2.5-flash"
    modo_audio: Literal["performance", "transcription"] = "performance"
    audio_device_id: str = ""
    umbral_ruido: float = 0.015
    cooldown_segundos: int = 75
    idioma: str = "es"
    auto_finalizar_stream: bool = False
    sonido_notificacion: bool = True
    categoria_stream: str = "gaming_general"
    titulo_stream: str = ""
    detector_voz: Literal["silero", "rms"] = "silero"
    vad_respaldo_rms: bool = True
    whisper_modelo: Literal["base", "small"] = "base"
    buffer_transcripcion_segundos: int = 150
    chat_contexto_n: int = 10
    llm_temperatura: float = 0.7
    llm_max_tokens: int = 300
    llm_un_solo_proveedor: bool = True
    informe_enviar_transcripcion: bool = True
    sal_seudonimo: str = ""
    updated_at: Optional[datetime] = None


class ProviderConfigModel(BaseModel):
    """Configuración guardada de un proveedor de IA (la clave nunca sale por la API)."""
    proveedor: str
    posicion: int
    habilitado: bool = True
    api_key: str = ""
    modelo: str = ""
    pausa_hasta: float = 0.0
    pausa_tipo: str = ""
    pausa_detalle: str = ""


class ChatMessageModel(BaseModel):
    """Modelo para un mensaje individual interceptado de YouTube Live."""
    id: Optional[int] = None
    sesion_id: str
    timestamp: Optional[datetime] = None
    autor: str
    texto: str


class SuggestionModel(BaseModel):
    """Modelo para una sugerencia emitida hacia OBS (IA, caché o banco semilla)."""
    id: Optional[int] = None
    sesion_id: str
    timestamp: Optional[datetime] = None
    espectadores: int = 0
    texto_sugerencia: str
    tokens_usados: int = 0
    tipo_sugerencia: str = "ancla_narrativa"
    fuente: str = ""
    proveedor: str = ""
    modelo: str = ""
    condicion: str = ""
    t_inicio_silencio: Optional[float] = None
    t_gatillo: Optional[float] = None
    t_solicitud_llm: Optional[float] = None
    t_respuesta_llm: Optional[float] = None
    t_emitida: Optional[float] = None
    t_visible: Optional[float] = None
    umbral_silencio_s: Optional[float] = None
    cooldown_s: Optional[float] = None
    palabras_transcripcion: int = 0
    mensajes_chat_contexto: int = 0
    error_llm: str = ""


class ValidationModel(BaseModel):
    """Correspondencia estimada (léxica) entre la sugerencia y lo que dijo el creador después.

    No mide si la sugerencia se usó: eso lo dice la revisión del creador (CSV de revisión).
    `score_similitud` guarda el valor de correspondencia estimada (0-1).
    """
    id: Optional[int] = None
    sugerencia_id: int
    texto_transcrito: str = ""
    score_similitud: float = 0.0
    estado: Literal["Correspondencia alta", "Correspondencia baja", "Pendiente"] = "Pendiente"
    timestamp: Optional[datetime] = None
