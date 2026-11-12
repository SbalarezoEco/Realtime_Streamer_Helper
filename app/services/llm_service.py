"""Enrutador de IA sobre la capa de proveedores (Groq por defecto; Gemini, Claude y ChatGPT opcionales).

- Modo piloto (`single_provider=True`): se usa SOLO el primer proveedor activo con clave y su
  modelo, para que todas las sesiones usen el mismo proveedor y modelo. Si está en pausa o falla,
  no se salta a otro proveedor: quien llama recurre a caché o banco semilla.

- El orden, el interruptor, la clave y el modelo de cada proveedor se guardan en SQLite.
- Cada proveedor tiene su propia pausa según el tipo de fallo (no hay un circuito global).
- Una cadena prueba cada proveedor disponible como máximo una vez, con tiempo máximo por
  llamada y por cadena. Si todos fallan, quien llama usa caché local o banco semilla.
- Las claves nunca salen en respuestas ni en logs.
"""

import asyncio
import time
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

import httpx

from app.core.config import get_settings
from app.core.llm_catalog import DEFAULT_ORDER, PROVIDERS, normalize_order
from app.core.logging_config import logger
from app.services import llm_providers as lp

# --------------------------------------------------------------------------- pausas
MINUTE = 60.0
HOUR = 3600.0
MAX_PROVIDER_PAUSE = 8 * 24 * HOUR       # tope de seguridad (cuota semanal + margen)
MIN_LIMIT_PAUSE = 15.0                    # nunca reintentar un 429 antes de esto
CONFIG_PAUSE = 24 * HOUR                  # clave o modelo mal: hasta que se corrija
NO_BALANCE_PAUSE = HOUR                   # sin saldo: se vuelve a comprobar cada hora

PAUSE_LABELS = {
    lp.SATURADO: "Tráfico elevado",
    f"{lp.LIMITE}_minuto": "Límite por minuto",
    f"{lp.LIMITE}_5h": "Cuota de 5 h agotada",
    f"{lp.LIMITE}_diaria": "Cuota diaria agotada",
    f"{lp.LIMITE}_semanal": "Cuota semanal agotada",
    lp.LIMITE: "Límite de uso alcanzado",
    lp.SIN_SALDO: "Sin saldo o créditos",
    lp.CLAVE_INVALIDA: "Clave inválida",
    lp.MODELO: "Modelo no disponible",
    lp.RECHAZADA: "Petición rechazada",
    lp.RESPUESTA_INVALIDA: "Respuesta inválida",
    lp.RED: "Sin conexión",
}

# Pausas que solo se arreglan cambiando la configuración o probando la clave
CONFIG_PAUSE_TYPES = {lp.CLAVE_INVALIDA, lp.MODELO, lp.SIN_SALDO}


def _backoff(base: float, consecutive: int, cap: float) -> float:
    return min(base * (2 ** max(consecutive - 1, 0)), cap)


def compute_pause(error: lp.ProviderError, consecutive: int) -> float:
    """Segundos de pausa para un proveedor según el fallo.

    Se usa la espera que indique el proveedor. Sin esa pista, la pausa es corta y crece con los
    fallos seguidos (nunca se asumen horas o días sin evidencia).
    """
    hint = error.retry_after
    if error.kind == lp.LIMITE:
        if hint is not None:
            return min(max(hint, MIN_LIMIT_PAUSE), MAX_PROVIDER_PAUSE)
        long_window = error.window in ("5h", "diaria", "semanal")
        return _backoff(MINUTE, consecutive, HOUR if long_window else 15 * MINUTE)
    if error.kind == lp.SATURADO:
        if hint is not None:
            return min(max(hint, 5.0), 30 * MINUTE)
        return _backoff(2 * MINUTE, consecutive, 15 * MINUTE)
    if error.kind == lp.RED:
        return _backoff(30.0, consecutive, 5 * MINUTE)
    if error.kind == lp.RESPUESTA_INVALIDA:
        return _backoff(MINUTE, consecutive, 15 * MINUTE)
    if error.kind == lp.RECHAZADA:
        return _backoff(5 * MINUTE, consecutive, HOUR)
    if error.kind == lp.SIN_SALDO:
        return NO_BALANCE_PAUSE
    return CONFIG_PAUSE


def pause_type(error: lp.ProviderError) -> str:
    if error.kind == lp.LIMITE and error.window:
        return f"{lp.LIMITE}_{error.window}"
    return error.kind


# --------------------------------------------------------------------------- modelos de datos
@dataclass
class ProviderSettings:
    id: str
    position: int
    enabled: bool = True
    api_key: str = ""
    model: str = ""


@dataclass
class ProviderHealth:
    paused_until: float = 0.0          # epoch (reloj de pared) para sobrevivir reinicios
    pause_type: str = ""
    pause_detail: str = ""
    consecutive_failures: int = 0
    last_success_at: float = 0.0
    last_error: str = ""
    # Número de secuencia (LLMService._health_seq) del suceso que puso la pausa actual. Una petición
    # que salió antes de ese suceso no puede quitarla al terminar bien (su éxito es más antiguo).
    pause_seq: int = 0


