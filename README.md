# Realtime Streamer Helper 🎙️

Asistente local para microstreamers de **YouTube Live** que usan **OBS Studio**. Cuando te quedas sin qué decir (silencio de **voz** durante el umbral configurado), muestra en OBS una sugerencia breve para que sigas hablando: un tema, una pregunta para ti mismo o una anécdota relacionada con lo que venías diciendo.

- La fuente principal es **lo que tú dices** (transcripción local), más la categoría y el título del stream.
- El chat de YouTube es **complementario**: si hay mensajes se usan como contexto; si está vacío o caído, todo funciona igual.
- **Nada se publica en el chat.** Las sugerencias solo las ves tú.
- El sistema **no busca** aumentar la interacción del chat ni pedir comentarios a los espectadores.

Diseñado para un piloto A/B con microstreamers hispanohablantes (0 a ~10 espectadores simultáneos): condición **A** sin asistencia (solo registro) y condición **B** con sugerencias.

---

## 🧭 Qué funciona en tu PC y qué usa internet

| Parte | Dónde se ejecuta |
| :--- | :--- |
| Transcripción de tu voz (`faster-whisper`, `base` o `small`, `int8` en CPU, español) | Tu PC. **El audio no sale del equipo y no se guarda en disco** |
| Detección de voz (Silero VAD; RMS solo como respaldo) | Tu PC |
| Panel `/config`, widget de OBS `/widget`, WebSockets | Tu PC (FastAPI local) |
| Registro del estudio, transcripción (texto), chat seudonimizado, exportaciones | Tu PC (SQLite y carpeta `exports/`) |
| Correspondencia estimada (comparación léxica) | Tu PC |
| Chat en vivo de YouTube (`pytchat`, sin clave) | Internet (YouTube) |
| Una sugerencia por disparo e informe post-stream | Internet: **Groq** por defecto (Gemini, OpenAI y Anthropic opcionales) |

**Qué se envía al proveedor de IA en cada disparo:** la transcripción reciente (texto de los últimos minutos), los últimos N mensajes del chat con el autor seudonimizado, la categoría y el título del stream, y las últimas 3 sugerencias para que no se repitan. El panel lo muestra en la tarjeta **🔒 Privacidad**.

**Qué se envía al generar el informe de cierre** (una llamada por informe): las métricas de la sesión, las sugerencias mostradas y un **extracto de la transcripción** de la sesión (hasta 1 500 palabras por defecto, `REPORT_TRANSCRIPT_MAX_WORDS`, repartidas a lo largo de la sesión) para listar los temas tratados. El informe indica cuántas palabras se enviaron. El envío del extracto se puede desactivar en la configuración («Informe de cierre: enviar un extracto de la transcripción…», activado por defecto); sin él, el informe sale sin temas.

> **Recomendación:** si usas Groq, activa **Zero Data Retention** en la consola de Groq (**Settings → Data Controls**) para que no conserve tus peticiones.

---

## 🌟 Cómo funciona

1. **Transcripción local continua.** Mientras dura la sesión, Silero VAD decide si hay voz y los tramos de voz se transcriben en local con `faster-whisper` (idioma español fijo). Se mantiene un búfer con los últimos minutos (150 s por defecto). Se mide el tiempo de cada transcripción y el CPU/RAM del proceso.
2. **Gatillo por silencio de voz.** Se activa cuando llevas en silencio de voz el umbral configurado (15 s por defecto) y pasó el cooldown (75 s por defecto). El chat **no** es condición.
3. **Una llamada por disparo** al proveedor con: transcripción reciente, últimos N mensajes del chat (10 por defecto; sin los tuyos), categoría y título. Pide **una** sugerencia de 1–2 oraciones, sin pedirte que «actives el chat».
4. **Respaldo si falla la API:** caché de sugerencias anteriores del LLM y, por último, banco semilla. Cada sugerencia registra su fuente (`llm`, `cache`, `semilla`).
5. **Correspondencia estimada:** 30 s después se compara (léxicamente) la sugerencia con lo que dijiste. **No** indica si la usaste; eso lo marcas tú en el CSV de revisión.

