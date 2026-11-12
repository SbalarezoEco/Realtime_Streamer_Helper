"""Entrypoint script for launching the Realtime Streamer Helper application."""

# Usa el almacén de certificados del sistema (Windows) para HTTPS. Sin esto, un antivirus que
# inspecciona HTTPS (p. ej. Kaspersky) hace fallar las llamadas a los proveedores con
# CERTIFICATE_VERIFY_FAILED, porque httpx solo confía en certifi.
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

import uvicorn
from app.core.config import get_settings
from app.core.logging_config import logger


def main():
    settings = get_settings()
    logger.info("=====================================================")
    logger.info("🚀 Iniciando Realtime Streamer Helper")
    logger.info(f"📍 Panel de Control: http://{settings.host}:{settings.port}/config")
    logger.info(f"📺 Widget OBS:      http://{settings.host}:{settings.port}/widget")
    logger.info("=====================================================")

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
        log_level="info"
    )


if __name__ == "__main__":
    main()
