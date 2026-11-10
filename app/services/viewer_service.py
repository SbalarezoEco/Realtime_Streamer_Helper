"""Lectura periódica de espectadores en vivo de YouTube sin API key ni cuota de Google.

Fuente: el mismo endpoint interno que usa la página de YouTube para refrescar el contador
«X usuarios viéndolo ahora» (`youtubei/v1/updated_metadata`). Casos contemplados:
- En directo con contador visible  -> número real.
- En directo con contador oculto   -> sin número (se avisa en el panel).
- Directo terminado / aún no empieza -> sin número (el total de visualizaciones NO se usa).
  Oculto, terminado y no disponible ponen el contador a 0 (modo solo) aunque sea el mismo video.
- Error de red -> se conserva el último valor del mismo video y se avisa (fallo transitorio).
"""

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import httpx

from app.core.logging_config import logger
from app.core.state import AppStateManager

YOUTUBE_METADATA_URL = "https://www.youtube.com/youtubei/v1/updated_metadata?prettyPrint=false"
YOUTUBE_CLIENT = {"clientName": "WEB", "clientVersion": "2.20250101.00.00", "hl": "es", "gl": "US"}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)

Fetcher = Callable[[str], Awaitable[Dict[str, Any]]]


def parse_viewer_payload(data: Dict[str, Any]) -> Tuple[Optional[int], str, str]:
    """(espectadores | None, estado, mensaje) a partir de la respuesta de YouTube."""
    actions = data.get("actions") if isinstance(data, dict) else None
    renderer = None
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        viewership = action.get("updateViewershipAction")
        if isinstance(viewership, dict):
            renderer = ((viewership.get("viewCount") or {}).get("videoViewCountRenderer")) or {}
            break
    if renderer is None:
        return None, "no_disponible", "YouTube no devolvió el contador (video privado, borrado o ID incorrecto). Se usa el modo solo."

    if renderer.get("isLive") is not True:
        return None, "terminado", "El video no está en directo (terminó o todavía no empieza). Se usa el modo solo."

    raw = str(renderer.get("originalViewCount") or "").strip()
    if raw.isdigit():
        return int(raw), "ok", ""
    return None, "oculto", "El canal oculta el número de espectadores. Se usa el modo solo."


async def _default_fetch(video_id: str) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": USER_AGENT}) as client:
        response = await client.post(
            YOUTUBE_METADATA_URL,
            json={"context": {"client": YOUTUBE_CLIENT}, "videoId": video_id},
        )
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}


class ViewerCountService:
    """Consulta los espectadores del directo conectado cada `interval_seconds`."""

    def __init__(
        self,
        state_manager: AppStateManager,
        ws_manager: Optional[Any] = None,
        interval_seconds: float = 60.0,
        fetcher: Optional[Fetcher] = None,
    ):
        self.state = state_manager
        self._ws_manager = ws_manager
        self.interval_seconds = interval_seconds
        self._fetch = fetcher or _default_fetch
        self.video_id: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        # Serializa el ciclo completo inicio/parada: sin esto, dos `start()` concurrentes
        # esperan la cancelación de la misma tarea y una de las nuevas queda huérfana.
        self._lifecycle_lock = asyncio.Lock()
        # Generación activa: cada inicio/parada la incrementa y las lecturas de una
        # generación anterior se descartan (no tocan el estado ni se publican).
        self._generation = 0

    @property
    def ws_manager(self):
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, video_id: str) -> None:
        """Empieza a leer espectadores de este video (si era otro, se olvida el valor anterior)."""
        async with self._lifecycle_lock:
            if self.is_running and self.video_id == video_id:
                return
            await self._stop_locked()
            if video_id != self.state.viewers_video_id:
                self.state.reset_viewers()
            self.video_id = video_id
            self.state.set_viewers(video_id, None, "esperando", "Leyendo espectadores de YouTube...")
            self._task = asyncio.create_task(self._loop(video_id, self._generation))

    async def stop(self, reset: bool = True) -> None:
        async with self._lifecycle_lock:
            await self._stop_locked()
            if reset:
                self.state.reset_viewers()
                await self._broadcast()

    async def _stop_locked(self) -> None:
        """Invalida la generación activa y cancela su tarea. Requiere `_lifecycle_lock`."""
        # Primero se invalida: aunque la tarea termine una lectura antes de cancelarse,
        # su resultado ya pertenece a una generación vieja y se descarta.
        self._generation += 1
        self.video_id = None
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def poll_once(self, video_id: str, generation: Optional[int] = None) -> Dict[str, Any]:
        """Una lectura. Nunca lanza: los fallos quedan reflejados en el estado.

        `generation` la pasa el bucle; una lectura manual toma la generación vigente al
        empezar. Si al terminar ya no es la activa (hubo inicio/parada) o el video activo
        es otro, el resultado se descarta sin tocar el estado ni publicarlo.
        """
        if generation is None:
            generation = self._generation
        try:
            data = await self._fetch(video_id)
            count, status, message = parse_viewer_payload(data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            count, status = None, "error"
            message = f"No se pudo leer el contador de YouTube ({exc.__class__.__name__}). Se mantiene el último valor."
        if not self._is_current(video_id, generation):
            return self.state.get_viewers_summary()
        self.state.set_viewers(video_id, count, status, message)
        summary = self.state.get_viewers_summary()
        await self._broadcast(summary)
        return summary

    def _is_current(self, video_id: str, generation: int) -> bool:
        if generation != self._generation:
            return False
        # Sin bucle activo (lectura manual) se acepta; con bucle, solo si es su video.
        return self.video_id in (None, video_id)

    async def _loop(self, video_id: str, generation: int) -> None:
        try:
            while self._generation == generation:
                await self.poll_once(video_id, generation)
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error(f"Lectura de espectadores detenida por un error inesperado: {exc}")

    async def _broadcast(self, summary: Optional[Dict[str, Any]] = None) -> None:
        try:
            await self.ws_manager.broadcast_to_dashboards({
                "event": "espectadores",
                "viewers": summary or self.state.get_viewers_summary(),
            })
        except Exception as ws_err:
            logger.debug(f"No se pudo emitir el contador de espectadores: {ws_err}")
