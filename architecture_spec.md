# Especificación Maestra de Arquitectura: Realtime Streamer Helper

Esta especificación formaliza todas las decisiones de diseño arquitectónico y funcional validadas tras la sesión de refinamiento exhaustivo (`/grill-me`).

---

## 1. Principios de Diseño del Sistema

1. **Cero Costos Operativos (100% Free-Tier):**
   - El sistema opera sin requerir cuentas de pago ni tarjetas de crédito.
   - Chat de YouTube capturado en vivo sin consumir cuotas de YouTube Data v3 API.
   - IA en la nube mediante **Google Gemini Free Tier** (con modelo Flash ultra-rápido).
   - Inferencia local (Whisper y MiniLM) optimizada para CPU sin requerir tarjeta gráfica dedicada.
2. **Impacto Mínimo en Recursos de Transmisión:**
   - La aplicación no compite con el codificador de OBS (NVENC/x264) ni con los videojuegos en ejecución.
   - Silencio monitoreado mediante VAD/RMS ultraligero (<0.5% CPU).
3. **Resiliencia y Asincronía Total:**
   - FastAPI como núcleo reactivo. Cero bloqueos en el Event Loop. Toda inferencia de CPU offloadeada a hilos secundarios.

---

## 2. Decisiones de Arquitectura Refinadas

### 2.1 Conexión con YouTube Live y Detección de Chat
- **Método Primario:** Ingreso de URL o Video ID en el Dashboard `/config`. Procesamiento directo con `pytchat` en streaming asíncrono.
- **Método Secundario (Opcional):** Integración local con OBS WebSocket para autodetectar la sesión activa de streaming si OBS está en vivo.

### 2.2 Estrategia Acústica y Modos de Inferencia
El panel `/config` ofrece un selector de modo:
- **Modo Rendimiento Máximo (Predeterminado):**
  - VAD/RMS continuo mide energía del micrófono en bloques pequeños (<0.5% CPU).
  - Si el nivel supera el umbral de ruido, actualiza la marca de tiempo de "Voz activa" sin transcribir.
  - Whisper (`faster-whisper` en `int8`) se activa **únicamente** en la ventana de 30 segundos tras emitir una sugerencia para validar si fue aceptada.
- **Modo Transcripción Total:**
  - Whisper transcribe de forma continua en chunks periódicos (5-10 s) para almacenar el log completo de todo lo hablado en la transmisión.

### 2.3 Selección de Micrófono y Calibración
- Enumeración de todos los dispositivos de audio disponibles (`sounddevice`).
- Selector de dispositivo en `/config` compatible con micrófonos dedicados (USB, interfaces físicas y cables virtuales como Voicemeeter o Wave Link).
- **VU-Meter en vivo:** Barra gráfica interactiva en el panel para visualizar el nivel de ganancia del micrófono en tiempo real y ajustar el umbral de silencio numéricamente.

### 2.4 Gatillo Dual (Dual Trigger), Anti-Spam y Retroceso Inteligente
- Evalúa:
  $$\Delta t_{\text{chat}} \ge T_{\text{inactividad\_chat}} \quad \land \quad \Delta t_{\text{voz}} \ge T_{\text{inactividad\_voz}}$$
- **Cooldown:** Tiempo mínimo de espera entre sugerencias (configurable, 60s - 90s).
- **Retroceso Inteligente (Smart Backoff):** Si el streamer ignora 3 sugerencias consecutivas, el sistema pausa o duplica el tiempo de espera para evitar spam visual y cuidar los tokens de Gemini.
- **Gatillo Manual:** Botón "Generar sugerencia ahora" en el Dashboard para forzar una sugerencia a demanda.

### 2.5 Widget de OBS Studio (`/widget`)
- Fuente de navegador (`Browser Source`) con fondo transparente (`background: transparent`).
- Tipografía de alta legibilidad con borde/sombra pronunciada contra fondos claros y oscuros.
- Desaparición automática animada tras 15 segundos.
- **Chime auditivo opcional:** Sonido sutil configurable y muteable emitido por el widget para avisar al streamer de una sugerencia entrante.
- **Botón "Probar Widget":** En `/config` para emitir una sugerencia simulada y ajustar el posicionamiento en OBS Studio.

### 2.6 Ciclo de Vida de Sesión y Análisis Post-Stream
- Controles de sesión explícitos: `Iniciar Asistencia` y `Finalizar y Analizar`.
- Toggle opcional: `Auto-detectar fin de stream vía YouTube/OBS para finalizar sesión automáticamente`.
- Al finalizar, `/analisis-post-stream` consulta la base de datos de la sesión y ejecuta una llamada analítica a Gemini para generar:
  - Resumen ejecutivo de la transmisión.
  - Tasa de efectividad de las sugerencias (Aceptadas vs Ignoradas).
  - Puntos de retención e ideas de mejora para el próximo stream.
  - Visualización en dashboard interactivo con botón de exportación a Markdown/JSON.

### 2.7 Soporte Multi-idioma
- Selector de idioma en `/config` (Español predeterminado, Inglés, etc.).
- Sincroniza el system prompt de Gemini y el decodificador de idioma de Whisper.

---

## 3. Modelo de Datos (SQLite)

```mermaid
erDiagram
    Configuracion_Usuario {
        int id PK
        string api_key
        int tiempo_inactividad_chat
        int tiempo_inactividad_voz
        string modelo_llm
        string modo_audio
        string audio_device_id
        float umbral_ruido
        int cooldown_segundos
        string idioma
        boolean auto_finalizar_stream
        boolean sonido_notificacion
    }

    Log_Chat {
        int id PK
        string sesion_id
        datetime timestamp
        string autor
        string texto
    }

    Registro_Sugerencias_LLM {
        int id PK
        string sesion_id
        datetime timestamp
        int espectadores
        string texto_sugerencia
        int tokens_usados
        string tipo_sugerencia
    }

    Validacion_Desempeno_IA {
        int id PK
        int sugerencia_id FK
        string texto_transcrito
        float score_similitud
        string estado
    }

    Registro_Sugerencias_LLM ||--o| Validacion_Desempeno_IA : valida
```
