// BambuDraw page. Talks to plotter/session.py: through pywebview in the desktop window,
// or over HTTP when served by `app.py --browser` (the URL then ends in #http).
'use strict';
const $ = id => document.getElementById(id);
const el = (tag, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; return e; };
const HTTP = location.hash === '#http';
let api = null;

/* ---------- bridge ---------- */
function connectBridge() {
  return new Promise(resolve => {
    if (HTTP) {
      api = new Proxy({}, {
        get: (_, name) => (...args) => fetch('/api/' + String(name), { method: 'POST', body: JSON.stringify(args) })
          .then(r => r.json()),
      });
      const poll = () => fetch('/events').then(r => r.json()).then(list => list.forEach(onPy))
        .catch(() => {}).finally(() => setTimeout(poll, 300));
      poll();
      return resolve();
    }
    const go = () => { api = window.pywebview.api; resolve(); };
    if (window.pywebview && window.pywebview.api && window.pywebview.api.init) go();
    else window.addEventListener('pywebviewready', go, { once: true });
  });
}
window.onPy = onPy;

/* ---------- state ---------- */
const state = {
  settings: {}, defaults: {}, conn: {}, drawing: null, kind: null,
  result: null, status: { conn: 'off' }, upload: null, sending: false,
  paperAt: null, // centre of the paper outline on the bed, once dragged; else the middle of the bed
};
let seq = 0;

/* ---------- small helpers ---------- */
function fmtTime(sec) {
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return h ? `${h} h ${String(m).padStart(2, '0')} min` : m ? `${m} min ${String(s).padStart(2, '0')} s` : `${s} s`;
}
const num = v => (Math.round(v * 100) / 100).toString();
let statusTimer = 0;
function say(msg, ms = 5000) {
  $('status').textContent = msg; clearTimeout(statusTimer);
  if (ms) statusTimer = setTimeout(() => { $('status').textContent = ''; }, ms);
}
function log(msg) {
  const t = new Date().toTimeString().slice(0, 8), line = el('div');
  line.append(Object.assign(el('b'), { textContent: t + ' ' }), msg);
  const box = $('log'); box.append(line); box.scrollTop = box.scrollHeight;
}
function ask(title, body, ok = 'OK') {
  const d = $('modal');
  $('mTitle').textContent = title; $('mBody').textContent = body; $('mOk').textContent = ok;
  return new Promise(resolve => {
    const done = v => { d.close(); $('mOk').onclick = $('mCancel').onclick = d.oncancel = null; resolve(v); };
    $('mOk').onclick = () => done(true); $('mCancel').onclick = () => done(false);
    d.oncancel = e => { e.preventDefault(); done(false); };
    d.showModal(); $('mOk').focus();
  });
}
async function call(name, ...args) {
  const r = await api[name](...args);
  if (r && r.error) { say(r.error, Math.max(5000, r.error.length * 60)); log(r.error); } // long ones stay longer
  return r;
}

