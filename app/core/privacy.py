"""Privacidad: seudónimos de autores del chat y descripción de lo que se envía al proveedor."""

import hashlib
import hmac

PSEUDONYM_PREFIX = "esp_"

# Lo único que sale del equipo hacia el proveedor de IA en cada disparo (se muestra en /config)
DATA_SENT_TO_PROVIDER = [
    "Transcripción reciente de tu voz (solo texto, los últimos minutos configurados)",
    "Últimos mensajes del chat, con el autor seudonimizado (nunca el nombre visible)",
    "Categoría y título del stream",
    "Las últimas 3 sugerencias de la sesión, para que no se repitan",
]
# Al pedir el informe de cierre (una llamada por informe, no en cada disparo)
REPORT_TRANSCRIPT_SENT = (
    "Al generar el informe de cierre: un extracto de la transcripción de la sesión (hasta {max_words} "
    "palabras repartidas a lo largo de la sesión) para listar los temas tratados. {estado}"
)
DATA_NEVER_SENT = [
    "Audio (se transcribe en tu PC con faster-whisper y no se guarda en disco)",
    "Nombres visibles de los espectadores",
    "Tus claves de API (solo viajan en la cabecera de autenticación del propio proveedor)",
]


def pseudonymize(author: str, salt: str) -> str:
    """Seudónimo estable por sesión de instalación: HMAC-SHA256(sal local, nombre) recortado.

    La sal vive solo en la base local, así que el seudónimo no se puede revertir desde fuera.
    """
    name = (author or "").strip()
    if not name:
        return f"{PSEUDONYM_PREFIX}anonimo"
    digest = hmac.new((salt or "").encode("utf-8"), name.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{PSEUDONYM_PREFIX}{digest[:10]}"
