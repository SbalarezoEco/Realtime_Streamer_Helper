"""Guardados del orden de la cola desde el panel con respuestas retrasadas.

Ejecuta en Node las funciones reales de config.js contra un DOM y un servidor falsos que
retienen cada respuesta hasta que la prueba la suelta:

- Un solo guardado a la vez; si el usuario reordena mientras tanto, solo se envía el último orden.
- La respuesta de un guardado anterior no redibuja las tarjetas durante un arrastre nuevo.
- Una lectura pedida antes de guardar no devuelve el orden viejo al llegar tarde.
- Si el último guardado falla, se muestra lo que de verdad quedó en el servidor.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_health_reload_race import _extract_function

CONFIG_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "config.js"
FUNCTIONS = (
    "startDrag", "finishDrag", "currentDomOrder", "saveOrder", "flushOrderSaves",
    "sortByOrder", "renderProviders", "loadProviders",
)

NODE_HARNESS = r"""
const INITIAL = ['gemini', 'claude', 'groq', 'openai'];
class FakeItem {
  constructor(id) { this.dataset = { id }; this.input = { dataset: { provider: id }, value: '' }; }
  querySelector() { return this.input; }
}
const queue = {
  items: [], rebuilds: 0,
  contains: () => false,
  querySelectorAll(sel) { return sel === '.provider-item' ? this.items : this.items.map(i => i.input); },
  set innerHTML(_) { this.items = []; this.rebuilds += 1; },
  appendChild(item) { this.items.push(item); },
};
const document = { activeElement: null };
let providerQueue = queue, providersSnapshot = [], draggingItem = null, orderBeforeDrag = null;
let savingOrder = false, pendingOrder = null, wantedOrder = null, confirmedOrder = null;
let orderEpoch = 0, deferredProviders = null;
const toasts = [];
function updateKeyBadge() {}
function buildProviderItem(p) { return new FakeItem(p.id); }
function showToast(msg, type) { toasts.push(type); }
function refreshFuelMeter() {}

// Servidor falso: cada petición espera a que la prueba la suelte con release().
const server = { order: INITIAL.slice(), received: [], rejectNext: false };
const waiting = [];
let putsInFlight = 0, maxPutsInFlight = 0;
const state = () => ({ proveedores: server.order.map(id => ({ id, nombre: id })) });
function fetch(url, opts = {}) {
  const method = opts.method || 'GET';
  // Una lectura toma la foto del servidor al llegar (aunque su respuesta tarde)
  const snapshot = method === 'GET' ? state() : null;
  if (method === 'PUT') { putsInFlight += 1; maxPutsInFlight = Math.max(maxPutsInFlight, putsInFlight); }
  return new Promise(resolve => waiting.push({ method, resolve, process() {
    if (method === 'GET') return { ok: true, json: async () => snapshot };
    putsInFlight -= 1;
    const orden = JSON.parse(opts.body).orden;
    if (server.rejectNext) {
      server.rejectNext = false;
      return { ok: false, json: async () => ({ detail: 'rechazado' }) };
    }
    server.order = orden.slice();
    server.received.push(orden.join(','));
    return { ok: true, json: async () => state() };
  }}));
}
const tick = async () => { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); };
async function release(method) {
  const idx = waiting.findIndex(w => w.method === method);
  if (idx < 0) throw new Error('no hay ' + method + ' pendiente');
  const [req] = waiting.splice(idx, 1);
  req.resolve(req.process());
  await tick();
}
const pending = method => waiting.filter(w => w.method === method).length;
const dom = () => currentDomOrder().join(',');
function setDom(order) {  // lo que hace el usuario al mover tarjetas
  const byId = Object.fromEntries(queue.items.map(i => [i.dataset.id, i]));
  queue.items = order.map(id => byId[id]);
}
function reset() {
  server.order = INITIAL.slice(); server.received = []; server.rejectNext = false;
  queue.items = INITIAL.map(id => new FakeItem(id)); queue.rebuilds = 0;
  maxPutsInFlight = 0; toasts.length = 0;
}

