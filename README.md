# Realtime Streamer Helper 🎙️🤖

Asistente conversacional ligero para micro-streamers en **YouTube Live** y **OBS Studio**. Vigila a la vez el chat y tu micrófono; cuando los dos llevan un rato en silencio, muestra en OBS una sugerencia para retomar la conversación (rompehielos, anclas narrativas o trivias). Las sugerencias las genera la IA que elijas (**Gemini, Groq, Claude o ChatGPT**, en el orden que quieras) y, si ninguna responde, salen de una caché local y de un banco semilla, así que OBS nunca se queda sin sugerencia.

---

## 🧭 Qué funciona en tu PC y qué usa internet

| Parte | Dónde se ejecuta | Coste |
| :--- | :--- | :--- |
| Panel `/config`, widget de OBS `/widget`, WebSockets | Tu PC (FastAPI local) | Gratis |
| Detección de voz / silencio (energía RMS del micrófono) | Tu PC | Gratis, <0.5 % de CPU |
| Validación: ¿el streamer usó la sugerencia? (similitud de textos) | Tu PC | Gratis, sin red |
| Caché de sugerencias, historial, configuración y claves | Tu PC (SQLite) | Gratis |
| Banco semilla de 53 sugerencias | Tu PC | Gratis |
| Chat en vivo de YouTube (`pytchat`) | Internet (YouTube), sin clave | Gratis, sin cuota de Google |
| Número de espectadores en vivo | Internet (YouTube), sin clave | Gratis, sin cuota de Google |
| Transcripción de 30 s tras cada sugerencia | Internet (servicio web de Google Speech, vía `SpeechRecognition`) | Gratis, sin clave |
| Generación de sugerencias e informe post-stream | Internet: Gemini, Groq, Claude o ChatGPT | Gemini y Groq tienen capa gratuita; Claude y ChatGPT cobran por uso |

---

## 🌟 Características Principales

- **Gatillo de Inactividad Dual:** se activa cuando el chat y el micrófono llevan en silencio el tiempo configurado (con *cooldown* y retroceso si ignoras varias sugerencias seguidas).
- **Conciencia de Audiencia con espectadores reales:** la app lee cada minuto cuántas personas ven el directo.
  - *0 a 1 espectadores (modo solo):* anclas narrativas para pensar en voz alta.
  - *2 o más (modo comunidad):* rompehielos, trivias y preguntas al chat.
  - El panel muestra el número, cuándo se actualizó y avisa si el dato es antiguo, si el canal oculta el contador o si el directo terminó; en esos dos casos el contador vuelve a 0 (modo solo). Un fallo de red conserva el último número. Al cambiar de directo no se reutiliza el número del anterior.
- **Proveedores de IA con orden de respaldo (ver abajo):** Gemini, Groq, Claude y ChatGPT como tarjetas fijas que se ordenan arrastrando.
- **Salvaguarda en capas (OBS nunca se queda sin sugerencia):**
  1. *Búfer en memoria:* entrega instantánea. Cada sugerencia guarda qué IA y qué modelo la generó.
  2. *Cola de IA por lotes:* 1 sola llamada genera ~10 sugerencias. Si la IA tarda más de 3 s, se muestra ya una sugerencia local y el lote llega en segundo plano.
  3. *Caché SQLite:* reutiliza sugerencias de directos anteriores de la misma categoría.
  4. *Banco semilla offline:* 53 sugerencias por categoría y tamaño de audiencia, disponibles desde el segundo 0.
- **Validación local de la sugerencia:** tras cada sugerencia se transcriben 30 s de tu voz y se compara con la sugerencia en tu PC para medir la tasa de aceptación.
- **Selector de micrófono y VU-meter en vivo** para calibrar el umbral de ruido.
- **Canales WebSocket separados:** `/ws/widget` (OBS, solo sugerencias) y `/ws/dashboard` (panel: chat, audio, espectadores y estado de la IA).
- **Widget para OBS (`/widget`):** fondo transparente, texto de alto contraste y aviso sonoro opcional.
- **Informe post-stream:** resumen con métricas, tasa de aceptación y consejos. Usa la misma cola de IA; sin IA genera un informe local.

---

## 🔑 Proveedores de IA y orden de respaldo

En `/config`, sección **Proveedores de IA y orden de respaldo**:

1. Cada proveedor (Gemini, Groq, Claude, ChatGPT) es una tarjeta fija: **no se escribe ningún nombre**.
2. Arrastra las tarjetas (⠿) o usa las flechas ↑/↓ para cambiar el orden. **El orden se guarda al soltar** y se mantiene al reiniciar.
3. Cada tarjeta tiene su clave (oculta), su modelo (lista cerrada), un interruptor para activarla y un botón **Probar** que comprueba clave y modelo **sin generar texto** (no gasta cuota).
4. Las claves se guardan solo en tu PC y la API nunca las devuelve.

