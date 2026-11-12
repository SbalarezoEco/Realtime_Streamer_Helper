/**
 * OBS Studio Browser Source Widget Controller
 * 
 * Escucha eventos por WebSocket en /ws/widget y despliega
 * las sugerencias. La actual queda fija hasta la siguiente; las 2 anteriores quedan
 * visibles y atenuadas encima (como un chat).
 */

(function () {
    'use strict';

    const card = document.getElementById('suggestion-card');
    const badge = document.getElementById('suggestion-badge');
    const textEl = document.getElementById('suggestion-text');
    const historyEl = document.getElementById('suggestion-history');
    // Sugerencias anteriores que quedan visibles (atenuadas) encima de la actual
    const MAX_HISTORY = 2;

    let hideTimeout = null;
    let ws = null;
    let reconnectDelay = 1000;
    const MAX_RECONNECT_DELAY = 10000;

    /**
     * Sintetizador de sonido sutil (Chime) usando Web Audio API.
     * Cero dependencias de archivos externos para evitar errores en OBS Browser Source.
     */
    function playChime() {
        try {
            const AudioContext = window.AudioContext || window.webkitAudioContext;
            if (!AudioContext) return;
            const ctx = new AudioContext();

            // Dos tonos armónicos suaves (Re5 -> La5)
            const notes = [587.33, 880.00];
            const startTime = ctx.currentTime;

            notes.forEach((freq, idx) => {
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();

                osc.type = 'sine';
                osc.frequency.setValueAtTime(freq, startTime + (idx * 0.08));

                gain.gain.setValueAtTime(0.001, startTime + (idx * 0.08));
                gain.gain.exponentialRampToValueAtTime(0.12, startTime + (idx * 0.08) + 0.02);
                gain.gain.exponentialRampToValueAtTime(0.0001, startTime + (idx * 0.08) + 0.45);

                osc.connect(gain);
                gain.connect(ctx.destination);

                osc.start(startTime + (idx * 0.08));
                osc.stop(startTime + (idx * 0.08) + 0.5);
            });
        } catch (e) {
            console.warn('No se pudo reproducir audio chime:', e);
        }
    }

    /**
     * Muestra la tarjeta de sugerencia y programa su ocultación.
     */
    function showSuggestion(data) {
        if (!card || !textEl || !badge) return;

        // Limpiar temporizadores anteriores si los hubiera
        if (hideTimeout) {
            clearTimeout(hideTimeout);
            hideTimeout = null;
        }

        // La sugerencia que estaba en pantalla pasa al historial (no desaparece)
        const previous = card.classList.contains('visible') && card.dataset.placeholder !== '1'
            ? textEl.textContent.trim() : '';
        delete card.dataset.placeholder;
        if (historyEl && previous) {
            const item = document.createElement('div');
            item.className = 'history-item';
            item.textContent = previous;
            historyEl.appendChild(item);
            while (historyEl.childElementCount > MAX_HISTORY) {
                historyEl.removeChild(historyEl.firstChild);
            }
        }

        // Configurar texto
        textEl.textContent = data.texto || 'Sugerencia disponible';

        // Configurar badge según el tipo
        const tipo = (data.tipo || 'rompehielos').toLowerCase();
        badge.className = 'badge';

        if (tipo.includes('continuar')) {
            badge.classList.add('badge-ancla');
            badge.innerHTML = '<span>💡</span> Para seguir hablando';
        } else if (tipo.includes('ancla')) {
            badge.classList.add('badge-ancla');
            badge.innerHTML = '<span>💡</span> Ancla Narrativa';
        } else if (tipo.includes('trivia')) {
            badge.classList.add('badge-trivia');
            badge.innerHTML = '<span>❓</span> Trivia';
        } else if (tipo.includes('test') || tipo.includes('prueba')) {
            badge.classList.add('badge-test');
            badge.innerHTML = '<span>🧪</span> Calibración OBS';
        } else {
            badge.classList.add('badge-rompehielos');
            badge.innerHTML = '<span>❄️</span> Rompehielos';
        }

        // Reproducir sonido si está habilitado
        if (data.sonido !== false) {
            playChime();
        }

        // Mostrar elemento con transición CSS
        card.classList.remove('hiding');
        card.classList.add('visible');

        // Confirmar al servidor cuándo la sugerencia ya está en pantalla (mide la latencia real).
        // Se espera al siguiente cuadro pintado para no adelantar la marca.
        if (data.id && Number(data.id) > 0 && Number(data.id) !== 999999) {
            requestAnimationFrame(() => requestAnimationFrame(() => {
                if (ws && ws.readyState === WebSocket.OPEN) {
                    ws.send(JSON.stringify({ event: 'sugerencia_visible', id: Number(data.id) }));
                }
            }));
        }

        // Sin ocultamiento automático: la sugerencia queda fija hasta que llega la siguiente,
        // para que el creador la lea cuando quiera.
    }

    /**
     * Oculta suavemente la tarjeta.
     */
    function hideSuggestion() {
        if (!card) return;
        card.classList.remove('visible');
        card.classList.add('hiding');

        setTimeout(() => {
            card.classList.remove('hiding');
        }, 550);
    }

    /**
     * Conecta al WebSocket exclusivo del widget (/ws/widget).
     */
    function connectWebSocket() {
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const host = window.location.host;
        const wsUrl = `${protocol}//${host}/ws/widget`;

        console.log(`[OBS Widget] Conectando a ${wsUrl}...`);
        ws = new WebSocket(wsUrl);

        ws.onopen = function () {
            console.log('[OBS Widget] Conectado exitosamente al servidor.');
            reconnectDelay = 1000;
        };

        ws.onmessage = function (event) {
            try {
                const message = JSON.parse(event.data);
                console.log('[OBS Widget] Mensaje recibido:', message);

                if (message.event === 'nueva_sugerencia') {
                    showSuggestion(message);
                }
            } catch (err) {
                console.error('[OBS Widget] Error al parsear mensaje:', err);
            }
        };

        ws.onclose = function () {
            console.warn(`[OBS Widget] Conexión cerrada. Reconectando en ${reconnectDelay}ms...`);
            setTimeout(connectWebSocket, reconnectDelay);
            reconnectDelay = Math.min(reconnectDelay * 1.5, MAX_RECONNECT_DELAY);
        };

        ws.onerror = function (error) {
            console.error('[OBS Widget] Error en WebSocket:', error);
            ws.close();
        };
    }

    // Fuera de OBS (pestaña normal del navegador) el fondo transparente se ve blanco y la
    // tarjeta oculta parece un fallo: se muestra fondo oscuro y un aviso de espera.
    function setupStandaloneView() {
        if (window.obsstudio) return;  // en OBS se conserva la transparencia
        document.documentElement.style.setProperty('background', '#0B1120', 'important');
        document.body.style.setProperty('background', '#0B1120', 'important');
        if (textEl && card && !card.classList.contains('visible')) {
            textEl.textContent = 'Conectado. Esperando la próxima sugerencia…';
            card.dataset.placeholder = '1';
            card.classList.add('visible');
        }
    }

    // Inicializar conexión
    window.addEventListener('DOMContentLoaded', () => {
        setupStandaloneView();
        connectWebSocket();
    });

    // Permitir pruebas manuales desde consola
    window.__testWidget = function (text, tipo) {
        showSuggestion({
            texto: text || "¡Esta es una sugerencia de prueba para OBS Studio!",
            tipo: tipo || "rompehielos",
            timeout: 10
        });
    };
})();
