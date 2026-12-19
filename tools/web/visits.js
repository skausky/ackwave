/* Visits: History as stories a person reads on a phone (tools/visits.py, api/visits).
   "10:03 - 10:47 AM · moving around Bed and Desk · 44 min", with a little map of the
   path, and its pieces folded under it. Filters: last hour / last night / today /
   24 h / 7 days, one board, and the small blips (hidden unless asked).
   Uses app.js's helpers (el, clock). Text only, never markup: names come from the network. */
(function () {
  'use strict';
  const SVG = 'http://www.w3.org/2000/svg';
  const sv = (tag, attrs = {}, ...kids) => {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, v);
    for (const k of kids) if (k) e.append(k);
    return e;
  };
  const $v = (q) => document.querySelector(q);
  const H = { headers: { 'X-Ackwave': '1' } };
  const WDN = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const zpart = (t) => (typeof zp === 'function' ? zp(t) : (() => { const d = new Date(t * 1000); return { y: d.getFullYear(), mo: d.getMonth() + 1, d: d.getDate(), h: d.getHours(), mi: d.getMinutes(), wd: d.getDay() }; })());
  const tm = (t) => (typeof clock === 'function' ? clock(t, false) : new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
  const dur = (s) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
  const ago = (s) => (s < 60 ? 'just now' : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`);
  // the span in 12-hour (or 24-hour) words: '10:03 - 10:47 AM' drops the first AM when both share it
  function when(v) {
    const a = tm(v.t0);
    if (v.t1 - v.t0 < 60) return a;
    const b = tm(v.t1), am = / (AM|PM)$/;
    const ma = a.match(am), mb = b.match(am);
    return `${ma && mb && ma[1] === mb[1] ? a.replace(am, '') : a} – ${b}`;
  }
  // the day's start (local midnight) and the last night: 8 PM to 8 AM, the one most recently begun
  function midnight(t) { const z = zpart(t); return t - z.h * 3600 - z.mi * 60 - (z.s || 0); }
  function lastNight(now) {
    let m = midnight(now);
    if (now - m < 20 * 3600) m -= 86400;            // before 8 PM: the night that started yesterday
    return [m + 20 * 3600, m + 32 * 3600];
  }
  const RANGES = [
    ['hour', 'Last hour', (n) => [n - 3600, n]],
    ['night', 'Last night', (n) => lastNight(n)],
    ['today', 'Today', (n) => [midnight(n), n]],
    ['day', '24 h', (n) => [n - 86400, n]],
    ['week', '7 days', (n) => [n - 7 * 86400, n]],
  ];
  const ST = { range: 'day', board: '', blips: false };
  let map = null, mapAt = 0;
  const cache = new Map();                          // 'hours|all' -> { at, data }
  const busy = new Set();

  async function getMap() {
    if (map && Date.now() - mapAt < 300000) return map;
    try { const r = await fetch('api/map', H); if (r.ok) { map = await r.json(); mapAt = Date.now(); } } catch (e) { /* keep */ }
    return map;
  }
  async function get(hours, all) {
    const k = `${hours}|${all ? 1 : 0}`;
    const c = cache.get(k);
    if (c && Date.now() - c.at < 20000) return c.data;
    if (!busy.has(k)) {
      busy.add(k);
      try {
        const r = await fetch(`api/visits?hours=${hours}&all=${all ? 1 : 0}`, H);
        if (r.ok) cache.set(k, { at: Date.now(), data: await r.json() });
      } catch (e) { /* offline: keep the last */ }
      busy.delete(k);
    }
    return (cache.get(k) || c || {}).data || null;
  }

  // the map drawn around a path: zones, boards (squares), routers (triangles), the path (start
  // ring, end dot). Small: a thumbnail, routers off it pinned to its edge. Big: the whole
  // neighbourhood with names, for the pop-up.
  const isBoard = (n) => String(n.key || '').startsWith('sat:') && Number.isFinite(n.x) && Number.isFinite(n.y);
  const isRouter = (n) => String(n.key || '').startsWith('r:') && Number.isFinite(n.x) && Number.isFinite(n.y);
  // 2026-12-09: framed on the whole house (every board, the hub at 0,0, and the path), so
  // every snapshot has the same scale and shows where in the house it was; routers off the
  // frame are an edge marker with their name and distance (big) or left out (small); labels
  // never sit on each other; a scale bar in the map's unit.
  function draw(v, big) {
    const W = big ? 720 : 112, Hh = big ? 480 : 80, u = big ? 3 : 1;
    const svg = sv('svg', { class: big ? 'vs-big' : 'vs-thumb', viewBox: `0 0 ${W} ${Hh}`, 'aria-hidden': big ? null : 'true', role: big ? 'img' : null });
    const nodes = [{ key: 'hub', name: 'Hub', x: 0, y: 0 }, ...((map && map.nodes) || []).filter(isBoard)];
    const routers = ((map && map.nodes) || []).filter(isRouter);
    const mine = nodes.filter((n) => (v.boards || []).includes(n.name || n.key));
    const pts = (v.path || []).filter((p) => Number.isFinite(p[0]) && Number.isFinite(p[1]));
    const ext = [...pts, ...nodes.map((n) => [n.x, n.y])];
    let x0 = Math.min(...ext.map((p) => p[0])), x1 = Math.max(...ext.map((p) => p[0]));
    let y0 = Math.min(...ext.map((p) => p[1])), y1 = Math.max(...ext.map((p) => p[1]));
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, pad = big ? 2.2 : 1.2;
    const half = Math.max(3, (x1 - x0) / 2 + pad, ((y1 - y0) / 2 + pad) * (W / Hh));
    x0 = cx - half; x1 = cx + half;
    const halfY = half * Hh / W; y0 = cy - halfY; y1 = cy + halfY;
    const k = W / (x1 - x0);                               // px per metre, same on both axes
    const sx = (x) => (x - x0) * k, sy = (y) => (y - y0) * k;
    const placed = [];                                     // label boxes so far (big)
    const label = (X, Y, t, cls) => {
      const w = t.length * 7 + 6, h = 15;
      let anchor = X > W * 0.8 ? 'end' : X < W * 0.2 ? 'start' : 'middle';
      const left = (xx) => (anchor === 'end' ? xx - w : anchor === 'middle' ? xx - w / 2 : xx);
      let yy = Y;
      for (let n = 0; n < 6 && placed.some((b) => left(X) < b[0] + b[2] && b[0] < left(X) + w && yy - h < b[1] && b[1] - b[3] < yy); n++) yy += h;
      placed.push([left(X), yy, w, h]);
      svg.append(sv('text', { x: X, y: yy, class: cls, 'text-anchor': anchor }, document.createTextNode(t)));
    };
    for (const z of (map && map.zones) || []) {
      if (z.watch || !z.w || !z.h) continue;
      svg.append(sv('rect', { x: sx(z.x), y: sy(z.y), width: z.w * k, height: z.h * k, class: 'vs-zone', rx: 2 * u }));
      if (big && z.name) label(sx(z.x + z.w / 2), sy(z.y + z.h / 2) + 4, z.name, 'vs-lbl zone');
    }
    const unit = (map && map.unit) === 'ft' ? 'ft' : 'm';
    const dist = (m) => (unit === 'ft' ? `${Math.round(m * 3.281)} ft` : `${m < 10 ? m.toFixed(1) : Math.round(m)} m`);
    const edge = [];
    for (const n of routers) {
      const X = sx(n.x), Y = sy(n.y);
      const off = X < 0 || X > W || Y < 0 || Y > Hh;
      if (off && !big) continue;                           // small: only what is in the house's frame
      const r = 3.4 * u;
      if (!off) {
        svg.append(sv('polygon', { points: `${X},${Y - r} ${X + r},${Y + r * 0.8} ${X - r},${Y + r * 0.8}`, class: 'vs-router' },
          sv('title', {}, document.createTextNode(n.name || 'router'))));
        if (big) label(X, Y + r + 14, n.name || 'router', 'vs-lbl router');
        continue;
      }
      // big, off the frame: collected, then one arrow per direction on the edge (below)
      const a = Math.atan2(Y - Hh / 2, X - W / 2);
      const tx = Math.abs(Math.cos(a)) > 1e-6 ? (W / 2 - 14) / Math.abs(Math.cos(a)) : Infinity;
      const ty = Math.abs(Math.sin(a)) > 1e-6 ? (Hh / 2 - 14) / Math.abs(Math.sin(a)) : Infinity;
      const t = Math.min(tx, ty);
      edge.push({ name: n.name || 'router', a, ex: W / 2 + Math.cos(a) * t, ey: Hh / 2 + Math.sin(a) * t, d: Math.hypot(n.x - cx, n.y - cy) });
    }
    // routers off the frame in about the same direction share one arrow (on the real map
    // three routers to the north landed 13-29 px apart): their names and the distance range
    edge.sort((p, q) => p.a - q.a);
    const groups = [];
    for (const r of edge) {
      const g = groups[groups.length - 1];
      if (g && Math.hypot(r.ex - g[g.length - 1].ex, r.ey - g[g.length - 1].ey) < 70) g.push(r); else groups.push([r]);
    }
    for (const g of groups) {
      const ex = g.reduce((t, r) => t + r.ex, 0) / g.length, ey = g.reduce((t, r) => t + r.ey, 0) / g.length;
      const a = Math.atan2(ey - Hh / 2, ex - W / 2), c = Math.cos(a), sn = Math.sin(a), L = 9;
      const names = g.slice().sort((p, q) => p.d - q.d).map((r) => r.name);
      const ds = g.map((r) => r.d), lo = Math.min(...ds), hi = Math.max(...ds);
      svg.append(sv('polygon', { points: `${ex + c * L},${ey + sn * L} ${ex - sn * L * 0.6},${ey + c * L * 0.6} ${ex + sn * L * 0.6},${ey - c * L * 0.6}`, class: 'vs-router off' },
        sv('title', {}, document.createTextNode(`${names.join(', ')}: off the map, ${dist(lo)}${hi - lo > 1 ? `–${dist(hi)}` : ''} away`))));
      const nm = names.length > 2 ? `${names.slice(0, 2).join(', ')} +${names.length - 2}` : names.join(', ');
      label(ex - c * 16, ey - sn * 16 + 4, `${nm} · ${hi - lo > 1 ? `${dist(lo).replace(/ (m|ft)$/, '')}–${dist(hi)}` : dist(lo)}`, 'vs-lbl router');
    }
    for (const n of nodes) {
      const X = sx(n.x), Y = sy(n.y), b = 2.8 * u;
      svg.append(sv('rect', { x: X - b, y: Y - b, width: 2 * b, height: 2 * b, rx: u, class: mine.includes(n) ? 'vs-board on' : 'vs-board' }));
      if (big) label(X, Y - b - 6, n.name || n.key, 'vs-lbl board');
    }
    if (big) {                                             // a scale bar: a round length about a fifth across
      const want = (x1 - x0) / 5 * (unit === 'ft' ? 3.281 : 1);
      const step = [1, 2, 5, 10, 20, 25, 50, 100].find((q) => q >= want * 0.6) || 100;
      const px = step / (unit === 'ft' ? 3.281 : 1) * k;
      svg.append(sv('path', { d: `M14,${Hh - 14} h${px} M14,${Hh - 19} v10 M${14 + px},${Hh - 19} v10`, class: 'vs-scale' }));
      label(14 + px / 2, Hh - 22, `${step} ${unit}`, 'vs-lbl scale');
    }
    if (!pts.length) { for (const n of mine) svg.append(sv('circle', { cx: sx(n.x), cy: sy(n.y), r: 6 * u, class: 'vs-sensor' })); return svg; }
    svg.append(sv('polyline', { points: pts.map((p) => `${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(' '), class: `vs-path ${v.kind || 'walk'}`, 'stroke-width': big ? 4 : null }));
    svg.append(sv('circle', { cx: sx(pts[0][0]), cy: sy(pts[0][1]), r: 2.4 * u, class: 'vs-start' }));
    const e = pts[pts.length - 1];
    svg.append(sv('circle', { cx: sx(e[0]), cy: sy(e[1]), r: 3.4 * u, class: 'vs-end' }));
    return svg;
  }
  // tap a little map: the big one in a pop-up (tap anywhere or Esc to close)
  function zoom(v, title) {
    const old = document.getElementById('vs-pop');
    if (old) old.remove();
    const pop = el('div', { id: 'vs-pop', className: 'vs-pop', role: 'dialog', 'aria-label': title },
      el('div', { className: 'vs-pop-card' },
        el('div', { className: 'vs-pop-head' }, el('b', { textContent: title }), el('button', { type: 'button', className: 'ghost', textContent: '✕', 'aria-label': 'Close' })),
        draw(v, true),
        el('div', { className: 'muted small', textContent: '○ start · ● end · ■ boards (bright: saw it) · ▲ routers (an arrow on the edge: off the map, how far) · shaded: your zones' })));
    const close = () => { pop.remove(); document.removeEventListener('keydown', esc); };
    const esc = (e) => { if (e.key === 'Escape') close(); };
    pop.onclick = close;
    document.addEventListener('keydown', esc);
    document.body.append(pop);
  }
  function thumb(v, title) {
    const t = draw(v, false);
    const b = el('button', { type: 'button', className: 'vs-thumb-btn', title: 'See it big', 'aria-label': 'See the map big' }, t);
    b.onclick = (e) => { e.preventDefault(); e.stopPropagation(); zoom(v, title || v.text); };
    return b;
  }

  function row(v, now, opt = {}) {
    const live = now - v.t1 < 30;
    const span = Math.max(v.t1 - v.t0, 1);
    const sub = [live ? 'going on now' : (opt.ago ? ago(now - v.t1) : null),
      span >= 60 ? dur(span) : `${Math.round(v.active_s || span)} s`,
      span >= 120 && v.active_s && v.active_s < span * 0.6 ? `on and off (${dur(v.active_s)} of it)` : null,
      v.kind === 'sensor' ? 'its own sensor, nobody placed' : null,
      v.kind === 'act' ? `${v.boards[0]} · ${v.acts[0].grade}` : null].filter(Boolean).join(' · ');
    const head = el('summary', { className: 'vs-head' }, thumb(v, `${when(v)} · ${v.text}`),
      el('div', { className: 'vs-txt' },
        el('div', { className: 'vs-when' }, el('b', { textContent: when(v) }), live ? el('span', { className: 'vs-live', textContent: 'now' }) : null),
        el('div', { className: 'vs-what', textContent: v.text }),
        (v.acts || []).length && v.kind !== 'act' ? el('div', { className: 'vs-walks' }, ...v.acts.map((x) => el('span', { className: 'vs-chip act',
          title: `${x.name}: ${x.grade}`, textContent: `${x.text}${x.grade === 'maybe' ? ' (maybe)' : ''}` }))) : null,
        (v.walks || []).length && v.kind !== 'walk' ? el('div', { className: 'vs-walks' }, ...v.walks.slice(-3).map((w) => el('span', { className: 'vs-chip', textContent: `${tm(w.t0)} ${w.text}` })),
          v.walks.length > 3 ? el('span', { className: 'muted small', textContent: `+${v.walks.length - 3} more` }) : null) : null,
        el('div', { className: 'muted small', textContent: sub })));
    const parts = v.parts || [];
    if (parts.length < 2) return el('div', { className: `vs-row ${v.kind}${live ? ' live' : ''}` }, el('div', { className: 'vs-head' }, ...head.childNodes));
    return el('details', { className: `vs-row ${v.kind}${live ? ' live' : ''}` }, head,
      el('ol', { className: 'vs-parts' }, ...parts.slice().reverse().map((p) => el('li', {},
        el('span', { className: 'muted', textContent: when(p) }), ' ', el('span', { textContent: p.text }),
        el('span', { className: 'muted small', textContent: ` · ${dur(Math.max(p.t1 - p.t0, 1))}${p.blip ? ' · blip' : ''}` })))));
  }

  // ---------- walks: detected, recorded and named ----------
  let routes = [], recTimer = null;
  const openRoutes = new Set();                  // named walks unfolded, kept over a redraw
  const M = (x) => `${(+x || 0).toFixed(1)} m`;
  const btn = (text, onclick, cls = 'ghost small', more = {}) => el('button', Object.assign({ type: 'button', className: cls, textContent: text, onclick }, more));
  // a second tap within 4 s does it
  const sure = (text, again, go) => btn(text, (e) => {
    const b = e.currentTarget;
    if (b.dataset.sure) { go(); return; }
    b.dataset.sure = '1'; b.textContent = again;
    setTimeout(() => { b.textContent = text; delete b.dataset.sure; }, 4000);
  });
  async function send(body) {
    const ok = typeof cmd === 'function' ? await cmd(body) : false;
    cache.clear();
    for (const b of document.querySelectorAll('#mo-list,#mo-home-list,#mo-routes,#mo-rec')) b.dataset.sig = '';
    page(); home();
    return ok;
  }
  // a text box with your names to pick from, and Save; extra goes along with the command
  function nameBox(m, extra, done) {
    const dl = el('datalist', { id: `mo-dl-${Math.round(m.t0 * 10)}` }, ...routes.map((r) => el('option', { value: r.name })));
    const inp = el('input', { type: 'text', maxLength: 40, placeholder: 'Name, e.g. Kitchen to door', 'aria-label': 'Name of this walk', autocomplete: 'off' });
    inp.setAttribute('list', dl.id);
    const go = () => { const n = inp.value.trim(); if (n) send(Object.assign({ cmd: 'route_add', name: n, path: m.path }, extra)); else inp.focus(); };
    inp.onkeydown = (e) => { if (e.key === 'Enter') go(); };
    return { inp, els: [inp, dl, btn('Save', go, ''), ...(done ? [btn('Cancel', done, 'ghost')] : [])] };
  }
  function nameForm(m, wrap) {
    const f = nameBox(m, {}, () => wrap.replaceChildren(...acts(m, wrap)));
    wrap.replaceChildren(...f.els);
    f.inp.focus();
  }
  function acts(m, wrap) {
    if (m.route) {
      return [btn('Confirm', () => send({ cmd: 'route_add', id: m.route_id, path: m.path }), 'ghost small', { title: `Add as an example of ${m.route}` }),
        btn('Wrong', () => send({ cmd: 'route_not', id: m.route_id, path: m.path }), 'ghost small', { title: `Not ${m.route}: walks like this one stop matching it` })];
    }
    return [btn('Name this walk', () => nameForm(m, wrap))];
  }
  const took = (m) => `${M(m.m)} in ${dur(Math.max(m.t1 - m.t0, 1))}`;
  function momentRow(m, now, opt = {}) {
    const live = now - m.t1 < 30;
    const wrap = el('div', { className: 'mo-acts' });
    if (opt.teach) wrap.append(...acts(m, wrap));
    const quiet = m.quiet_s && m.quiet_s >= 600 ? `first position fix in ${dur(m.quiet_s)}` : null;
    const sub = [live ? 'just now' : ago(now - m.t1), took(m), m.route && m.fit != null ? `fit ${M(m.fit)}` : null, quiet].filter(Boolean).join(' · ');
    return el('div', { className: `vs-row mo-row walk${m.route ? ' named' : ''}${live ? ' live' : ''}` },
      el('div', { className: 'vs-head' }, thumb(Object.assign({ kind: 'walk' }, m), `${tm(m.t0)} · ${m.route || m.text}`),
        el('div', { className: 'vs-txt' },
          el('div', { className: 'vs-when' }, el('b', { textContent: tm(m.t0) }), live ? el('span', { className: 'vs-live', textContent: 'now' }) : null),
          m.route ? el('div', { className: 'vs-what mo-name', textContent: m.route }) : null,
          el('div', { className: m.route ? 'muted' : 'vs-what mo-text', textContent: `${m.start} → ${m.end}` }),
          el('div', { className: 'muted small', textContent: sub }),
          wrap)));
  }

  // The recorder: start (no name needed), what it sees while you walk, then the walks it held
  function recBox(d, now) {
    const box = $v('#mo-rec');
    if (!box) return;
    const rec = d.recording || null, f = d.found || null;
    clearTimeout(recTimer);
    if (rec || (f && !f.final)) recTimer = setTimeout(recPoll, 2500);
    const sig = JSON.stringify([rec && [Math.round(now), rec.dots], f && [f.t0, f.final, f.walks.map((w) => w.saved || '')], routes.map((r) => r.name)]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const start = (id) => send(Object.assign({ cmd: 'route_rec', act: 'start' }, id ? { id } : {}));
    const close = () => send({ cmd: 'route_rec', act: 'cancel' });
    if (rec) {
      const s = Math.max(0, Math.round(now - rec.t0));
      const fix = rec.dots ? `${rec.dots} position fix${rec.dots !== 1 ? 'es' : ''} · last ${rec.last_s} s ago, ${rec.at}`
        : rec.lines ? `0 position fixes (${rec.lines} readings gave only the line that moved)` : 'no position fix yet';
      box.replaceChildren(el('div', { className: 'mo-recbox on' },
        el('div', { className: 'mo-rechead' }, el('span', { className: 'vs-live', textContent: 'REC' }),
          el('b', { className: 'mo-clock', textContent: `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` }), rec.name ? el('span', { textContent: `example for ${rec.name}` }) : null),
        el('div', { className: 'small', textContent: fix }),
        el('div', { className: 'muted small', textContent: 'Stand 5 s, walk the route, stand. Stops 15 s after arrival.' }),
        el('div', { className: 'mo-acts' }, btn('Stop', () => send({ cmd: 'route_rec', act: 'stop' }), ''), btn('Cancel', close, 'ghost'))));
      return;
    }
    if (!f) {
      box.replaceChildren(el('div', { className: 'mo-acts' }, btn('Record a walk', () => start(), ''),
        el('span', { className: 'muted small', textContent: 'Stand 5 s, walk the route, stand. Name it afterwards.' })));
      return;
    }
    const n = f.walks.length;
    const head = [`Recording ${tm(f.t0)}`, dur(Math.max(f.t1 - f.t0, 1)), `${f.dots} position fixes`, f.auto ? 'stopped on arrival' : null].filter(Boolean).join(' · ');
    box.replaceChildren(el('div', { className: 'mo-recbox' },
      el('div', { className: 'muted small', textContent: head }),
      n ? el('b', { textContent: n > 1 ? `${n} walks found. Name the ones to keep:` : '1 walk found:' })
        : el('div', { className: 'mo-why', textContent: f.final ? f.why : 'Reading the last seconds…' }),
      ...f.walks.map((w, k) => el('div', { className: 'mo-found' }, thumb(Object.assign({ kind: 'walk' }, w), `${w.start} → ${w.end}`),
        el('div', { className: 'vs-txt' },
          el('div', { className: 'mo-text', textContent: `${n > 1 ? `${k + 1}. ` : ''}${w.start} → ${w.end}` }),
          el('div', { className: 'muted small', textContent: [tm(w.t0), took(w), w.route ? `matches “${w.route}”, fit ${M(w.fit)}` : 'matches no named walk'].join(' · ') }),
          w.saved ? el('div', { className: 'mo-saved small', textContent: `Saved as “${w.saved}”` })
            : el('div', { className: 'mo-acts' },
              ...[...new Map([[f.id, f.name], [w.route_id, w.route]].filter((q) => q[0])).entries()].map(([id, name]) => btn(`Add to “${name}”`, () => send({ cmd: 'route_add', id, path: w.path, pick: k }), '')),
              ...nameBox(w, { pick: k }).els)))),
      el('div', { className: 'mo-acts' }, btn('Record again', () => start(f.id), 'ghost'), btn('Close', close, 'ghost'))));
  }
  // while recording: a short range only, every 2.5 s
  async function recPoll() {
    const box = $v('#mo-rec');
    if (!box || !box.offsetParent) return;       // another page is open: page() starts it again
    cache.clear();
    const d = await get(0.25, false);
    if (!d) { recTimer = setTimeout(recPoll, 5000); return; }
    routes = d.routes || routes;
    recBox(d, Date.now() / 1000);
    if (!d.recording && d.found && d.found.final) { cache.clear(); page(); }
  }

  // The named walks: how many examples, how many are used, each with its map and a delete
  function routesBox() {
    const box = $v('#mo-routes');
    if (!box) return;
    const sig = JSON.stringify(routes.map((r) => [r.id, r.name, r.ex.length, r.used, r.warn, r.nots, r.sound, r.sound_on, r.sound_vol]));
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(...(routes.length ? [el('h3', { className: 'mo-h', textContent: `Named walks · ${routes.length}` })] : []), ...routes.map((r) => {
      const bad = r.ex.length - r.used;
      const det = el('details', { className: 'mo-route', open: openRoutes.has(r.id) },
        el('summary', {}, el('b', { className: 'mo-name', textContent: r.name }),
          el('span', { className: `small ${r.used ? 'muted' : 'mo-bad'}`, textContent: `${r.used} of ${r.ex.length} example${r.ex.length !== 1 ? 's' : ''} used${r.sound ? ' · sound on' : ''}` }),
          r.warn.length ? el('span', { className: 'small mo-bad', textContent: 'conflict' }) : null),
        ...r.warn.map((w) => el('p', { className: 'mo-why small', textContent: w })),
        !r.used ? el('p', { className: 'mo-why small', textContent: 'No usable example: this walk cannot be recognised. Record one.' })
          : bad ? el('p', { className: 'muted small', textContent: 'Unused examples do no harm; delete them to tidy up.' }) : null,
        el('div', { className: 'mo-exs' }, ...r.ex.map((x, i) => el('div', { className: `mo-ex${x.ok ? '' : ' off'}` },
          thumb({ kind: 'walk', path: x.path, boards: [] }, `${r.name} · example ${i + 1}`),
          el('div', { className: 'small', textContent: x.ok ? `${i + 1} · used · ${M(x.m)}` : `${i + 1} · messy, not used: ${x.why}` }),
          sure('Delete', 'Tap again', () => send({ cmd: 'route_ex_del', id: r.id, i, n: r.ex.length }))))),
        el('div', { className: 'mo-acts' },
          btn('Record an example', () => { send({ cmd: 'route_rec', act: 'start', id: r.id }); $v('#mo-rec').scrollIntoView({ block: 'center' }); }),
          btn(r.sound ? 'Sound: on' : 'Sound: off', () => soundPanel(r), 'ghost small', { title: r.sound && window.Buzzer ? `Plays ${window.Buzzer.summary(r)}` : 'Play a sound when this walk happens' }),
          sure('Delete walk', 'Tap again to delete', () => send({ cmd: 'route_del', id: r.id })),
          r.nots ? el('span', { className: 'muted small', textContent: `${r.nots} marked wrong` }) : null));
      det.ontoggle = () => { if (det.open) openRoutes.add(r.id); else openRoutes.delete(r.id); };
      return det;
    }));
  }
  // a named walk's sound: which, how loud, on which boards (buzzer.js's picker)
  function soundPanel(r) {
    const box = $v('#mo-sound');
    if (!box || !window.Buzzer) return;
    const o = { sound: r.sound || 'rising', sound_on: r.sound_on || [], sound_vol: r.sound_vol || 0 };
    box.hidden = false;
    box.replaceChildren(el('b', { textContent: `Sound for ${r.name}` }), window.Buzzer.picker(o),
      el('div', { className: 'mo-acts' },
        el('button', { type: 'button', textContent: 'Save', onclick: () => { box.hidden = true; send({ cmd: 'route_sound', id: r.id, sound: o.sound, sound_on: o.sound_on, sound_vol: o.sound_vol }); } }),
        el('button', { type: 'button', className: 'ghost', textContent: 'Cancel', onclick: () => { box.hidden = true; } })),
      el('p', { className: 'muted small', textContent: 'Plays 15 to 20 s after arrival, once it is certain the walk has ended.' }));
  }
  function momentsInto(box, sumEl, ms, now, opt) {
    const sig = JSON.stringify([ms.length, ms[0] && [ms[0].t0, now - ms[0].t1 < 30], ms.map((m) => m.route_id || '').join(), routes.map((r) => r.name), opt.n]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    if (sumEl) sumEl.textContent = ms.length ? `${ms.length} walk${ms.length > 1 ? 's' : ''}${ms.some((m) => m.route) ? ` · ${ms.filter((m) => m.route).length} named` : ''}` : '';
    // named ones first on Home (they're what you taught it to look for), newest first after
    const list = opt.home ? [...ms.filter((m) => m.route), ...ms.filter((m) => !m.route)].slice(0, opt.n) : ms.slice(0, opt.n);
    box.replaceChildren(...(list.length ? list.map((m) => momentRow(m, now, opt))
      : [el('p', { className: 'muted small', textContent: 'No walks in this range.' })]));
  }

  // Why no walks show: the map places people only with links between boards (2026-12-08: they
  // stopped for 13 h and nothing was placed). null when nothing is wrong.
  function placeProblem(d) {
    const h = d && d.health;
    if (!h || !d.tracking) return null;
    if (h.boards >= 2 && h.board_links === 0) {
      if (h.peer_on === false) {
        return 'Links between boards are switched off (Settings → Your boards), so the map can\'t place anyone and no walks are found.';
      }
      if ((h.up_s || 0) < 300) return null;      // just started: the boards are still linking up
      return 'Your boards are not linked to each other right now, so the map can\'t place anyone and no walks are found. '
        + 'They keep being asked again (every 2 min, then every 30 min); a board that stays unlinked may need a restart.';
    }
    if (!h.dots) return 'The map has not placed anyone in this range (it needs two or more boards to see you at once), so there are no walks to show.';
    return null;
  }

  function healthNote(box, d, n) {
    if (!box) return;
    const old = box.parentElement && box.parentElement.querySelector('.mo-health');
    if (old) old.remove();
    const msg = placeProblem(d);
    let text = msg;
    if (!text && !n && d.health) text = `No walks: ${d.health.dots} position fixes in this range, none moving from one place to another.`;
    if (!text) return;
    if (!n) box.replaceChildren();                // the note says why: no second "no walks" line
    box.after(el('p', { className: `mo-health small ${msg ? 'warn' : 'muted'}`, textContent: text }));
  }

  // Home: the latest few stories of the last 12 hours
  async function home() {
    const box = $v('#vs-home-list');
    if (!box) return;
    await getMap();
    const d = await get(12, false);
    if (!d) return;
    routes = d.routes || routes;
    const mc = $v('#mo-home-card'), ml = $v('#mo-home-list');
    if (mc && ml) {
      mc.hidden = !d.tracking;                  // empty, it says why (placeProblem)
      momentsInto(ml, $v('#mo-home-sum'), d.moments || [], Date.now() / 1000, { home: true, n: 4 });
      healthNote(ml, d, (d.moments || []).length);
    }
    const warn = $v('#ov-warn');
    if (warn) {
      const msg = placeProblem(d);
      warn.hidden = !msg || !(d.health && d.health.board_links === 0);
      warn.textContent = msg || '';
    }
    const sig = JSON.stringify([d.now, d.visits.length, d.visits[0] && d.visits[0].t1]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const now = Date.now() / 1000;
    const vs = d.visits.slice(0, 6);
    $v('#vs-home-sum').textContent = d.visits.length ? `${d.visits.length} time${d.visits.length > 1 ? 's' : ''}` : '';
    box.replaceChildren(...(vs.length ? vs.map((v) => row(v, now, { ago: true }))
      : [el('p', { className: 'muted', textContent: d.tracking ? 'Nothing in the last 12 hours.' : 'Place your boards on the Map page to see where people were.' })]));
  }

  // History: the chips, the board filter, the blips; newest first, by day
  async function page() {
    const box = $v('#vs-list');
    if (!box) return;
    bind();
    const now = Date.now() / 1000;
    const [, , fn] = RANGES.find((r) => r[0] === ST.range);
    const [a, b] = fn(now);
    const hours = Math.min(168, Math.max(1, Math.ceil((now - a) / 3600)));
    await getMap();
    const d = await get(hours, ST.blips);
    if (!d) { box.replaceChildren(el('p', { className: 'muted', textContent: 'Loading…' })); return; }
    const names = [...new Set(d.visits.flatMap((v) => v.boards))].sort();
    const sel = $v('#vs-board');
    if (sel.dataset.sig !== names.join('|')) {
      sel.dataset.sig = names.join('|');
      sel.replaceChildren(el('option', { value: '', textContent: 'anywhere' }), ...names.map((n) => el('option', { value: n, textContent: `near ${n}` })));
      sel.value = names.includes(ST.board) ? ST.board : '';
    }
    routes = d.routes || routes;
    recBox(d, now);
    routesBox();
    const ms = (d.moments || []).filter((m) => m.t1 >= a && m.t0 <= b && (!ST.board || m.boards.includes(ST.board)));
    if ($v('#mo-list')) {
      momentsInto($v('#mo-list'), $v('#mo-sum'), ms, now, { teach: true, n: 40 });
      healthNote($v('#mo-list'), d, ms.length);
    }
    const vs = d.visits.filter((v) => v.t1 >= a && v.t0 <= b && (!ST.board || v.boards.includes(ST.board)));
    const sig = JSON.stringify([d.now, ST, vs.length, vs[0] && vs[0].t1]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    for (const btn of document.querySelectorAll('#vs-range button')) btn.classList.toggle('on', btn.dataset.r === ST.range);
    const tot = vs.reduce((s, v) => s + (v.active_s || 0), 0);
    $v('#vs-sum').textContent = vs.length ? `${vs.length} time${vs.length > 1 ? 's' : ''} · about ${dur(tot)} of movement` : '';
    const out = [];
    let day = null;
    for (const v of vs) {
      const z = zpart(v.t0), dk = `${z.y}-${z.mo}-${z.d}`;
      if (dk !== day) {
        day = dk;
        const today = zpart(now), isToday = z.y === today.y && z.mo === today.mo && z.d === today.d;
        out.push(el('div', { className: 'vs-day', textContent: isToday ? 'Today' : `${WDN[z.wd]} ${z.mo}/${z.d}` }));
      }
      out.push(row(v, now));
    }
    box.replaceChildren(...(out.length ? out : [el('p', { className: 'muted', textContent: d.tracking ? 'No movement in this range.' : 'Place your boards on the Map page to see where people were.' })]));
  }

  function bind() {
    const r = $v('#vs-range');
    if (!r || r.dataset.bound) return;
    r.dataset.bound = '1';
    r.replaceChildren(...RANGES.map(([k, t]) => el('button', { type: 'button', textContent: t, dataset: { r: k }, onclick: () => { ST.range = k; page(); } })));
    $v('#vs-board').onchange = (e) => { ST.board = e.target.value; page(); };
    $v('#vs-blips').onchange = (e) => { ST.blips = e.target.checked; page(); };
  }

  window.Visits = { home, page, build: { when, lastNight, draw } };
}());
