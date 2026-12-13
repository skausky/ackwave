/* Live, per board (Stats page, top): pick any board (or all of them) and watch it now:
   its state and how sure, its motion level against its threshold over the last 5 minutes,
   router signal, packets per second, its links' levels, breathing and uptime.
   Reads app.js's `slow` (every board's state, once a second); keeps the last 5 minutes of
   each board's level in memory from when the page opened. Text only, never markup. */
(function () {
  'use strict';
  const KEEP_S = 300;
  const NS = 'http://www.w3.org/2000/svg';
  const $l = (q) => document.querySelector(q);
  const hist = new Map();                  // board key -> [[t, level]]
  let pick = '', lastSlow = null;             // '' = all boards
  const sv = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v); return e; };
  const span = (s) => (typeof fmtSpan === 'function' ? fmtSpan(s) : `${Math.round(s)} s`);
  const STATE = { moving: 'Moving', still: 'Someone still', empty: 'Empty', quiet: 'Quiet', weak: 'Weak link', calibrating: 'Calibrating', gone: 'Not heard' };

  function boards() {
    const s = typeof slow !== 'undefined' ? slow : null;
    return s && Array.isArray(s.bstates) ? s.bstates : [];
  }
  function sensorOf(key) {
    const s = typeof slow !== 'undefined' ? slow : null;
    return ((s && s.sensors && s.sensors.now) || []).find((x) => x.key === key) || null;
  }

  function sample() {
    const s = typeof slow !== 'undefined' ? slow : null;
    if (!s || s === lastSlow) return;
    lastSlow = s;
    const now = Date.now() / 1000;
    for (const b of boards()) {
      if (typeof b.level !== 'number') continue;
      const h = hist.get(b.key) || [];
      h.push([now, b.state === 'gone' ? null : b.level]);
      while (h.length && h[0][0] < now - KEEP_S) h.shift();
      hist.set(b.key, h);
    }
  }

  function tile(label, value, sub, cls) {
    return el('div', { className: `lv-tile ${cls || ''}` }, el('span', { className: 'lv-k', textContent: label }),
      el('b', { className: 'lv-v', textContent: value }), sub ? el('span', { className: 'lv-s muted', textContent: sub }) : null);
  }
  const dbm = (v) => (typeof v === 'number' && v ? `${v} dBm` : '–');
  const sig = (v) => (typeof v !== 'number' || !v ? '' : v >= -60 ? 'strong' : v >= -72 ? 'good' : v >= -82 ? 'fair' : 'weak');

  function chart(key) {
    const W = 1000, H = 150, P = 6;
    const svg = sv('svg', { viewBox: `0 0 ${W} ${H}`, class: 'lv-chart', role: 'img', 'aria-label': 'Motion level, last 5 minutes' });
    const h = hist.get(key) || [];
    const now = Date.now() / 1000;
    const top = Math.max(2, ...h.map((p) => p[1] || 0)) * 1.1;
    const y = (v) => H - P - (H - 2 * P) * Math.min(v, top) / top;
    const x = (t) => W * (1 - (now - t) / KEEP_S);
    svg.append(sv('rect', { x: 0, y: y(top), width: W, height: y(1) - y(top), class: 'lv-over' }));
    svg.append(sv('line', { x1: 0, x2: W, y1: y(1), y2: y(1), class: 'lv-th' }));
    const t1 = sv('text', { x: W - 4, y: y(1) - 5, 'text-anchor': 'end', class: 'lv-lbl' });
    t1.textContent = 'motion threshold';
    svg.append(t1);
    let d = '', pen = false;
    for (const [t, v] of h) {
      if (v === null) { pen = false; continue; }
      d += `${pen ? 'L' : 'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    }
    if (d) {
      svg.append(sv('path', { d: `${d}L${x(h[h.length - 1][0]).toFixed(1)},${H - P}L${x(h.find((p) => p[1] !== null)[0]).toFixed(1)},${H - P}Z`, class: 'lv-area' }));
      svg.append(sv('path', { d, class: 'lv-line' }));
    }
    for (const m of [60, 120, 180, 240]) {
      const lb = sv('text', { x: x(now - m), y: H - 2, 'text-anchor': 'middle', class: 'lv-lbl' });
      lb.textContent = `−${m / 60} min`;
      svg.append(lb);
    }
    return svg;
  }

  function one(b) {
    const se = sensorOf(b.key);
    const st = b.state || 'quiet';
    const lvl = typeof b.level === 'number' ? b.level : null;
    const head = el('div', { className: `lv-head ${st}` },
      el('span', { className: 'lv-dot' }),
      el('b', { className: 'lv-state', textContent: STATE[st] || st }),
      se && se.conf !== undefined ? el('span', { className: 'muted', textContent: ` · ${se.grade || ''} ${se.conf}%` }) : null,
      el('span', { className: 'muted lv-since', textContent: b.since ? ` · for ${span(Date.now() / 1000 - b.since)}` : '' }));
    const why = se && se.why && se.why.length ? el('p', { className: 'muted small lv-why', textContent: se.why.join(' · ') }) : null;
    const tiles = el('div', { className: 'lv-tiles' },
      tile('Motion level', lvl === null ? '–' : `×${lvl.toFixed(2)}`, lvl === null ? '' : lvl >= 1 ? 'over its threshold' : `${Math.round(lvl * 100)}% of threshold`, lvl !== null && lvl >= 1 ? 'hot' : ''),
      tile('Router signal', dbm(b.router_rssi), sig(b.router_rssi) + (b.weak ? ' · weak link' : ''), b.weak ? 'warn' : ''),
      tile('Packets', typeof b.acks === 'number' ? `${b.acks}/s` : '–', 'acknowledgements heard'),
      tile('Links', String((b.wires || []).filter((w) => w.state !== 'off').length), `of ${(b.wires || []).length} answering`),
      tile('Breathing', b.breathing_rate ? `${Math.round(b.breathing_rate)}/min` : b.breathing || '–', b.breathing ? 'on its router link' : ''),
      tile('Up', typeof b.up_s === 'number' ? span(b.up_s) : b.via === 'usb' ? 'USB' : '–', b.via === 'usb' ? 'the hub, on this Pi' : typeof b.heard_rssi === 'number' ? `hub hears it at ${b.heard_rssi} dBm` : ''));
    const wires = (b.wires || []).slice().sort((a, c) => (c.level || 0) - (a.level || 0)).map((w) => {
      const v = typeof w.level === 'number' ? w.level : null;
      return el('div', { className: `lv-wire ${w.state || ''}` },
        el('span', { className: 'lv-wn', textContent: w.to }),
        el('span', { className: 'lv-bar' }, el('i', { style: `width:${v === null ? 0 : Math.min(100, v / 2 * 100)}%` }), el('em', { style: 'left:50%' })),
        el('span', { className: 'lv-wv muted', textContent: w.state === 'off' ? 'not answering' : v === null ? '–' : `×${v.toFixed(2)} · ${w.state}` }));
    });
    return [head, why, tiles,
      el('div', { className: 'lv-sub' }, el('h3', { textContent: 'Motion level · last 5 minutes' }), chart(b.key)),
      wires.length ? el('div', { className: 'lv-sub' }, el('h3', { textContent: 'Its links' }), ...wires) : null];
  }

  function all(bs) {
    const rows = bs.map((b) => {
      const se = sensorOf(b.key);
      return el('tr', { className: 'lv-row', onclick: () => { pick = b.key; render(true); } },
        el('td', {}, el('b', { textContent: b.name })),
        el('td', { className: `lv-st ${b.state}`, textContent: (STATE[b.state] || b.state) + (se && se.conf !== undefined ? ` · ${se.conf}%` : '') }),
        el('td', { textContent: typeof b.level === 'number' ? `×${b.level.toFixed(2)}` : '–' }),
        el('td', { textContent: dbm(b.router_rssi) }),
        el('td', { textContent: typeof b.acks === 'number' ? `${b.acks}/s` : '–' }),
        el('td', { textContent: `${(b.wires || []).filter((w) => w.state !== 'off').length}/${(b.wires || []).length}` }),
        el('td', { textContent: typeof b.up_s === 'number' ? span(b.up_s) : b.via === 'usb' ? 'USB' : '–' }));
    });
    return [el('div', { className: 'table-wrap' }, el('table', {},
      el('thead', {}, el('tr', {}, ...['Board', 'Now', 'Motion level', 'Router signal', 'Packets', 'Links', 'Up'].map((t) => el('th', { textContent: t })))),
      el('tbody', {}, ...rows))),
      el('p', { className: 'muted small', textContent: 'Tap a board for its own live view.' })];
  }

  function render(force) {
    const box = $l('#lv-body');
    const pg = $l('[data-page="stats"]');
    if (!box || !pg || pg.hidden) return;
    const bs = boards();
    const seg = $l('#lv-pick');
    const keys = ['', ...bs.map((b) => b.key)];
    if (pick !== '' && !bs.some((b) => b.key === pick)) pick = bs.length ? bs[0].key : '';
    const ss = keys.join('|');
    if (seg.dataset.sig !== ss) {
      seg.dataset.sig = ss;
      seg.replaceChildren(...keys.map((k) => el('button', { type: 'button', dataset: { k },
        textContent: k ? (bs.find((b) => b.key === k) || {}).name || k : 'All boards', onclick: () => { pick = k; render(true); } })));
    }
    for (const btn of seg.querySelectorAll('button')) btn.classList.toggle('on', btn.dataset.k === pick);
    if (!bs.length) { box.replaceChildren(el('p', { className: 'muted', textContent: 'Waiting for the boards…' })); return; }
    const b = bs.find((x) => x.key === pick);
    box.replaceChildren(...(b ? one(b) : all(bs)).filter(Boolean));
    if (force) box.scrollIntoView({ block: 'nearest' });
  }

  setInterval(() => { sample(); if (!document.hidden) render(false); }, 1000);
  window.StatsLive = { render };
}());