@dataclass
class ChainResult:
    ok: bool
    text: str = ""
    data: Optional[Dict[str, Any]] = None
    provider: str = ""
    model: str = ""
    tokens: int = 0
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""


# persist(proveedor, pausa_hasta, tipo, detalle, *, api_key=..., modelo=...): solo debe escribir si
# la fila sigue teniendo esa clave y ese modelo (así un fallo antiguo no pausa una clave recién guardada).
PersistPause = Callable[..., Awaitable[None]]


class LLMService:
    """Enrutador compartido por el gatillo de sugerencias y el informe post-stream."""

    # Tiempos máximos por defecto (segundos)
    BATCH_CALL_TIMEOUT = 20.0
    BATCH_CHAIN_BUDGET = 45.0
    REPORT_CALL_TIMEOUT = 45.0
    REPORT_CHAIN_BUDGET = 120.0
    CHECK_TIMEOUT = 10.0

    def __init__(
        self,
        api_key: Optional[str] = None,
        providers: Optional[List[ProviderSettings]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        clock: Callable[[], float] = time.time,
    ):
        if providers is None:
            providers = self._providers_from_keys({"gemini": api_key}) if api_key is not None \
                else self._providers_from_settings()
        self._providers: List[ProviderSettings] = self._normalize(providers)
        self._health: Dict[str, ProviderHealth] = {pid: ProviderHealth() for pid in PROVIDERS}
        # Versión de la configuración (clave + modelo) de cada proveedor. Una petición recuerda la
        # versión con la que salió; si al volver ya es otra, su resultado no toca la salud nueva.
        self._config_version: Dict[str, int] = {pid: 0 for pid in PROVIDERS}
        # Reloj lógico de la salud: crece con cada pausa registrada (fallo o pausa restaurada de
        # SQLite). Cada petición anota su valor al salir; si al volver con éxito la pausa del
        # proveedor tiene un número mayor, esa pausa es posterior y el éxito no la borra.
        self._health_seq = 0
        self._transport = transport
        self._http_client: Optional[httpx.AsyncClient] = None
        self._clock = clock
        self._persist_pause: Optional[PersistPause] = None
        # Un único bloqueo para (a) cada cambio de salud junto con su escritura en SQLite y (b) cada
        # recarga desde SQLite (lectura + aplicación). Así una recarga nunca lee una pausa antigua
        # y la aplica después de que «Probar» o un éxito la hayan quitado y guardado.
        self._state_lock: Optional[asyncio.Lock] = None
        # Proveedores cuya última escritura de salud falló: SQLite va por detrás de la memoria y
        # una recarga no debe restaurar su pausa (la memoria manda hasta la próxima escritura buena).
        self._unsynced: Set[str] = set()
        self.last_response: Optional[Dict[str, Any]] = None
        # Parámetros de generación configurables (se sincronizan desde Configuracion_Usuario)
        self.single_provider: bool = False
        self.temperature: float = 0.7
        self.max_tokens: int = 300

    def apply_generation_settings(
        self, single_provider: Optional[bool] = None, temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> None:
        if single_provider is not None:
            self.single_provider = bool(single_provider)
        if temperature is not None:
            self.temperature = max(0.0, min(2.0, float(temperature)))
        if max_tokens is not None:
            self.max_tokens = max(32, min(4096, int(max_tokens)))

    # ------------------------------------------------------------------ configuración
    @staticmethod
    def _providers_from_keys(keys: Dict[str, Optional[str]]) -> List[ProviderSettings]:
        return [
            ProviderSettings(
                id=pid,
                position=index,
                enabled=True,
                api_key=(keys.get(pid) or "").strip(),
                model=PROVIDERS[pid].modelo_por_defecto,
            )
            for index, pid in enumerate(DEFAULT_ORDER)
        ]

    @classmethod
    def _providers_from_settings(cls) -> List[ProviderSettings]:
        settings = get_settings()
        return cls._providers_from_keys({
            "gemini": settings.gemini_api_key,
            "claude": settings.anthropic_api_key,
            "groq": settings.groq_api_key,
            "openai": settings.openai_api_key,
        })

    @staticmethod
    def _normalize(providers: List[ProviderSettings]) -> List[ProviderSettings]:
        by_id = {p.id: p for p in providers if p.id in PROVIDERS}
        ordered_ids = normalize_order([p.id for p in sorted(providers, key=lambda p: p.position)])
        result = []
        for index, pid in enumerate(ordered_ids):
            current = by_id.get(pid) or ProviderSettings(id=pid, position=index, model=PROVIDERS[pid].modelo_por_defecto)
            model = current.model if current.model in PROVIDERS[pid].modelos else PROVIDERS[pid].modelo_por_defecto
            result.append(ProviderSettings(
                id=pid, position=index, enabled=bool(current.enabled),
                api_key=(current.api_key or "").strip(), model=model,
            ))
        return result

    def _lock(self) -> asyncio.Lock:
        if self._state_lock is None:
            self._state_lock = asyncio.Lock()
        return self._state_lock

    async def reload_saved_configs(self, loader: Callable[[], Awaitable[List[Any]]]) -> None:
        """Lee la cola guardada y la aplica sin que ningún cambio de salud se cuele entre ambas.

        Las transiciones de salud (fallo, éxito, «Probar») cambian la memoria y la guardan dentro
        de este mismo bloqueo; por tanto, lo que la recarga lee de SQLite ya refleja la memoria.
        """
        async with self._lock():
            configs = await loader()
            if configs:
                self.apply_saved_configs(configs, restore_pauses=True)

    def set_pause_persistence(self, persist: Optional[PersistPause]) -> None:
        """Función async que guarda las pausas en SQLite (None = solo en memoria)."""
        self._persist_pause = persist

    def apply_saved_configs(self, configs: List[Any], restore_pauses: bool = True) -> None:
        """Reemplaza la configuración de una vez (lista de ProviderConfigModel de SQLite).

        Las cadenas en curso siguen con su copia; las nuevas usan esta.
        """
        new_providers = [
            ProviderSettings(
                id=c.proveedor, position=c.posicion, enabled=c.habilitado,
                api_key=c.api_key, model=c.modelo,
            )
            for c in configs
        ]
        old_by_id = {p.id: p for p in self._providers}
        self._providers = self._normalize(new_providers)
        for provider in self._providers:
            old = old_by_id.get(provider.id)
            if old and (old.api_key != provider.api_key or old.model != provider.model):
                self._reset_for_new_config(provider.id)
        if restore_pauses:
            for c in configs:
                if c.proveedor in self._unsynced:
                    continue  # SQLite no recibió el último cambio: su pausa puede estar caducada
                health = self._health.get(c.proveedor)
                if health and c.pausa_hasta and c.pausa_hasta > health.paused_until:
                    health.paused_until = c.pausa_hasta
                    health.pause_type = c.pausa_tipo
                    health.pause_detail = c.pausa_detalle
                    health.pause_seq = self._next_health_seq()

    def update_api_key(self, new_key: str, provider_id: str = "gemini") -> None:
        """Compatibilidad: cambia la clave de un proveedor en memoria."""
        for provider in self._providers:
            if provider.id == provider_id:
                if provider.api_key != (new_key or "").strip():
                    self._reset_for_new_config(provider_id)
                provider.api_key = (new_key or "").strip()

    def _reset_for_new_config(self, provider_id: str) -> None:
        """Clave o modelo nuevos: salud limpia y nueva versión (invalida peticiones en curso)."""
        self._health[provider_id] = ProviderHealth()
        self._config_version[provider_id] += 1
        self._unsynced.discard(provider_id)  # la fila se reescribió con la configuración nueva

    def _next_health_seq(self) -> int:
        self._health_seq += 1
        return self._health_seq

    def health_seq(self) -> int:
        """Valor actual del reloj de salud; se anota justo antes de enviar cada petición."""
        return self._health_seq

    def config_version(self, provider_id: str) -> int:
        return self._config_version.get(provider_id, 0)

    def _is_current(self, provider: ProviderSettings, version: int) -> bool:
        """¿Sigue vigente la clave/modelo con la que salió esta petición?"""
        if self._config_version.get(provider.id) != version:
            return False
        live = next((p for p in self._providers if p.id == provider.id), None)
        return live is not None and live.api_key == provider.api_key and live.model == provider.model

    @property
    def api_key(self) -> str:
        """Compatibilidad: clave de Gemini."""
        return next((p.api_key for p in self._providers if p.id == "gemini"), "")

    def get_order(self) -> List[str]:
        return [p.id for p in self._providers]

    # ------------------------------------------------------------------ estado
    def _is_paused(self, provider_id: str, now: Optional[float] = None) -> bool:
        now = self._clock() if now is None else now
        return self._health[provider_id].paused_until > now

    def available_providers(self) -> List[ProviderSettings]:
        """Proveedores activos, con clave y sin pausa, en el orden de la cola."""
        now = self._clock()
        return [p for p in self._providers if p.enabled and p.api_key and not self._is_paused(p.id, now)]

    def primary_provider(self) -> Optional[ProviderSettings]:
        """Primer proveedor activo y con clave en el orden (esté o no en pausa)."""
        return next((p for p in self._providers if p.enabled and p.api_key), None)

    def chain_candidates(self) -> List[ProviderSettings]:
        """Proveedores que puede probar una cadena. En modo piloto, solo el principal si no está en pausa."""
        if self.single_provider:
            primary = self.primary_provider()
            if primary is None or self._is_paused(primary.id):
                return []
            return [primary]
        return self.available_providers()

    def has_available_provider(self) -> bool:
        return bool(self.chain_candidates())

    def has_any_key(self) -> bool:
        return any(p.api_key for p in self._providers)

    def provider_status(self) -> List[Dict[str, Any]]:
        """Estado de la cola para el panel (sin claves)."""
        now = self._clock()
        status = []
        for provider in self._providers:
            spec = PROVIDERS[provider.id]
            health = self._health[provider.id]
            paused = health.paused_until > now
            if not provider.enabled:
                state = "desactivado"
            elif not provider.api_key:
                state = "sin_clave"
            elif paused:
                state = "en_pausa"
            else:
                state = "listo"
            status.append({
                "id": provider.id,
                "nombre": spec.nombre,
                "empresa": spec.empresa,
                "posicion": provider.position,
                "habilitado": provider.enabled,
                "tiene_clave": bool(provider.api_key),
                "modelo": provider.model,
                "modelos": list(spec.modelos),
                "url_clave": spec.url_clave,
                "estado": state,
                "pausa": {
                    "tipo": health.pause_type,
                    "etiqueta": PAUSE_LABELS.get(health.pause_type, "En pausa"),
                    "detalle": health.pause_detail,
                    "hasta": round(health.paused_until, 1),
                    "segundos_restantes": max(int(health.paused_until - now), 0),
                } if paused else None,
                "ultimo_exito": round(health.last_success_at, 1) if health.last_success_at else None,
                "ultimo_error": health.last_error or None,
            })
        return status

    def summary(self) -> Dict[str, Any]:
        available = self.chain_candidates()
        active = available[0] if available else None
        configured = [p for p in self._providers if p.enabled and p.api_key]
        if active:
            mode = "ia"
            text = f"IA conectada: {PROVIDERS[active.id].nombre} ({active.model})"
        elif configured:
            mode = "respaldo_local"
            text = "Todos los proveedores en pausa: usando caché y banco semilla"
        else:
            mode = "sin_ia"
            text = "Sin claves de IA: usando caché y banco semilla"
        return {
            "modo": mode,
            "texto": text,
            "proveedor_activo": active.id if active else None,
            "modelo_activo": active.model if active else None,
            "disponibles": len(available),
            "configurados": len(configured),
            "ultima_respuesta": self.last_response,
            "un_solo_proveedor": self.single_provider,
            "temperatura": self.temperature,
            "max_tokens": self.max_tokens,
        }

    # ------------------------------------------------------------------ registro de resultados
    async def _record_success(
        self, provider: ProviderSettings, purpose: str, version: int, started_seq: int
    ) -> None:
        """`started_seq` es `health_seq()` en el momento de enviar la petición."""
        now = self._clock()
        # La generación ocurrió (el panel la muestra) aunque la configuración haya cambiado después
        self.last_response = {
            "proveedor": provider.id,
            "nombre": PROVIDERS[provider.id].nombre,
            "modelo": provider.model,
            "hora": round(now, 1),
            "uso": purpose,
        }
        async with self._lock():
            if not self._is_current(provider, version):
                # Respuesta de una clave/modelo ya sustituidos: no dice nada de la salud de la nueva
                logger.info(f"IA {PROVIDERS[provider.id].nombre}: respuesta de una configuración anterior; su salud no se modifica.")
                return
            health = self._health[provider.id]
            health.last_success_at = now
            if health.pause_seq > started_seq:
                # Otra petición con esta misma clave/modelo falló (p. ej. 429 con Retry-After)
                # después de que esta saliera: esa información es más nueva que este éxito y su
                # pausa se respeta entera, en memoria y en SQLite.
                logger.info(
                    f"IA {PROVIDERS[provider.id].nombre}: respuesta correcta de una petición anterior a "
                    f"la pausa actual ({health.pause_type}); la pausa se mantiene."
                )
                if provider.id in self._unsynced:
                    await self._save_pause(provider, health)
                return
            had_pause = bool(health.paused_until or health.pause_type)
            health.consecutive_failures = 0
            health.last_error = ""
            health.paused_until = 0.0
            health.pause_type = ""
            health.pause_detail = ""
            if had_pause or provider.id in self._unsynced:
                await self._save_pause(provider, health)

    async def _record_failure(self, provider: ProviderSettings, error: lp.ProviderError, version: int) -> bool:
        """Pausa al proveedor. Devuelve False (sin tocar ni guardar nada) si el fallo es de una
        clave/modelo que ya se sustituyó mientras la petición estaba en vuelo."""
        async with self._lock():
            return await self._record_failure_locked(provider, error, version)

    async def _record_failure_locked(self, provider: ProviderSettings, error: lp.ProviderError, version: int) -> bool:
        if not self._is_current(provider, version):
            logger.info(
                f"IA {PROVIDERS[provider.id].nombre}: se descarta un fallo de la configuración anterior "
                f"({pause_type(error)}); la clave o el modelo actuales no se pausan."
            )
            return False
        health = self._health[provider.id]
        health.consecutive_failures += 1
        now = self._clock()
        seconds = compute_pause(error, health.consecutive_failures)
        new_until = now + seconds
        kind = pause_type(error)
        detail = lp.sanitize(error.message, provider.api_key)
        health.last_error = detail
        # Un fallo nunca acorta una pausa vigente: con lotes simultáneos, el timeout de una petición
        # antigua puede llegar después de un 429 con Retry-After de horas. Se conserva el
        # vencimiento más largo junto con su motivo (en memoria y en SQLite).
        keep_current = health.paused_until > now and health.paused_until >= new_until
        if not keep_current:
            health.paused_until = new_until
            health.pause_type = kind
            health.pause_detail = detail
        # El fallo es más nuevo que cualquier petición ya enviada: sus éxitos tampoco quitan la pausa
        health.pause_seq = self._next_health_seq()
        label = PAUSE_LABELS.get(kind, kind)
        if keep_current:
            logger.warning(
                f"IA {PROVIDERS[provider.id].nombre} ({provider.model}) falló: {label} — "
                f"{detail.rstrip('.')}. Se mantiene la pausa más larga ya vigente "
                f"({health.pause_type}, {int(health.paused_until - now)} s restantes)."
            )
        else:
            logger.warning(
                f"IA {PROVIDERS[provider.id].nombre} ({provider.model}) falló: {label} — "
                f"{detail.rstrip('.')}. En pausa {int(seconds)} s."
            )
        await self._save_pause(provider, health)
        return True

    async def _save_pause(self, provider: ProviderSettings, health: ProviderHealth) -> None:
        """Guarda la salud en SQLite. Exige tener `self._lock()` (cambio + escritura atómicos)."""
        if not self._persist_pause:
            return
        try:
            await self._persist_pause(
                provider.id, health.paused_until, health.pause_type, health.pause_detail,
                api_key=provider.api_key, modelo=provider.model,
            )
        except Exception as exc:
            self._unsynced.add(provider.id)
            logger.debug(f"No se pudo guardar la pausa de {provider.id}: {exc}")
        else:
            self._unsynced.discard(provider.id)

    def clear_pause(self, provider_id: str) -> None:
        if provider_id in self._health:
            self._health[provider_id] = ProviderHealth(last_success_at=self._health[provider_id].last_success_at)

    # ------------------------------------------------------------------ HTTP
    def _http(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(transport=self._transport, timeout=self.BATCH_CALL_TIMEOUT)
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
        self._http_client = None

    # ------------------------------------------------------------------ cadena de respaldo
    async def run_chain(
        self,
        system: str,
        prompt: str,
        *,
        parse: Optional[Callable[[str], Dict[str, Any]]] = None,
        json_mode: bool = True,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        call_timeout: Optional[float] = None,
        chain_budget: Optional[float] = None,
        purpose: str = "sugerencias",
    ) -> ChainResult:
        """Prueba los proveedores disponibles en orden; cada uno como máximo una vez."""
        call_timeout = call_timeout or self.BATCH_CALL_TIMEOUT
        chain_budget = chain_budget or self.BATCH_CHAIN_BUDGET
        # Copias: si la clave cambia en memoria durante la cadena, esta petición sigue con la suya
        snapshot = [replace(p) for p in self.chain_candidates()]
        max_tokens = self.max_tokens if max_tokens is None else max_tokens
        temperature = self.temperature if temperature is None else temperature
        versions = {p.id: self._config_version[p.id] for p in snapshot}
        attempts: List[Dict[str, Any]] = []
        if not snapshot:
            return ChainResult(ok=False, error="ningún proveedor de IA disponible", attempts=attempts)

        started = time.monotonic()
        for provider in snapshot:
            remaining = chain_budget - (time.monotonic() - started)
            if remaining < 2.0:
                attempts.append({"proveedor": provider.id, "resultado": "omitido_por_tiempo"})
                break
            if self._is_paused(provider.id):
                continue  # otra cadena lo pausó mientras esta avanzaba
            timeout = min(call_timeout, remaining)
            started_seq = self.health_seq()
            try:
                # El timeout de httpx solo limita cada espera de red (un servidor que gotea
                # bytes nunca lo agota); wait_for impone el plazo total y cancela la llamada.
                try:
                    reply = await asyncio.wait_for(
                        lp.generate(
                            self._http(), provider.id, provider.api_key, provider.model,
                            system, prompt, json_mode=json_mode, max_tokens=max_tokens,
                            temperature=temperature, timeout=timeout,
                        ),
                        timeout=timeout,
                    )
                except asyncio.TimeoutError:
                    raise lp.ProviderError(lp.RED, f"sin respuesta completa en {int(timeout)} s")
                data = None
                if parse is not None:
                    try:
                        data = parse(reply.text)
                    except (ValueError, TypeError, KeyError) as parse_err:
                        raise lp.ProviderError(lp.RESPUESTA_INVALIDA, f"respuesta malformada: {parse_err}")
            except lp.ProviderError as error:
                await self._record_failure(provider, error, versions[provider.id])
                attempts.append({
                    "proveedor": provider.id,
                    "resultado": pause_type(error),
                    "detalle": lp.sanitize(error.message, provider.api_key),
                })
                continue
            except Exception as unexpected:  # nunca dejar caer al gatillo
                error = lp.ProviderError(lp.RESPUESTA_INVALIDA, f"error inesperado: {unexpected.__class__.__name__}")
                await self._record_failure(provider, error, versions[provider.id])
                attempts.append({"proveedor": provider.id, "resultado": lp.RESPUESTA_INVALIDA})
                continue

            await self._record_success(provider, purpose, versions[provider.id], started_seq)
            attempts.append({"proveedor": provider.id, "resultado": "ok"})
            return ChainResult(
                ok=True, text=reply.text, data=data, provider=provider.id,
                model=provider.model, tokens=reply.tokens, attempts=attempts,
            )

        return ChainResult(ok=False, error="todos los proveedores fallaron", attempts=attempts)

    async def check_provider(self, provider_id: str) -> Dict[str, Any]:
        """Botón «Probar»: comprueba clave y modelo sin generar texto."""
        provider = next((replace(p) for p in self._providers if p.id == provider_id), None)
        if provider is None:
            return {"ok": False, "tipo": lp.RECHAZADA, "mensaje": "Proveedor desconocido."}
        if not provider.api_key:
            return {"ok": False, "tipo": "sin_clave", "mensaje": "Primero guarda una clave para este proveedor."}
        version = self._config_version[provider.id]
        started_seq = self.health_seq()
        try:
            try:
                await asyncio.wait_for(
                    lp.check_key(self._http(), provider.id, provider.api_key, provider.model,
                                 timeout=self.CHECK_TIMEOUT),
                    timeout=self.CHECK_TIMEOUT,
                )
            except asyncio.TimeoutError:
                raise lp.ProviderError(lp.RED, f"sin respuesta completa en {int(self.CHECK_TIMEOUT)} s")
        except lp.ProviderError as error:
            kind = pause_type(error)
            if error.kind in CONFIG_PAUSE_TYPES:
                await self._record_failure(provider, error, version)
            return {
                "ok": False,
                "tipo": kind,
                "mensaje": f"{PAUSE_LABELS.get(kind, 'Error')}: {lp.sanitize(error.message, provider.api_key)}",
            }
        async with self._lock():
            health = self._health[provider.id]
            # Solo quita una pausa que ya existía al salir la prueba, no una registrada mientras tanto
            if (self._is_current(provider, version) and health.pause_type in CONFIG_PAUSE_TYPES
                    and health.pause_seq <= started_seq):
                self.clear_pause(provider.id)
                await self._save_pause(provider, self._health[provider.id])
        return {
            "ok": True,
            "tipo": "ok",
            "mensaje": f"La clave de {PROVIDERS[provider.id].nombre} funciona con {provider.model}.",
        }

    # ------------------------------------------------------------------ sugerencias
    @staticmethod
    def _language_name(language: str) -> str:
        return "Español" if (language or "es").startswith("es") else "English"

    @staticmethod
    def _parse_batch(text: str) -> Dict[str, Any]:
        data = lp.extract_json_object(text)

        def clean(values: Any) -> List[str]:
            if not isinstance(values, list):
                return []
            result: List[str] = []
            for value in values:
                item = str(value).strip().strip('"').strip()
                if 8 <= len(item) <= 320 and item not in result:
                    result.append(item)
            return result

        anclas = clean(data.get("anclas"))
        rompehielos = clean(data.get("rompehielos"))
        if not anclas and not rompehielos:
            raise ValueError("el JSON no trae sugerencias en 'anclas' ni 'rompehielos'")
        return {"anclas": anclas, "rompehielos": rompehielos}

    async def generate_suggestion_batch(
        self,
        category: str = "gaming_general",
        stream_title: str = "",
        language: str = "es",
        recent_chat: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Genera un lote de anclas narrativas y rompehielos con 1 sola llamada (la primera IA que responda)."""
        if not self.has_available_provider():
            return {"anclas": [], "rompehielos": [], "error": "Sin proveedor de IA disponible", "is_429": False}

        chat_lines = [
            f"{m.get('autor', 'Espectador')}: {m.get('texto', '')}"
            for m in (recent_chat or [])[-5:] if m.get("texto")
        ]
        chat_context = "\n".join(chat_lines) if chat_lines else "(sin mensajes recientes)"
        system = (
            "Eres un copiloto de streaming en vivo. Propones frases breves y naturales para que el "
            "streamer rompa silencios incómodos. Respondes únicamente con JSON válido."
        )
        prompt = f"""Genera sugerencias de conversación para un streamer en vivo.
Contexto:
- Categoría / tipo de contenido: {category}
- Título del stream o juego: {stream_title or 'Transmisión en vivo'}
- Idioma: {self._language_name(language)}
- Últimos mensajes del chat:
{chat_context}

Requisitos:
1. "anclas": 5 anclas narrativas breves (1-2 oraciones) para cuando el streamer está solo o con 0-1 espectadores (pensar en voz alta, estrategias, reflexiones personales, SIN preguntas al chat).
2. "rompehielos": 5 preguntas o trivias interactivas (1-2 oraciones) para cuando hay 2 o más espectadores y se desea reactivar el chat.

Responde ÚNICAMENTE con un objeto JSON válido con esta estructura exacta:
{{
  "anclas": ["...", "...", "...", "...", "..."],
  "rompehielos": ["...", "...", "...", "...", "..."]
}}
"""
        result = await self.run_chain(
            system, prompt, parse=self._parse_batch, json_mode=True, max_tokens=max(self.max_tokens, 2048),
            call_timeout=self.BATCH_CALL_TIMEOUT, chain_budget=self.BATCH_CHAIN_BUDGET,
            purpose="sugerencias",
        )
        if not result.ok:
            limited = any(str(a.get("resultado", "")).startswith(lp.LIMITE) for a in result.attempts)
            return {
                "anclas": [], "rompehielos": [], "error": result.error,
                "is_429": limited, "intentos": result.attempts,
            }
        data = result.data or {}
        logger.info(
            f"Lote generado por {PROVIDERS[result.provider].nombre} ({result.model}): "
            f"{len(data.get('anclas', []))} anclas, {len(data.get('rompehielos', []))} rompehielos."
        )
        return {
            "anclas": data.get("anclas", []),
            "rompehielos": data.get("rompehielos", []),
            "proveedor": result.provider,
            "modelo": result.model,
            "tokens_usados": result.tokens,
            "is_429": False,
            "intentos": result.attempts,
        }

    # Tiempo máximo de una sugerencia por disparo: el creador está en silencio esperando
    SUGGESTION_CALL_TIMEOUT = 10.0
    SUGGESTION_CHAIN_BUDGET = 12.0

    SUGGESTION_SYSTEM = (
        "Eres un apoyo discreto para un creador de contenido que transmite en vivo en YouTube y "
        "acaba de quedarse sin qué decir. Solo el creador ve tu sugerencia; no se publica en el chat. "
        "Tu objetivo es que el creador pueda seguir hablando con naturalidad, no aumentar la "
        "participación del chat. Respondes únicamente con JSON válido."
    )

    @staticmethod
    def _parse_single(text: str) -> Dict[str, Any]:
        data = lp.extract_json_object(text)
        value = data.get("sugerencia")
        if isinstance(value, list):
            value = value[0] if value else ""
        suggestion = " ".join(str(value or "").strip().strip('"').split())
        if not 8 <= len(suggestion) <= 400:
            raise ValueError("el JSON no trae una 'sugerencia' de longitud válida")
        return {"sugerencia": suggestion}

    @staticmethod
    def build_suggestion_prompt(
        transcript: str,
        chat_messages: List[Dict[str, Any]],
        category: str,
        stream_title: str,
        avoid: List[str],
    ) -> str:
        """Prompt de una sugerencia por disparo. Público para poder revisarlo en pruebas."""
        transcript = (transcript or "").strip()
        transcript_block = transcript if transcript else "(no hay transcripción reciente: el creador lleva un rato sin hablar)"
        chat_lines = [
            f"- {m.get('autor', 'esp')}: {str(m.get('texto', '')).strip()}"
            for m in chat_messages if str(m.get("texto", "")).strip()
        ]
        chat_block = "\n".join(chat_lines) if chat_lines else "(sin mensajes del chat)"
        avoid_lines = [f"- {t}" for t in avoid if t]
        avoid_block = "\n".join(avoid_lines) if avoid_lines else "(ninguna todavía)"
        return f"""Contexto de la transmisión:
- Categoría: {category or 'general'}
- Título: {stream_title or '(sin título)'}

Lo que el creador dijo en los últimos minutos (transcripción automática, puede tener errores):
\"\"\"{transcript_block}\"\"\"

Mensajes recientes del chat (autores seudonimizados; puede estar vacío):
{chat_block}

Sugerencias ya mostradas en esta sesión (NO las repitas ni las parafrasees):
{avoid_block}

Tarea: escribe UNA sola sugerencia breve (1 o 2 oraciones) en español para que el creador
continúe hablando. Puede ser un tema, una pregunta que el creador se haga a sí mismo en voz alta
o una anécdota relacionada con lo que venía diciendo.
Reglas:
1. Básate sobre todo en lo que el creador venía diciendo; usa la categoría y el título si no hay transcripción.
2. Si hay mensajes del chat, puedes (no es obligatorio) proponer responder o comentar lo que opinó el chat.
3. No le pidas que active el chat, que pida comentarios, likes o suscripciones, ni que haga preguntas para que los espectadores escriban.
4. Háblale al creador en segunda persona del singular («tú»), de forma natural y concreta; no uses «cuéntanos» ni te dirijas a los espectadores.
5. No empieces con las mismas palabras que las sugerencias ya mostradas (por ejemplo, evita repetir «Aprovecha este momento»).

Responde ÚNICAMENTE con este JSON: {{"sugerencia": "..."}}"""

    async def generate_contextual_suggestion(
        self,
        transcript: str,
        chat_messages: Optional[List[Dict[str, Any]]] = None,
        category: str = "",
        stream_title: str = "",
        avoid: Optional[List[str]] = None,
        clock: Callable[[], float] = time.time,
    ) -> Dict[str, Any]:
        """Una llamada por disparo con el contexto actual. Devuelve texto, origen, tokens y marcas
        de tiempo de solicitud y respuesta (epoch). Si falla, `ok` es False y el llamador usa respaldo."""
        prompt = self.build_suggestion_prompt(
            transcript, chat_messages or [], category, stream_title, (avoid or [])[-3:]
        )
        t_request = clock()
        if not self.has_available_provider():
            return {"ok": False, "error": "Sin proveedor de IA disponible", "t_solicitud": t_request,
                    "t_respuesta": clock(), "intentos": []}
        result = await self.run_chain(
            self.SUGGESTION_SYSTEM, prompt, parse=self._parse_single, json_mode=True,
            call_timeout=self.SUGGESTION_CALL_TIMEOUT, chain_budget=self.SUGGESTION_CHAIN_BUDGET,
            purpose="sugerencia",
        )
        t_response = clock()
        if not result.ok:
            limited = any(str(a.get("resultado", "")).startswith(lp.LIMITE) for a in result.attempts)
            return {"ok": False, "error": result.error, "is_429": limited, "intentos": result.attempts,
                    "t_solicitud": t_request, "t_respuesta": t_response}
        return {
            "ok": True,
            "texto": (result.data or {}).get("sugerencia", ""),
            "proveedor": result.provider,
            "modelo": result.model,
            "tokens_usados": result.tokens,
            "t_solicitud": t_request,
            "t_respuesta": t_response,
            "intentos": result.attempts,
        }

    async def generate_suggestion(
        self,
        viewers: int,
        recent_chat: List[Dict[str, Any]],
        language: str = "es",
        category: str = "gaming_general",
    ) -> Dict[str, Any]:
        """Una sugerencia suelta adaptada a la audiencia (usa el mismo lote y toma la primera)."""
        is_solo = viewers <= 1
        suggestion_type = "ancla_narrativa" if is_solo else "rompehielos"
        batch = await self.generate_suggestion_batch(category=category, language=language, recent_chat=recent_chat)
        items = batch.get("anclas" if is_solo else "rompehielos") or []
        if items:
            return {
                "texto": items[0],
                "tipo": suggestion_type,
                "tokens_usados": batch.get("tokens_usados", 0),
                "espectadores": viewers,
                "proveedor": batch.get("proveedor"),
                "modelo": batch.get("modelo"),
            }
        from app.core.seed_bank import get_random_seed_suggestion
        return {
            "texto": get_random_seed_suggestion(category, is_solo=is_solo),
            "tipo": suggestion_type,
            "tokens_usados": 0,
            "espectadores": viewers,
            "proveedor": None,
            "modelo": None,
            "error": batch.get("error"),
            "is_429": batch.get("is_429", False),
        }

    async def generate_report(self, system: str, prompt: str) -> ChainResult:
        """Informe post-stream: misma cola, tiempos más largos."""
        return await self.run_chain(
            system, prompt, parse=lp.extract_json_object, json_mode=True, max_tokens=4096,
            call_timeout=self.REPORT_CALL_TIMEOUT, chain_budget=self.REPORT_CHAIN_BUDGET,
            purpose="informe",
        )

    # ------------------------------------------------------------------ correspondencia estimada
    async def compute_estimated_correspondence(self, text1: str, text2: str) -> float:
        """«Correspondencia estimada» entre la sugerencia y lo que dijo el creador (0-1).

        Es una medida LÉXICA, local y determinista (SequenceMatcher, Jaccard de palabras y
        trigramas de caracteres); no entiende sinónimos ni paráfrasis. No mide si la sugerencia
        se usó: el uso real se mide con la revisión del creador (CSV de revisión).
        """
        t1 = text1.strip().lower()
        t2 = text2.strip().lower()

        if not t1 or not t2:
            return 0.0

        if t1 == t2:
            return 1.0

        # 1. Correspondencia difusa de secuencias (SequenceMatcher)
        matcher = SequenceMatcher(None, t1, t2)
        ratio = matcher.ratio()

        # 2. Solapamiento de palabras clave (Jaccard token overlap)
        stopwords = {
            "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "a",
            "en", "para", "por", "con", "que", "qué", "y", "o", "u", "al", "se", "es",
            "si", "no", "te", "me", "tu", "su", "mi", "the", "a", "an", "in", "on", "to"
        }
        tokens1 = {w for w in t1.split() if len(w) > 2 and w not in stopwords}
        tokens2 = {w for w in t2.split() if len(w) > 2 and w not in stopwords}

        token_overlap = 0.0
        if tokens1 and tokens2:
            intersection = len(tokens1 & tokens2)
            token_overlap = intersection / min(len(tokens1), len(tokens2))

        # 3. Similitud por 3-gramas de caracteres (subpalabras / raíces)
        def get_trigrams(text: str) -> set:
            clean = "".join(c for c in text if c.isalnum())
            return {clean[i:i+3] for i in range(len(clean) - 2)} if len(clean) >= 3 else set()

        tri1 = get_trigrams(t1)
        tri2 = get_trigrams(t2)
        tri_overlap = 0.0
        if tri1 and tri2:
            tri_overlap = (2.0 * len(tri1 & tri2)) / (len(tri1) + len(tri2))

        # Ponderación combinada
        final_score = max(ratio, (token_overlap * 0.6) + (tri_overlap * 0.4))
        return round(float(min(1.0, max(0.0, final_score))), 3)
