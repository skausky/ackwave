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

  // a little map: the boards (squares), the zones, the path (start dot, end arrow head)
  function thumb(v) {
    const W = 76, Hh = 56;
    const svg = sv('svg', { class: 'vs-thumb', viewBox: `0 0 ${W} ${Hh}`, 'aria-hidden': 'true' });
    const nodes = ((map && map.nodes) || []).filter((n) => String(n.key || '').startsWith('sat:') && Number.isFinite(n.x) && Number.isFinite(n.y));
    const mine = nodes.filter((n) => v.boards.includes(n.name || n.key));
    const pts = v.path || [];
    const box = [...pts, ...(pts.length ? [] : mine.map((n) => [n.x, n.y]))];
    if (!box.length) { svg.append(sv('circle', { cx: W / 2, cy: Hh / 2, r: 5, class: 'vs-sensor' })); return svg; }
    // around the path, with the boards near it for reference
    let x0 = Math.min(...box.map((p) => p[0])), x1 = Math.max(...box.map((p) => p[0]));
    let y0 = Math.min(...box.map((p) => p[1])), y1 = Math.max(...box.map((p) => p[1]));
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    const half = Math.max(2.5, (x1 - x0) / 2 + 1, ((y1 - y0) / 2 + 1) * (W / Hh));
    x0 = cx - half; x1 = cx + half;
    const halfY = half * Hh / W; y0 = cy - halfY; y1 = cy + halfY;
    const sx = (x) => ((x - x0) / (x1 - x0)) * W, sy = (y) => ((y - y0) / (y1 - y0)) * Hh;
    for (const z of (map && map.zones) || []) {
      if (z.watch || !z.w || !z.h) continue;
      svg.append(sv('rect', { x: sx(z.x), y: sy(z.y), width: (z.w / (x1 - x0)) * W, height: (z.h / (y1 - y0)) * Hh, class: 'vs-zone', rx: 2 }));
    }
    for (const n of nodes) {
      const X = sx(n.x), Y = sy(n.y);
      if (X < -4 || X > W + 4 || Y < -4 || Y > Hh + 4) continue;
      svg.append(sv('rect', { x: X - 2.5, y: Y - 2.5, width: 5, height: 5, rx: 1, class: mine.includes(n) ? 'vs-board on' : 'vs-board' }));
    }
    if (!pts.length) { for (const n of mine) svg.append(sv('circle', { cx: sx(n.x), cy: sy(n.y), r: 6, class: 'vs-sensor' })); return svg; }
    svg.append(sv('polyline', { points: pts.map((p) => `${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(' '), class: `vs-path ${v.kind}` }));
    svg.append(sv('circle', { cx: sx(pts[0][0]), cy: sy(pts[0][1]), r: 2.2, class: 'vs-start' }));
    const e = pts[pts.length - 1];
    svg.append(sv('circle', { cx: sx(e[0]), cy: sy(e[1]), r: 3.2, class: 'vs-end' }));
    return svg;
  }

  function row(v, now, opt = {}) {
    const live = now - v.t1 < 30;
    const span = Math.max(v.t1 - v.t0, 1);
    const sub = [live ? 'going on now' : (opt.ago ? ago(now - v.t1) : null),
      span >= 60 ? dur(span) : `${Math.round(v.active_s || span)} s`,
      span >= 120 && v.active_s && v.active_s < span * 0.6 ? `on and off (${dur(v.active_s)} of it)` : null,
      v.kind === 'sensor' ? 'its own sensor, nobody placed' : null].filter(Boolean).join(' · ');
    const head = el('summary', { className: 'vs-head' }, thumb(v),
      el('div', { className: 'vs-txt' },
        el('div', { className: 'vs-when' }, el('b', { textContent: when(v) }), live ? el('span', { className: 'vs-live', textContent: 'now' }) : null),
        el('div', { className: 'vs-what', textContent: v.text }),
        el('div', { className: 'muted small', textContent: sub })));
    const parts = v.parts || [];
    if (parts.length < 2) return el('div', { className: `vs-row ${v.kind}${live ? ' live' : ''}` }, el('div', { className: 'vs-head' }, ...head.childNodes));
    return el('details', { className: `vs-row ${v.kind}${live ? ' live' : ''}` }, head,
      el('ol', { className: 'vs-parts' }, ...parts.slice().reverse().map((p) => el('li', {},
        el('span', { className: 'muted', textContent: when(p) }), ' ', el('span', { textContent: p.text }),
        el('span', { className: 'muted small', textContent: ` · ${dur(Math.max(p.t1 - p.t0, 1))}${p.blip ? ' · blip' : ''}` })))));
  }

  // Home: the latest few stories of the last 12 hours
  async function home() {
    const box = $v('#vs-home-list');
    if (!box) return;
    await getMap();
    const d = await get(12, false);
    if (!d) return;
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

  window.Visits = { home, page, build: { when, lastNight } };
}());
