"""Muestreo periódico de CPU y RAM del proceso, para comprobar que no afecta la transmisión."""

import asyncio
import time
from typing import Any, Dict, List, Optional

from app.core.logging_config import logger

try:
    import psutil
except ImportError:  # el monitor se desactiva sin romper la app
    psutil = None


class ResourceMonitor:
    def __init__(self, state_manager: Any, interval_seconds: float = 30.0, db_path: Optional[str] = None,
                 process: Any = None):
        self.state = state_manager
        self.interval_seconds = interval_seconds
        self.db_path = db_path
        self._process = process
        self._task: Optional[asyncio.Task] = None
        self.samples: List[Dict[str, float]] = []

    @property
    def available(self) -> bool:
        return self._process is not None or psutil is not None

    def _proc(self):
        if self._process is None and psutil is not None:
            self._process = psutil.Process()
            self._process.cpu_percent(None)  # la primera lectura siempre es 0: inicializa
        return self._process

    def sample(self) -> Optional[Dict[str, float]]:
        proc = self._proc()
        if proc is None:
            return None
        cpu = float(proc.cpu_percent(None))
        ram_mb = float(proc.memory_info().rss) / (1024 * 1024)
        data = {"timestamp": time.time(), "cpu_pct": round(cpu, 1), "ram_mb": round(ram_mb, 1)}
        self.samples.append(data)
        return data

    async def start(self) -> None:
        if not self.available:
            logger.warning("psutil no está instalado: no se registrará CPU/RAM.")
            return
        if self._task and not self._task.done():
            return
        self.samples = []
        self._proc()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.interval_seconds)
                data = self.sample()
                if not data:
                    continue
                logger.info(f"Recursos del proceso: CPU {data['cpu_pct']} %, RAM {data['ram_mb']} MB")
                if self.state.is_session_active and self.state.session_id:
                    try:
                        from app.db.crud import save_resource_sample
                        await save_resource_sample(
                            self.state.session_id, data["timestamp"], data["cpu_pct"], data["ram_mb"],
                            db_path=self.db_path,
                        )
                    except Exception as db_err:
                        logger.debug(f"No se pudo guardar la muestra de recursos: {db_err}")
        except asyncio.CancelledError:
            pass