__FUNCTIONS__

(async () => {
  const out = {};
  const A = ['claude', 'gemini', 'groq', 'openai'];
  const B = ['groq', 'claude', 'gemini', 'openai'];
  const C = ['openai', 'groq', 'claude', 'gemini'];

  // 1) Caso del fallo: la respuesta de A llega mientras el usuario arrastra hacia B
  reset();
  setDom(A); saveOrder(A);
  startDrag(queue.items[2]); setDom(B);
  await release('PUT');
  out.during_drag = { dom: dom(), rebuilds: queue.rebuilds, server: server.order.join(',') };
  finishDrag();
  out.puts_after_drop = pending('PUT');
  await release('PUT');
  out.after_drag = { dom: dom(), server: server.order.join(','), received: server.received };

  // 2) Dos cambios seguidos con la primera respuesta retrasada
  reset();
  setDom(A); saveOrder(A);
  setDom(B); saveOrder(B);
  setDom(C); saveOrder(C);
  out.puts_waiting = pending('PUT');
  await release('PUT');
  out.after_first = { dom: dom(), rebuilds: queue.rebuilds, puts_waiting: pending('PUT') };
  await release('PUT');
  out.consecutive = {
    dom: dom(), server: server.order.join(','), received: server.received,
    max_in_flight: maxPutsInFlight, rebuilds: queue.rebuilds, toasts: toasts.slice(),
  };

  // 3) Lecturas pedidas antes de guardar que llegan después (periódica y forzada)
  reset();
  loadProviders(); loadProviders(true);
  setDom(B); saveOrder(B);
  await release('PUT');
  await release('GET');
  await release('GET');
  out.stale_reads = { dom: dom(), server: server.order.join(',') };
  loadProviders(true);  // una lectura nueva sí se aplica tal cual
  await release('GET');
  out.fresh_read = dom();

  // 4) El último guardado falla: se pinta lo que quedó de verdad en el servidor
  reset();
  setDom(A); saveOrder(A);
  setDom(B); saveOrder(B);
  await release('PUT');
  server.rejectNext = true;
  await release('PUT');
  await release('GET');
  out.failed_last = { dom: dom(), server: server.order.join(','), toasts: toasts.slice(), saving: savingOrder };

  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node no está instalado")
def test_order_saves_are_serialized_and_old_responses_do_not_redraw(tmp_path):
    source = CONFIG_JS.read_text(encoding="utf-8")
    functions = "\n\n".join(_extract_function(source, name) for name in FUNCTIONS)
    script = tmp_path / "order_harness.js"
    script.write_text(NODE_HARNESS.replace("__FUNCTIONS__", functions), encoding="utf-8")
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)

    a, b, c = "claude,gemini,groq,openai", "groq,claude,gemini,openai", "openai,groq,claude,gemini"

    # 1) La respuesta de A no toca las tarjetas mientras se arrastra hacia B
    assert out["during_drag"] == {"dom": b, "rebuilds": 0, "server": a}
    assert out["puts_after_drop"] == 1
    assert out["after_drag"] == {"dom": b, "server": b, "received": [a, b]}

    # 2) Un solo PUT a la vez; B queda reemplazado por C antes de enviarse
    assert out["puts_waiting"] == 1
    assert out["after_first"] == {"dom": c, "rebuilds": 0, "puts_waiting": 1}
    assert out["consecutive"] == {
        "dom": c, "server": c, "received": [a, c],
        "max_in_flight": 1, "rebuilds": 1, "toasts": ["success"],
    }

    # 3) Lecturas viejas no devuelven el orden anterior; una nueva sí manda
    assert out["stale_reads"] == {"dom": b, "server": b}
    assert out["fresh_read"] == b

    # 4) Si el último falla, el panel muestra el orden que de verdad se guardó
    assert out["failed_last"] == {"dom": a, "server": a, "toasts": ["error"], "saving": False}
