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
- **Arquitectura de Salvaguarda en 5 Capas (Zero-Failure Safeguard):**
  - *Búfer Dinámico en Memoria:* Entrega instantánea (0ms) sin realizar llamadas de red.
  - *Generación por Lote (Batch Prompting):* 1 sola petición a Gemini (1 RPD) genera 10-14 sugerencias de alta densidad, multiplicando por 10 el rendimiento de la cuota gratuita.
  - *Circuit Breaker Proactivo:* Bloquea reintentos ante errores `429 (ResourceExhausted)` o `503 (Unavailable)` para no quemar la cuota diaria y activa el modo de ahorro sin interrupción visual en OBS.
  - *Caché Persistente en SQLite:* Tabla `Sugerencias_Cache_Local` que reutiliza sugerencias exitosas de transmisiones anteriores según la temática del juego.
  - *Banco Semilla Frío Offline:* Más de 60 disparadores conversacionales pre-empaquetados y clasificados por categoría (competitivo, historia, charla, dev, general) disponibles desde el segundo 0 ($t=0$).
  - *Validación 100% Local:* Eliminación total de llamadas a la nube para embeddings en la verificación acústica, ahorrando el 50% de las peticiones diarias.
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
| `/api/config` | `GET` / `PUT` | Consulta y actualización de configuración del usuario en SQLite |
| `/api/config/audio-devices` | `GET` | Enumeración de micrófonos y dispositivos de audio del sistema |
| `/api/config/fuel-meter` | `GET` | Estimación de horas de transmisión restantes (Medidor de Combustible) |
| `/api/stream/chat/connect` | `POST` | Conectar al chat en vivo mediante URL o ID de YouTube |
| `/api/stream/chat/disconnect` | `POST` | Desconectar el servicio de chat |
| `/api/stream/chat/status` | `GET` | Estado del chat y mensajes en la ventana deslizante |
| `/api/stream/audio/start` | `POST` | Iniciar captura de audio y VAD para el micrófono seleccionado |
| `/api/stream/audio/stop` | `POST` | Detener captura de audio |
| `/api/stream/audio/status` | `GET` | Estado del micrófono, RMS actual y actividad de voz |
| `/api/stream/session/start` | `POST` | Iniciar sesión oficial de streaming (activa persistencia SQLite y gatillo) |
| `/api/stream/session/stop` | `POST` | Finalizar sesión activa de streaming |
| `/api/stream/session/trigger-now`| `POST` | Forzar generación inmediata de sugerencia a demanda (botón de pánico) |
| `/api/stream/session/analyze` | `POST` | Generar informe analítico post-stream (JSON y Markdown ejecutivo) |
| `/api/stream/widget/test` | `POST` | Emitir sugerencia de prueba hacia OBS para calibración |
| `/config` | `GET` | Panel de control web interactivo (Dashboard) |
| `/widget` | `GET` | Widget optimizado para OBS Studio Browser Source |
| `/` | `GET` | Redirección automática hacia el dashboard (`/config`) |
| `/ws/widget` | `WebSocket` | Canal exclusivo para OBS Studio Browser Source |
| `/ws/dashboard` | `WebSocket` | Canal de telemetría y chat para el panel de control |

---

## 🧪 Pruebas Automatizadas

