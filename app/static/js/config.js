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
    const fuelActiveProviderEl = document.getElementById('fuel-active-provider');
    const lastSuggestionOriginEl = document.getElementById('last-suggestion-origin');
    const lastGenerationOriginEl = document.getElementById('last-generation-origin');
    const fuelPausedList = document.getElementById('fuel-paused-list');
    const fuelModeBadge = document.getElementById('fuel-mode-badge');
    const fuelBarFill = document.getElementById('fuel-bar-fill');
    const fuelQuotaDetails = document.getElementById('fuel-quota-details');

    // YouTube Chat
    const ytUrlInput = document.getElementById('yt-url-input');
    const btnConnectChat = document.getElementById('btn-connect-chat');
    const btnDisconnectChat = document.getElementById('btn-disconnect-chat');
    const chatStatusPill = document.getElementById('chat-status-pill');
    const viewerCountBadge = document.getElementById('viewer-count-badge');
    const audienceModePill = document.getElementById('audience-mode-pill');
    const viewerFreshness = document.getElementById('viewer-freshness');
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
    const sessionConditionSelect = document.getElementById('session-condition-select');
    const voiceDetectorSelect = document.getElementById('voice-detector-select');
    const vadFallbackCheckbox = document.getElementById('vad-fallback-checkbox');
    const whisperModelSelect = document.getElementById('whisper-model-select');
    const voiceDetectorActive = document.getElementById('voice-detector-active');
    const transcriptBox = document.getElementById('transcript-box');
    const suggestionsBox = document.getElementById('suggestions-box');
    const streamTitleInput = document.getElementById('stream-title-input');
    const transcriptBufferInput = document.getElementById('transcript-buffer-input');
    const chatContextInput = document.getElementById('chat-context-input');
    const llmTemperatureInput = document.getElementById('llm-temperature-input');
    const llmMaxTokensInput = document.getElementById('llm-max-tokens-input');
    const singleProviderCheckbox = document.getElementById('single-provider-checkbox');
    const reportTranscriptCheckbox = document.getElementById('report-transcript-checkbox');
    const sessionsList = document.getElementById('sessions-list');
    const btnRefreshSessions = document.getElementById('btn-refresh-sessions');

    // Proveedores de IA
    const providerQueue = document.getElementById('provider-queue');
    const keyStatusBadge = document.getElementById('key-status-badge');
    let providersSnapshot = [];
    let draggingItem = null;
    let orderBeforeDrag = null;
    // Guardado del orden: un solo PUT a la vez; si el usuario reordena mientras tanto, solo se
    // conserva el último orden pedido y se envía al terminar el actual (el servidor recibe los
    // cambios en el mismo orden en que se hicieron).
    let savingOrder = false;      // hay un guardado en curso o pendiente
    let pendingOrder = null;      // último orden pedido que aún no se ha enviado
    let wantedOrder = null;       // orden que el usuario ve mientras se guarda
    let confirmedOrder = null;    // orden que confirmó el último guardado terminado
    let orderEpoch = 0;           // sube cada vez que termina una tanda de guardados
    let deferredProviders = null; // estado que llegó durante un arrastre; se pinta al soltar

    // Espectadores
    let lastViewers = null;
    let lastViewersReceivedAt = 0;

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
     * Formatea la hora a la que vuelve un proveedor en pausa
     */
    function formatReturnTime(secondsLeft) {
        const when = new Date(Date.now() + Math.max(0, secondsLeft) * 1000);
        const hhmm = when.toLocaleTimeString('es', { hour: '2-digit', minute: '2-digit' });
        if (secondsLeft < 60) return 'vuelve en menos de 1 min';
        if (secondsLeft < 24 * 3600 && when.getDate() === new Date().getDate()) return `vuelve a las ${hhmm}`;
        const day = when.toLocaleDateString('es', { weekday: 'short', day: '2-digit', month: '2-digit' });
        return `vuelve el ${day} a las ${hhmm}`;
    }

    function pauseHint(pausa) {
        if (!pausa) return '';
        if (pausa.tipo === 'clave_invalida') return 'corrige la clave y pulsa «Probar»';
        if (pausa.tipo === 'modelo_no_disponible') return 'elige otro modelo o pulsa «Probar»';
        if (pausa.tipo === 'sin_saldo') return 'recarga saldo y pulsa «Probar» (se reintenta cada hora)';
        return formatReturnTime(pausa.segundos_restantes);
    }

    function formatAgo(epochSeconds) {
        if (!epochSeconds) return '';
        const secs = Math.max(0, Math.round(Date.now() / 1000 - epochSeconds));
        if (secs < 60) return 'hace unos segundos';
        if (secs < 3600) return `hace ${Math.round(secs / 60)} min`;
        return `hace ${Math.round(secs / 3600)} h`;
    }

    function describeOrigin(origin) {
        if (!origin || !origin.proveedor) return null;
        const name = origin.nombre || origin.proveedor_nombre || origin.proveedor;
        return `${name} · ${origin.modelo || ''}`.trim();
    }

    // Origen de una sugerencia EMITIDA: IA (proveedor), caché local o banco semilla
    function describeEmission(emission) {
        if (!emission) return null;
        const ai = describeOrigin(emission);
        if (ai) return ai;
        if (emission.fuente === 'cache' || emission.fuente === 'sqlite_cache') return 'caché local';
        if (emission.fuente === 'semilla' || emission.fuente === 'seed_bank_offline') return 'banco semilla';
        return 'IA';
    }

    function renderLastSuggestion(emission) {
        const text = describeEmission(emission);
        if (!lastSuggestionOriginEl || !text) return;
        lastSuggestionOriginEl.textContent = `${text} (${formatAgo(emission.hora) || 'ahora'})`;
    }

    /**
     * Actualiza la interfaz del medidor de combustible y salvaguarda
     */
    async function refreshFuelMeter() {
        try {
            const res = await fetch('/api/config/fuel-meter');
            if (!res.ok) return;
            const data = await res.json();

            if (fuelActiveProviderEl) {
                if (data.proveedor_activo) {
                    const active = providersSnapshot.find(p => p.id === data.proveedor_activo);
                    fuelActiveProviderEl.textContent = `${active ? active.nombre : data.proveedor_activo}`;
                    fuelActiveProviderEl.title = data.modelo_activo || '';
                } else {
                    fuelActiveProviderEl.textContent = 'Respaldo local';
                    fuelActiveProviderEl.title = 'Caché SQLite y banco semilla';
                }
            }

            if (fuelModeBadge) {
                fuelModeBadge.textContent = data.estado_combustible || 'Cola de respaldo de IA';
            }

            // Última sugerencia mostrada en OBS y último lote/informe generado: orígenes separados
            renderLastSuggestion(data.ultima_sugerencia);
            if (lastGenerationOriginEl && data.ultima_generacion && data.ultima_generacion.proveedor) {
                const uso = data.ultima_generacion.uso === 'informe' ? 'informe' : 'lote';
                lastGenerationOriginEl.textContent =
                    `${describeOrigin(data.ultima_generacion)} · ${uso} (${formatAgo(data.ultima_generacion.hora)})`;
            }

            if (fuelBarFill) {
                const total = data.proveedores_configurados || 0;
                const pct = total ? Math.round((data.proveedores_disponibles / total) * 100) : 0;
                fuelBarFill.style.width = `${pct}%`;
            }

            if (fuelQuotaDetails) {
                fuelQuotaDetails.textContent = `Intervalo mínimo: ${data.intervalo_minimo_entre_sugerencias_segundos}s | ` +
                    `máx. ~${data.llamadas_ia_por_hora_estimadas} llamadas a la IA por hora (1 por sugerencia) | ` +
                    `${data.proveedores_disponibles} de ${data.proveedores_configurados} proveedores disponibles`;
            }

            if (fuelPausedList) {
                fuelPausedList.innerHTML = '';
                (data.proveedores_en_pausa || []).forEach(p => {
                    const li = document.createElement('li');
                    li.textContent = `⏸ ${p.nombre}: ${p.etiqueta} · ${pauseHint(p)}`;
                    li.title = p.detalle || '';
                    fuelPausedList.appendChild(li);
                });
            }

            const safeguardText = document.getElementById('safeguard-status-text');
            const bufferBadge = document.getElementById('buffer-count-badge');

            if (safeguardText && data.modo_salvaguarda) {
                safeguardText.textContent = data.modo_salvaguarda;
                safeguardText.style.color = data.proveedor_activo ? '#38BDF8' : '#F59E0B';
            }

            if (bufferBadge) bufferBadge.remove();
        } catch (e) {
            console.warn('Error al obtener datos del medidor de combustible:', e);
        }
    }

    // =========================================================================
    // Cola de proveedores de IA (ordenable arrastrando, con flechas de respaldo)
    // =========================================================================

    const STATE_LABELS = {
        listo: ['status-active', 'Listo'],
        sin_clave: ['status-off', 'Sin clave'],
        desactivado: ['status-off', 'Desactivado'],
        en_pausa: ['status-paused', 'En pausa']
    };

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function updateKeyBadge(providers) {
        if (!keyStatusBadge) return;
        const ready = providers.filter(p => p.estado === 'listo').length;
        const withKey = providers.filter(p => p.tiene_clave).length;
        if (ready > 0) {
            keyStatusBadge.className = 'status-pill status-active';
            keyStatusBadge.innerHTML = '<span class="status-dot"></span> ';
            keyStatusBadge.appendChild(document.createTextNode(`${ready} listo${ready > 1 ? 's' : ''} para responder`));
        } else if (withKey > 0) {
            keyStatusBadge.className = 'status-pill status-paused';
            keyStatusBadge.innerHTML = '<span class="status-dot"></span> Todos en pausa: respaldo local';
        } else {
            keyStatusBadge.className = 'status-pill status-inactive';
            keyStatusBadge.innerHTML = '<span class="status-dot"></span> Sin claves: respaldo local';
        }
    }

    async function patchProvider(id, payload, successMessage) {
        const epoch = orderEpoch;
        try {
            const res = await fetch(`/api/config/providers/${encodeURIComponent(id)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (!res.ok) {
                const detail = Array.isArray(data.detail) ? data.detail.map(d => d.msg).join(' ') : data.detail;
                showToast(detail || 'No se pudo guardar el cambio', 'error');
                await loadProviders(true);
                return false;
            }
            // Clave guardada o quitada: su campo no se conserva al redibujar (si no, la clave
            // pasaría al campo nuevo y seguiría recuperable con «👁»).
            const keyChanged = Object.prototype.hasOwnProperty.call(payload, 'api_key') || payload.borrar_clave === true;
            renderProviders(data, true, keyChanged ? id : null, epoch);
            if (successMessage) showToast(successMessage, 'success');
            refreshFuelMeter();
            return true;
        } catch (e) {
            showToast('Error de red al guardar el proveedor', 'error');
            return false;
        }
    }

    function buildProviderItem(p, index) {
        const li = el('li', 'provider-item');
        li.dataset.id = p.id;
        li.draggable = true;
        if (!p.habilitado) li.classList.add('is-disabled');

        // Fila principal
        const row = el('div', 'provider-row');
        const handle = el('span', 'drag-handle', '⠿');
        handle.title = 'Arrastra para cambiar el orden';
        const pos = el('span', 'provider-pos', String(index + 1));
        const name = el('div', 'provider-name');
        name.appendChild(el('strong', '', p.nombre));
        name.appendChild(el('small', '', p.empresa));

        const [pillClass, pillText] = STATE_LABELS[p.estado] || ['status-off', p.estado];
        const pill = el('span', `status-pill ${pillClass}`);
        pill.appendChild(el('span', 'status-dot'));
        pill.appendChild(document.createTextNode(` ${p.estado === 'en_pausa' && p.pausa ? p.pausa.etiqueta : pillText}`));

        const move = el('div', 'provider-move');
        const up = el('button', 'btn btn-secondary btn-icon', '↑');
        up.type = 'button';
        up.title = 'Subir en la cola';
        up.disabled = index === 0;
        up.addEventListener('click', () => moveProvider(li, -1));
        const down = el('button', 'btn btn-secondary btn-icon', '↓');
        down.type = 'button';
        down.title = 'Bajar en la cola';
        down.disabled = index === providersSnapshot.length - 1;
        down.addEventListener('click', () => moveProvider(li, 1));
        move.appendChild(up);
        move.appendChild(down);

        const sw = el('label', 'switch');
        const toggle = el('input');
        toggle.type = 'checkbox';
        toggle.checked = p.habilitado;
        toggle.addEventListener('change', () => {
            patchProvider(p.id, { habilitado: toggle.checked },
                toggle.checked ? `${p.nombre} activado` : `${p.nombre} desactivado`);
        });
        sw.appendChild(toggle);
        sw.appendChild(el('span', '', 'Activo'));

        row.appendChild(handle);
        row.appendChild(pos);
        row.appendChild(name);
        row.appendChild(pill);
        row.appendChild(move);
        row.appendChild(sw);
        li.appendChild(row);

        // Configuración: modelo + clave
        const config = el('div', 'provider-config');
        const select = el('select', 'form-control');
        select.title = 'Modelo';
        p.modelos.forEach(m => {
            const opt = el('option', '', m);
            opt.value = m;
            opt.selected = m === p.modelo;
            select.appendChild(opt);
        });
        select.addEventListener('change', () => patchProvider(p.id, { modelo: select.value }, `Modelo de ${p.nombre}: ${select.value}`));

        const keyInput = el('input', 'form-control provider-key-input');
        keyInput.type = 'password';
        keyInput.autocomplete = 'off';
        keyInput.spellcheck = false;
        keyInput.placeholder = p.tiene_clave ? 'Clave guardada (escribe otra para reemplazarla)' : `Pega aquí tu clave de ${p.nombre}`;
        keyInput.dataset.provider = p.id;

        const eye = el('button', 'btn btn-secondary btn-icon', '👁');
        eye.type = 'button';
        eye.title = 'Mostrar u ocultar lo que escribes';
        eye.addEventListener('click', () => {
            keyInput.type = keyInput.type === 'password' ? 'text' : 'password';
            eye.textContent = keyInput.type === 'password' ? '👁' : '🔒';
        });

        const save = el('button', 'btn btn-primary btn-icon', 'Guardar clave');
        save.type = 'button';
        save.addEventListener('click', async () => {
            const key = keyInput.value.trim();
            if (!key) {
                showToast('Pega una clave antes de guardar', 'warning');
                return;
            }
            // patchProvider ya descarta la clave del campo redibujado; esto limpia este nodo por si
            // quedara alguna referencia a él.
            const okSaved = await patchProvider(p.id, { api_key: key }, `Clave de ${p.nombre} guardada`);
            if (okSaved) keyInput.value = '';
        });

        const test = el('button', 'btn btn-secondary btn-icon', 'Probar');
        test.type = 'button';
        test.disabled = !p.tiene_clave;
        test.title = 'Comprueba la clave y el modelo sin gastar cuota';
        test.addEventListener('click', async () => {
            test.disabled = true;
            test.textContent = 'Probando...';
            const epoch = orderEpoch;
            try {
                const res = await fetch(`/api/config/providers/${encodeURIComponent(p.id)}/test`, { method: 'POST' });
                const data = await res.json();
                showToast(data.mensaje || (data.ok ? 'Clave correcta' : 'La prueba falló'), data.ok ? 'success' : 'error');
                if (data.proveedores) renderProviders(data, true, null, epoch);
                refreshFuelMeter();
            } catch (e) {
                showToast('Error de red al probar la clave', 'error');
            } finally {
                test.disabled = false;
                test.textContent = 'Probar';
            }
        });

        config.appendChild(select);
        config.appendChild(keyInput);
        config.appendChild(eye);
        config.appendChild(save);
        config.appendChild(test);

        if (p.tiene_clave) {
            const remove = el('button', 'btn btn-danger btn-icon', 'Quitar clave');
            remove.type = 'button';
            remove.addEventListener('click', () => {
                if (confirm(`¿Quitar la clave guardada de ${p.nombre}?`)) {
                    patchProvider(p.id, { borrar_clave: true }, `Clave de ${p.nombre} eliminada`);
                }
            });
            config.appendChild(remove);
        }

        const link = el('a', '', 'Obtener clave ↗');
        link.href = p.url_clave;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        config.appendChild(link);
        li.appendChild(config);

        if (p.estado === 'en_pausa' && p.pausa) {
            const pause = el('div', 'provider-pause',
                `⏸ ${p.pausa.etiqueta} · ${pauseHint(p.pausa)}. Mientras tanto responde el siguiente de la cola.`);
            pause.title = p.pausa.detalle || '';
            li.appendChild(pause);
        } else if (p.ultimo_exito) {
            li.appendChild(el('small', 'provider-last-ok', `Última respuesta correcta ${formatAgo(p.ultimo_exito)}`));
        }

        // Arrastrar y soltar
        li.addEventListener('dragstart', (ev) => {
            // No iniciar arrastre desde campos editables
            if (ev.target !== li) return;
            startDrag(li);
            li.classList.add('dragging');
            ev.dataTransfer.effectAllowed = 'move';
            ev.dataTransfer.setData('text/plain', p.id);
        });
        li.addEventListener('dragend', () => {
            li.classList.remove('dragging');
            finishDrag();
        });
        // Evitar que escribir en los campos arrastre la tarjeta
        [select, keyInput].forEach(input => {
            input.addEventListener('mousedown', () => { li.draggable = false; });
            input.addEventListener('blur', () => { li.draggable = true; });
        });
        return li;
    }

    function startDrag(item) {
        draggingItem = item;
        orderBeforeDrag = currentDomOrder();
    }

    // Al soltar: si cambió el orden se guarda; si no, se pinta lo que llegó durante el arrastre.
    function finishDrag() {
        const before = orderBeforeDrag;
        draggingItem = null;
        orderBeforeDrag = null;
        const after = currentDomOrder();
        const deferred = deferredProviders;
        deferredProviders = null;
        if (before && before.join() !== after.join()) {
            // La respuesta de este guardado traerá un estado más reciente que el aplazado
            saveOrder(after);
        } else if (deferred) {
            renderProviders(deferred, true);
        }
    }

    function currentDomOrder() {
        if (!providerQueue) return [];
        return Array.from(providerQueue.querySelectorAll('.provider-item')).map(item => item.dataset.id);
    }

    function itemAfterPointer(y) {
        const items = Array.from(providerQueue.querySelectorAll('.provider-item:not(.dragging)'));
        let closest = { offset: Number.NEGATIVE_INFINITY, element: null };
        items.forEach(item => {
            const box = item.getBoundingClientRect();
            const offset = y - box.top - box.height / 2;
            if (offset < 0 && offset > closest.offset) {
                closest = { offset, element: item };
            }
        });
        return closest.element;
    }

    if (providerQueue) {
        providerQueue.addEventListener('dragover', (ev) => {
            if (!draggingItem) return;
            ev.preventDefault();
            const after = itemAfterPointer(ev.clientY);
            if (after === null) {
                providerQueue.appendChild(draggingItem);
            } else if (after !== draggingItem) {
                providerQueue.insertBefore(draggingItem, after);
            }
            renumberQueue();
        });
        providerQueue.addEventListener('drop', (ev) => ev.preventDefault());
    }

    function renumberQueue() {
        const items = Array.from(providerQueue.querySelectorAll('.provider-item'));
        items.forEach((item, idx) => {
            const pos = item.querySelector('.provider-pos');
            if (pos) pos.textContent = String(idx + 1);
            const buttons = item.querySelectorAll('.provider-move button');
            if (buttons.length === 2) {
                buttons[0].disabled = idx === 0;
                buttons[1].disabled = idx === items.length - 1;
            }
        });
    }

    function moveProvider(item, delta) {
        const before = currentDomOrder();
        if (delta < 0 && item.previousElementSibling) {
            providerQueue.insertBefore(item, item.previousElementSibling);
        } else if (delta > 0 && item.nextElementSibling) {
            providerQueue.insertBefore(item.nextElementSibling, item);
        }
        renumberQueue();
        const after = currentDomOrder();
        if (before.join() !== after.join()) saveOrder(after);
    }

    function saveOrder(order) {
        pendingOrder = order.slice();
        wantedOrder = pendingOrder;
        if (savingOrder) return;  // el bucle en curso enviará este orden al terminar el actual
        savingOrder = true;
        flushOrderSaves();
    }

    // Envía los órdenes de uno en uno. Las respuestas intermedias no se pintan (ya hay otro orden
    // más nuevo en la pantalla); solo la del último guardado redibuja las tarjetas.
    async function flushOrderSaves() {
        let data = null;
        let error = null;
        while (pendingOrder) {
            const order = pendingOrder;
            pendingOrder = null;
            try {
                const res = await fetch('/api/config/providers/order', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ orden: order })
                });
                const body = await res.json();
                if (res.ok) {
                    data = body;
                    error = null;
                } else {
                    data = null;
                    error = body.detail || 'No se pudo guardar el orden';
                }
            } catch (e) {
                data = null;
                error = 'Error de red: el orden no se guardó';
            }
        }
        // Sin await entre el bucle y aquí: ningún orden nuevo puede colarse sin enviarse.
        savingOrder = false;
        wantedOrder = null;
        orderEpoch += 1;  // respuestas pedidas antes de este punto traen un orden caducado
        if (data) {
            confirmedOrder = data.proveedores.map(p => p.id);
            renderProviders(data, true);
            const names = data.proveedores.map(p => p.nombre).join(' → ');
            showToast(`Orden guardado: ${names}`, 'success');
            refreshFuelMeter();
        } else {
            confirmedOrder = null;
            showToast(error, 'error');
            await loadProviders(true);
        }
    }

    // Ordena la lista según `order` (ids); los que no aparezcan quedan al final en su orden.
    function sortByOrder(list, order) {
        const rank = new Map(order.map((id, idx) => [id, idx]));
        return list
            .map((p, idx) => [p, rank.has(p.id) ? rank.get(p.id) : order.length + idx])
            .sort((a, b) => a[1] - b[1])
            .map(([p]) => p);
    }

    // discardKeyFor: proveedor cuya clave se acaba de guardar o quitar; lo escrito en su campo se
    // descarta en lugar de copiarse al campo nuevo.
    // sentAtEpoch: valor de orderEpoch cuando se pidió esta respuesta. Si desde entonces terminó
    // un guardado del orden, el orden que trae es anterior y se sustituye por el confirmado.
    function renderProviders(data, force = false, discardKeyFor = null, sentAtEpoch = null) {
        if (!providerQueue || !data || !Array.isArray(data.proveedores)) return;

        // La clave guardada o quitada se borra siempre de su campo, se redibuje o no la cola
        if (discardKeyFor) {
            providerQueue.querySelectorAll('.provider-key-input').forEach(input => {
                if (input.dataset.provider === discardKeyFor) input.value = '';
            });
        }

        // Una respuesta antigua no puede deshacer el orden que el usuario acaba de elegir
        let proveedores = data.proveedores;
        const staleOrder = sentAtEpoch !== null && sentAtEpoch < orderEpoch ? confirmedOrder : null;
        const order = wantedOrder || staleOrder;
        if (order) proveedores = sortByOrder(proveedores, order);

        providersSnapshot = proveedores;
        updateKeyBadge(proveedores);

        // Durante un arrastre nunca se redibuja: lo forzado se aplaza hasta soltar la tarjeta
        if (draggingItem) {
            if (force) deferredProviders = { proveedores };
            return;
        }
        // Tampoco las actualizaciones periódicas mientras se guarda el orden o se escribe una clave
        const active = document.activeElement;
        const typing = active && providerQueue.contains(active) && active.tagName !== 'BUTTON';
        if (!force && (savingOrder || typing)) return;

        const typed = {};
        providerQueue.querySelectorAll('.provider-key-input').forEach(input => {
            if (input.value) typed[input.dataset.provider] = input.value;
        });

        providerQueue.innerHTML = '';
        proveedores.forEach((p, idx) => {
            const item = buildProviderItem(p, idx);
            providerQueue.appendChild(item);
            const input = item.querySelector('.provider-key-input');
            if (input && typed[p.id]) input.value = typed[p.id];
        });
    }

    async function loadProviders(force = false) {
        const epoch = orderEpoch;
        try {
            const res = await fetch('/api/config/providers');
            if (!res.ok) return;
            renderProviders(await res.json(), force, null, epoch);
        } catch (e) {
            console.warn('No se pudo cargar la cola de proveedores:', e);
        }
    }

    // =========================================================================
    // Espectadores en vivo y modo de audiencia
    // =========================================================================

    const VIEWER_STATUS_TEXT = {
        esperando: 'Leyendo espectadores…',
        oculto: 'Contador oculto por el canal',
        terminado: 'El directo no está en vivo',
        no_disponible: 'Contador no disponible',
        sin_video: 'Conecta un directo'
    };

    function updateViewers(v) {
        if (!v) return;
        lastViewers = v;
        lastViewersReceivedAt = Date.now();
        renderViewers();
    }

    function renderViewers() {
        const v = lastViewers;
        if (!v) return;
        const extraAge = (Date.now() - lastViewersReceivedAt) / 1000;
        const age = v.antiguedad_segundos !== null && v.antiguedad_segundos !== undefined
            ? v.antiguedad_segundos + extraAge : null;
        const stale = age !== null && age > 300;

        if (viewerCountBadge) {
            if (v.estado === 'ok' || (v.estado === 'error' && v.actualizado_en)) {
                viewerCountBadge.textContent = `👥 ${v.espectadores} espectador${v.espectadores === 1 ? '' : 'es'}`;
            } else {
                viewerCountBadge.textContent = `👥 ${VIEWER_STATUS_TEXT[v.estado] || 'Sin dato'}`;
            }
        }

        if (audienceModePill) {
            const community = v.modo === 'comunidad';
            audienceModePill.className = `mode-pill ${community ? 'mode-comunidad' : 'mode-solo'}`;
            audienceModePill.textContent = community ? 'Modo comunidad' : 'Modo solo';
        }

        if (viewerFreshness) {
            let text;
            if (age !== null) {
                const ago = age < 60 ? `hace ${Math.round(age)} s` : `hace ${Math.round(age / 60)} min`;
                text = `Espectadores actualizados ${ago}.`;
                if (stale) text += ' Dato antiguo: YouTube no responde.';
            } else {
                text = 'Chat y espectadores se leen sin clave ni cuota de la API de YouTube.';
            }
            if (v.mensaje) text += ` ${v.mensaje}`;
            viewerFreshness.textContent = text;
            viewerFreshness.classList.toggle('is-stale', stale || v.estado === 'error');
        }
    }

    setInterval(renderViewers, 5000);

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
            defOpt.textContent = data.audio_disponible === false
                ? '⚠️ Micrófono no disponible (falta PortAudio)'
                : 'Micrófono predeterminado del sistema';
            audioDeviceSelect.appendChild(defOpt);
            if (data.audio_disponible === false && data.mensaje) {
                audioDeviceSelect.title = data.mensaje;
                showToast(data.mensaje, 'warning');
            }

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

            if (languageSelect) languageSelect.value = 'es';
            if (voiceDetectorSelect) voiceDetectorSelect.value = cfg.detector_voz || 'silero';
            if (vadFallbackCheckbox) vadFallbackCheckbox.checked = cfg.vad_respaldo_rms !== false;
            if (whisperModelSelect) whisperModelSelect.value = cfg.whisper_modelo || 'base';
            if (streamTitleInput) streamTitleInput.value = cfg.titulo_stream || '';
            if (transcriptBufferInput) transcriptBufferInput.value = cfg.buffer_transcripcion_segundos || 150;
            if (chatContextInput) chatContextInput.value = cfg.chat_contexto_n ?? 10;
            if (llmTemperatureInput) llmTemperatureInput.value = cfg.llm_temperatura ?? 0.7;
            if (llmMaxTokensInput) llmMaxTokensInput.value = cfg.llm_max_tokens || 300;
            if (singleProviderCheckbox) singleProviderCheckbox.checked = cfg.llm_un_solo_proveedor !== false;
            if (reportTranscriptCheckbox) reportTranscriptCheckbox.checked = cfg.informe_enviar_transcripcion !== false;
            if (categorySelect && cfg.categoria_stream) categorySelect.value = cfg.categoria_stream;
            if (chimeCheckbox) chimeCheckbox.checked = cfg.sonido_notificacion;

            // Cola de proveedores de IA
            await loadProviders(true);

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
            if (st.viewers) updateViewers(st.viewers);
            if (st.chat_status) renderChatStatus(st.chat_status);
            if (st.is_session_active && voiceDetectorActive && st.voice_detector) {
                voiceDetectorActive.textContent = `Detector en uso: ${st.voice_detector} (condición ${st.session_condition})`;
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
            const author = (data.author || data.autor) + (data.es_creador ? ' (tú, no se usa)' : '');
            appendChatMessage(author, data.text || data.texto);
            return;
        }

        // 3a. Estado del chat: chat_ok / chat_caido / sin_chat
        if (data.event === 'chat_status') {
            renderChatStatus(data.estado || (data.connected ? 'chat_ok' : 'sin_chat'), data.message);
            return;
        }

        // 3a-bis. Transcripción local reciente
        if (data.event === 'transcripcion') {
            appendTranscript(data.texto, data.tiempo_ms);
            return;
        }

        // 3a-ter. El widget confirmó que la sugerencia ya es visible
        if (data.event === 'sugerencia_visible') {
            return;
        }

        // 3b. Espectadores reales de YouTube
        if (data.event === 'espectadores') {
            updateViewers(data.viewers);
            return;
        }

        // 3c. Estado de la cola de IA (quién responde, quién está en pausa)
        if (data.event === 'ia_estado') {
            renderProviders({ proveedores: data.proveedores });
            refreshFuelMeter();
            return;
        }

        // 4. Cambios de Ciclo de Vida de Sesión
        if (data.event === 'session_started') {
            setSessionState(true, data.session_id);
            if (voiceDetectorActive && data.detector_voz) {
                voiceDetectorActive.textContent = `Detector en uso: ${data.detector_voz}`;
                voiceDetectorActive.style.color = data.detector_voz === 'silero' ? 'var(--success)' : '#F59E0B';
            }
            if (suggestionsBox) {
                suggestionsBox.innerHTML = '';
                suggestionsBox.dataset.started = '1';
            }
            showToast(`Sesión ${data.condicion || ''} iniciada: ${data.session_id}`, 'success');
            return;
        }

        if (data.event === 'session_stopped') {
            setSessionState(false, null);
            showToast('Sesión finalizada. Exportaciones guardadas en la carpeta exports/.', 'info');
            loadSessions();
            return;
        }

        // 5. Sugerencia emitida al widget
        if (data.event === 'nueva_sugerencia') {
            const origin = describeEmission({
                fuente: data.fuente, proveedor: data.proveedor,
                nombre: data.proveedor_nombre, modelo: data.modelo
            });
            if (lastSuggestionOriginEl) {
                lastSuggestionOriginEl.textContent = `${origin} (ahora)`;
            }
            appendSuggestion(data, origin);
            refreshFuelMeter();
            loadProviders();
            return;
        }

        // 6. Correspondencia estimada (léxica) tras 30 s; no indica si la sugerencia se usó
        if (data.event === 'correspondencia_estimada') {
            // Dato del estudio: se anota junto a la sugerencia, sin aviso emergente
            const item = suggestionsBox && suggestionsBox.querySelector(`[data-id="${data.sugerencia_id}"] .suggestion-meta`);
            if (item) item.textContent += ` · correspondencia estimada ${data.score}`;
            return;
        }
    }

    const CHAT_STATUS_LABELS = {
        chat_ok: ['status-active', 'Chat OK'],
        conectando: ['status-inactive', 'Conectando...'],
        chat_caido: ['status-inactive', 'Chat caído (sigue sin chat)'],
        sin_chat: ['status-inactive', 'Sin chat'],
    };

    function renderChatStatus(estado, message) {
        if (!chatStatusPill) return;
        const [cls, label] = CHAT_STATUS_LABELS[estado] || CHAT_STATUS_LABELS.sin_chat;
        chatStatusPill.className = `status-pill ${cls}`;
        chatStatusPill.innerHTML = `<span class="status-dot"></span> ${label}`;
        chatStatusPill.title = message || '';
        if (estado === 'chat_caido') chatStatusPill.style.color = '#F59E0B';
        else chatStatusPill.style.color = '';
    }

    function appendSuggestion(data, origin) {
        if (!suggestionsBox || !data.texto) return;
        if (suggestionsBox.dataset.started !== '1') {
            suggestionsBox.innerHTML = '';
            suggestionsBox.dataset.started = '1';
        }
        suggestionsBox.querySelectorAll('.suggestion-item.latest').forEach(el => el.classList.remove('latest'));
        const item = document.createElement('div');
        item.className = 'suggestion-item latest';
        item.dataset.id = data.id;
        item.textContent = data.texto;
        const meta = document.createElement('span');
        meta.className = 'suggestion-meta';
        const hora = new Date().toLocaleTimeString('es', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        meta.textContent = `#${data.id} · ${hora} · ${origin}`;
        item.appendChild(meta);
        suggestionsBox.appendChild(item);
        while (suggestionsBox.childElementCount > 20) suggestionsBox.removeChild(suggestionsBox.firstChild);
        suggestionsBox.scrollTop = suggestionsBox.scrollHeight;
    }

    function appendTranscript(text, ms) {
        if (!transcriptBox || !text) return;
        if (transcriptBox.dataset.started !== '1') {
            transcriptBox.innerHTML = '';
            transcriptBox.dataset.started = '1';
        }
        const line = document.createElement('div');
        line.className = 'chat-msg';
        line.textContent = text;
        if (ms !== undefined && ms !== null) line.title = `Transcrito en ${Math.round(ms)} ms`;
        transcriptBox.appendChild(line);
        while (transcriptBox.childElementCount > 30) transcriptBox.removeChild(transcriptBox.firstChild);
        transcriptBox.scrollTop = transcriptBox.scrollHeight;
    }

    async function loadPrivacy() {
        try {
            const res = await fetch('/api/config/privacy');
            if (!res.ok) return;
            const data = await res.json();
            const providerEl = document.getElementById('privacy-provider');
            if (providerEl) {
                providerEl.textContent = data.proveedor
                    ? `Proveedor: ${data.proveedor} (${data.modelo})` : 'Proveedor: ninguno con clave (se usa respaldo local)';
            }
            const fill = (id, items) => {
                const ul = document.getElementById(id);
                if (!ul) return;
                ul.innerHTML = '';
                (items || []).forEach(t => {
                    const li = document.createElement('li');
                    li.textContent = t;
                    ul.appendChild(li);
                });
            };
            fill('privacy-sent', data.se_envia);
            fill('privacy-never', data.nunca_se_envia);
            const rec = document.getElementById('privacy-recommendation');
            if (rec) rec.textContent = data.recomendacion || '';
        } catch (e) {
            console.warn('No se pudo cargar la información de privacidad:', e);
        }
    }

    function formatEpoch(ts) {
        if (!ts) return '—';
        return new Date(ts * 1000).toLocaleString();
    }

    async function loadSessions() {
        if (!sessionsList) return;
        try {
            const res = await fetch('/api/stream/sessions');
            if (!res.ok) return;
            const data = await res.json();
            const sessions = data.sesiones || [];
            sessionsList.innerHTML = '';
            if (!sessions.length) {
                sessionsList.textContent = 'Todavía no hay sesiones registradas.';
                return;
            }
            sessions.forEach(sess => {
                const row = document.createElement('div');
                row.style.cssText = 'display:flex; gap:8px; align-items:center; flex-wrap:wrap; padding:6px 0; border-bottom:1px solid rgba(148,163,184,0.15);';
                const info = document.createElement('span');
                const dur = sess.duracion_s ? `${Math.round(sess.duracion_s / 60)} min` : 'en curso';
                info.textContent = `${sess.sesion_id} · condición ${sess.condicion} · ${formatEpoch(sess.inicio)} · ${dur} · ` +
                    `detector ${sess.detector_voz || '—'} · chat ${sess.chat_estado || '—'}`;
                info.style.flex = '1';
                row.appendChild(info);
                const link = (label, href) => {
                    const a = document.createElement('a');
                    a.className = 'btn btn-secondary';
                    a.style.cssText = 'padding:2px 8px; font-size:0.78rem;';
                    a.textContent = label;
                    a.href = href;
                    a.target = '_blank';
                    row.appendChild(a);
                };
                const sid = encodeURIComponent(sess.sesion_id);
                link('JSON', `/api/stream/session/${sid}/report`);
                link('CSV', `/api/stream/session/${sid}/export.csv`);
                if (sess.condicion === 'B') link('CSV revisión', `/api/stream/session/${sid}/review.csv`);
                const del = document.createElement('button');
                del.className = 'btn btn-secondary';
                del.style.cssText = 'padding:2px 8px; font-size:0.78rem; color:#F87171;';
                del.textContent = 'Borrar datos';
                del.addEventListener('click', async () => {
                    if (!confirm(`¿Borrar todos los datos de ${sess.sesion_id}? No se puede deshacer.`)) return;
                    const r = await fetch(`/api/stream/session/${sid}`, { method: 'DELETE' });
                    const body = await r.json().catch(() => ({}));
                    showToast(r.ok ? 'Datos de la sesión borrados' : (body.detail || 'No se pudo borrar'), r.ok ? 'success' : 'warning');
                    loadSessions();
                });
                row.appendChild(del);
                sessionsList.appendChild(row);
            });
        } catch (e) {
            sessionsList.textContent = 'No se pudieron cargar las sesiones.';
        }
    }

    if (btnRefreshSessions) btnRefreshSessions.addEventListener('click', loadSessions);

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
            const options = { method: 'POST' };
            if (!isSessionActive) {
                options.headers = { 'Content-Type': 'application/json' };
                options.body = JSON.stringify({ condicion: sessionConditionSelect ? sessionConditionSelect.value : 'B' });
            }
            try {
                const res = await fetch(endpoint, options);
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
                    showToast(data.detail || data.message || 'No se pudo generar la sugerencia', 'warning');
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
                    updateViewers({ estado: 'esperando', espectadores: 0, modo: 'solo', antiguedad_segundos: null, mensaje: '' });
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
            const num = (el, fallback, parse = parseInt) => {
                if (!el) return fallback;
                const v = parse(el.value, 10);
                return Number.isNaN(v) ? fallback : v;
            };
            const payload = {
                tiempo_inactividad_voz: parseInt(voiceInactiveSlider.value, 10),
                cooldown_segundos: parseInt(cooldownSlider.value, 10),
                umbral_ruido: parseFloat(noiseSlider.value),
                audio_device_id: audioDeviceSelect.value || null,
                idioma: 'es',
                categoria_stream: categorySelect ? categorySelect.value : 'gaming_general',
                sonido_notificacion: chimeCheckbox.checked,
                titulo_stream: streamTitleInput ? streamTitleInput.value.trim() : '',
                detector_voz: voiceDetectorSelect ? voiceDetectorSelect.value : 'silero',
                vad_respaldo_rms: vadFallbackCheckbox ? vadFallbackCheckbox.checked : true,
                whisper_modelo: whisperModelSelect ? whisperModelSelect.value : 'base',
                buffer_transcripcion_segundos: num(transcriptBufferInput, 150),
                chat_contexto_n: num(chatContextInput, 10),
                llm_temperatura: num(llmTemperatureInput, 0.7, parseFloat),
                llm_max_tokens: num(llmMaxTokensInput, 300),
                llm_un_solo_proveedor: singleProviderCheckbox ? singleProviderCheckbox.checked : true,
                informe_enviar_transcripcion: reportTranscriptCheckbox ? reportTranscriptCheckbox.checked : true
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
                    await loadPrivacy();
                } else {
                    showToast('No se pudieron aplicar los cambios', 'warning');
                }
            } catch (e) {
                showToast('Error de red al guardar configuración', 'error');
            }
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
        loadPrivacy();
        loadSessions();
        connectWebSocket();
        // Refresco periódico de pausas y del proveedor activo
        setInterval(() => { loadProviders(); refreshFuelMeter(); }, 20000);
    });

})();