Cuando un proveedor falla, se salta al siguiente y ese proveedor queda en pausa según el motivo:

| Motivo detectado | Pausa |
| :--- | :--- |
| Tráfico elevado (503, 529, sobrecarga) | Unos minutos (2 min, creciendo hasta 15 min) |
| Límite de uso / cuota de 5 h / cuota diaria / cuota semanal (429) | El tiempo que indique el proveedor (cabeceras o mensaje). Si no indica nada: 1 min, creciendo hasta 15 min (o hasta 1 h si menciona cuota diaria, de 5 h o semanal). Nunca se suponen horas o días sin que el proveedor lo diga. |
| Sin saldo o créditos | Se vuelve a comprobar cada hora (o al pulsar «Probar») |
| Clave inválida / modelo no disponible | Hasta que cambies la clave o el modelo, o pulses «Probar» |
| Respuesta malformada | 1 min |
| Sin conexión / sin respuesta a tiempo | 30 s, creciendo hasta 5 min |

Cada llamada tiene un tiempo máximo (20 s para sugerencias, 45 s para el informe) y cada cadena prueba cada proveedor como máximo una vez. Las pausas se guardan y se respetan tras reiniciar. Si cambias la clave o el modelo mientras una petición está en camino, su resultado ya no pausa la configuración nueva. El panel muestra qué IA está respondiendo, de dónde salió la última sugerencia mostrada en OBS (IA, caché o banco semilla), qué IA generó el último lote o informe y cuándo vuelve cada proveedor en pausa.

> Las cuotas de 5 h y semanales son propias de las suscripciones (Claude Pro, ChatGPT Plus). Las claves API cobran por uso y no siempre dicen qué límite se agotó: por eso la app usa la espera que indica el proveedor y, si no la indica, una pausa corta.

---

## 🛠️ Stack Tecnológico

- **Backend:** Python 3.10+, FastAPI, `asyncio`, Uvicorn.
- **IA en la nube:** APIs REST de Gemini, Groq, Claude y ChatGPT con `httpx` asíncrono (sin SDKs por proveedor).
- **Chat y espectadores de YouTube:** `pytchat` y el endpoint público de YouTube que refresca el contador en vivo (sin API key).
- **Audio:** `sounddevice` + `numpy` (energía RMS) y `SpeechRecognition` (servicio web gratuito de Google Speech).
- **Base de datos:** SQLite asíncrono con `aiosqlite` en modo WAL.
- **Frontend:** HTML5, CSS3 y JavaScript sin frameworks.

---

## 📐 Endpoints Principales

| Ruta | Método / Protocolo | Descripción |
| :--- | :--- | :--- |
| `/api/health` | `GET` | Estado del sistema, sesión, espectadores y cola de IA |
| `/api/config` | `GET` / `PUT` | Configuración del usuario (nunca devuelve claves) |
| `/api/config/providers` | `GET` | Proveedores de IA en orden, con estado y pausas (sin claves) |
| `/api/config/providers/order` | `PUT` | Guarda el orden completo de la cola (los 4, sin repetir) |
| `/api/config/providers/{id}` | `PATCH` | Cambia clave, modelo o interruptor de un proveedor |
| `/api/config/providers/{id}/test` | `POST` | Comprueba clave y modelo sin gastar cuota |
| `/api/config/audio-devices` | `GET` | Micrófonos disponibles (y aviso si falta PortAudio) |
| `/api/config/fuel-meter` | `GET` | Ritmo de uso de la IA, proveedor activo y proveedores en pausa |
| `/api/stream/chat/connect` | `POST` | Conectar al chat y al contador de espectadores (URL o ID) |
| `/api/stream/chat/disconnect` | `POST` | Desconectar chat y contador |
| `/api/stream/chat/status` | `GET` | Estado del chat, mensajes recientes y espectadores |
| `/api/stream/audio/start` · `/stop` · `/status` | `POST` / `GET` | Control y estado del micrófono |
| `/api/stream/session/start` · `/stop` | `POST` | Iniciar / finalizar la sesión de directo |
| `/api/stream/session/trigger-now` | `POST` | Forzar una sugerencia ahora |
| `/api/stream/session/analyze` | `POST` | Informe post-stream (JSON y Markdown) |
| `/api/stream/widget/test` | `POST` | Sugerencia de prueba para calibrar OBS |
| `/config` · `/widget` · `/` | `GET` | Panel, widget de OBS y redirección al panel |
| `/ws/widget` · `/ws/dashboard` | `WebSocket` | Canal de OBS y canal del panel |

