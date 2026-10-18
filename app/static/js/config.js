/**
 * Dashboard Controller - Realtime Streamer Helper
 * 
 * Gestiona la configuración, medidor de combustible, VU-meter en tiempo real,
 * ingesta de chat, control de sesión y análisis post-stream vía REST y WebSockets.
 */

(function () {
    'use strict';

    // Estado local
    let isSessionActive = false;
    let currentSessionId = null;
    let ws = null;
    let reconnectTimer = null;

    // Elementos DOM
    const sessionBadge = document.getElementById('session-badge');
    const wsBadge = document.getElementById('ws-badge');
    const btnToggleSession = document.getElementById('btn-toggle-session');
    const btnManualTrigger = document.getElementById('btn-manual-trigger');
    const btnCopyWidgetUrl = document.getElementById('btn-copy-widget-url');

    // Fuel Meter
    const fuelHoursEl = document.getElementById('fuel-hours');
    const fuelBarFill = document.getElementById('fuel-bar-fill');
    const fuelQuotaDetails = document.getElementById('fuel-quota-details');

    // YouTube Chat
    const ytUrlInput = document.getElementById('yt-url-input');
    const btnConnectChat = document.getElementById('btn-connect-chat');
    const btnDisconnectChat = document.getElementById('btn-disconnect-chat');
    const chatStatusPill = document.getElementById('chat-status-pill');
    const viewerCountBadge = document.getElementById('viewer-count-badge');
    const chatBox = document.getElementById('chat-window');

    // Audio & VU Meter
    const audioDeviceSelect = document.getElementById('audio-device-select');
    const btnRefreshDevices = document.getElementById('btn-refresh-devices');
    const noiseSlider = document.getElementById('noise-threshold-slider');
    const noiseValueDisplay = document.getElementById('noise-threshold-val');
    const vuBar = document.getElementById('vu-bar');
    const vuMarker = document.getElementById('vu-marker');
    const vuRmsValue = document.getElementById('vu-rms-value');
    const vuVoiceState = document.getElementById('vu-voice-state');

    // Configuración & Gatillo
    const chatInactiveSlider = document.getElementById('chat-inactivity-slider');
    const chatInactiveVal = document.getElementById('chat-inactivity-val');
    const voiceInactiveSlider = document.getElementById('voice-inactivity-slider');
    const voiceInactiveVal = document.getElementById('voice-inactivity-val');
    const cooldownSlider = document.getElementById('cooldown-slider');
    const cooldownVal = document.getElementById('cooldown-val');
    const languageSelect = document.getElementById('language-select');
    const categorySelect = document.getElementById('category-select');
    const chimeCheckbox = document.getElementById('chime-checkbox');
    const btnSaveConfig = document.getElementById('btn-save-config');

    // Gemini API
    const apiKeyInput = document.getElementById('gemini-api-key');
    const btnToggleKeyVisibility = document.getElementById('btn-toggle-key');
    const btnSaveApiKey = document.getElementById('btn-save-key');
    const keyStatusBadge = document.getElementById('key-status-badge');

    // Widget Tester
    const testTextInput = document.getElementById('test-text-input');
    const testTypeSelect = document.getElementById('test-type-select');
    const btnSendTestWidget = document.getElementById('btn-send-test-widget');

    // Post Stream Modal
    const btnAnalyzeSession = document.getElementById('btn-analyze-session');
    const reportModal = document.getElementById('report-modal');
    const btnCloseModal = document.getElementById('btn-close-modal');
    const reportContentEl = document.getElementById('report-content');
    const btnDownloadReport = document.getElementById('btn-download-report');
    let lastGeneratedMarkdown = "";

    /**
     * Sistema de Notificaciones Toast
     */
    function showToast(message, type = 'info') {
        const container = document.getElementById('toast-container');
        if (!container) return;

        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        toast.textContent = message;

        container.appendChild(toast);
        setTimeout(() => {
            toast.style.opacity = '0';
            setTimeout(() => toast.remove(), 300);
        }, 4000);
    }

    /**
     * Actualiza la interfaz del medidor de combustible y salvaguarda
     */
    async function refreshFuelMeter() {
        try {
            const res = await fetch('/api/config/fuel-meter');
            if (!res.ok) return;
            const data = await res.json();

            if (fuelHoursEl) {
                fuelHoursEl.textContent = `~${data.horas_asistencia_diaria_estimadas}h`;
            }

            if (fuelBarFill) {
                const pct = Math.min(100, Math.max(10, (data.horas_asistencia_diaria_estimadas / 24) * 100));
                fuelBarFill.style.width = `${pct}%`;
            }

            if (fuelQuotaDetails) {
                fuelQuotaDetails.textContent = `Intervalo mínimo: ${data.intervalo_minimo_entre_sugerencias_segundos}s | Cuota libre: ${data.limite_diario_solicitudes} peticiones/día`;
            }

            const safeguardText = document.getElementById('safeguard-status-text');
            const bufferBadge = document.getElementById('buffer-count-badge');

            if (safeguardText && data.modo_salvaguarda) {
                safeguardText.textContent = data.modo_salvaguarda;
                if (data.quota_exhausted || data.circuit_breaker_status === 'OPEN') {
                    safeguardText.style.color = '#F59E0B';
                } else {
                    safeguardText.style.color = '#38BDF8';
                }
            }

            if (bufferBadge && data.buffer_counts) {
                bufferBadge.textContent = `Búfer: ${data.buffer_counts.ancla_narrativa || 0} anclas / ${data.buffer_counts.rompehielos || 0} rompehielos`;
            }
        } catch (e) {
            console.warn('Error al obtener datos del medidor de combustible:', e);
        }
    }

    /**
     * Carga la lista de dispositivos de audio físicos
     */
    async function loadAudioDevices(selectedId = null) {
        if (!audioDeviceSelect) return;
        try {
            const res = await fetch('/api/config/audio-devices');
            if (!res.ok) return;
            const data = await res.json();

            audioDeviceSelect.innerHTML = '';
            const defOpt = document.createElement('option');
            defOpt.value = '';
            defOpt.textContent = 'Micrófono predeterminado del sistema';
            audioDeviceSelect.appendChild(defOpt);

            data.devices.forEach(dev => {
                const opt = document.createElement('option');
                opt.value = dev.id;
                opt.textContent = `${dev.name} (${dev.hostapi})`;
                if (selectedId !== null && String(dev.id) === String(selectedId)) {
                    opt.selected = true;
                }
                audioDeviceSelect.appendChild(opt);
            });
        } catch (e) {
            console.error('Error al cargar dispositivos de audio:', e);
        }
    }

    /**
     * Carga la configuración inicial desde SQLite
     */
    async function loadConfiguration() {
        try {
            const res = await fetch('/api/config');
            if (!res.ok) return;
            const data = await res.json();
            const cfg = data.config;

            if (chatInactiveSlider) {
                chatInactiveSlider.value = cfg.tiempo_inactividad_chat;
                chatInactiveVal.textContent = `${cfg.tiempo_inactividad_chat}s`;
            }

            if (voiceInactiveSlider) {
                voiceInactiveSlider.value = cfg.tiempo_inactividad_voz;
                voiceInactiveVal.textContent = `${cfg.tiempo_inactividad_voz}s`;
            }

            if (cooldownSlider) {
                cooldownSlider.value = cfg.cooldown_segundos;
                cooldownVal.textContent = `${cfg.cooldown_segundos}s`;
            }

            if (noiseSlider) {
                noiseSlider.value = cfg.umbral_ruido;
                noiseValueDisplay.textContent = Number(cfg.umbral_ruido).toFixed(3);
                updateThresholdMarker(cfg.umbral_ruido);
            }

            if (languageSelect) languageSelect.value = cfg.idioma || 'es';
            if (categorySelect && cfg.categoria_stream) categorySelect.value = cfg.categoria_stream;
            if (chimeCheckbox) chimeCheckbox.checked = cfg.sonido_notificacion;

            // Estado de la API Key
            if (keyStatusBadge) {
                if (data.has_api_key) {
                    keyStatusBadge.className = 'status-pill status-active';
                    keyStatusBadge.innerHTML = '<span class="status-dot"></span> Clave Configurada';
                } else {
                    keyStatusBadge.className = 'status-pill status-inactive';
                    keyStatusBadge.innerHTML = '<span class="status-dot"></span> Modo Contingencia (Sin Key)';
                }
            }

            // Dispositivos de audio
            await loadAudioDevices(cfg.audio_device_id);
            await refreshFuelMeter();

        } catch (e) {
            console.error('Error al cargar configuración:', e);
            showToast('Error al conectar con el servidor', 'error');
        }
    }

    /**
     * Mueve el marcador vertical de umbral en el VU-meter
     */
    function updateThresholdMarker(threshold) {
        if (!vuMarker) return;
        // Escala no lineal visual: umbral RMS va típicamente de 0.001 a 0.1
        const pct = Math.min(100, Math.max(2, (Number(threshold) / 0.1) * 100));
        vuMarker.style.left = `${pct}%`;
    }

    /**
     * Conecta al canal WebSockets del Dashboard (/ws/dashboard)
     */
    function connectWebSocket() {
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const host = window.location.host;
        const wsUrl = `${protocol}//${host}/ws/dashboard`;

        if (wsBadge) {
            wsBadge.className = 'status-pill status-inactive';
            wsBadge.innerHTML = '<span class="status-dot"></span> Conectando...';
        }

        ws = new WebSocket(wsUrl);

        ws.onopen = function () {
            if (wsBadge) {
                wsBadge.className = 'status-pill status-active';
                wsBadge.innerHTML = '<span class="status-dot"></span> WebSockets En Vivo';
            }
        };

        ws.onmessage = function (event) {
            try {
                const msg = JSON.parse(event.data);
                handleWsMessage(msg);
            } catch (err) {
                console.error('Error procesando mensaje WebSocket:', err);
            }
        };

        ws.onclose = function () {
            if (wsBadge) {
                wsBadge.className = 'status-pill status-inactive';
                wsBadge.innerHTML = '<span class="status-dot"></span> Desconectado';
            }
            clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(connectWebSocket, 2000);
        };

        ws.onerror = function () {
            ws.close();
        };
    }

    /**
     * Manejador de eventos WebSocket recibidos
     */
    function handleWsMessage(data) {
        // 1. Snapshot Inicial
        if (data.event === 'initial_state') {
            const st = data.state;
            setSessionState(st.is_session_active, st.session_id);
            if (st.is_chat_connected) {
                setChatConnectedState(true, data.video_id, st.sliding_window_size);
            }
            // Precargar mensajes históricos/demo en el chat si existen
            if (data.recent_messages && data.recent_messages.length > 0 && chatBox) {
                chatBox.innerHTML = '';
                data.recent_messages.forEach(msg => {
                    appendChatMessage(msg.autor, msg.texto);
                });
            }
            return;
        }

        // 2. VU-Meter en Vivo (~10Hz)
        if (data.event === 'vu_meter') {
            const rms = data.rms || 0.0;
            const isSpeech = data.is_speech;
            if (vuBar) {
                // Escala visual suave
                const pct = Math.min(100, (rms / 0.1) * 100);
                vuBar.style.width = `${pct}%`;
            }
            if (vuRmsValue) {
                vuRmsValue.textContent = Number(rms).toFixed(4);
            }
            if (vuVoiceState) {
                if (isSpeech) {
                    vuVoiceState.textContent = 'Voz detectada 🗣️';
                    vuVoiceState.style.color = 'var(--success)';
                } else {
                    vuVoiceState.textContent = 'Silencio 🤫';
                    vuVoiceState.style.color = 'var(--text-muted)';
                }
            }
            return;
        }

        // 3. Mensajes de Chat de YouTube
        if (data.event === 'chat_message') {
            appendChatMessage(data.author, data.text);
            if (viewerCountBadge && data.viewers !== undefined) {
                viewerCountBadge.textContent = `${data.viewers} Espectadores`;
            }
            return;
        }

        // 4. Cambios de Ciclo de Vida de Sesión
        if (data.event === 'session_started') {
            setSessionState(true, data.session_id);
            showToast(`Sesión iniciada: ${data.session_id}`, 'success');
            return;
        }

        if (data.event === 'session_stopped') {
            setSessionState(false, null);
            showToast('Sesión de streaming finalizada', 'info');
            return;
        }

        // 5. Sugerencia emitida al widget
        if (data.event === 'nueva_sugerencia') {
            showToast(`Sugerencia generada (#${data.id}): ${data.texto}`, 'info');
            refreshFuelMeter();
            return;
        }

        // 6. Validación de 30s completada
        if (data.event === 'sugerencia_evaluada') {
            const toastType = data.estado === 'Aceptada' ? 'success' : 'warning';
            showToast(`Sugerencia #${data.sugerencia_id}: ${data.estado} (Score: ${data.score})`, toastType);
            return;
        }
    }

    /**
     * Agrega mensaje al cuadro de chat en vivo con scroll automático
     */
    function appendChatMessage(author, text) {
        if (!chatBox) return;
        const msgDiv = document.createElement('div');
        msgDiv.className = 'chat-msg';

        const authorSpan = document.createElement('span');
        authorSpan.className = 'chat-author';
        authorSpan.textContent = `${author}:`;

        const textSpan = document.createElement('span');
        textSpan.className = 'chat-text';
        textSpan.textContent = text;

        msgDiv.appendChild(authorSpan);
        msgDiv.appendChild(textSpan);
        chatBox.appendChild(msgDiv);

        // Auto-scroll hacia el final
        chatBox.scrollTop = chatBox.scrollHeight;
    }

    /**
     * Actualiza el estado visual de la sesión activa
     */
    function setSessionState(active, sessionId) {
        isSessionActive = active;
        currentSessionId = sessionId;

        if (sessionBadge) {
            if (active) {
                sessionBadge.className = 'status-pill status-active';
                sessionBadge.innerHTML = `<span class="status-dot"></span> EN DIRECTO (${sessionId})`;
            } else {
                sessionBadge.className = 'status-pill status-inactive';
                sessionBadge.innerHTML = '<span class="status-dot"></span> Inactiva';
            }
        }

        if (btnToggleSession) {
            if (active) {
                btnToggleSession.className = 'btn btn-danger';
                btnToggleSession.textContent = '⏹ Finalizar Sesión';
            } else {
                btnToggleSession.className = 'btn btn-success';
                btnToggleSession.textContent = '▶ Iniciar Sesión';
            }
        }
    }

    /**
     * Actualiza el estado visual de conexión del chat de YouTube
     */
    function setChatConnectedState(connected, videoId = null, count = 0) {
        if (chatStatusPill) {
            if (connected) {
                chatStatusPill.className = 'status-pill status-active';
                chatStatusPill.innerHTML = `<span class="status-dot"></span> Chat Conectado (${videoId})`;
            } else {
                chatStatusPill.className = 'status-pill status-inactive';
                chatStatusPill.innerHTML = '<span class="status-dot"></span> Chat Desconectado';
            }
        }

        if (btnConnectChat) btnConnectChat.disabled = connected;
        if (btnDisconnectChat) btnDisconnectChat.disabled = !connected;
    }

    // =========================================================================
    // Manejadores de Eventos de Usuario
    // =========================================================================

    // Iniciar / Finalizar Sesión
    if (btnToggleSession) {
        btnToggleSession.addEventListener('click', async () => {
            const endpoint = isSessionActive ? '/api/stream/session/stop' : '/api/stream/session/start';
            try {
                const res = await fetch(endpoint, { method: 'POST' });
                const data = await res.json();
                if (data.success) {
                    setSessionState(!isSessionActive, data.session_id);
                } else {
                    showToast(data.message || 'Error al cambiar sesión', 'warning');
                }
            } catch (e) {
                showToast('Error de comunicación con la API', 'error');
            }
        });
    }

    // Botón Manual: Disparar Sugerencia Ahora
    if (btnManualTrigger) {
        btnManualTrigger.addEventListener('click', async () => {
            try {
                btnManualTrigger.disabled = true;
                const res = await fetch('/api/stream/session/trigger-now', { method: 'POST' });
                const data = await res.json();
                if (data.success) {
                    showToast('¡Sugerencia enviada a OBS Studio!', 'success');
                } else {
                    showToast(data.message || 'No se pudo generar la sugerencia', 'warning');
                }
            } catch (e) {
                showToast('Error al disparar sugerencia manual', 'error');
            } finally {
                setTimeout(() => { btnManualTrigger.disabled = false; }, 2000);
            }
        });
    }

    // Conectar Chat de YouTube
    if (btnConnectChat) {
        btnConnectChat.addEventListener('click', async () => {
            const urlVal = ytUrlInput.value.trim();
            if (!urlVal) {
                showToast('Ingresa una URL o ID de YouTube Live válida', 'warning');
                return;
            }

            try {
                btnConnectChat.disabled = true;
                const res = await fetch('/api/stream/chat/connect', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url_or_id: urlVal })
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    setChatConnectedState(true, data.video_id);
                    showToast(`Conectado al chat: ${data.video_id}`, 'success');
                } else {
                    showToast(data.detail || data.message || 'Fallo al conectar al chat', 'error');
                    btnConnectChat.disabled = false;
                }
            } catch (e) {
                showToast('Error de red al conectar al chat', 'error');
                btnConnectChat.disabled = false;
            }
        });
    }

    // Desconectar Chat de YouTube
    if (btnDisconnectChat) {
        btnDisconnectChat.addEventListener('click', async () => {
            try {
                const res = await fetch('/api/stream/chat/disconnect', { method: 'POST' });
                const data = await res.json();
                setChatConnectedState(false);
                showToast('Chat desconectado', 'info');
            } catch (e) {
                showToast('Error al desconectar chat', 'error');
            }
        });
    }

    // Copiar URL del Widget
    if (btnCopyWidgetUrl) {
        btnCopyWidgetUrl.addEventListener('click', () => {
            const widgetUrl = `${window.location.origin}/widget`;
            navigator.clipboard.writeText(widgetUrl).then(() => {
                showToast('¡Enlace del Widget copiado al portapapeles!', 'success');
            }).catch(() => {
                prompt('Copia el enlace del Browser Source para OBS:', widgetUrl);
            });
        });
    }

    // Probar Widget de OBS
    if (btnSendTestWidget) {
        btnSendTestWidget.addEventListener('click', async () => {
            const texto = testTextInput.value.trim() || '¡Esta es una sugerencia de prueba para OBS Studio!';
            const tipo = testTypeSelect.value;

            try {
                const res = await fetch('/api/stream/widget/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ texto, tipo, timeout: 15 })
                });
                const data = await res.json();
                if (data.success) {
                    showToast('Prueba enviada. Verifica la pantalla de OBS Studio', 'success');
                }
            } catch (e) {
                showToast('Error al enviar prueba al widget', 'error');
            }
        });
    }

    // Guardar Configuración de Inactividad & Audio
    if (btnSaveConfig) {
        btnSaveConfig.addEventListener('click', async () => {
            const payload = {
                tiempo_inactividad_chat: parseInt(chatInactiveSlider.value, 10),
                tiempo_inactividad_voz: parseInt(voiceInactiveSlider.value, 10),
                cooldown_segundos: parseInt(cooldownSlider.value, 10),
                umbral_ruido: parseFloat(noiseSlider.value),
                audio_device_id: audioDeviceSelect.value || null,
                idioma: languageSelect.value,
                categoria_stream: categorySelect ? categorySelect.value : 'gaming_general',
                sonido_notificacion: chimeCheckbox.checked
            };

            try {
                const res = await fetch('/api/config', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                const data = await res.json();
                if (data.success) {
                    showToast('Configuración guardada exitosamente', 'success');
                    await refreshFuelMeter();
                } else {
                    showToast('No se pudieron aplicar los cambios', 'warning');
                }
            } catch (e) {
                showToast('Error de red al guardar configuración', 'error');
            }
        });
    }

    // Guardar API Key de Gemini
    if (btnSaveApiKey) {
        btnSaveApiKey.addEventListener('click', async () => {
            const key = apiKeyInput.value.trim();
            if (!key) {
                showToast('Ingresa una API Key válida', 'warning');
                return;
            }

            try {
                const res = await fetch('/api/config', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ api_key: key })
                });
                const data = await res.json();
                if (data.success) {
                    showToast('Clave API de Gemini guardada correctamente', 'success');
                    apiKeyInput.value = '';
                    keyStatusBadge.className = 'status-pill status-active';
                    keyStatusBadge.innerHTML = '<span class="status-dot"></span> Clave Configurada';
                    await refreshFuelMeter();
                }
            } catch (e) {
                showToast('Error al guardar API Key', 'error');
            }
        });
    }

    // Ver / Ocultar API Key
    if (btnToggleKeyVisibility) {
        btnToggleKeyVisibility.addEventListener('click', () => {
            const type = apiKeyInput.getAttribute('type') === 'password' ? 'text' : 'password';
            apiKeyInput.setAttribute('type', type);
            btnToggleKeyVisibility.textContent = type === 'password' ? '👁' : '🔒';
        });
    }

    // Refrescar Dispositivos de Audio
    if (btnRefreshDevices) {
        btnRefreshDevices.addEventListener('click', async () => {
            await loadAudioDevices(audioDeviceSelect.value);
            showToast('Dispositivos de audio actualizados', 'info');
        });
    }

    // Sliders en vivo (actualizan el texto al arrastrar)
    if (chatInactiveSlider) {
        chatInactiveSlider.addEventListener('input', (e) => {
            chatInactiveVal.textContent = `${e.target.value}s`;
        });
    }
    if (voiceInactiveSlider) {
        voiceInactiveSlider.addEventListener('input', (e) => {
            voiceInactiveVal.textContent = `${e.target.value}s`;
        });
    }
    if (cooldownSlider) {
        cooldownSlider.addEventListener('input', (e) => {
            cooldownVal.textContent = `${e.target.value}s`;
        });
    }
    if (noiseSlider) {
        noiseSlider.addEventListener('input', (e) => {
            noiseValueDisplay.textContent = Number(e.target.value).toFixed(3);
            updateThresholdMarker(e.target.value);
        });
    }

    // Análisis Post-Stream
    if (btnAnalyzeSession) {
        btnAnalyzeSession.addEventListener('click', async () => {
            try {
                btnAnalyzeSession.disabled = true;
                btnAnalyzeSession.textContent = '⏳ Analizando sesión...';

                const res = await fetch('/api/stream/session/analyze', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ session_id: currentSessionId })
                });

                const data = await res.json();
                if (data.success && data.data) {
                    lastGeneratedMarkdown = data.data.markdown_completo || "";
                    if (reportContentEl) {
                        reportContentEl.textContent = lastGeneratedMarkdown;
                    }
                    if (reportModal) {
                        reportModal.style.display = 'flex';
                    }
                } else {
                    showToast(data.message || 'No se pudo generar el análisis post-stream', 'warning');
                }
            } catch (e) {
                showToast('Error al solicitar análisis post-stream', 'error');
            } finally {
                btnAnalyzeSession.disabled = false;
                btnAnalyzeSession.textContent = '📊 Analizar Sesión Post-Stream';
            }
        });
    }

    // Cerrar Modal de Análisis
    if (btnCloseModal && reportModal) {
        btnCloseModal.addEventListener('click', () => {
            reportModal.style.display = 'none';
        });
    }

    // Descargar Reporte en Markdown (.md)
    if (btnDownloadReport) {
        btnDownloadReport.addEventListener('click', () => {
            if (!lastGeneratedMarkdown) return;
            const blob = new Blob([lastGeneratedMarkdown], { type: 'text/markdown;charset=utf-8;' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `informe_stream_${currentSessionId || 'sesion'}.md`;
            a.click();
            URL.revokeObjectURL(url);
            showToast('Reporte descargado', 'success');
        });
    }

    // =========================================================================
    // Herramientas de Demostración en Vivo (Para Grabación de Video)
    // =========================================================================
    const btnDemoChat = document.getElementById('btn-demo-chat');
    const btnDemoVoice = document.getElementById('btn-demo-voice');
    const btnDemoObs = document.getElementById('btn-demo-obs');
    const btnDemoLoop = document.getElementById('btn-demo-loop');

    let demoLoopInterval = null;

    const DEMO_COMMENTS_POOL = [
        { author: "Valkyria_88", text: "¡Esa jugada estuvo épica! Casi no la cuentas jajaja 🔥" },
        { author: "PixelCat", text: "¿Vas a subir de nivel el arco o la espada primero?" },
        { author: "Dev_Lucas", text: "Qué fluida va la transmisión a 60 fps hoy 👍" },
        { author: "NekoChan_", text: "¡Hola a todos en el chat! Saludos desde Colombia 💖" },
        { author: "SpeedyGonzales", text: "Cuidado con la trampa en la esquina derecha ⚠️" },
        { author: "ShadowGamer", text: "¡Vamos con todo por el récord de hoy!" },
        { author: "Elena_Stream", text: "¿Mañana habrá directo a la misma hora?" },
        { author: "Carlos_R", text: "El combo pesado hace el doble de daño crítico" },
        { author: "GamerPro_99", text: "GG esa batalla, qué reflejos tienes" }
    ];

    const DEMO_OBS_SUGGESTIONS = [
        { texto: "¿En el chat alguno ya probó la nueva build o recomiendan la clásica?", tipo: "rompehielos" },
        { texto: "Pensando en voz alta: deberíamos farmear minerales antes de enfrentar al boss de la colina.", tipo: "ancla_narrativa" },
        { texto: "Trivia rápida: ¿recuerdan en qué zona encontramos el mapa secreto?", tipo: "trivia" },
        { texto: "¿Cuál ha sido su momento favorito del directo de hoy? Los leo en el chat.", tipo: "rompehielos" }
    ];

    let commentIndex = 0;
    let suggestionIndex = 0;

    // 1. Simular mensaje de chat
    if (btnDemoChat) {
        btnDemoChat.addEventListener('click', async () => {
            const comment = DEMO_COMMENTS_POOL[commentIndex % DEMO_COMMENTS_POOL.length];
            commentIndex++;
            try {
                await fetch('/api/stream/demo/simulate-chat', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(comment)
                });
            } catch (e) {
                console.warn('Error al simular chat:', e);
            }
        });
    }

    // 2. Simular pulso de voz en el VU-Meter
    if (btnDemoVoice) {
        btnDemoVoice.addEventListener('click', async () => {
            const pulseLevels = [0.035, 0.058, 0.042, 0.026, 0.005];
            pulseLevels.forEach((level, idx) => {
                setTimeout(async () => {
                    try {
                        await fetch('/api/stream/demo/simulate-audio', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                rms: level,
                                is_speech: level >= 0.018
                            })
                        });
                    } catch (e) {}
                }, idx * 120);
            });
        });
    }

    // 3. Simular sugerencia a OBS Studio
    if (btnDemoObs) {
        btnDemoObs.addEventListener('click', async () => {
            const sug = DEMO_OBS_SUGGESTIONS[suggestionIndex % DEMO_OBS_SUGGESTIONS.length];
            suggestionIndex++;
            try {
                await fetch('/api/stream/widget/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        texto: sug.texto,
                        tipo: sug.tipo,
                        timeout: 15
                    })
                });
                showToast(`Sugerencia enviada a OBS: ${sug.texto.slice(0, 35)}...`, 'info');
            } catch (e) {
                showToast('Error al enviar sugerencia a OBS', 'error');
            }
        });
    }

    // 4. Auto-simulación en bucle continuo
    if (btnDemoLoop) {
        btnDemoLoop.addEventListener('click', () => {
            if (demoLoopInterval) {
                clearInterval(demoLoopInterval);
                demoLoopInterval = null;
                btnDemoLoop.className = 'btn btn-primary';
                btnDemoLoop.textContent = '▶ Iniciar Auto-Simulación Dinámica';
                showToast('Auto-simulación detenida', 'info');
            } else {
                btnDemoLoop.className = 'btn btn-danger';
                btnDemoLoop.textContent = '⏸ Detener Auto-Simulación';
                showToast('Auto-simulación iniciada. ¡Listo para grabar tu video!', 'success');

                // Disparo inicial
                if (btnDemoChat) btnDemoChat.click();
                if (btnDemoVoice) setTimeout(() => btnDemoVoice.click(), 400);

                let step = 0;
                demoLoopInterval = setInterval(() => {
                    step++;
                    if (step % 2 === 0 && btnDemoChat) {
                        btnDemoChat.click();
                    }
                    if (step % 3 === 0 && btnDemoVoice) {
                        btnDemoVoice.click();
                    }
                    if (step % 8 === 0 && btnDemoObs) {
                        btnDemoObs.click();
                    }
                }, 2500);
            }
        });
    }

    // Inicialización al cargar la página
    window.addEventListener('DOMContentLoaded', () => {
        loadConfiguration();
        connectWebSocket();
    });

})();
