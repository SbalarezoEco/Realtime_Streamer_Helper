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
- **Widget Optimizado para OBS Studio (`/widget`):** Browser Source con fondo 100% transparente, tipografía de alto contraste, animación suave y alerta sonora sutil (chime opcional).
- **Análisis Asíncrono Post-Stream (`/analisis-post-stream`):** Resumen integral de la sesión con métricas de retención, tasa de sugerencias aceptadas y recomendaciones para el siguiente directo.

---

## 🛠️ Stack Tecnológico

- **Backend:** Python 3.10+, FastAPI, `asyncio`, Uvicorn.
- **Conectividad:** WebSockets nativos de alto rendimiento.
- **Ingesta de Chat:** `pytchat` (streaming asíncrono en vivo de YouTube sin cuota API) y soporte OBS WebSocket.
- **IA en la Nube:** Google Gemini Flash (`google-genai` SDK).
- **IA Local:** `faster-whisper` (`compute_type="int8"` en CPU) y `sentence-transformers` (`all-MiniLM-L6-v2`).
- **Base de Datos:** SQLite asíncrono con `aiosqlite` en modo WAL.
- **Frontend:** HTML5, CSS3, Vanilla JavaScript (sin frameworks pesados).

---

## 📐 Arquitectura de la Base de Datos

El sistema gestiona de forma autónoma 4 tablas en SQLite:
1. `Configuracion_Usuario`: Ajustes de API Key, dispositivo de audio, umbrales de inactividad, modo de audio e idioma.
2. `Log_Chat`: Historial y ventana deslizante de los mensajes del chat en vivo.
3. `Registro_Sugerencias_LLM`: Registro de cada sugerencia emitida con espectadores concurrentes y tokens consumidos.
4. `Validacion_Desempeno_IA`: Registro de similitud semántica y estado (`Aceptada` vs `Ignorada`) tras la ventana de escucha.

---

## 🧪 Pruebas Automatizadas

El proyecto incluye una suite completa de pruebas unitarias, de integración y de resiliencia ante usuarios no técnicos:
```powershell
# Ejecutar todas las pruebas con pytest
.\.venv\Scripts\pytest -v tests
```
- **17 pruebas automatizadas:**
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
- [ ] **Sprint 2:** WebSockets Hub, Ingesta de YouTube (`pytchat`) y Ventana Deslizante de Contexto.
- [ ] **Sprint 3:** Audio Service (VAD + `faster-whisper`), Gatillo Dual, Gemini LLM, Validación Semántica y Análisis Post-Stream.
- [ ] **Sprint 4:** Frontend Dashboard (`/config`), VU-Meter, Widget OBS (`/widget`), Medidor de Combustible y Pruebas E2E.