---

## 🧪 Piloto A/B y registro

En el panel elige la condición antes de **Iniciar Sesión**:

- **Condición A (sin asistencia):** solo se registran los periodos de silencio de voz y el chat. No se genera ni se muestra nada.
- **Condición B (con asistencia):** además se generan y muestran sugerencias.

Se registra por sugerencia (B): inicio del silencio, activación del gatillo, solicitud al LLM, respuesta, emisión al widget y confirmación de «visible» del widget; proveedor, modelo, fuente, tokens, umbrales y tamaño del contexto. Por sesión (A y B): duración, número y duración de los silencios de voz, mensajes del chat y autores únicos, CPU/RAM y tiempos de transcripción.

Al detener la sesión se escriben en `exports/<sesion>/`:
- `<sesion>.json` — todo lo anterior.
- `<sesion>_sugerencias.csv` — una fila por sugerencia con marcas de tiempo y latencias.
- `<sesion>_revision.csv` (solo B) — hora y texto de cada sugerencia, con columnas vacías `utilidad_1a5` y `uso_usada_adaptada_no_usada` para que el creador las marque.

La tarjeta **🧾 Sesiones del piloto** permite descargar estos archivos y **borrar los datos** de una sesión.

### Informe de cierre

El botón **📊 Analizar Sesión Post-Stream** genera un informe (en Markdown en el panel) que también se guarda en `exports/<sesion>/<sesion>_informe.json` y `<sesion>_informe.md`. Funciona en las condiciones A y B, y sin IA:

- **Momentos sin conversación** (local, sin IA): minuto de la transmisión (mm:ss) en que empezó cada silencio de voz, su duración, si hubo sugerencia en ese periodo (solo B) y **de qué venías hablando** (las últimas ~20 s de transcripción, hasta 30 palabras). Resumen con número, duración total, media y el más largo. Si hay más de 10, se muestran los 10 más largos. Este mapa también queda en `<sesion>.json` (clave `momentos_sin_conversacion`).
- **Temas tratados e ideas para retomar** (solo con IA): de 3 a 6 temas y 3 ideas para la próxima transmisión, pedidos en la misma llamada del informe a partir del extracto de la transcripción. Sin proveedor de IA el informe lo indica («Temas no disponibles sin proveedor de IA»).

---

## 🔑 Proveedores de IA

En `/config`, sección **Proveedores de IA**: cada proveedor (Groq, Gemini, Claude, ChatGPT) tiene su clave (oculta), su modelo (lista cerrada) y un botón **Probar** que no gasta cuota. **Groq va primero por defecto** (modelo `openai/gpt-oss-120b`).

- **Modo piloto (un solo proveedor y modelo, activado por defecto):** se usa solo el primero de la lista que esté activo y tenga clave. Si falla o está en pausa, **no** se salta a otro proveedor: se usa el respaldo local. Así todas las sesiones del piloto usan el mismo proveedor y modelo.
- **Temperatura** (0,7) y **máximo de tokens** (300) se configuran en el panel.
- Ante 429, 5xx, errores de red o de clave, el proveedor queda en pausa según el motivo (respetando el `Retry-After` que indique) y las pausas sobreviven a un reinicio.
- En una instalación que ya existía, el orden guardado se respeta: arrastra Groq al primer puesto si quieres usarlo en el piloto.

---

## 🛠️ Stack

- **Backend:** Python 3.11, FastAPI, Uvicorn, `asyncio`.
- **Voz:** `sounddevice` (captura en memoria), Silero VAD y `faster-whisper` (CTranslate2, `int8`, CPU).
- **IA:** API REST de Groq (compatible con OpenAI) con `httpx`; Gemini, OpenAI y Anthropic opcionales.
- **Chat:** `pytchat` (no oficial, sin clave).
- **Datos:** SQLite con `aiosqlite` (modo WAL). **Recursos:** `psutil`.
- **Frontend:** HTML, CSS y JavaScript sin frameworks.