El proyecto incluye una suite completa de pruebas unitarias, de integración, de interfaz y de resiliencia ante usuarios no técnicos:
```powershell
# Ejecutar todas las pruebas con pytest
.\.venv\Scripts\pytest -v tests
```
- **60 pruebas automatizadas (100% aprobadas):**
  - `tests/test_seed_bank.py`: Catálogo offline (Banco Semilla Frío) con 50+ disparadores estructurados y selectores por audiencia.
  - `tests/test_circuit_breaker.py`: Ciclo de vida del Circuit Breaker (CLOSED, OPEN, HALF_OPEN) y operaciones del búfer dinámico.
  - `tests/test_resilience_safeguard_pipeline.py`: Flujo de integración de la salvaguarda en 5 capas ante cuota 429, caídas de red y arranque en frío ($t=0$).
  - `tests/test_demo_endpoints.py`: Endpoints de simulación interactiva para grabación de video (chat y pulso de voz).
  - `tests/test_e2e_user_journey.py`: Simulación integral de la experiencia del streamer (configuración, medidor de combustible, directo, chat, sugerencia, detención y reporte analítico post-stream).
  - `tests/test_frontend_ui.py`: Entrega de páginas HTML5 (`/config`, `/widget`, `/`), validación estricta de CSS para OBS (fondo transparente y alto contraste) y scripts de WebSockets.
  - `tests/test_audio_service.py`: Detección de energía RMS, buffer circular de audio, arranque/parada y enumeración de dispositivos físicos.
  - `tests/test_llm_service.py`: Generación adaptativa según audiencia (ancla narrativa vs rompehielos), fallback de contingencia sin API Key y cálculo de similitud semántica.
  - `tests/test_trigger_and_validation.py`: Bucle del Gatillo Dual y ciclo completo de validación acústica de 30 segundos con persistencia en SQLite.
  - `tests/test_post_stream.py`: Generación de informe post-stream ejecutivo (Markdown y métricas clave) para sesiones con y sin actividad.
  - `tests/test_config_api.py`: Endpoints REST para configuración del usuario, medidor de combustible, disparo manual y análisis post-stream.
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

## 🎬 Datos de Prueba y Herramientas para Grabación de Video

Para facilitar grabaciones de demostración, pruebas offline o creación de videos explicativos del producto sin necesidad de tener un directo de YouTube activo ni un micrófono conectado:

1. **Poblar la base de datos con datos de prueba realistas:**
   ```powershell
   .\.venv\Scripts\python scripts/seed_demo_data.py
   ```
   *Crea una sesión histórica completa con 14 mensajes reales de chat, métricas y 4 sugerencias previas analizadas.*

2. **Simulador Interactivo por Terminal (opcional):**
   ```powershell
   .\.venv\Scripts\python scripts/simulate_live_stream.py
   ```
   *Permite emitir mensajes de chat aleatorios, simular actividad de voz en el VU-meter o lanzar sugerencias animadas al widget de OBS mientras grabas.*

3. **Controles de Demostración en el Dashboard (`/config`):**
   En la parte inferior del panel se encuentra la tarjeta **"Herramientas de Demostración en Vivo"**:
   - **Simular Mensaje de Chat:** Inyecta mensajes al visor en tiempo real.
   - **Simular Pulso de Voz:** Activa el VU-meter y el indicador de habla.
   - **Enviar Sugerencia a OBS:** Lanza un pop-up con sonido durante 15s en OBS.
   - **Auto-Simulación Dinámica:** Alterna un bucle continuo de actividad para que las interfaces se vean vivas mientras hablas a cámara.
   - **Analizar Sesión Post-Stream:** Genera instantáneamente el reporte ejecutivo con métricas visuales y Markdown descargable.

---

## 🎥 Configuración en OBS Studio

1. En **OBS Studio**, añade una nueva fuente: **Navegador (Browser Source)**.
2. Configura los siguientes parámetros:
   - **URL:** `http://localhost:8000/widget`
   - **Ancho (Width):** `800`
   - **Alto (Height):** `300`
   - **CSS personalizado:** *(dejar vacío, el widget ya gestiona la transparencia absoluta)*.
   - **Controlar audio vía OBS:** *(opcional si deseas nivelar el chime sutil desde el mezclador de OBS)*.
3. Presiona el botón **"Copiar Enlace OBS"** o **"Probar"** en el panel de control (`http://localhost:8000/config`) para verificar la animación.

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
- [x] **Sprint 3:** Audio Service (VAD RMS), Gatillo Dual, Gemini LLM (Flash + Similitud Semántica), Ventana de Validación 30s y Análisis Post-Stream.
- [x] **Sprint 4:** Frontend Dashboard (`/config`), VU-Meter, Widget OBS (`/widget`), Medidor de Combustible y Suite de Pruebas E2E.
- [x] **Demo & Video Assets:** Semillas de datos realistas, simulador en vivo y herramientas interactivas para grabación de pantalla.
