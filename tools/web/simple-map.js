// The radar: a heat map of where people are, over the layout made on the console's Map page
// (boards, routers, areas, floor plan). Look only, nothing can be moved here.
//   Live   the Pi's own likelihood for every half metre (track.py cloud: widened by its measured
//          error), with an afterglow of some seconds. Wide heat = it can't tell more exactly.
//          Seen by one board alone: a faint even area around it.
//   Today / 7 days   where people were placed, by time spent (tools/hotspots.py)
// Nothing is drawn that wasn't measured: no sweep, and a movement with no known spot is a
// dashed ring around the board that saw it, not heat.
(() => {
  'use strict';
  const FT = 0.3048, GLOW_S = 7, JUMP_M = 3, VAGUE_M = 3, CELL = 0.25, GRID_M = 6;
  // A spot is never claimed closer than this: beside a radar that measures distance (2026-12-18) the
  // estimate was off by 5.4 ft half of the time.
  const SURE_M = 1.65, off_ = (p) => Math.max(SURE_M, p.r), LOST_M = 6, AREA_M = 4, wide = (p) => Math.max(AREA_M, p.r);   // past LOST_M either way it isn't a place any more: said so, not drawn
  // unlikely -> likeliest: transparent, violet, orange, pale yellow (reads in order without its colour too)
  const STOPS = [[0, 60, 30, 120, 0], [0.12, 80, 35, 150, 0.25], [0.4, 190, 50, 110, 0.6], [0.7, 250, 130, 40, 0.8], [1, 255, 240, 165, 0.95]];
  const LUT = new Uint8ClampedArray(256 * 4);
  for (let i = 0; i < 256; i++) {
    const v = i / 255, k = Math.max(1, STOPS.findIndex((s) => s[0] >= v)), a = STOPS[k - 1], b = STOPS[k], f = (v - a[0]) / (b[0] - a[0]);
    for (let c = 0; c < 4; c++) LUT[4 * i + c] = (a[c + 1] + (b[c + 1] - a[c + 1]) * f) * (c === 3 ? 255 : 1);
  }
  const LUT32 = new Uint32Array(LUT.buffer);
  const SAYS = { moving: 'movement', still: 'probably still here', quiet: 'quiet', empty: 'quiet', gone: 'not heard' };
  const COL = { moving: '#ff5d55', still: '#b18cff', quiet: '#3ecf8e', empty: '#3ecf8e', weak: '#ffb547' };
  let m = null, at = 0, busy = false, cv = null, ctx = null, st = {}, wires = [], truth = null, V = null;
  let located = {};                                   // where the Pi thinks the routers and devices are
  let still = [];                                     // where people stopped (presence.py)
  let people = [], peopleAt = 0, buf = null, bufAt = 0, raf = 0, mode = 'live', hot = null, hotAt = 0, hotAsk = 0;
  const shown = new Map(), calm = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  let gliding = false, ends = {}, devices = false;     // devices: every router and device shown, not only those in use
  const pics = new Map(), off = document.createElement('canvas'), hotCv = document.createElement('canvas');
  let U = null;                                       // your own view: k (1 = the automatic frame) and its centre in metres
  try { const u = JSON.parse(localStorage.getItem('ackwave.view')); if (u && [u.k, u.x, u.y].every(Number.isFinite)) U = u; } catch (e) { /* private mode */ }
  let dim = 0.4;                                      // the photo's brightness, so the heat reads on lawn and roof alike
  try { dim = Math.min(1, Math.max(0.1, +localStorage.getItem('ackwave.dim') || 0.4)); } catch (e) { /* private mode */ }
  try { mode = { today: 'today', 168: '168' }[localStorage.getItem('ackwave.heat')] || 'live'; } catch (e) { /* private mode */ }

  const ask = async (url) => { const r = await fetch(url, { headers: { 'X-Ackwave': '1' } }); if (!r.ok) throw new Error(url); return r; };
  let asked = 0, had = '';
  async function load(force) {                        // force: the layout just changed, so an answer still on its way is old
    if (!force && (busy || Date.now() < at)) return;
    const mine = ++asked;
    busy = true; at = Date.now() + 60000;
    try {
      const got = await (await ask('api/map')).text();
      if (mine !== asked) return;
      if (got !== had || !m) { had = got; m = JSON.parse(got); V = null; }   // the same layout: the heat stays as it is
      kick();
      for (const p of m.plans || []) {
        if (p.hidden || pics.has(p.id)) continue;
        try { pics.set(p.id, await createImageBitmap(await (await ask(`api/plan?id=${encodeURIComponent(p.id)}`)).blob())); kick(); } catch (e) { /* the other pictures still load */ }
      }
    } catch (e) { if (mine === asked) at = Date.now() + (m ? 60000 : 5000); } finally { if (mine === asked) busy = false; }
  }
  async function loadHot() {
    if (mode === 'live' || Date.now() - hotAt < 60000) return;
    hotAt = Date.now();
    const mine = ++hotAsk;
    let d = null;
    try { d = await (await ask(`api/hotspots?hours=${mode}`)).json(); } catch (e) { /* asked again in a minute */ }
    if (mine !== hotAsk) return;
    hot = d || (hot && !hot.failed ? hot : { failed: true });
    if (d && d.grid) paint(hotCv, d.grid.w, d.grid.h, d.grid.v, 99, 0.25);   // the core only, as on the Map page
    kick(); list();
  }
  function paint(c, w, h, v, top, low = 0) {
    c.width = w; c.height = h;
    const x = c.getContext('2d'), im = x.createImageData(w, h), px = new Uint32Array(im.data.buffer);
    for (let i = 0; i < w * h; i++) px[i] = LUT32[Math.min(255, Math.round(255 * Math.max(0, v[i] / top - low) / (1 - low)))];
    x.putImageData(im, 0, 0);
  }

  // ---------- where things are ----------
  const isBoard = (k) => k === 'hub' || k.startsWith('sat:');
  function spots() {                                  // what you placed: the hub is always at 0,0
    const out = new Map([['hub', { x: 0, y: 0 }]]);
    for (const n of (m && m.nodes) || []) if (Number.isFinite(n.x) && Number.isFinite(n.y) && (n.placed || n.key.startsWith('sat:'))) out.set(n.key, n);
    return out;
  }
  function guesses() {                                // the far ends of the links you haven't placed: where they probably are
    const out = new Map(), at_ = spots();
    for (const w of wires) for (const k of w.state === 'off' ? [] : [w.a, w.b]) {
      if (at_.has(k) || out.has(k) || isBoard(k) || k === 'ap:0') continue;
      const g = located[k], n = (m.nodes || []).find((q) => q.key === k), f = n && n.fit;
      const q = g && Number.isFinite(g.x) ? { x: g.x, y: g.y, r: g.err_m } : f ? { x: f[0], y: f[1], r: null } : null;
      if (q) out.set(k, { ...q, name: (ends[k] && ends[k].name) || (n && n.name) || '' });
    }
    if (window.SimpleFind) for (const r of window.SimpleFind.rows()) {      // the same words as the list; all of them after Find my devices
      if (r.grade === 'hand' || at_.has(r.key) || (!devices && !out.has(r.key))) continue;
      out.set(r.key, { x: r.x, y: r.y, r: r.err, name: r.name, grade: r.grade });
    }
    return out;
  }
  // The part of the air a link feels: an oval between its ends (the first Fresnel zone), widest halfway
  function band(a, b) {
    const d = Math.hypot(b.x - a.x, b.y - a.y), ax = X(a.x), ay = Y(a.y), bx = X(b.x), by = Y(b.y);
    ctx.beginPath(); ctx.ellipse((ax + bx) / 2, (ay + by) / 2, d / 2 * V.s, Math.max(3, Math.sqrt(0.123 * d) / 2 * V.s), Math.atan2(by - ay, bx - ax), 0, 2 * Math.PI);
  }
  function glide(p, now) {                            // the marker moves to a new estimate in about half a second, no jumps
    const g = shown.get(p.id);
    if (!g || Math.hypot(g.x - p.x, g.y - p.y) > 2 * JUMP_M || now - g.t > 3000) { const q = { x: p.x, y: p.y, r: p.r, t: now }; shown.set(p.id, q); return q; }
    const f = calm ? 1 : 1 - Math.exp(-(now - g.t) / 350);
    g.x += (p.x - g.x) * f; g.y += (p.y - g.y) * f; g.r += (p.r - g.r) * f; g.t = now;
    if (Math.hypot(g.x - p.x, g.y - p.y) * V.s > 0.7) gliding = true;
    return g;
  }
  const unit = () => (m && m.unit === 'm' ? 1 : FT);
  const len = (v) => (unit() === 1 ? `${v < 10 ? v.toFixed(1) : Math.round(v)} m` : `${Math.round(v / FT)} ft`);
  function fit() {
    const W = cv.clientWidth, H = cv.clientHeight, dpr = Math.min(2, window.devicePixelRatio || 1);
    if (!W || !H) return false;
    if (V && V.W === W && V.H === H && V.dpr === dpr) return true;
    const zs = (m.zones || []).filter((z) => z.watch && Number.isFinite(z.w));          // the watched house is always in it
    const pts = [...spots().values(), ...(devices ? [...guesses().values()].filter((g) => g.grade !== 'no') : []), ...(devices ? [] : zs).flatMap((z) => [{ x: z.x, y: z.y }, { x: z.x + z.w, y: z.y + z.h }])], xs = pts.map((p) => p.x), ys = pts.map((p) => p.y), pad = 2.2;   // (the tracker looks 2 m past the outermost)
    const x0 = Math.min(...xs) - pad, x1 = Math.max(...xs) + pad, y0 = Math.min(...ys) - pad, y1 = Math.max(...ys) + pad;
    const s = Math.min(W / (x1 - x0), H / (y1 - y0)), cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    // a (auto scale), cx, cy: the automatic frame. The heat's grid (from g0x, g0y) reaches GRID_M past it on
    // every side and stays there whatever you zoom to, so no heat is cut off when you zoom out
    const gwM = W / s + 2 * GRID_M, ghM = H / s + 2 * GRID_M;
    V = { W, H, dpr, a: s, cx, cy, g0x: cx - gwM / 2, g0y: cy - ghM / 2 };
    cv.width = W * dpr; cv.height = H * dpr;
    V.cell = Math.max(CELL, Math.sqrt(gwM * ghM / 20000));       // a big property: coarser heat, the same work
    V.gw = Math.ceil(gwM / V.cell); V.gh = Math.ceil(ghM / V.cell); buf = new Float32Array(V.gw * V.gh);
    look();
    return true;
  }
  // ---------- zoom and pan ----------
  const OUT = 0.1, IN = 15;
  function look() {                                   // the view you chose, or the automatic frame
    if (U) {
      U.k = Math.min(IN, Math.max(OUT, U.k));         // never so far off that the house can't be found again
      const rx = V.W / 2 / V.a * Math.max(1, 1 / U.k), ry = V.H / 2 / V.a * Math.max(1, 1 / U.k);
      U.x = Math.min(V.cx + rx, Math.max(V.cx - rx, U.x)); U.y = Math.min(V.cy + ry, Math.max(V.cy - ry, U.y));
    }
    const u = U || { k: 1, x: V.cx, y: V.cy };
    V.s = V.a * u.k; V.x0 = u.x - V.W / 2 / V.s; V.y0 = u.y - V.H / 2 / V.s;
    const b = document.querySelector('#map-fit'); if (b) b.disabled = !U;
    for (const [id, end] of [['#map-in', IN], ['#map-out', OUT]]) { const z = document.querySelector(id); if (z) z.disabled = u.k === end; }
  }
  let keepAt = 0;
  function setView(u) {
    U = u; look(); kick();
    clearTimeout(keepAt);
    keepAt = setTimeout(() => { try { if (U) localStorage.setItem('ackwave.view', JSON.stringify(U)); else localStorage.removeItem('ackwave.view'); } catch (e) { /* private mode */ } }, 300);
  }
  function zoom(f, px, py, dx = 0, dy = 0) {          // the spot under px,py stays there; dx,dy: moved as well
    if (!cv || !m || !fit()) return;
    if (px === undefined) { px = V.W / 2; py = V.H / 2; }
    const mx = V.x0 + (px - dx) / V.s, my = V.y0 + (py - dy) / V.s, k = Math.min(IN, Math.max(OUT, V.s / V.a * f)), s = V.a * k;
    setView({ k, x: mx + (V.W / 2 - px) / s, y: my + (V.H / 2 - py) / s });
  }
  function hands(c) {                                 // two fingers or the wheel zoom; a mouse drags. One finger scrolls the page, and drags when expanded
    const on = new Map(), big = () => !!c.closest('.big');
    const where = () => { const p = [...on.values()], r = c.getBoundingClientRect(); return { x: p.reduce((s, q) => s + q.x, 0) / p.length - r.left, y: p.reduce((s, q) => s + q.y, 0) / p.length - r.top, d: p.length > 1 ? Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) : 0 }; };
    c.addEventListener('pointerdown', (e) => { if (on.size > 1 || e.button > 0) return; on.set(e.pointerId, { x: e.clientX, y: e.clientY }); if (e.pointerType === 'mouse' || big() || on.size > 1) { try { c.setPointerCapture(e.pointerId); } catch (x) { /* already gone */ } } });
    c.addEventListener('pointermove', (e) => {
      if (!on.has(e.pointerId)) return;
      const a = where(); on.set(e.pointerId, { x: e.clientX, y: e.clientY }); const b = where();
      if (on.size > 1 || e.pointerType === 'mouse' || big()) zoom(a.d > 10 && b.d > 10 ? b.d / a.d : 1, b.x, b.y, b.x - a.x, b.y - a.y);
    });
    for (const t of ['pointerup', 'pointercancel', 'lostpointercapture']) c.addEventListener(t, (e) => on.delete(e.pointerId));
    window.addEventListener('pointerup', (e) => on.delete(e.pointerId));
    c.addEventListener('touchmove', (e) => { if (e.touches.length > 1 && e.cancelable) e.preventDefault(); }, { passive: false });
    let scrolled = -1e9;                              // scrolling past with the wheel isn't zooming
    window.addEventListener('scroll', () => { scrolled = performance.now(); }, { passive: true });
    c.addEventListener('wheel', (e) => {
      if (!big() && !e.ctrlKey && performance.now() - scrolled < 400) { scrolled = performance.now(); return; }
      e.preventDefault();
      const r = c.getBoundingClientRect(), d = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
      zoom(Math.exp(-Math.max(-200, Math.min(200, d)) * (e.ctrlKey ? 0.01 : 0.002)), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    const b = (id, f) => { const z = document.querySelector(id); if (z) z.onclick = f; };
    b('#map-in', () => zoom(1.5)); b('#map-out', () => zoom(1 / 1.5)); b('#map-fit', () => { if (cv && m && fit()) setView(null); });
  }
  const X = (x) => (x - V.x0) * V.s, Y = (y) => (y - V.y0) * V.s;

  // ---------- live ----------
  function cool(now) {                                // the afterglow: everything fades, about GLOW_S to a third
    const f = Math.exp(-Math.max(0, now - bufAt) / 1000 / GLOW_S);
    let top = 0;
    if (buf) for (let i = 0; i < buf.length; i++) { buf[i] *= f; if (buf[i] > top) top = buf[i]; }
    bufAt = now;
    return top;
  }
  function heat(x, y, cs, w, h, val) {                // a grid of 0..1 into the afterglow, smoothly
    const i0 = Math.max(0, Math.floor((x - V.g0x) / V.cell)), i1 = Math.min(V.gw, Math.ceil((x + w * cs - V.g0x) / V.cell));
    const j0 = Math.max(0, Math.floor((y - V.g0y) / V.cell)), j1 = Math.min(V.gh, Math.ceil((y + h * cs - V.g0y) / V.cell));
    const g = (a, b) => (a < 0 || b < 0 || a >= w || b >= h ? 0 : val(a, b));
    for (let j = j0; j < j1; j++) {
      const fy = (V.g0y + (j + 0.5) * V.cell - y) / cs - 0.5, b = Math.floor(fy), q = fy - b;
      for (let i = i0; i < i1; i++) {
        const fx = (V.g0x + (i + 0.5) * V.cell - x) / cs - 0.5, a = Math.floor(fx), p = fx - a;
        const v = (g(a, b) * (1 - p) + g(a + 1, b) * p) * (1 - q) + (g(a, b + 1) * (1 - p) + g(a + 1, b + 1) * p) * q;
        const k = j * V.gw + i;
        if (v > buf[k]) buf[k] = v;
      }
    }
  }
  function feed(got) {                                // several a second, from the stream
    const now = Date.now(), idle = !people.length && !(got && got.length);
    people = got || []; peopleAt = now;
    if (!cv || !m || cv.closest('[hidden]') || !fit()) return;
    cool(now);
    for (const p of people) {
      if (p.age > 1.5 || p.line) continue;            // only kept on a little longer: it fades. A line: lit as a whole (draw)
      const home = !p.around && !p.area && p.place && spots().get(p.place);
      if (home) {                                     // around a board: all of its area evenly, for where in it isn't known
        const others = [...spots()].filter(([k]) => isBoard(k) && k !== p.place).map(([, q]) => q), n = Math.ceil(2 * AREA_M / 0.5) + 2, o = n * 0.25;
        heat(home.x - o, home.y - o, 0.5, n, n, (a, b) => {
          const x = home.x - o + (a + 0.5) * 0.5, y = home.y - o + (b + 0.5) * 0.5, d = Math.hypot(x - home.x, y - home.y);
          const side = Math.min(1, ...others.map((q) => Math.max(0, (Math.hypot(x - q.x, y - q.y) - d) / 1.5 + 0.5)));   // up to halfway to the next board
          return 0.55 * side * Math.min(1, Math.max(0, (AREA_M - d) / 1.2));
        });
      } else if (p.area) {                                   // somewhere in the zone: all of it, evenly and faintly
        const [zx, zy, zw, zh] = p.area, w = Math.ceil(zw / 0.5), h = Math.ceil(zh / 0.5);
        heat(zx, zy, 0.5, w, h, () => 0.3);
      } else if (p.around) {                          // one board alone saw it: an even, faint area, brightest nowhere
        const n = 2 * Math.ceil(p.r / 0.5) + 3, o = n * 0.25;
        heat(p.x - o, p.y - o, 0.5, n, n, (a, b) => 0.3 * Math.min(1, Math.max(0, (p.r - Math.hypot((a + 0.5) * 0.5 - o, (b + 0.5) * 0.5 - o)) / 1.5)));
      } else { const n = 2 * Math.ceil(wide(p) * 2 / 0.5) + 1, s = wide(p) / 1.515, o = n * 0.25; heat(p.x - o, p.y - o, 0.5, n, n, (a, b) => 0.4 * Math.exp(-(((a + 0.5) * 0.5 - o) ** 2 + ((b + 0.5) * 0.5 - o) ** 2) / (2 * s * s))); }
    }
    if (!idle) kick();                                // nobody there: the once-a-second drawing is enough
  }

  // ---------- drawing ----------
  let glow = 0;                                       // one timer: every drawing started its own before, and they added up
  function kick() { if (!raf && cv && m) raf = requestAnimationFrame(draw); }
  function ringStep() {                               // 3 to 5 rings on the shorter side
    const want = Math.max(V.W, V.H) / V.s / unit() / 7;
    return [1, 2, 5, 10, 20, 25, 50, 100, 200, 500].find((s) => s >= want) || 1000;
  }
  let boxes = [];                                     // what is written already: board names and areas keep off each other
  function place_(t, x, y, o, tries) {                // the first of the tries that is free, else the first
    ctx.font = `${o.w || 600} ${o.size || 12}px ui-sans-serif, system-ui, sans-serif`;
    const w = Math.max(...[].concat(t).map((s) => ctx.measureText(s).width || 7 * s.length)), h = 14 * [].concat(t).length;
    const at = ([dx, dy, al]) => { const l = x + dx - (al === 'right' ? w : al === 'center' ? w / 2 : 0); return [l, y + dy - 8, l + w, y + dy - 8 + h]; };
    const free = (b) => b[0] > 2 && b[2] < V.W - 2 && b[1] > 2 && b[3] < V.H - 2 && !boxes.some((q) => b[0] < q[2] + 3 && b[2] > q[0] - 3 && b[1] < q[3] && b[3] > q[1]);
    const k = tries.find((q) => free(at(q))) || (o.must === false ? null : tries[0]);
    if (k) boxes.push(at(k)); return k;                 // (must: false = rather not written than over something)
  }
  function label(t, x, y, o = {}) {
    ctx.font = `${o.w || 600} ${o.size || 12}px ui-sans-serif, system-ui, sans-serif`; ctx.textAlign = o.align || 'left'; ctx.textBaseline = 'middle';
    ctx.lineWidth = 3.5; ctx.lineJoin = 'round'; ctx.strokeStyle = 'rgba(7,10,15,.85)'; ctx.strokeText(t, x, y); ctx.fillStyle = o.color || '#e9eef4'; ctx.fillText(t, x, y);
  }
  function draw() {
    raf = 0;
    if (cv.closest('[hidden]') || !fit()) return;
    const now = Date.now(), at_ = spots(), live = mode === 'live', dead = window.Ack.stale, about = live ? guesses() : new Map();
    gliding = false; boxes = [...at_].filter(([k]) => isBoard(k)).map(([, p]) => [X(p.x) - 9, Y(p.y) - 9, X(p.x) + 9, Y(p.y) + 9]);
    boxes.push([0, V.H - 34, V.W * 0.3 + 24, V.H], [V.W - 56, V.H - 184, V.W, V.H - 24]);      // the scale bar, the zoom buttons
    ctx.setTransform(V.dpr, 0, 0, V.dpr, 0, 0);
    ctx.fillStyle = '#070a0f'; ctx.fillRect(0, 0, V.W, V.H);
    // the brightness slider sets the strongest picture; the others keep their share of it
    const most = Math.max(0.01, ...(m.plans || []).filter((p) => !p.hidden).map((p) => (p.opacity === undefined ? 1 : p.opacity)));
    for (const p of m.plans || []) {
      const b = pics.get(p.id);
      if (!b || p.hidden) continue;
      ctx.save(); ctx.globalAlpha = dim * (p.opacity === undefined ? 1 : p.opacity) / most; ctx.translate(X(p.x), Y(p.y)); ctx.rotate(p.rot || 0);
      ctx.drawImage(b, 0, 0, p.w * V.s, p.w * V.s * b.height / b.width); ctx.restore();
    }
    const step = ringStep(), far = Math.hypot(Math.max(Math.abs(X(0)), Math.abs(V.W - X(0))), Math.max(Math.abs(Y(0)), Math.abs(V.H - Y(0)))) / V.s;
    ctx.strokeStyle = 'rgba(120,170,200,.17)'; ctx.lineWidth = 1;
    for (let k = 1; k * step * unit() < far; k++) { ctx.beginPath(); ctx.arc(X(0), Y(0), k * step * unit() * V.s, 0, 2 * Math.PI); ctx.stroke(); }
    ctx.beginPath(); ctx.moveTo(X(0), 0); ctx.lineTo(X(0), V.H); ctx.moveTo(0, Y(0)); ctx.lineTo(V.W, Y(0)); ctx.stroke();
    for (const z of m.zones || []) {
      if (!Number.isFinite(z.w)) continue;
      ctx.strokeStyle = z.watch ? 'rgba(79,214,207,.6)' : 'rgba(160,180,200,.4)'; ctx.strokeRect(X(z.x), Y(z.y), z.w * V.s, z.h * V.s);
    }
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    let top = 0;
    if (live) {
      top = cool(now);
      if (top > 0.03) { paint(off, V.gw, V.gh, buf, 1); ctx.drawImage(off, X(V.g0x), Y(V.g0y), V.gw * V.cell * V.s, V.gh * V.cell * V.s); }
      const both = new Map();                         // a pair hears each other both ways: drawn once, as its livelier side
      for (const w of wires) {
        const a = at_.get(w.a) || about.get(w.a), b = at_.get(w.b) || about.get(w.b), k = [w.a, w.b].sort().join('|'), old = both.get(k);
        if (!a || !b || w.state === 'off') continue;
        const mv = w.state === 'moving' && !dead;
        if (!old || (mv && !old.mv) || (mv === old.mv && w.level > old.level)) both.set(k, { a, b, mv, level: w.level || 0, rough: about.has(w.a) || about.has(w.b) });
      }
      for (const { a, b, mv, level, rough } of [...both.values()].sort((p, q) => p.mv - q.mv)) {
        const on = Math.min(1, 0.4 + 0.2 * level);
        band(a, b);
        ctx.fillStyle = mv ? `rgba(255,120,105,${0.3 * on})` : 'rgba(130,175,210,.07)'; ctx.fill();
        ctx.setLineDash(rough ? [4, 5] : []); ctx.strokeStyle = mv ? `rgba(255,140,125,${0.9 * on})` : 'rgba(140,180,210,.28)'; ctx.lineWidth = mv ? 1.5 : 1; ctx.stroke(); ctx.setLineDash([]);
      }
    } else if (hot && hot.grid) ctx.drawImage(hotCv, X(hot.grid.x0), Y(hot.grid.y0), hot.grid.w * hot.grid.cs * V.s, hot.grid.h * hot.grid.cs * V.s);
    const [dx, dy, room] = [[0, -1, Y(0)], [0, 1, V.H - Y(0)], [1, 0, V.W - X(0)], [-1, 0, X(0)]].sort((a, b) => b[2] - a[2])[0];   // ring distances, where there's most room
    for (const [k, p] of at_) if (!isBoard(k)) { ctx.save(); ctx.translate(X(p.x), Y(p.y)); ctx.rotate(Math.PI / 4); ctx.fillStyle = '#94a1b2'; ctx.fillRect(-4, -4, 8, 8); ctx.restore(); }
    const later = [];
    for (const g of about.values()) {                 // not placed by you: hollow, and how far off it may be
      const x = X(g.x), y = Y(g.y);
      ctx.strokeStyle = 'rgba(160,178,196,.35)'; ctx.lineWidth = 1;
      if (g.r && g.r <= LOST_M) { ctx.setLineDash([2, 5]); ctx.beginPath(); ctx.arc(x, y, g.r * V.s, 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]); }
      ctx.save(); ctx.translate(x, y); ctx.rotate(Math.PI / 4); ctx.fillStyle = '#070a0f'; ctx.strokeStyle = '#94a1b2'; ctx.lineWidth = 1.5; ctx.fillRect(-4, -4, 8, 8); ctx.strokeRect(-4, -4, 8, 8); ctx.restore();
      if (!g.name) continue;
      later.push(() => {                              // after the boards' names, which come first
      const t = g.grade === 'sure' ? g.name : g.grade === 'no' ? `${g.name}, not sure` : `${g.name}, roughly`, sides = x > V.W / 2 ? ['right', 'left'] : ['left', 'right'];
      const [lx, ly, al] = place_(t, x, y, { size: 11, w: 500, must: false }, [0, -15, 15, -28, 28].flatMap((dy) => sides.map((a) => [a === 'right' ? -11 : 11, dy, a]))) || [];
      if (!al) return;
      label(t, x + lx, y + ly, { size: 11, w: 500, color: g.grade === 'sure' ? '#e9eef4' : '#b3bfcc', align: al });
      });
    }
    const placed = live && !dead && now - peopleAt < 5000 ? people.filter((p) => p.r <= LOST_M && !p.line) : [];
    const where_ = (k) => at_.get(k) || about.get(k);
    const onLine = live && !dead && now - peopleAt < 5000 ? people.filter((p) => p.line && p.line.every(where_)) : [];   // (an end that isn't on the map: the ring around the board says it)
    for (const [k, p] of at_) {
      if (!isBoard(k)) continue;
      const s = dead ? null : st[k], c = COL[s && s.state] || '#7d8794', x = X(p.x), y = Y(p.y);
      const busy = (d) => [...at_].some(([q, o]) => q !== k && isBoard(q) && Math.abs(Y(o.y) - y) < 30 && (X(o.x) - x) * d > 0 && Math.abs(X(o.x) - x) < 200);
      const f = k === 'hub' ? m.hub_facing : p.facing;                                 // which way it looks: set by the Pi, towards the router
      if (Number.isFinite(f)) { ctx.save(); ctx.translate(x, y); ctx.rotate(f); ctx.fillStyle = '#4fd6cf'; ctx.beginPath(); ctx.moveTo(18, 0); ctx.lineTo(10, -4.5); ctx.lineTo(10, 4.5); ctx.closePath(); ctx.fill(); ctx.restore(); }
      const left = busy(-1) !== busy(1) && (busy(1) ? x : V.W - x) > 110 ? busy(1) : x > V.W / 2;      // its name on the side without another board
      if (live && s && s.state === 'moving' && !placed.length && !onLine.length) {          // seen, but where exactly isn't known
        ctx.strokeStyle = c; ctx.lineWidth = 1.5; ctx.setLineDash([5, 5]); ctx.beginPath(); ctx.arc(x, y, Math.max(26, 2.5 * V.s), 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]);
      }
      ctx.fillStyle = '#070a0f'; ctx.strokeStyle = c; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, 7, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
      ctx.fillStyle = c; ctx.beginPath(); ctx.arc(x, y, 3, 0, 2 * Math.PI); ctx.fill();
      const nm = (st[k] && st[k].name) || (k === 'hub' ? 'Hub' : p.name || ''), says = live && !devices && s && SAYS[s.state] ? (s.state === 'moving' || !s.since || V.W < 500 ? SAYS[s.state] : `${SAYS[s.state]} ${window.Ack.dur(now / 1000 - s.since)}`) : '';
      const sides = left ? ['right', 'left'] : ['left', 'right'], tries = [0, -18, 18, -32, 32].flatMap((dy) => sides.map((al) => [al === 'right' ? -13 : 13, dy, al]));
      const [lx, ly, al] = place_(says ? [nm, says] : nm, x, y, {}, tries);
      label(nm, x + lx, y + ly, { align: al });
      if (says) label(says, x + lx, y + ly + 14, { size: 11, w: 500, color: c, align: al });
    }
    for (const write of later) write();
    for (const z of m.zones || []) {                  // the houses' names: in whichever corner is free
      if (!Number.isFinite(z.w) || !z.name) continue;
      const o = { size: 11, must: false }, x0 = X(z.x), y0 = Y(z.y), x1 = X(z.x + z.w), y1 = Y(z.y + z.h);
      const q = place_(z.name, 0, 0, o, [[x0 + 6, y0 + 11, 'left'], [x1 - 6, y0 + 11, 'right'], [x1 - 6, y1 - 11, 'right'], [x0 + 6, y1 - 11, 'left'], [x0, y0 - 9, 'left'], [x1, y0 - 9, 'right']]);
      if (q) label(z.name, q[0], q[1], { size: 11, color: '#94a1b2', align: q[2] });
    }
    for (let k = 1; k * step * unit() * V.s < room - 16; k++) {
      const d = k * step * unit() * V.s, t = len(k * step * unit()), x = X(0) + dx * d + (dx ? 0 : 5), y = Y(0) + dy * d + (dx ? 9 : 0), al = dx ? 'center' : 'left';
      if (place_(t, x, y, { size: 11, w: 500, must: false }, [[0, 0, al]])) label(t, x, y, { size: 11, w: 500, color: '#94a1b2', align: al });
    }
    if (live) {
      // (someone who stopped: the board's own "probably still here" says it; a dot would claim a spot nobody measured)
      const lit = new Set();
      for (const p of onLine) {                          // one link alone: all of it, for where along it isn't known
        const a = at_.get(p.line[0]) || about.get(p.line[0]), b = at_.get(p.line[1]) || about.get(p.line[1]), k = [...p.line].sort().join('|');
        if (!a || !b || lit.has(k)) continue;
        lit.add(k); band(a, b);
        ctx.globalAlpha = p.age > 1.5 ? 0.5 : 1; ctx.fillStyle = 'rgba(255,150,70,.35)'; ctx.fill(); ctx.strokeStyle = '#ffb070'; ctx.lineWidth = 2; ctx.stroke();
        label('Movement somewhere along here', X((a.x + b.x) / 2), Y((a.y + b.y) / 2) + 16 * (lit.size - 1), { align: 'center', size: 12 }); ctx.globalAlpha = 1;
      }
      const said = new Set();
      for (const p of placed) {
        const g = glide(p, now), x = X(g.x), y = Y(g.y);
        ctx.globalAlpha = p.age > 1.5 ? 0.5 : 1; ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5;
        if (p.area) {
          const [zx, zy, zw, zh] = p.area;
          ctx.setLineDash([4, 4]); ctx.strokeRect(X(zx), Y(zy), zw * V.s, zh * V.s); ctx.setLineDash([]);
          label('In here or on the way', x, y, { align: 'center' }); ctx.globalAlpha = 1;
          continue;
        }
        const home = !p.around && p.place && at_.get(p.place), by = p.around && (p.zone ? (p.to || [])[0] : (st[p.around] && st[p.around].name) || 'Hub');   // (in the watched house it is around a router, not a board)
        if (home) {                                      // its area glows; no ring and no dot in it
          if (!said.has(p.place) && !devices) {
            said.add(p.place);
            const t = `Movement around ${endName(p.place)}`, hx = X(home.x), hy = Y(home.y), q = place_(t, hx, hy, { size: 13, must: false }, [-34, 42, -52, 60, -70, 78, -90, -110].flatMap((dy) => [[0, dy, 'center'], [60, dy, 'center']]));
            if (q) label(t, hx + q[0], hy + q[1], { align: 'center', size: 13, color: '#ffd0a0' });
          }
          ctx.globalAlpha = 1;
          continue;
        }
        const rr = Math.max(14, (p.around ? off_(p) : wide(p)) * V.s);
        ctx.setLineDash([4, 4]); ctx.beginPath(); ctx.arc(x, y, rr, 0, 2 * Math.PI); ctx.stroke(); ctx.setLineDash([]);
        const t = by ? `Around ${by}, within ${len(off_(p))}` : 'Movement, area unclear', q = place_(t, x, y, {}, [-rr - 9, rr + 9, 0].map((dy) => [0, dy, 'center']));
        label(t, x, y + q[1], { align: 'center' });
        ctx.globalAlpha = 1;
      }
      for (const p of truth || []) { ctx.strokeStyle = '#4fd6cf'; ctx.lineWidth = 2; ctx.strokeRect(X(p.x) - 5, Y(p.y) - 5, 10, 10); label('real (simulated)', X(p.x) + 10, Y(p.y) + 12, { size: 11, color: '#4fd6cf' }); }
      if (dead) label('No live data', V.W / 2, 16, { align: 'center', color: '#ffb547' });
      if (top > 0.03 && !glow) glow = setTimeout(() => { glow = 0; kick(); }, 120);           // only while something glows
    } else {
      for (const p of (hot && hot.by) || []) {        // by a router or device: around it, no closer
        ctx.beginPath(); ctx.arc(X(p.x), Y(p.y), p.r * V.s, 0, 2 * Math.PI); ctx.fillStyle = 'rgba(250,130,40,.12)'; ctx.fill();
        ctx.strokeStyle = 'rgba(250,170,90,.7)'; ctx.lineWidth = 1; ctx.setLineDash([2, 5]); ctx.stroke(); ctx.setLineDash([]);
        label(`By ${p.name}`, X(p.x), Y(p.y), { align: 'center', size: 11 });
      }
      for (const [i, s] of ((hot && hot.spots) || []).entries()) label(String(i + 1), X(s.x), Y(s.y), { align: 'center', size: 15, w: 700 });
    }
    for (const id of shown.keys()) if (!people.some((p) => p.id === id)) shown.delete(id);
    if (gliding) kick();
    legend();
  }
  function legend() {                                 // the scale bar, north and whose photo it is
    const n = [1, 2, 5, 10, 20, 25, 50, 100, 200, 500].filter((s) => s * unit() * V.s <= V.W * 0.3).pop();
    if (n) {
      const w = n * unit() * V.s, y = V.H - 12;
      for (const [c, lw] of [['rgba(7,10,15,.85)', 5], ['#e9eef4', 2]]) { ctx.strokeStyle = c; ctx.lineWidth = lw; ctx.beginPath(); ctx.moveTo(12, y - 5); ctx.lineTo(12, y); ctx.lineTo(12 + w, y); ctx.lineTo(12 + w, y - 5); ctx.stroke(); }
      label(`${n} ${unit() === 1 ? 'm' : 'ft'}`, 12 + w / 2, y - 12, { size: 11, align: 'center' });
    }
    const seen = (m.plans || []).filter((p) => !p.hidden && pics.has(p.id)), up = seen.find((p) => p.north);
    if (up) {
      ctx.save(); ctx.translate(V.W - 24, 28); ctx.rotate(up.rot || 0); ctx.fillStyle = '#e9eef4'; ctx.strokeStyle = 'rgba(7,10,15,.85)'; ctx.lineWidth = 3;
      ctx.beginPath(); ctx.moveTo(0, -16); ctx.lineTo(7, 6); ctx.lineTo(0, 1); ctx.lineTo(-7, 6); ctx.closePath(); ctx.stroke(); ctx.fill(); ctx.restore();
      const a = up.rot || 0; label('N', V.W - 24 - 17 * Math.sin(a), 28 + 17 * Math.cos(a), { size: 11, align: 'center' });
    }
    const cr = [...new Set(seen.map((p) => p.credit).filter(Boolean))].join(' · ');
    if (cr) label(cr, V.W - 8, V.H - 10, { size: 10, w: 400, align: 'right', color: '#c3ccd6' });
  }

  // ---------- in words ----------
  const $ = (s) => document.querySelector(s);
  const endName = (k) => (st[k] && st[k].name) || (ends[k] && ends[k].name) || ((m.nodes || []).find((n) => n.key === k) || {}).name || (k === 'hub' ? 'the hub' : 'a device');
  function rows() {
    if (mode !== 'live') {
      if (!hot) return [['Loading…', '']];
      if (hot.failed) return [['Could not load the heat map', 'It tries again in a minute.']];
      const by = (hot.by || []).map((p) => [`By ${p.name}, in ${p.zone}`, `About ${window.Ack.dur(p.secs)}, somewhere within ${len(p.r)} of it. Not an exact spot.`]);
      if (!hot.spots.length && !by.length) return [['No one spot stands out yet', 'It builds up as people move around.']];
      return hot.spots.map((s, i) => [`${i + 1}. ${s.name}`, `${window.Ack.dur(s.secs)}, ${Math.round(100 * s.share)} % of the time, give or take ${len(s.pm)}`]).concat(by);
    }
    if (window.Ack.stale) return [['No live data', 'The map shows movement again when the connection is back.']];
    const at_ = [...spots()].filter(([k]) => isBoard(k));
    if (people.length && Date.now() - peopleAt < 5000) {
      return people.filter((p, i) => !p.place || p.around || people.findIndex((q) => q.place === p.place && !q.around) === i).map((p) => {
        if (p.zone) {
          const by = window.Ack.list(p.seen_by.map((k) => (st[k] && st[k].name) || 'the hub')), to = window.Ack.list(p.to);
          return p.area ? [`Movement in ${p.zone}, or on the way to it`, `Only the line from ${by} to ${to} sees it.`]
            : [`Movement in ${p.zone}, by ${to}`, `Seen by ${by}, within about ${len(p.r)}.`];
        }
        if (p.line) return [`Movement somewhere between ${endName(p.line[0])} and ${endName(p.line[1])}`, 'Only that link clearly reacts, so where along it isn\'t known.'];
        if (p.around) return [`Around ${(st[p.around] && st[p.around].name) || 'the hub'}, within about ${len(p.r)}`, 'Only this sensor sees it. Two are needed to tell where.'];
        if (p.r > LOST_M) return ['Someone is moving', 'Where exactly isn\'t known: the links don\'t agree on a place.'];
        if (p.place) return [`Movement around ${endName(p.place)}`, `Somewhere within about ${len(AREA_M)} of it. Where exactly isn't measured${p.age > 1.5 ? '. Just lost' : ''}.`];
        return ['Someone is moving, area unclear', 'Not clearly by one of your sensors.'];
      });
    }
    const mv = Object.values(st).filter((s) => s.state === 'moving');
    return mv.length ? [[`${window.Ack.list(mv.map((s) => s.name))} ${mv.length > 1 ? 'see' : 'sees'} movement`, 'Where exactly isn\'t known: too few links see it.']] : [['Nobody moving', 'Heat appears where someone moves.']];
  }
  function list() {
    const r = rows(), box = $('#radar-list');
    if (!box || !window.Ack.changed('radar', r)) return;
    box.replaceChildren(...r.map(([a, b]) => window.Ack.el('li', {}, window.Ack.el('b', { textContent: a }), window.Ack.el('span', { textContent: b }))));
    cv.setAttribute('aria-label', `Radar. ${r.map((x) => x.join(', ')).join('. ')}`);
  }
  async function save(change, edits) {                // part of the layout, merged on the Pi with what other pages changed
    try {
      const r = await fetch('api/map', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Ackwave': '1' }, body: JSON.stringify({ ...m, ...change, edits }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.msg);
      m = j.map; had = ''; V = null; load(true); kick(); window.Ack.toast('Saved'); window.Ack.render();
      return true;
    } catch (e) { window.Ack.toast(`Not saved. ${e.message || 'Can\'t reach ackwave.'}`, true); return false; }
  }
  function setMode(v) {
    mode = v; hot = null; hotAt = 0;
    try { localStorage.setItem('ackwave.heat', v); } catch (e) { /* private mode */ }
    words(); loadHot(); kick(); list();
  }
  function words() { $('#key-lo').textContent = mode === 'live' ? 'Fading' : 'Least time'; $('#key-hi').textContent = mode === 'live' ? 'Now' : 'Most time'; }

  // called with each slow message; false when there is no map to show (no second board placed)
  function render(canvas, slow) {
    if (!cv) { words(); hands(canvas); } cv = canvas; ctx = ctx || cv.getContext('2d');
    load(); loadHot();
    st = Object.fromEntries(((slow.sensors && slow.sensors.now) || []).map((s) => [s.key, s]));
    still = (slow.tracked && slow.tracked.still) || []; wires = (slow.wires && slow.wires.wires) || []; ends = (slow.wires && slow.wires.ends) || {}; located = slow.located || {}; truth = slow.demo_people;
    if (!m || [...spots().keys()].filter(isBoard).length < 2) return false;
    kick(); list();
    return true;
  }
  window.addEventListener('resize', kick);                    // (fit sees a new size itself: a phone's address bar sliding away must not wipe the heat)
  const reload = () => load(true);       // the layout was changed on the Pi (undo, automatic)
  window.SimpleMap = { render, load, reload, feed, setMode, get mode() { return mode; }, save, spots, pics, isBoard, len,
    get devices() { return devices; }, set devices(v) { devices = !!v; V = null; U = null; const b = document.querySelector('#map-dev-off'); if (b) { b.hidden = !devices; b.previousElementSibling.hidden = devices; } kick(); },
    get layout() { return m; }, get unit() { return m && m.unit === 'm' ? 'm' : 'ft'; },
    get dim() { return dim; }, set dim(v) { dim = v; try { localStorage.setItem('ackwave.dim', v); } catch (e) { /* private mode */ } kick(); }, redraw() { V = null; kick(); } };
})();
