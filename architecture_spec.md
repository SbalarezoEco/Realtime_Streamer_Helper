# Especificación de Arquitectura: Realtime Streamer Helper

Versión alineada con la redefinición del trabajo de titulación (piloto A/B con microstreamers
hispanohablantes de YouTube Live, de 0 a unos 10 espectadores simultáneos).

---

## 1. Objetivo y alcance

- El sistema apoya al **creador cuando se queda sin qué decir**. No busca aumentar la interacción
  del chat ni convertir espectadores pasivos en activos.
- **Fuente principal** de las sugerencias: lo que dice el creador durante la transmisión
  (transcripción local), más la categoría y el título del stream.
- **Fuente complementaria:** el chat de YouTube Live, si hay mensajes. El sistema funciona igual
  con el chat vacío o caído.
- **Nada se publica en el chat:** las sugerencias solo las ve el creador (widget de OBS o panel).

---

## 2. Principios de diseño

1. **El audio no sale del equipo.** La transcripción se hace en local con `faster-whisper`
   (CTranslate2, `int8` en CPU). No hay reconocedores en la nube en el código.
2. **Minimización de datos.** El audio crudo vive solo en memoria y se descarta tras transcribirlo.
   Se guardan segmentos de texto con marca de tiempo, en SQLite local.
3. **Impacto bajo en la transmisión.** Una sola inferencia de Whisper a la vez, en un hilo aparte;
   se registra el tiempo de cada transcripción y el uso de CPU/RAM del proceso.
4. **Asincronía.** FastAPI + `asyncio`; toda inferencia en CPU se delega con `asyncio.to_thread`.
5. **Resiliencia.** Si el proveedor de IA falla, hay respaldo local (caché y banco semilla);
   si el chat falla, el sistema sigue sin chat.

---

## 3. Flujo en vivo

```
Micrófono (sounddevice, solo RAM)
   └─► SpeechPipeline (cada ~0,25 s)
         ├─ VAD Silero (faster_whisper.vad) ──► AppStateManager.mark_voice()
         │                                      └─ periodos de silencio de voz (≥ umbral)
         └─ segmentos de voz ──► faster-whisper local (es) ──► búfer de transcripción (2–3 min)
                                                             └─ Transcripcion_Segmentos (texto)
TriggerService (cada 1 s)
   ├─ guarda periodos de silencio (condiciones A y B)
   └─ condición B y silencio de voz ≥ umbral y cooldown cumplido
         └─ LLMService.generate_contextual_suggestion()  (1 llamada por disparo)
               contexto: transcripción reciente + últimos N mensajes del chat (seudónimos,
               sin los del creador) + categoría + título + «no repetir» (últimas 3)
         └─ si falla: caché de sugerencias LLM anteriores → banco semilla
         └─ Registro_Sugerencias_LLM (fuente, marcas de tiempo, umbrales, contexto)
         └─ /ws/widget ─► widget OBS ─► confirma «visible» ─► t_visible
ValidatorService (30 s después): correspondencia estimada (léxica) con lo que dijo el creador
```

### 3.1 Detección de voz (2.2)
- **Silero VAD** (incluido en `faster-whisper`, ONNX en CPU): distingue voz humana de música,
  sonido del juego o ruido. Es el detector por defecto.
- **RMS** (energía) queda como respaldo configurable (`vad_respaldo_rms`) o como detector elegido.
  El detector realmente usado (`silero`, `rms` o `rms_respaldo`) se guarda en la sesión y en cada
  periodo de silencio.

### 3.2 Gatillo (2.3)
- Condición: `silencio_de_voz ≥ umbral` **y** `cooldown` cumplido. El chat no es condición.
- Condición A: modo registro (detecta y guarda silencios y chat; no genera ni muestra nada).
- Sin retroceso automático: el cooldown aplicado es siempre el configurado y registrado.
- Los espectadores (`viewer_service`) son solo informativos; no deciden el tipo de sugerencia.

### 3.3 Proveedores de IA (2.5)
- Capa con interfaz común `LLMProvider` (`generate`, `check`) en `app/services/llm_providers.py`:
  `OpenAICompatibleProvider` (Groq y OpenAI), `GeminiProvider`, `AnthropicProvider`.
- **Groq** es el proveedor por defecto y el del piloto (`openai/gpt-oss-120b`; `llama-3.3-70b-versatile` ya no está disponible en la cuenta de prueba en nov-2026).
- Configurables: proveedor (orden de la lista), modelo, clave, temperatura y máximo de tokens.
- **Modo piloto** (`llm_un_solo_proveedor`, activo por defecto): se usa solo el primer proveedor
  activo con clave; si falla o está en pausa no se salta a otro proveedor, se usa el respaldo local.
