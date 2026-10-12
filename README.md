# Realtime Streamer Helper 🎙️🤖

Asistente conversacional inteligente y ultraligero para micro-streamers en **YouTube Live** y **OBS Studio**. El sistema monitorea en tiempo real la inactividad del chat y del micrófono del streamer para ofrecer sugerencias de interacción (rompehielos, anclas narrativas y trivias) generadas por IA (Google Gemini Flash) con validación acústica local (Whisper y Embeddings Semánticos).

---

## 🌟 Características Principales

- **100% Gratuito (Zero-Cost Stack):** Funciona íntegramente con servicios y modelos gratuitos (Gemini Free Tier, Whisper local por CPU, captura de YouTube sin cuotas de API de pago).
- **Gatillo de Inactividad Dual (Dual Trigger):** Detecta cuando el chat guarda silencio y el streamer calla para emitir sugerencias contextualmente oportunas.
- **Conciencia de Audiencia:**
  - *0 a 1 espectadores:* Anclas narrativas y monólogos reflexivos en voz alta.
  - *2 o más espectadores:* Rompehielos interactivos, trivias y preguntas directas.
- **Eficiencia Acústica Extrema:**
  - *Modo Rendimiento Máximo:* VAD por energía RMS (<0.5% CPU). Whisper se activa únicamente durante 30 segundos tras cada sugerencia para comprobar si el streamer la aceptó.
  - *Modo Transcripción Total:* Transcripción continua para registro íntegro de la sesión.
- **Selector de Micrófono & VU-Meter en Vivo:** Selección precisa del dispositivo de entrada y calibración gráfica del umbral de ruido.
- **Anti-Spam & Smart Backoff:** Cooldown configurable y retroceso inteligente si se ignoran sugerencias consecutivas.
- **Canales WebSockets Segmentados (Cero Lag en OBS):**
  - `/ws/widget`: Canal exclusivo para el Browser Source de OBS Studio (recibe únicamente las sugerencias, sin tráfico de telemetría).
  - `/ws/dashboard`: Canal para el panel web (recibe chat en vivo, métricas de audio RMS y estado de conexión).
- **Widget Optimizado para OBS Studio (`/widget`):** Browser Source con fondo 100% transparente, tipografía de alto contraste, animación suave y alerta sonora sutil (chime opcional).
- **Análisis Asíncrono Post-Stream (`/analisis-post-stream`):** Resumen integral de la sesión con métricas de retención, tasa de sugerencias aceptadas y recomendaciones para el siguiente directo.

---

## 🛠️ Stack Tecnológico

- **Backend:** Python 3.10+, FastAPI, `asyncio`, Uvicorn.
- **Conectividad:** WebSockets nativos de alto rendimiento segmentados por rol.
- **Ingesta de Chat:** `pytchat` (streaming asíncrono en vivo de YouTube sin cuota API) con parser inteligente de URLs.
- **IA en la Nube:** Google Gemini Flash (`google-genai` SDK).
- **IA Local:** `faster-whisper` (`compute_type="int8"` en CPU) y `sentence-transformers` (`all-MiniLM-L6-v2`).
- **Base de Datos:** SQLite asíncrono con `aiosqlite` en modo WAL.
- **Frontend:** HTML5, CSS3, Vanilla JavaScript (sin frameworks pesados).

---

## 📐 Endpoints Principales

| Ruta | Método / Protocolo | Descripción |
| :--- | :--- | :--- |
| `/api/health` | `GET` | Estado del sistema, gestor de estado y clientes conectados |
| `/api/stream/chat/connect` | `POST` | Conectar al chat en vivo mediante URL o ID de YouTube |
| `/api/stream/chat/disconnect` | `POST` | Desconectar el servicio de chat |
| `/api/stream/chat/status` | `GET` | Estado del chat y mensajes en la ventana deslizante |
| `/api/stream/session/start` | `POST` | Iniciar sesión oficial de streaming (activa persistencia SQLite) |
| `/api/stream/session/stop` | `POST` | Finalizar sesión activa de streaming |
| `/api/stream/widget/test` | `POST` | Emitir sugerencia de prueba hacia OBS para calibración |
| `/ws/widget` | `WebSocket` | Canal exclusivo para OBS Studio Browser Source |
| `/ws/dashboard` | `WebSocket` | Canal de telemetría y chat para el panel de control |

---

## 🧪 Pruebas Automatizadas

El proyecto incluye una suite completa de pruebas unitarias, de integración y de resiliencia ante usuarios no técnicos:
```powershell
# Ejecutar todas las pruebas con pytest
.\.venv\Scripts\pytest -v tests
```
- **29 pruebas automatizadas (100% aprobadas):**
  - `tests/test_youtube_parser.py`: Parser tolerante para URLs estándar, cortas, `/live/`, parámetros accidentales y mensajes claros ante links de canales.
  - `tests/test_websockets.py`: Aislamiento estricto de canales (/ws/widget vs /ws/dashboard) y poda de conexiones caídas.
  - `tests/test_websockets_e2e.py`: Conexión e intercambio de estado en endpoints WebSocket reales de FastAPI.
  - `tests/test_chat_service.py`: Ingesta de chat en bucle no bloqueante, ventana deslizante y persistencia condicional a sesión activa.
  - `tests/test_stream_api.py`: Ciclo de vida de sesión, endpoints de chat y emisión de sugerencias de prueba para OBS.
  - `tests/test_config.py`: Validación de configuración, sanitización de espacios en API keys y normalización de idiomas.
  - `tests/test_database.py`: Creación idempotente de tablas SQLite, modo WAL y operaciones CRUD completas.
  - `tests/test_state_manager.py`: Ciclo de vida de sesión, ventana deslizante, lógica del Gatillo Dual y Smart Backoff.
  - `tests/test_integration_flow.py`: Verificación del endpoint de salud y ciclo de vida de FastAPI.
  - `tests/test_user_resilience.py`: Soporte para emojis, caracteres especiales en chat y tolerancia a fallos en campos extra.

---

## 🚀 Inicio Rápido

1. **Crear entorno virtual e instalar dependencias:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   ```
2. **Ejecutar el servidor:**
   ```powershell
   .\.venv\Scripts\python run.py
   ```
3. **Acceder a las interfaces:**
   - Panel de control: `http://localhost:8000/config`
   - Widget para OBS: `http://localhost:8000/widget`

---

## 📋 Plan de Desarrollo

- [x] **Fase 0:** Definición Arquitectónica, Refinamiento (`/grill-me`) y Setup de Plugins.
- [x] **Sprint 1:** Modelos SQLite (`aiosqlite`), Gestor de Estado (`AppStateManager`), Configuración y Base Backend con Suite de Tests.
- [x] **Sprint 2:** WebSockets Hub Segmentado, Ingesta de YouTube (`pytchat`), Parser de URLs y Control de Sesión.
- [ ] **Sprint 3:** Audio Service (VAD + `faster-whisper`), Gatillo Dual, Gemini LLM, Validación Semántica y Análisis Post-Stream.
- [ ] **Sprint 4:** Frontend Dashboard (`/config`), VU-Meter, Widget OBS (`/widget`), Medidor de Combustible y Pruebas E2E.