/* ---------- see-through dropdown (from Attractor Plotter's controls.js) ---------- */
function enhanceSelect(sel) {
  const wrap = el('div', 'dd'), btn = el('button', 'ddBtn'), list = el('ul', 'ddList');
  btn.type = 'button'; btn.setAttribute('aria-haspopup', 'listbox'); btn.setAttribute('aria-expanded', 'false');
  list.setAttribute('role', 'listbox'); list.hidden = true;
  sel.parentNode.insertBefore(wrap, sel); wrap.append(btn, list, sel); sel.classList.add('ddNative');
  let hi = -1;
  const items = () => [...list.children];
  const mark = () => items().forEach((li, i) => { li.setAttribute('aria-selected', i === sel.selectedIndex); li.classList.toggle('hi', i === hi); });
  const refresh = () => {
    list.textContent = '';
    [...sel.options].forEach((o, i) => { const li = el('li'); li.setAttribute('role', 'option'); li.textContent = o.textContent; li.dataset.i = i; list.append(li); });
    const o = sel.options[sel.selectedIndex]; btn.textContent = o ? o.textContent : ''; mark();
  };
  const close = () => { list.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  const open = () => {
    refresh(); hi = sel.selectedIndex; mark(); list.hidden = false; btn.setAttribute('aria-expanded', 'true');
    list.classList.remove('up'); if (list.getBoundingClientRect().bottom > innerHeight - 8) list.classList.add('up');
  };
  const choose = i => { close(); if (i >= 0 && i !== sel.selectedIndex) { sel.selectedIndex = i; sel.dispatchEvent(new Event('change', { bubbles: true })); } refresh(); btn.focus(); };
  btn.addEventListener('click', () => list.hidden ? open() : close());
  list.addEventListener('click', e => { const li = e.target.closest('li'); if (li) choose(+li.dataset.i); });
  list.addEventListener('pointermove', e => { const li = e.target.closest('li'); if (li && +li.dataset.i !== hi) { hi = +li.dataset.i; mark(); } });
  btn.addEventListener('keydown', e => {
    const n = sel.options.length;
    if (e.key === 'Escape' && !list.hidden) { close(); e.preventDefault(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (list.hidden) open(); else { hi = Math.max(0, Math.min(n - 1, hi + (e.key === 'ArrowDown' ? 1 : -1))); mark(); } }
    else if ((e.key === 'Enter' || e.key === ' ') && !list.hidden) { e.preventDefault(); choose(hi); }
    else if (e.key === 'Tab') close();
  });
  document.addEventListener('pointerdown', e => { if (!wrap.contains(e.target)) close(); });
  sel._refresh = refresh;
  refresh();
}

/* ---------- form <-> settings ---------- */
const keyed = () => [...document.querySelectorAll('[data-key]')];
function fillForm(s) {
  keyed().forEach(inp => {
    const v = s[inp.dataset.key];
    if (v === undefined) return;
    if (inp.type === 'checkbox') inp.checked = !!v;
    else if (inp.type === 'number') inp.value = num(v);
    else inp.value = v;
    inp.classList.remove('bad');
  });
  $('scale').value = s.scale;
  syncCenter();
}
function readForm() {
  const out = {};
  let ok = true;
  keyed().forEach(inp => {
    const k = inp.dataset.key;
    if (inp.type === 'checkbox') out[k] = inp.checked;
    else if (inp.type === 'number') {
      const v = parseFloat(inp.value.replace(',', '.'));
      const bad = !isFinite(v) || (inp.min !== '' && v < +inp.min);
      inp.classList.toggle('bad', bad);
      if (bad) ok = false; else out[k] = v;
    } else out[k] = inp.value;
  });
  return ok ? out : null;
}
function syncCenter() {
  const c = document.querySelector('[data-key="center"]').checked;
  $('ox').disabled = $('oy').disabled = c;
}

let updTimer = 0;
function scheduleUpdate(delay = 120) { clearTimeout(updTimer); updTimer = setTimeout(update, delay); }
async function update(extra = {}) {
  const s = readForm();
  if (!s) { say('Some values are not valid numbers.'); return; }
  const my = ++seq;
  const r = await api.update(s, extra.layers || null, extra.includeFill ?? null);
  if (my !== seq || !r) return;
  state.settings = { ...state.settings, ...s };
  state.result = r;
  render();
}

/* ---------- files ---------- */
async function loadFile(file) {
  if (!file) return;
  say('Reading ' + file.name + '…', 0);
  const text = await file.text();
  await applyLoaded(await call('load_text', file.name, text));
}
async function applyLoaded(r) {
  if (!r || r.error) return;
  state.kind = r.kind; state.drawing = r.drawing;
  fillForm(r.settings);
  $('fileName').textContent = r.name;
  const d = r.drawing;
  $('fileInfo').textContent = d ? `${num(d.page[0])} × ${num(d.page[1])} mm page` : 'G-code, sent as is';
  buildLayers();
  say(r.fitted ? 'The page is larger than the bed: scaled to fit.' : 'Loaded ' + r.name + '.');
  await update();
}
function buildLayers() {
  const box = $('layers'); box.textContent = '';
  const d = state.drawing;
  $('fillRow').hidden = true;
  $('placeSec').style.opacity = state.kind === 'gcode' ? .4 : '';
  $('placeSec').inert = state.kind === 'gcode';
  $('drawingHint').textContent = state.kind === 'gcode'
    ? 'G-code files are sent unchanged: placement and pen settings do not apply. The preview counts Z below midway between pen up and down as drawing.'
    : '';
  if (!d) return;
  if (!d.layers.length) { $('drawingHint').textContent = 'No drawable shapes in this file.'; return; }
  d.layers.forEach(L => {
    const row = el('label', 'layer'), ck = el('input'), sw = el('i', 'sw'), name = el('span'), n = el('span', 'n');
    ck.type = 'checkbox'; ck.checked = L.on;
    sw.style.background = L.color || 'var(--ink)';
    name.textContent = L.name; n.textContent = L.count.toLocaleString('en-US');
    ck.addEventListener('change', () => { L.on = ck.checked; syncFillRow(); update({ layers: { [L.key]: ck.checked } }); });
    row.append(ck, sw, name, n); box.append(row);
  });
  $('includeFill').checked = d.include_fill;
  syncFillRow();
}
function syncFillRow() { // offer fill-only shapes only when a layer that is on has some
  const d = state.drawing, n = d ? d.layers.filter(L => L.on).reduce((a, L) => a + L.fill, 0) : 0;
  $('fillRow').hidden = !n;
  $('fillText').textContent = `Draw outlines of ${n} fill-only shape${n > 1 ? 's' : ''}`;
}

/* ---------- preview ---------- */
const cv = $('cv'), ctx = cv.getContext('2d');
function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
function render() { drawPreview(); renderStats(); renderButtons(); $('centerPaper').disabled = !$('paper').value || !state.paperAt; }

// Paper outline, to help place the sheet. It stays where it is on the bed (centred to start, state.paperAt is its
// centre once dragged) and the drawing is moved over it. Sizes in mm, width along X (left to right) and height
// along Y (front to back), as the preview shows them.
const PAPERS = { a4p: ['A4', 210, 297], a4l: ['A4', 297, 210] };
function bedSize() { const r = state.result; return r ? r.bed : [state.settings.bed_w || 256, state.settings.bed_h || 256]; }
// Where the pen can draw, [x, y, w, h]: the nozzle has to stay over the bed, so the pen offset takes a strip away
// (as reach() in gcode.py). Null when the whole bed is in reach, and for G-code files, which are sent as is.
function reachRect() {
  const { pen_dx: dx = 0, pen_dy: dy = 0 } = state.settings, [w, h] = bedSize();
  if (state.kind === 'gcode' || (!dx && !dy)) return null;
  const x = Math.max(0, dx), y = Math.max(0, dy), rw = w + Math.min(0, dx) - x, rh = h + Math.min(0, dy) - y;
  return rw > 0 && rh > 0 ? [x, y, rw, rh] : null;
}
function paperRect() {
  const p = PAPERS[$('paper').value];
  if (!p) return null;
  const [name, w, h] = p, bed = bedSize();
  let [cx, cy] = state.paperAt || [bed[0] / 2, bed[1] / 2];
  if (drag && drag.what === 'paper') { cx += drag.dx; cy += drag.dy; }
  return { name, x: cx - w / 2, y: cy - h / 2, w, h };
}

// Dragging on the preview: the drawing (inside its page) or the paper. Offsets in mm.
let drag = null, view = null;
const toBed = e => { const b = cv.getBoundingClientRect(); return [(e.clientX - b.left - view.ox) / view.k, (view.oy - (e.clientY - b.top)) / view.k]; };
const inside = (p, x, y, w, h) => p[0] >= x && p[0] <= x + w && p[1] >= y && p[1] <= y + h;
function grabbable(p) {
  const r = state.result;
  if (r && r.page && state.kind !== 'gcode' && inside(p, ...r.page)) return 'drawing';
  const pr = paperRect();
  if (pr && inside(p, pr.x, pr.y, pr.w, pr.h)) return 'paper';
  return null;
}

// Snapping, one axis at a time, so a corner snaps when both do: the near edge, middle and far edge of what is dragged
// meet the same edge or middle of the targets. All are [start, size] in mm. Returns the new start and where the
// guide line goes, or null when nothing is within `tol`.
function snapAxis(start, size, targets, tol) {
  let best = null;
  targets.forEach(([s, n]) => [0, .5, 1].forEach(f => {
    const at = s + f * n, pos = at - f * size, d = Math.abs(pos - start);
    if (d <= tol && (!best || d < best.d - 1e-6)) best = { pos, at, d };
  }));
  return best;
}
const SNAP_PX = 8, DRAG_PX = 3; // reach of a snap, and how far the pointer moves before a press is a drag
function dragTo(p, free) {
  const [x, y, w, h] = drag.base, bed = bedSize(), r = state.result;
  const mx = p[0] - drag.start[0], my = p[1] - drag.start[1];
  if (!drag.moved && Math.hypot(mx, my) * view.k < DRAG_PX) return;
  drag.moved = true;
  const other = drag.what === 'drawing' ? paperRect() : r && r.page ? { x: r.page[0], y: r.page[1], w: r.page[2], h: r.page[3] } : null;
  const tx = [[0, bed[0]]], ty = [[0, bed[1]]];
  const reach = drag.what === 'drawing' && reachRect();
  if (reach) { tx.push([reach[0], reach[2]]); ty.push([reach[1], reach[3]]); }
  if (other) { tx.unshift([other.x, other.w]); ty.unshift([other.y, other.h]); }
  const tol = free ? -1 : SNAP_PX / view.k;
  const sx = snapAxis(x + mx, w, tx, tol), sy = snapAxis(y + my, h, ty, tol);
  drag.dx = (sx ? sx.pos : half(x + mx)) - x; drag.dy = (sy ? sy.pos : half(y + my)) - y;
  drag.guides = [sx ? sx.at : null, sy ? sy.at : null];
}

function drawPreview() {
  const r = state.result, rect = $('bench').getBoundingClientRect(), dpr = devicePixelRatio || 1;
  cv.width = Math.max(1, Math.round(rect.width * dpr)); cv.height = Math.max(1, Math.round(rect.height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, rect.height);
  const ink = css('--ink'), line = css('--line'), muted = css('--muted');
  const bed = bedSize();
  // the view fits the bed, and the paper where it hangs over the bed; kept still while dragging
  const paper = paperRect();
  const x0 = paper ? Math.min(0, paper.x) : 0, x1 = paper ? Math.max(bed[0], paper.x + paper.w) : bed[0];
  const y0 = paper ? Math.min(0, paper.y) : 0, y1 = paper ? Math.max(bed[1], paper.y + paper.h) : bed[1];
  if (!drag) {
    const pad = 28, k = Math.min((rect.width - 2 * pad) / (x1 - x0), (rect.height - 2 * pad - 16) / (y1 - y0));
    if (!(k > 0)) return;
    view = { k, ox: rect.width / 2 - (x0 + x1) / 2 * k, oy: (rect.height - 16) / 2 + (y0 + y1) / 2 * k, y0 };
  }
  const { k, ox, oy } = view;
  const X = x => ox + x * k, Y = y => oy - y * k;
  // the drawing, shifted while it is dragged
  const [ddx, ddy] = drag && drag.what === 'drawing' ? [drag.dx, drag.dy] : [0, 0];
  const XD = x => X(x + ddx), YD = y => Y(y + ddy);

  // centre lines of a sheet or page, dash-dot as on a technical drawing
  const centreLines = (x, y, w, h, color, alpha) => {
    ctx.strokeStyle = color; ctx.globalAlpha = alpha; ctx.lineWidth = 1; ctx.setLineDash([10, 4, 2, 4]); ctx.beginPath();
    ctx.moveTo(X(x + w / 2), Y(y)); ctx.lineTo(X(x + w / 2), Y(y + h));
    ctx.moveTo(X(x), Y(y + h / 2)); ctx.lineTo(X(x + w), Y(y + h / 2));
    ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
  };

  // bed: a faint plate with a 50 mm grid
  ctx.fillStyle = ink + '08'; // ink at 3% opacity
  ctx.fillRect(X(0), Y(bed[1]), bed[0] * k, bed[1] * k);
  ctx.strokeStyle = line; ctx.lineWidth = 1;
  ctx.beginPath();
  for (let v = 50; v < bed[0]; v += 50) { ctx.moveTo(Math.round(X(v)) + .5, Y(0)); ctx.lineTo(Math.round(X(v)) + .5, Y(bed[1])); }
  for (let v = 50; v < bed[1]; v += 50) { ctx.moveTo(X(0), Math.round(Y(v)) + .5); ctx.lineTo(X(bed[0]), Math.round(Y(v)) + .5); }
  ctx.setLineDash([1, 4]); ctx.stroke(); ctx.setLineDash([]);
  const reach = reachRect();
  if (reach) { // hatch what the pen cannot reach, and mark the limit
    const [ax, ay, aw, ah] = reach, left = X(0), top = Y(bed[1]), bw = bed[0] * k, bh = bed[1] * k;
    ctx.save();
    ctx.beginPath(); ctx.rect(left, top, bw, bh); ctx.rect(X(ax), Y(ay + ah), aw * k, ah * k); ctx.clip('evenodd');
    ctx.strokeStyle = muted; ctx.globalAlpha = .45; ctx.beginPath();
    for (let d = 0; d < bw + bh; d += 8) { ctx.moveTo(left + d, top); ctx.lineTo(left + d - bh, top + bh); }
    ctx.stroke(); ctx.restore();
    ctx.strokeStyle = r && r.oob ? css('--danger') : muted;
    ctx.strokeRect(X(ax), Y(ay + ah), aw * k, ah * k);
  }
  ctx.strokeStyle = r && r.oob && !reach ? css('--danger') : line;
  ctx.strokeRect(Math.round(X(0)) + .5, Math.round(Y(bed[1])) + .5, Math.round(bed[0] * k), Math.round(bed[1] * k));
  ctx.fillStyle = muted; ctx.font = '500 11px ' + css('--mono');
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  const below = Y(view.y0) + 7; // under the bed, or under the paper where it hangs over the front
  ctx.fillText('FRONT', X(bed[0] / 2), below);
  ctx.textAlign = 'left'; ctx.fillText('0,0', X(0), below);
  ctx.textAlign = 'right'; ctx.fillText(num(bed[0]) + ' mm', X(bed[0]), below);

  if (paper) { // the sheet: faintly filled, solid edge, named in its corner
    const px = X(paper.x), py = Y(paper.y + paper.h), pw = paper.w * k, ph = paper.h * k;
    ctx.fillStyle = '#ffffff08'; ctx.fillRect(px, py, pw, ph);
    ctx.strokeStyle = ink; ctx.globalAlpha = .5; ctx.lineWidth = 1.5;
    ctx.strokeRect(px, py, pw, ph);
    ctx.globalAlpha = .75; ctx.fillStyle = ink; ctx.textAlign = 'left'; ctx.textBaseline = 'top';
    ctx.fillText(`${paper.name} ${paper.w} × ${paper.h}`, px + 6, py + 5);
    ctx.globalAlpha = 1; ctx.lineWidth = 1;
    if ($('paperLines').checked) centreLines(paper.x, paper.y, paper.w, paper.h, ink, .45);
  }

  if (!r || (!r.strokes.length && !r.page)) {
    ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.font = '400 14px ' + css('--sans');
    ctx.fillText(state.kind ? 'Nothing to draw' : 'Drop an SVG here', X(bed[0] / 2), Y(bed[1] / 2));
    drawGuides();
    return;
  }
  if (r.page && $('showPage').checked) { // the page, dashed
    const [px, py, pw, ph] = r.page;
    ctx.strokeStyle = muted; ctx.globalAlpha = .7; ctx.setLineDash([4, 4]);
    ctx.strokeRect(XD(px), YD(py + ph), pw * k, ph * k);
    ctx.setLineDash([]); ctx.globalAlpha = 1;
  }
  if (r.page && $('pageLines').checked) centreLines(r.page[0] + ddx, r.page[1] + ddy, r.page[2], r.page[3], muted, .9);
  if ($('showTravel').checked && r.travels.length) {
    ctx.strokeStyle = muted; ctx.globalAlpha = .6; ctx.setLineDash([2, 3]); ctx.beginPath();
    r.travels.forEach(t => { ctx.moveTo(XD(t[0]), YD(t[1])); ctx.lineTo(XD(t[2]), YD(t[3])); });
    ctx.stroke(); ctx.setLineDash([]); ctx.globalAlpha = 1;
  }
  const on = state.drawing ? state.drawing.layers.filter(L => L.on) : [];
  ctx.strokeStyle = on.length === 1 && on[0].color && on[0].color.toLowerCase() !== '#000000' && on[0].color.toLowerCase() !== '#000' ? on[0].color : ink;
  ctx.lineWidth = 1; ctx.lineJoin = ctx.lineCap = 'round';
  ctx.beginPath();
  r.strokes.forEach(s => { ctx.moveTo(XD(s[0]), YD(s[1])); for (let i = 2; i < s.length; i += 2) ctx.lineTo(XD(s[i]), YD(s[i + 1])); });
  ctx.stroke();
  drawGuides();

  function drawGuides() { // what the dragged sheet or page is snapped to, across the whole preview
    if (!drag || !drag.guides) return;
    const [gx, gy] = drag.guides;
    ctx.strokeStyle = css('--danger'); ctx.lineWidth = 1; ctx.beginPath();
    if (gx !== null) { ctx.moveTo(X(gx), 0); ctx.lineTo(X(gx), rect.height); }
    if (gy !== null) { ctx.moveTo(0, Y(gy)); ctx.lineTo(rect.width, Y(gy)); }
    ctx.stroke();
  }
}
new ResizeObserver(() => requestAnimationFrame(drawPreview)).observe($('bench'));

// drag to move: the drawing sets the page corner (and turns off centring), the paper its own position. It snaps,
// or moves in 0.5 mm steps; Shift moves freely.
const half = v => Math.round(v * 2) / 2;
cv.addEventListener('pointerdown', e => {
  if (e.button !== 0 || !view) return;
  const p = toBed(e), what = grabbable(p);
  if (!what) return;
  const pr = paperRect();
  drag = { what, start: p, dx: 0, dy: 0, moved: false, guides: null,
    base: what === 'drawing' ? [...state.result.page] : [pr.x, pr.y, pr.w, pr.h] };
  cv.setPointerCapture(e.pointerId); cv.style.cursor = 'grabbing'; e.preventDefault();
});
cv.addEventListener('pointermove', e => {
  if (!view) return;
  const p = toBed(e);
  if (!drag) { cv.style.cursor = grabbable(p) ? 'grab' : ''; return; }
  dragTo(p, e.shiftKey);
  drawPreview(); renderStats();
});
function endDrag(e, cancel) {
  if (!drag) return;
  const d = drag; drag = null;
  cv.style.cursor = view && grabbable(toBed(e)) ? 'grab' : '';
  if (cancel || (!d.dx && !d.dy)) { render(); return; }
  if (d.what === 'paper') {
    const bed = bedSize(), [cx, cy] = state.paperAt || [bed[0] / 2, bed[1] / 2];
    state.paperAt = [cx + d.dx, cy + d.dy];
    api.set_ui({ paper_at: state.paperAt });
    render();
    return;
  }
  // the drawing: show it where it was dropped until the new plan arrives
  const r = state.result, [x, y] = [r.page[0] + d.dx, r.page[1] + d.dy];
  r.page = [x, y, r.page[2], r.page[3]];
  r.strokes = r.strokes.map(s => s.map((v, i) => v + (i % 2 ? d.dy : d.dx)));
  r.travels = r.travels.map(t => [t[0] + d.dx, t[1] + d.dy, t[2] + d.dx, t[3] + d.dy]);
  $('center').checked = false; syncCenter();
  $('ox').value = num(x); $('oy').value = num(y);
  render();
  say(`Page corner at X ${num(x)}, Y ${num(y)} mm.`);
  scheduleUpdate(0);
}
cv.addEventListener('pointerup', e => endDrag(e, false));
cv.addEventListener('pointercancel', e => endDrag(e, true));
function centerPaper() { state.paperAt = null; api.set_ui({ paper_at: null }); render(); }
cv.addEventListener('dblclick', e => { if (view && grabbable(toBed(e)) === 'paper') centerPaper(); });

function renderStats() {
  const r = state.result, box = $('stats'); box.textContent = '';
  const notice = $('notice');
  const notes = r ? r.notes : [];
  notice.textContent = notes.join(' '); notice.hidden = !notes.length;
  notice.classList.toggle('danger', !!(r && (r.oob || r.too_low)));
  const s = state.settings;
  $('zd').classList.toggle('bad', s.z_down < s.min_z);
  $('zu').classList.toggle('bad', s.z_up < s.min_z);
  if (!r || !r.stats) return;
  const st = r.stats, items = [];
  if (state.kind === 'gcode') {
    items.push([st.lines.toLocaleString('en-US'), 'lines of G-code'], [st.strokes.toLocaleString('en-US'), 'strokes']);
  } else {
    items.push([`${num(r.page[2])} × ${num(r.page[3])}`, 'mm on the bed'],
      [st.draw_m.toFixed(2) + ' m', 'drawing'],
      [st.lifts.toLocaleString('en-US'), st.lifts === 1 ? 'pen lift' : 'pen lifts'],
      [fmtTime(st.seconds), 'estimated time']);
    if (st.nozzle) items.push([`${st.nozzle[0].toFixed(0)}–${st.nozzle[2].toFixed(0)} · ${st.nozzle[1].toFixed(0)}–${st.nozzle[3].toFixed(0)}`, 'nozzle X · Y range']);
  }
  const paper = paperRect();
  if (paper) items.push([`${paper.x.toFixed(0)}–${(paper.x + paper.w).toFixed(0)} · ${paper.y.toFixed(0)}–${(paper.y + paper.h).toFixed(0)}`, `${paper.name} edges, X · Y on the bed`]);
  items.forEach(([a, b]) => { const d = el('div', 'stat'), x = el('b'), y = el('small'); x.textContent = a; y.textContent = b; d.append(x, y); box.append(d); });
}

/* ---------- printer ---------- */
const STATES = { IDLE: 'Idle', RUNNING: 'Plotting', PAUSE: 'Paused', FINISH: 'Finished', FAILED: 'Failed', PREPARE: 'Preparing', SLICING: 'Preparing' };
const IN_JOB = ['RUNNING', 'PAUSE', 'PREPARE', 'SLICING']; // states where a percentage means something
function onPy(ev) {
  if (ev.type === 'log') { log(ev.msg); if (!/^Connecting/.test(ev.msg)) say(ev.msg); }
  else if (ev.type === 'status') { state.status = ev; renderPrinter(); }
  else if (ev.type === 'upload') { state.upload = ev.f; renderPrinter(); }
  else if (ev.type === 'sent') { state.sending = false; state.upload = null; renderPrinter(); if (ev.error) ask('Sending failed', ev.error.replace(/^Sending failed: /, ''), 'Close').then(() => {}); }
}
function renderPrinter() {
  const s = state.status, pill = $('pill');
  pill.dataset.conn = s.conn;
  let text = { off: 'Offline', connecting: 'Connecting…', refused: 'Refused' }[s.conn] || STATES[s.state] || 'Connected';
  if (s.conn === 'connected' && IN_JOB.includes(s.state) && typeof s.pct === 'number') text += ' ' + s.pct + '%';
  $('pillText').textContent = text;
  pill.title = s.conn === 'refused' ? (s.error || '') : s.ip ? 'Printer at ' + s.ip : '';
  $('connect').textContent = s.conn === 'off' || s.conn === 'refused' ? 'Connect' : 'Disconnect';

  const job = $('job');
  const active = s.conn === 'connected' && ['RUNNING', 'PAUSE', 'PREPARE', 'FINISH', 'FAILED'].includes(s.state);
  if (state.sending) {
    job.hidden = false;
    const f = state.upload ?? 0;
    $('jobPct').textContent = Math.round(f * 100) + '%';
    $('jobText').textContent = f >= 1 ? 'Uploaded, starting…' : 'Uploading to the SD card';
    $('jobBar').style.width = (f * 100) + '%';
    $('pause').hidden = $('resume').hidden = $('stop').hidden = true;
  } else if (active) {
    job.hidden = false;
    const pct = typeof s.pct === 'number' ? s.pct : (s.state === 'FINISH' ? 100 : 0);
    $('jobPct').textContent = STATES[s.state] + (IN_JOB.includes(s.state) ? ' ' + pct + '%' : '');
    const bits = [s.job];
    if (s.remaining > 0 && IN_JOB.includes(s.state)) bits.push(s.remaining + ' min left');
    if (s.error) bits.push('error ' + s.error);
    $('jobText').textContent = bits.filter(Boolean).join(' · ');
    $('jobBar').style.width = pct + '%';
    const running = s.state === 'RUNNING' || s.state === 'PREPARE', paused = s.state === 'PAUSE';
    $('pause').hidden = !running; $('resume').hidden = !paused; $('stop').hidden = !(running || paused);
  } else job.hidden = true;
  renderButtons();
}
function renderButtons() {
  const s = state.status, r = state.result;
  const busy = state.sending || (s.conn === 'connected' && ['RUNNING', 'PAUSE', 'PREPARE'].includes(s.state));
  const hasPlot = state.kind === 'gcode' || !!(r && r.strokes && r.strokes.length);
  const low = !!(r && r.too_low);
  $('send').disabled = busy || !hasPlot || low;
  $('save').disabled = !hasPlot;
  $('send').title = !hasPlot ? 'Open a drawing first' : low ? 'The nozzle would go below Min Z' : s.conn !== 'connected' ? 'Connect to the printer first (Printer, on the right)' : '';
}
function readConn() {
  const c = {};
  document.querySelectorAll('[data-conn]').forEach(i => { c[i.dataset.conn] = i.value.trim(); });
  return c;
}

/* ---------- wiring ---------- */
function wire() {
  // files
  $('open').addEventListener('click', () => $('fileInput').click());
  $('fileInput').addEventListener('change', e => { loadFile(e.target.files[0]); e.target.value = ''; });
  const bench = $('bench');
  ['dragenter', 'dragover'].forEach(t => document.addEventListener(t, e => { e.preventDefault(); bench.classList.add('over'); $('open').classList.add('over'); }));
  ['dragleave', 'drop'].forEach(t => document.addEventListener(t, e => {
    e.preventDefault();
    if (t === 'dragleave' && e.relatedTarget) return;
    bench.classList.remove('over'); $('open').classList.remove('over');
  }));
  document.addEventListener('drop', e => { const f = e.dataTransfer && e.dataTransfer.files[0]; if (f) loadFile(f); });
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'o') { e.preventDefault(); $('fileInput').click(); }
  });

  // settings
  keyed().forEach(inp => inp.addEventListener(inp.type === 'checkbox' ? 'change' : 'input', () => {
    if (inp.dataset.key === 'center') syncCenter();
    if (inp.id === 'scaleNum') $('scale').value = inp.value;
    scheduleUpdate(inp.tagName === 'TEXTAREA' ? 400 : 120);
  }));
  $('scale').addEventListener('input', e => { $('scaleNum').value = num(+e.target.value); scheduleUpdate(60); });
  $('includeFill').addEventListener('change', e => update({ includeFill: e.target.checked }));
  $('fit').addEventListener('click', async () => {
    const s = readForm(); if (!s) return;
    const r = await call('fit', s);
    if (!r || r.error) return;
    fillForm(r.settings); state.settings = r.settings; state.result = r; render();
  });
  $('resetTpl').addEventListener('click', () => {
    document.querySelector('[data-key="header"]').value = state.defaults.header;
    document.querySelector('[data-key="footer"]').value = state.defaults.footer;
    scheduleUpdate(0);
  });
  $('showTravel').addEventListener('change', () => { render(); api.set_ui({ show_travel: $('showTravel').checked }); });
  $('paper').addEventListener('change', () => { render(); api.set_ui({ paper: $('paper').value }); });
  $('centerPaper').addEventListener('click', centerPaper);
  $('pageLines').addEventListener('change', () => { render(); api.set_ui({ page_lines: $('pageLines').checked }); });
  $('paperLines').addEventListener('change', () => { render(); api.set_ui({ paper_lines: $('paperLines').checked }); });
  $('showPage').addEventListener('change', () => { render(); api.set_ui({ show_page: $('showPage').checked }); });

  // printer
  document.querySelectorAll('[data-conn]').forEach(i => i.addEventListener('change', () => api.set_conn(readConn())));
  $('connect').addEventListener('click', async () => {
    if (state.status.conn === 'off' || state.status.conn === 'refused') {
      const r = await call('connect', readConn());
      if (r && !r.error) { state.status = r; renderPrinter(); $('logBox').open = true; }
    } else { state.status = await call('disconnect'); renderPrinter(); log('Disconnected.'); }
  });
  document.querySelectorAll('[data-jog]').forEach(b => b.addEventListener('click', async () => {
    const r = await call('jog', b.dataset.jog);
    if (r && r.ok) say(b.textContent + ' sent.');
  }));
  const manual = async () => {
    const line = $('manual').value.trim(); if (!line) return;
    const r = await call('gcode_line', line);
    if (r && r.ok) { log('> ' + line); $('manual').value = ''; }
  };
  $('manualSend').addEventListener('click', manual);
  $('manual').addEventListener('keydown', e => { if (e.key === 'Enter') manual(); });
  $('pause').addEventListener('click', () => call('job', 'pause'));
  $('resume').addEventListener('click', () => call('job', 'resume'));
  $('stop').addEventListener('click', async () => {
    if (await ask('Stop the plot?', 'A stopped plot cannot be resumed.', 'Stop')) call('job', 'stop');
  });

  // send and save
  $('send').addEventListener('click', async () => {
    const chk = await call('check_send');
    if (!chk || chk.error) return;
    const est = chk.seconds ? `Estimated time: ${fmtTime(chk.seconds)}.\n\n` : '';
    if (!await ask('Upload and start plotting?', est + 'Check that the pen and paper are in place, and that nothing on the bed can be hit.', 'Plot')) return;
    const r = await call('send');
    if (r && r.ok) { state.sending = true; state.upload = 0; renderPrinter(); }
  });
  $('save').addEventListener('click', async () => {
    if (HTTP) { // a browser: download it
      const text = await api.gcode_text(); if (!text) return;
      const a = Object.assign(el('a'), { href: URL.createObjectURL(new Blob([text], { type: 'text/plain' })), download: (readConn().name || 'plot') + '.gcode' });
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      return;
    }
    const r = await call('save_gcode');
    if (r && r.saved) say('Saved ' + r.saved + '.');
  });
}

/* ---------- start ---------- */
(async function start() {
  enhanceSelect($('method'));
  await connectBridge();
  const init = await api.init();
  state.settings = init.settings; state.defaults = init.defaults; state.conn = init.conn;
  fillForm(init.settings);
  document.querySelectorAll('[data-conn]').forEach(i => { i.value = init.conn[i.dataset.conn] ?? ''; });
  $('method')._refresh();
  $('showTravel').checked = !!(init.ui && init.ui.show_travel);
  $('showPage').checked = !(init.ui && init.ui.show_page === false); // shown unless turned off
  $('pageLines').checked = !(init.ui && init.ui.page_lines === false);
  $('paperLines').checked = !(init.ui && init.ui.paper_lines === false);
  $('paper').value = (init.ui && PAPERS[init.ui.paper]) ? init.ui.paper : '';
  const at = init.ui && init.ui.paper_at;
  state.paperAt = Array.isArray(at) && at.length === 2 && at.every(Number.isFinite) ? at : null;
  enhanceSelect($('paper'));
  state.status = init.status;
  wire();
  renderPrinter();
  render();
  if (init.opened) { if (init.opened.error) say(init.opened.error); else await applyLoaded(init.opened); }
})();