- Errores (429, 5xx, red, clave…) pausan al proveedor según el motivo (circuit breaker por
  proveedor, pausas persistidas en SQLite). El informe post-stream usa la misma capa.
- Informe de cierre (`post_stream_service.py` + `silence_map.py`): «Momentos sin conversación» local
  (silencios de voz con minuto mm:ss, duración, si hubo sugerencia y las últimas ~20 s de
  transcripción previas) en A y B y sin IA; con IA, en la misma llamada, temas tratados (3-6) e
  ideas para retomar (3) a partir de un extracto de hasta `REPORT_TRANSCRIPT_MAX_WORDS` palabras
  (1 500) repartido en la sesión; desactivable con `informe_enviar_transcripcion`. Se guarda en
  `exports/<sesion>/<sesion>_informe.json|md`.

### 3.4 Chat (2.6)
- `pytchat` (biblioteca no oficial; repositorio archivado desde 2022). Estado `chat_ok`,
  `chat_caido`, `sin_chat` visible en el panel y guardado en la sesión, con el número de caídas.
- Autores con seudónimo `esp_` + HMAC-SHA256(sal local, nombre). La sal se crea una vez y no se
  expone por la API. Los mensajes del creador (`isChatOwner`) se excluyen del contexto y del registro.

### 3.5 Correspondencia estimada (2.8)
- `LLMService.compute_estimated_correspondence`: medida **léxica** (SequenceMatcher, Jaccard de
  palabras, trigramas). Estados `Correspondencia alta` / `Correspondencia baja`.
- No mide uso. El uso real se mide con la revisión del creador (CSV de revisión).

---

## 4. Registro para el estudio (2.7)

- `Sesiones.condicion` = `A` o `B`, con la configuración vigente al iniciar (umbral, cooldown,
  detector, modelo Whisper, búfer, N de chat, proveedor, modelo, temperatura, máx. tokens).
- Por sugerencia (B): `t_inicio_silencio`, `t_gatillo`, `t_solicitud_llm`, `t_respuesta_llm`,
  `t_emitida`, `t_visible` (confirmación del widget), proveedor, modelo, fuente, tokens,
  umbrales, palabras de transcripción, mensajes del chat en el contexto y texto.
- Por sesión (A y B): duración, periodos de silencio de voz, mensajes del chat y autores únicos.
- Al cerrar: `exports/<sesion>/<sesion>.json`, `<sesion>_sugerencias.csv` y, en B,
  `<sesion>_revision.csv` con columnas vacías `utilidad_1a5` y `uso_usada_adaptada_no_usada`.

---

## 5. Modelo de datos (SQLite)

| Tabla | Contenido |
| :--- | :--- |
| `Configuracion_Usuario` | Umbral de silencio (`tiempo_inactividad_voz`), cooldown, detector, Whisper, búfer, N de chat, temperatura, máx. tokens, modo piloto, título, categoría, sal de seudónimos |
| `Proveedores_IA` | Orden, clave, modelo, interruptor y pausa de cada proveedor |
| `Sesiones` | Condición A/B, inicio, fin, duración, parámetros vigentes, estado del chat |
| `Transcripcion_Segmentos` | Texto transcrito con marca de tiempo y tiempo de transcripción (sin audio) |
| `Periodos_Silencio` | Inicio, fin, duración, detector y umbral de cada silencio de voz ≥ umbral |
| `Metricas_Recursos` | CPU (%) y RAM (MB) del proceso cada `resource_sample_seconds` |
| `Log_Chat` | Mensajes del chat con autor seudonimizado |
| `Registro_Sugerencias_LLM` | Sugerencias con fuente, proveedor, modelo, tokens y marcas de tiempo |
| `Validacion_Desempeno_IA` | Correspondencia estimada de cada sugerencia |
| `Sugerencias_Cache_Local` | Banco semilla y sugerencias anteriores del LLM (respaldo) |

---

## 6. Privacidad (2.9)

- Al proveedor solo se envían: transcripción reciente (texto), últimos mensajes del chat con
  seudónimo, categoría, título y las últimas 3 sugerencias. Se muestra en `/config` (tarjeta
  «Privacidad») y en `GET /api/config/privacy`.
- `DELETE /api/stream/session/{id}` (botón «Borrar datos») elimina la sesión de SQLite y sus exportaciones.
- Recomendación: activar **Zero Data Retention** en Groq (Settings → Data Controls).
