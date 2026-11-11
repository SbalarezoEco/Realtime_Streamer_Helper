"""Lectura del chat de YouTube Live con pytchat (biblioteca no oficial, sin cuota de API).

El chat es contexto COMPLEMENTARIO: el sistema funciona igual si está vacío o caído. El estado
(`chat_ok` / `chat_caido` / `sin_chat`) se muestra en el panel y se guarda en la sesión.
Los autores se guardan con seudónimo (HMAC con sal local) y los mensajes del propio creador
(`isChatOwner`) se excluyen del contexto y del registro.
"""

import re
import asyncio
from typing import Optional, Dict, Any
import pytchat

from app.core.logging_config import logger
from app.core.state import AppStateManager
from app.core.privacy import pseudonymize
from app.db.crud import get_user_config, save_chat_message, update_session

CHAT_OK = "chat_ok"
CHAT_CAIDO = "chat_caido"
SIN_CHAT = "sin_chat"
CONECTANDO = "conectando"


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
        self._salt: str = ""
        self.last_error: str = ""

    async def _set_status(self, status: str, message: str = "") -> None:
        """Actualiza el estado del chat, lo guarda en la sesión activa y avisa al panel."""
        previous = self.state.chat_status
        if status == CHAT_CAIDO and previous != CHAT_CAIDO:
            self.state.chat_drop_count += 1
        self.state.chat_status = status
        self.state.is_chat_connected = status == CHAT_OK
        if self.state.is_session_active and self.state.session_id:
            try:
                await update_session(
                    self.state.session_id, chat_estado=status, chat_caidas=self.state.chat_drop_count
                )
            except Exception as db_err:
                logger.debug(f"No se pudo guardar el estado del chat: {db_err}")
        try:
            await self.ws_manager.broadcast_to_dashboards({
                "event": "chat_status",
                "connected": status == CHAT_OK,
                "estado": status,
                "video_id": self.video_id or "",
                "message": message,
            })
        except Exception:
            pass

    async def handle_item(self, item: Any) -> Optional[Dict[str, Any]]:
        """Procesa un mensaje de pytchat. Devuelve lo registrado (None si se descartó)."""
        author = getattr(item, "author", None)
        author_name = getattr(author, "name", "") or "Desconocido"
        message_text = getattr(item, "message", "") or ""
        if not message_text:
            return None
        is_owner = getattr(author, "isChatOwner", False) is True
        if is_owner:
            # Mensajes del propio creador: solo se muestran en el panel, no son contexto ni se guardan
            await self.ws_manager.broadcast_to_dashboards({
                "event": "chat_message", "autor": author_name, "texto": message_text,
                "es_creador": True, "timestamp": getattr(item, "datetime", ""),
            })
            return None
        pseudo = pseudonymize(author_name, self._salt)
        await self.state.add_chat_message(pseudo, message_text)
        # El panel local muestra el nombre visible en vivo; no se guarda en ningún sitio
        await self.ws_manager.broadcast_to_dashboards({
            "event": "chat_message", "autor": author_name, "seudonimo": pseudo, "texto": message_text,
            "timestamp": getattr(item, "datetime", ""),
        })
        if self.state.is_session_active and self.state.session_id:
            try:
                await save_chat_message(sesion_id=self.state.session_id, autor=pseudo, texto=message_text)
            except Exception as db_err:
                logger.error(f"Error al guardar mensaje en SQLite: {db_err}")
        return {"autor": pseudo, "texto": message_text}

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
        self.state.youtube_video_id = ""
        await self._set_status(SIN_CHAT, "Chat desconectado.")

        logger.info(f"Escucha de chat detenida para: {stopped_id}")
        return {"success": True, "message": "Chat de YouTube desconectado exitosamente."}

    async def _listen_loop(self, video_id: str) -> None:
        """Bucle no bloqueante que extrae mensajes de pytchat. Si falla, la app sigue sin chat."""
        try:
            try:
                self._salt = (await get_user_config()).sal_seudonimo
            except Exception:
                self._salt = ""
            await self._set_status(CONECTANDO, "Conectando al chat de YouTube Live...")
            self._chat = await asyncio.to_thread(pytchat.create, video_id=video_id)
            await self._set_status(CHAT_OK, "Conectado al chat de YouTube Live.")
            logger.info(f"Conexión establecida con pytchat para {video_id}.")

            while self._running:
                is_alive = await asyncio.to_thread(self._chat.is_alive)
                if not is_alive:
                    logger.warning(f"El chat de {video_id} no está activo; el sistema sigue sin chat.")
                    await self._set_status(
                        CHAT_CAIDO, "El chat no responde o el directo terminó. Las sugerencias siguen sin chat."
                    )
                    break
                data = await asyncio.to_thread(self._chat.get)
                for item in (data.items if data else []):
                    await self.handle_item(item)
                await asyncio.sleep(1.0)

        except asyncio.CancelledError:
            logger.info(f"Tarea de escucha de chat cancelada para {video_id}.")
        except Exception as exc:
            self.last_error = str(exc)
            logger.error(f"Error en el chat de YouTube ({video_id}): {exc}. El sistema sigue sin chat.")
            await self._set_status(CHAT_CAIDO, f"Error en el chat: {exc}. Las sugerencias siguen sin chat.")
        finally:
            self._running = False
            self.state.is_chat_connected = False
            if self._chat:
                try:
                    self._chat.terminate()
                except Exception:
                    pass
                self._chat = None
