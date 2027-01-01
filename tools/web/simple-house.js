// The house the watched router is in: one box on the map. Everything else follows from it: the
// router and every device on that network are kept inside, by the Pi, and each network keeps its
// own house (web.py _zone_follow). Nothing else has to be placed by hand, and every change can
// be undone.
(() => {
  'use strict';
  const A = window.Ack, R = window.SimpleMap, { el, cmd, ask, toast } = A;
  const btn = (t, f, c = '') => el('button', { type: 'button', className: `btn ${c}`, textContent: t, onclick: f });
  const st = () => (A.slow && A.slow.map_state) || {};
  const areas = () => ((R.layout && R.layout.zones) || []).filter((z) => Number.isFinite(z.w));
  const mine = () => areas().find((z) => z.id === st().house_id);

  // the map with one box: drag on empty ground draws it, its corners resize it, inside moves it
  function canvas(start, changed) {
    const cv = el('canvas', { className: 'photo-cv', aria: { label: 'Map: drag a box around the house' } });
    let b = start && { x: start.x, y: start.y, w: start.w, h: start.h }, v = null, drag = null;
    const X = (x) => (x - v.x) * v.s, Y = (y) => (y - v.y) * v.s;
    const view = () => {                              // the boards, the areas and some ground around them
      const W = cv.clientWidth, H = cv.clientHeight, xs = [], ys = [];
      for (const p of R.spots().values()) { xs.push(p.x); ys.push(p.y); }
      for (const z of areas()) { xs.push(z.x, z.x + z.w); ys.push(z.y, z.y + z.h); }
      const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys), pad = Math.max(4, 0.25 * Math.max(x1 - x0, y1 - y0));
      const s = Math.min(W / (x1 - x0 + 2 * pad), H / (y1 - y0 + 2 * pad));
      v = { s, x: (x0 + x1) / 2 - W / 2 / s, y: (y0 + y1) / 2 - H / 2 / s };
    };
    const draw = () => {
      const W = cv.clientWidth, H = cv.clientHeight, d = Math.min(2, window.devicePixelRatio || 1), c = cv.getContext('2d');
      if (!W) return;
      if (!v) view();
      cv.width = W * d; cv.height = H * d; c.setTransform(d, 0, 0, d, 0, 0); c.fillStyle = '#070a0f'; c.fillRect(0, 0, W, H);
      for (const p of (R.layout.plans || [])) {
        const pic = R.pics.get(p.id);
        if (!pic || p.hidden) continue;
        c.save(); c.globalAlpha = 0.6 * (p.opacity === undefined ? 1 : p.opacity); c.translate(X(p.x), Y(p.y)); c.rotate(p.rot || 0);
        c.drawImage(pic, 0, 0, p.w * v.s, p.w * v.s * pic.height / pic.width); c.restore();
      }
      c.font = '600 12px system-ui, sans-serif'; c.textBaseline = 'middle';
      const text = (t, x, y, col) => { c.lineWidth = 3.5; c.strokeStyle = 'rgba(7,10,15,.85)'; c.strokeText(t, x, y); c.fillStyle = col; c.fillText(t, x, y); };
      for (const z of areas()) if (!start || z.id !== start.id) { c.strokeStyle = 'rgba(160,180,200,.45)'; c.lineWidth = 1; c.strokeRect(X(z.x), Y(z.y), z.w * v.s, z.h * v.s); text(z.name || '', X(z.x) + 6, Y(z.y) + 11, '#94a1b2'); }
      for (const [k, p] of R.spots()) if (R.isBoard(k)) { c.fillStyle = '#3ecf8e'; c.beginPath(); c.arc(X(p.x), Y(p.y), 5, 0, 7); c.fill(); text(A.nameOf(k) === k ? p.name || 'Board' : A.nameOf(k), X(p.x) + 10, Y(p.y), '#e9eef4'); }
      if (b) {
        c.fillStyle = 'rgba(79,214,207,.14)'; c.strokeStyle = '#4fd6cf'; c.lineWidth = 2; c.fillRect(X(b.x), Y(b.y), b.w * v.s, b.h * v.s); c.strokeRect(X(b.x), Y(b.y), b.w * v.s, b.h * v.s);
        c.fillStyle = '#4fd6cf'; for (const [x, y] of corners()) { c.beginPath(); c.arc(X(x), Y(y), 7, 0, 7); c.fill(); }
        text(`${R.len(b.w)} by ${R.len(b.h)}`, X(b.x) + 8, Y(b.y) + 14, '#fff');
      }
    };
    const corners = () => [[b.x, b.y], [b.x + b.w, b.y], [b.x + b.w, b.y + b.h], [b.x, b.y + b.h]];
    const at = (e) => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) / v.s + v.x, (e.clientY - r.top) / v.s + v.y]; };
    const box = (p, q) => ({ x: Math.min(p[0], q[0]), y: Math.min(p[1], q[1]), w: Math.max(0.3, Math.abs(p[0] - q[0])), h: Math.max(0.3, Math.abs(p[1] - q[1])) });
    cv.onpointerdown = (e) => {
      if (!v || drag) return;                         // a second finger changes nothing
      const p = at(e), was = b;
      const i = b ? corners().findIndex((q) => Math.hypot(q[0] - p[0], q[1] - p[1]) * v.s < 22) : -1;
      if (i >= 0) drag = { from: corners()[(i + 2) % 4], was };
      else if (b && p[0] > b.x && p[0] < b.x + b.w && p[1] > b.y && p[1] < b.y + b.h) drag = { move: [p[0] - b.x, p[1] - b.y], was };
      else drag = { from: p, was, fresh: true };
      cv.setPointerCapture(e.pointerId);
    };
    cv.onpointermove = (e) => {
      if (!drag) return;
      const p = at(e);
      if (drag.move) b = { ...b, x: p[0] - drag.move[0], y: p[1] - drag.move[1] };
      else if (!drag.fresh || Math.hypot(p[0] - drag.from[0], p[1] - drag.from[1]) * v.s > 12) { drag.fresh = false; b = box(drag.from, p); }   // a tap draws nothing
      draw(); changed(b);
    };
    const end = () => { if (drag && b && (b.w * v.s < 8 || b.h * v.s < 8)) b = drag.was; drag = null; draw(); changed(b); };
    cv.onpointerup = end; cv.onpointercancel = end;
    const zoom = (k) => { const W = cv.clientWidth / 2 / v.s, H = cv.clientHeight / 2 / v.s, cx = v.x + W, cy = v.y + H; v = { s: v.s * k, x: cx - W / k, y: cy - H / k }; draw(); };
    requestAnimationFrame(draw);
    return { cv, zoom, get box() { return b; } };
  }

  function open() {
    const net = st().net;
    if (!R.layout) { toast('The map is still loading', true); return; }
    const z = mine(), name = el('input', { type: 'text', maxLength: 32, value: z ? z.name : '', placeholder: 'Watched house' });
    const c = canvas(z, (b) => { save.disabled = !b; });
    const save = btn('Save', async () => {
      const b = c.box, r = (n) => Math.round(n * 100) / 100, at = { x: r(b.x), y: r(b.y), w: r(b.w), h: r(b.h), name: name.value.trim() || 'Watched house', watch: true, ...(net ? { net } : {}) };
      let id = 1; while (areas().some((q) => q.id === `h${id}`)) id += 1;
      const rest = ((R.layout.zones) || []).map((q) => { const { watch, ...o } = q; return net && o.net === net ? (({ net: n, ...p }) => p)(o) : o; });   // one house is watched at a time
      save.disabled = true;
      const zones = z ? rest.map((q) => (q.id === z.id ? { ...q, ...at } : q)) : [...rest, { id: `h${id}`, ...at }];
      if (await R.save({ zones }, ['zones'])) A.closeSheet(); else save.disabled = false;
    });
    save.disabled = !z;
    const sheet = [el('p', { className: 'note', style: 'margin-top:10px', textContent: `Drag a box around the house ${net ? `where ${net} is` : 'your router is in'}. The router and everything on it go inside, by themselves.` }), c.cv,
      el('div', { className: 'btns', style: 'margin-top:8px' }, btn('Zoom in', () => c.zoom(1.4), 'ghost'), btn('Zoom out', () => c.zoom(1 / 1.4), 'ghost')), A.field('Name', name), el('div', { className: 'btns end' }, save)];
    A.sheet('The router\'s house', sheet);
  }

  // Setup: what is watched, whether it is all automatic, the links and the way back
  function card(box) {
    const s = A.slow, m = st(), d = s.devices || {}, n = m.links || {};
    if (!A.changed('house', [m, d.mode])) return;
    const on = d.mode !== 'off';
    box.replaceChildren(...[
      el('div', { className: 'row wrap' }, el('div', { className: 'grow' }, el('h3', { textContent: m.house || 'No house drawn yet' }),
        el('p', { className: 'note', textContent: m.house ? `The router and devices on ${m.net || 'your network'} are kept inside it.` : `Draw a box around the house ${m.net ? `where ${m.net} is` : 'your router is in'}. The router and its devices go inside by themselves.` })),
      btn(m.house ? 'Change' : 'Draw it', open, m.house ? 'ghost' : '')),
      m.by_hand ? el('div', { className: 'row wrap', style: 'margin-top:12px' }, el('p', { className: 'note grow', textContent: `${m.by_hand} ${m.by_hand === 1 ? 'router or device was' : 'routers or devices were'} placed by hand.` }),
        btn('Make automatic', async () => { if (await ask('Place them automatically?', 'They go back inside the house by signal strength. Boards stay where they are. You can undo this.', 'Make automatic')) await cmd({ cmd: 'map_auto' }) && R.reload(); }, 'ghost')) : null,
      el('div', { style: 'margin-top:12px' }, A.toggle('Links to devices', on, async (v) => cmd({ cmd: 'mode', mode: v ? 'auto' : 'off' }),
        on ? `${n.devices || 0} device and ${n.boards || 0} board links now. Every device that answers and stays put is used, up to ${n.max || 4} links a board.${n.old ? ' Boards with older firmware stop at 4.' : ''}` : 'Off: no board contacts a phone, plug or speaker.')),
      m.undo ? el('div', { className: 'btns end' }, btn('Undo last map change', async () => { if (await cmd({ cmd: 'map_undo' })) R.reload(); }, 'ghost')) : null].filter(Boolean));
  }
  window.SimpleHouse = { open, card };
})();