---

## 🚀 Inicio Rápido

### Windows
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python run.py
```
En Windows no hace falta nada más: `sounddevice` incluye PortAudio y `SpeechRecognition` incluye FLAC.

### Linux
```bash
sudo apt install libportaudio2 flac   # micrófono y conversión de audio para la transcripción
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```
Sin PortAudio la app arranca igual, pero sin micrófono, y el panel indica qué instalar.

Después abre:
- Panel de control: `http://localhost:8000/config` (pega ahí tus claves de IA y ordénalas).
- Widget para OBS: `http://localhost:8000/widget`

Las claves también se pueden poner en un `.env` (ver `.env.example`); solo rellenan proveedores que aún no tengan clave guardada. Las rutas relativas (por ejemplo, la base de datos) se resuelven desde la carpeta del proyecto, sin importar desde dónde se arranque.

---

## 🎥 Configuración en OBS Studio

1. En **OBS Studio**, añade una fuente **Navegador (Browser Source)**.
2. Parámetros:
   - **URL:** `http://localhost:8000/widget`
   - **Ancho:** `800` · **Alto:** `300`
   - **CSS personalizado:** vacío (el widget ya es transparente).
3. En el panel, usa **Calibración del Widget en OBS → Probar** o **Copiar Enlace OBS** para comprobarlo.

---

## 🧪 Pruebas Automatizadas

```powershell
.\.venv\Scripts\pytest -v tests        # Windows
.venv/bin/pytest -v tests              # Linux
```

**121 pruebas.** Ninguna usa claves reales ni red: `tests/conftest.py` vacía las claves y `tests/llm_fakes.py` simula las respuestas HTTP de los 4 proveedores. Entre otras cubren:
- `tests/test_llm_router.py`: orden de la cola, salto al siguiente y pausas por tráfico, cuota de 5 h, semanal, diaria, sin saldo, clave inválida, respuesta malformada y sin conexión en cada proveedor; claves fuera de logs.
- `tests/test_provider_api.py`: la API nunca devuelve claves, validación del orden, orden y pausas que sobreviven a un reinicio, guardados simultáneos, migración de la clave de Gemini de la versión anterior.
- `tests/test_trigger_fallback_and_viewers.py`: respaldo local inmediato si la IA tarda, origen de cada sugerencia, todos los proveedores caídos, informe con la misma cola y lectura de espectadores (en vivo, oculto, terminado, error, cambio de video).
- `tests/test_stale_results.py`: un fallo de la clave anterior no pausa la nueva, los lotes pedidos antes de cambiar categoría o idioma se descartan, directo terminado u oculto ponen el contador a 0 y el panel separa la última sugerencia mostrada del último lote generado.
- El resto: banco semilla, salvaguarda en capas, audio (también sin PortAudio), gatillo y validación, WebSockets, chat de YouTube, base de datos, panel y flujo completo del streamer.

---

## 🎬 Datos de Prueba y Herramientas para Grabación de Video

1. **Poblar la base de datos con datos de prueba:**
   ```powershell
   .\.venv\Scripts\python scripts/seed_demo_data.py
   ```
2. **Simulador por terminal (opcional):**
   ```powershell
   .\.venv\Scripts\python scripts/simulate_live_stream.py
   ```
3. **Tarjeta «Herramientas de Demostración en Vivo» del panel:** simula mensajes de chat, pulsos de voz y sugerencias en OBS, o un bucle continuo de actividad para grabar.

---

## 📋 Plan de Desarrollo

- [x] **Sprint 1:** SQLite (`aiosqlite`), gestor de estado, configuración y suite base de pruebas.
- [x] **Sprint 2:** WebSockets segmentados, chat de YouTube (`pytchat`), parser de URLs y control de sesión.
- [x] **Sprint 3:** Audio (VAD RMS), gatillo dual, ventana de validación de 30 s e informe post-stream.
- [x] **Sprint 4:** Panel `/config`, VU-meter, widget de OBS, medidor de combustible y pruebas E2E.
- [x] **Demo:** datos de prueba, simulador y herramientas para grabar.
- [x] **Sprint 5:** cola de IA ordenable (Gemini, Groq, Claude, ChatGPT) con pausas por proveedor, espectadores reales de YouTube e instalación limpia en Windows y Linux.
- [ ] **Siguiente:** aviso por voz al oído (TTS) e instalador para Windows.
