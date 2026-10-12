"""YouTube Live Chat interception service using pytchat with non-blocking async loops."""

import re
import asyncio
from typing import Optional, Dict, Any
import pytchat

from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.db.crud import save_chat_message


def extract_video_id(url_or_id: str) -> str:
    """Extrae y valida el Video ID de 11 caracteres desde URLs de YouTube o ID crudo.
    
    Soporta formatos estándar, cortos, directos (/live/) y limpia parámetros de query.
    Arroja ValueError con explicaciones claras para usuarios no técnicos.
    """
    if not url_or_id or not isinstance(url_or_id, str):
        raise ValueError("Debes ingresar una URL o un ID de video de YouTube.")

    cleaned = url_or_id.strip()

    # Detección de error común: Enlace a canal de YouTube en vez de video en vivo
    if "/@" in cleaned or "/channel/" in cleaned or "/c/" in cleaned or "/user/" in cleaned:
        raise ValueError(
            "Has introducido el enlace de un canal de YouTube. "
            "Debes ingresar el enlace directo de la transmisión en vivo (ej: https://www.youtube.com/watch?v=... o https://youtu.be/...)."
        )

    # Si ya es un ID de 11 caracteres alfanuméricos directos
    if re.fullmatch(r"^[a-zA-Z0-9_-]{11}$", cleaned):
        return cleaned

    # Expresiones regulares para diferentes variantes de URLs
    patterns = [
        r"(?:v=|\/v\/|\/embed\/|\/live\/)([a-zA-Z0-9_-]{11})",
        r"(?:youtu\.be\/)([a-zA-Z0-9_-]{11})",
    ]

    for pattern in patterns:
        match = re.search(pattern, cleaned)
        if match:
            return match.group(1)

    raise ValueError(
        "No se pudo extraer el ID del video. Por favor verifica que la URL de YouTube sea válida."
    )


class YouTubeChatService:
    """Servicio para interceptar el chat de YouTube Live de forma no bloqueante."""

    def __init__(self, state_manager: AppStateManager, ws_manager: Optional[Any] = None):
        self.state = state_manager
        self._ws_manager = ws_manager
        self.video_id: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self._chat: Optional[pytchat.LiveChat] = None

    @property
    def ws_manager(self):
        """Obtiene la instancia del gestor de WebSockets de forma desacoplada."""
        if self._ws_manager is None:
            from app.api.websockets import ws_manager
            self._ws_manager = ws_manager
        return self._ws_manager

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    async def start(self, video_id_or_url: str) -> Dict[str, Any]:
        """Inicia la captura asíncrona del chat de YouTube Live."""
        target_video_id = extract_video_id(video_id_or_url)

        if self.is_running:
            if self.video_id == target_video_id:
                return {
                    "success": True,
                    "message": f"Ya conectado al chat de la transmisión ({target_video_id}).",
                    "video_id": target_video_id
                }
            # Si era otro video, detener el anterior
            await self.stop()

        self.video_id = target_video_id
        self._running = True
        self.state.youtube_video_id = target_video_id
        self._task = asyncio.create_task(self._listen_loop(target_video_id))
        logger.info(f"Iniciada tarea de escucha de chat para video ID: {target_video_id}")

        return {
            "success": True,
            "message": f"Conectando al chat de YouTube en vivo ({target_video_id})...",
            "video_id": target_video_id
        }

    async def stop(self) -> Dict[str, Any]:
        """Detiene la captura de chat y libera recursos."""
        self._running = False
        stopped_id = self.video_id

        if self._chat:
            try:
                self._chat.terminate()
            except Exception as e:
                logger.debug(f"Error al terminar pytchat: {e}")
            self._chat = None

        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

        self._task = None
        self.video_id = None
        self.state.is_chat_connected = False
        self.state.youtube_video_id = ""

        # Notificar al dashboard sobre la desconexión
        await self.ws_manager.broadcast_to_dashboards({
            "event": "chat_status",
            "connected": False,
            "video_id": "",
            "message": "Chat desconectado."
        })

        logger.info(f"Escucha de chat detenida para: {stopped_id}")
        return {"success": True, "message": "Chat de YouTube desconectado exitosamente."}

    async def _listen_loop(self, video_id: str) -> None:
        """Bucle principal no bloqueante que extrae mensajes de pytchat."""
        try:
            # Crear la instancia de pytchat
            self._chat = await asyncio.to_thread(pytchat.create, video_id=video_id)
            self.state.is_chat_connected = True

            await self.ws_manager.broadcast_to_dashboards({
                "event": "chat_status",
                "connected": True,
                "video_id": video_id,
                "message": "Conectado al chat de YouTube Live."
            })

            logger.info(f"Conexión establecida con pytchat para {video_id}.")

            while self._running:
                is_alive = await asyncio.to_thread(self._chat.is_alive)
                if not is_alive:
                    logger.warning(f"La transmisión {video_id} no está en vivo o el chat ha finalizado.")
                    self.state.is_chat_connected = False
                    await self.ws_manager.broadcast_to_dashboards({
                        "event": "chat_status",
                        "connected": False,
                        "video_id": video_id,
                        "message": "La transmisión en vivo no está activa o el chat se ha cerrado."
                    })
                    break

                # Obtener mensajes en un hilo secundario para no bloquear el loop principal
                data = await asyncio.to_thread(self._chat.get)
                items = data.items if data else []

                for item in items:
                    author_name = getattr(item.author, "name", "Desconocido")
                    message_text = getattr(item, "message", "")

                    if not message_text:
                        continue

                    # 1. Actualizar la ventana deslizante y el temporizador en memoria
                    await self.state.add_chat_message(author_name, message_text)

                    # 2. Emitir el mensaje en tiempo real al panel web
                    await self.ws_manager.broadcast_to_dashboards({
                        "event": "chat_message",
                        "autor": author_name,
                        "texto": message_text,
                        "timestamp": getattr(item, "datetime", "")
                    })

                    # 3. Persistir en SQLite únicamente si hay sesión activa
                    if self.state.is_session_active and self.state.session_id:
                        try:
                            await save_chat_message(
                                sesion_id=self.state.session_id,
                                autor=author_name,
                                texto=message_text
                            )
                        except Exception as db_err:
                            logger.error(f"Error al guardar mensaje en SQLite: {db_err}")

                # Esperar 1 segundo antes de pedir el siguiente bloque de chat
                await asyncio.sleep(1.0)

        except asyncio.CancelledError:
            logger.info(f"Tarea de escucha de chat cancelada para {video_id}.")
        except Exception as exc:
            logger.error(f"Error crítico en el chat de YouTube ({video_id}): {exc}")
            self.state.is_chat_connected = False
            await self.ws_manager.broadcast_to_dashboards({
                "event": "chat_status",
                "connected": False,
                "video_id": video_id,
                "message": f"Error en la conexión del chat: {str(exc)}"
            })
        finally:
            self._running = False
            self.state.is_chat_connected = False
            if self._chat:
                try:
                    self._chat.terminate()
                except Exception:
                    pass
                self._chat = None
