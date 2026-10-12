"""Logging configuration for Realtime Streamer Helper."""

import logging
import sys


def setup_logger(name: str = "streamer_helper", level: int = logging.INFO) -> logging.Logger:
    """Configura y retorna un logger unificado para la aplicación.
    
    Evita la duplicación de handlers y proporciona un formato limpio y legible.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)

    if not logger.handlers:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        formatter = logging.Formatter(
            fmt="[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    return logger


logger = setup_logger()