---

## 📐 Endpoints principales

| Ruta | Método | Descripción |
| :--- | :--- | :--- |
| `/api/stream/session/start` | `POST` | Inicia una sesión. Cuerpo: `{"condicion": "A"}` o `{"condicion": "B"}` |
| `/api/stream/session/stop` | `POST` | Cierra la sesión y exporta JSON/CSV |
| `/api/stream/session/trigger-now` | `POST` | Pide una sugerencia ahora (solo B) |
| `/api/stream/sessions` | `GET` | Sesiones registradas |
| `/api/stream/session/{id}/report` | `GET` | Resumen completo (JSON) |
| `/api/stream/session/{id}/export.csv` | `GET` | CSV de sugerencias |
| `/api/stream/session/{id}/review.csv` | `GET` | CSV de revisión del creador |
| `/api/stream/session/{id}` | `DELETE` | Borra los datos de la sesión |
| `/api/config` | `GET` / `PUT` | Configuración (nunca devuelve claves ni la sal) |
| `/api/config/privacy` | `GET` | Qué se envía al proveedor y qué no |
| `/api/config/providers` · `/order` · `/{id}` · `/{id}/test` | varios | Proveedores de IA |
| `/api/stream/chat/connect` · `/disconnect` · `/status` | varios | Chat de YouTube |
| `/api/health` | `GET` | Estado, incluida la transcripción local |
| `/config` · `/widget` | `GET` | Panel y widget de OBS |
| `/ws/widget` · `/ws/dashboard` | WebSocket | Canal de OBS (también recibe la confirmación «visible») y del panel |

---

## 🚀 Inicio rápido

### Windows
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python run.py
```

### Linux
```bash
sudo apt install libportaudio2
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```

La primera sesión descarga el modelo de `faster-whisper` elegido desde Hugging Face (`base` ≈ 145 MB, `small` ≈ 480 MB) y luego queda en caché local. Después abre:
- Panel: `http://localhost:8000/config`
- Widget para OBS: `http://localhost:8000/widget` (Browser Source de 800 × 300, sin CSS personalizado)

Las claves también se pueden poner en un `.env` (ver `.env.example`).

---

## 🧪 Pruebas

```powershell
.\.venv\Scripts\pytest -q tests        # Windows
.venv/bin/pytest -q tests              # Linux
```

164 pruebas (162 pasan; 2 se omiten si Node.js no está instalado, porque prueban el JavaScript del panel). Ninguna usa claves reales ni red: `tests/llm_fakes.py` simula los proveedores y el audio se simula con arreglos numpy. `tests/test_titulacion_redesign.py` cubre la transcripción local, Silero VAD, el gatillo por silencio de voz, la generación contextual, la capa de proveedores, el chat seudonimizado, el registro A/B, la correspondencia estimada y la privacidad.

### Latencia de 20 disparos
```powershell
.\.venv\Scripts\python scripts/measure_latency.py            # proveedor simulado (solo sobrecarga local)
$env:GROQ_API_KEY="gsk_..."; .\.venv\Scripts\python scripts/measure_latency.py --real   # Groq real
```

---

## 🎬 Herramientas de demostración

- `scripts/seed_demo_data.py` y `scripts/simulate_live_stream.py`.
- Tarjeta **Herramientas de Demostración en Vivo** del panel: simula chat, pulsos de voz y sugerencias en OBS.

---

## ⚠️ Limitaciones conocidas

- `pytchat` es una biblioteca no oficial cuyo repositorio está archivado desde 2022: hay que verificarla con un directo real antes del piloto. Si falla, el sistema sigue sin chat y lo muestra como `chat_caido`.
- La correspondencia estimada es léxica: no reconoce paráfrasis ni sinónimos y no mide uso.
