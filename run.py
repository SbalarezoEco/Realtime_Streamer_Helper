"""Entrypoint script for launching the Realtime Streamer Helper application."""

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
