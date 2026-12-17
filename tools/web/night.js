/* Activity log (History page, top): read like a security system's event list. Only movement
   the boards were likely or sure about (sensors.py grades), joined into events across all
   boards (gaps under the range's GAP are one), newest first: when, which boards, how long, how
   sure. Long quiet stretches are said too, and what moves right now is on top. Ranges: last
   hour (refreshed every 10 s while open), last night, today, 24 h.
   Uses app.js's el and visits.js's helpers (Visits.build). Text only, never markup. */
(function () {
  'use strict';
  const H = { headers: { 'X-Ackwave': '1' } };
  const $n = (q) => document.querySelector(q);
  const dur = (s) => (s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min`
    : `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`);
  // the day's start in the zone set in Settings (app.js zp), as History's other cards use
  const midnight = (t) => {
    if (typeof zp === 'function') { const z = zp(t); return t - z.h * 3600 - z.mi * 60 - (z.s || 0); }
    const d = new Date(t * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000;
  };
  // [key, label, range(now), join gap s, quiet worth a line s]
  const RANGES = [
    ['hour', 'Last hour', (n) => [n - 3600, n], 60, 600],
    ['night', 'Last night', (n) => window.Visits.build.lastNight(n), 300, 3600],
    ['today', 'Today', (n) => [midnight(n), n], 300, 3600],
    ['day', '24 h', (n) => [n - 86400, n], 300, 3600],
  ];
  const RANK = { sure: 2, likely: 1 };
  let range = 'hour', at = 0, timer = null, busy = false;

  function events(periods, a, b, gap) {
    const mv = periods.filter((e) => e.state === 'moving' && RANK[e.grade] && e.t1 > a && e.t0 < b)
      .map((e) => ({ t0: Math.max(e.t0, a), t1: Math.min(e.t1, b), name: e.name || e.key, g: e.grade, live: !!e.live }))
      .sort((x, y) => x.t0 - y.t0);
    const out = [];
    for (const e of mv) {
      const cur = out[out.length - 1];
      if (cur && e.t0 - cur.t1 <= gap) {
        cur.active += Math.max(0, e.t1 - Math.max(e.t0, cur.t1));
        cur.t1 = Math.max(cur.t1, e.t1);
        cur.secs[e.name] = (cur.secs[e.name] || 0) + (e.t1 - e.t0);
        if (RANK[e.g] > RANK[cur.g]) cur.g = e.g;
        cur.live = cur.live || e.live;
      } else {
        out.push({ t0: e.t0, t1: e.t1, active: e.t1 - e.t0, secs: { [e.name]: e.t1 - e.t0 }, g: e.g, live: e.live });
      }
    }
    return out;
  }

  function boardsText(secs) {
    const ns = Object.entries(secs).sort((x, y) => y[1] - x[1]);
    const tot = ns.reduce((s, [, v]) => s + v, 0) || 1;
    const main = ns.filter(([, v]) => v / tot >= 0.2).map(([n]) => n);
    return main.length ? main.join(' + ') : ns[0][0];
  }

  function bind() {
    const seg = $n('#ln-range');
    if (!seg || seg.dataset.bound) return;
    seg.dataset.bound = '1';
    seg.replaceChildren(...RANGES.map(([k, t]) => el('button', { type: 'button', textContent: t, dataset: { r: k },
      onclick: () => { range = k; at = 0; render(); } })));
  }

  async function render() {
    const box = $n('#ln-list');
    if (!box || !window.Visits || busy) return;
    bind();
    const now = Date.now() / 1000;
    if (now - at < 10) return;                     // the page ticks every second: 10 s is live enough
    at = now;
    if (!timer) timer = setInterval(() => { if (!document.hidden && $n('#ln-list') && $n('#ln-list').offsetParent) render(); }, 10000);
    const [, , fn, gap, quietS] = RANGES.find((r) => r[0] === range);
    const [a, b0] = fn(now);
    const b = Math.min(b0, now);
    let d = null, act = [];
    busy = true;
    const hours = Math.ceil((now - a) / 3600) + 1;
    try {
      const [r, q] = await Promise.all([fetch(`api/sensors?hours=${hours}`, H), fetch(`api/activities?hours=${hours}&main=1`, H)]);
      if (r.ok) d = await r.json();
      if (q.ok) act = (await q.json()).log.filter((x) => x.t1 > a && x.t0 < b);
    } catch (e) { /* keep */ }
    busy = false;
    if (!d) return;
    for (const btn of document.querySelectorAll('#ln-range button')) btn.classList.toggle('on', btn.dataset.r === range);
    const live = (d.now || []).filter((x) => x.state === 'moving');
    const periods = (d.log || []).concat(live.map((x) => ({ state: 'moving', grade: x.grade, t0: x.since, t1: now, name: x.name, live: true })));
    const evs = events(periods, a, b, gap);
    const when = window.Visits.build.when;

    // right now
    const nowEl = $n('#ln-now');
    if (nowEl) {
      const sure = live.filter((x) => RANK[x.grade]);
      nowEl.className = `ln-now ${sure.length ? 'on' : ''}`;
      nowEl.textContent = sure.length
        ? `● Moving now: ${sure.map((x) => `${x.name} (${x.grade})`).join(', ')}`
        : live.length ? `○ Maybe moving: ${live.map((x) => x.name).join(', ')} (not sure yet)` : '○ All quiet right now';
    }

    // the bar: movement in 12 slices of the range
    const bar = $n('#ln-hours');
    if (bar) {
      const step = (b0 - a) / 12, cells = [];
      for (let h = 0; h < 12; h++) {
        const h0 = a + h * step, h1 = h0 + step;
        let m = 0;
        for (const x of evs) m += Math.max(0, Math.min(x.t1, h1) - Math.max(x.t0, h0)) * (x.active / Math.max(1, x.t1 - x.t0));
        const lab = when({ t0: h0, t1: h0 });
        cells.push(el('div', { className: 'ln-h', title: `${lab}: about ${dur(m)} of movement` },
          el('i', { className: m > 0 ? 'on' : '', style: m > 0 ? `opacity:${Math.min(1, 0.35 + m / (step * 0.25))}` : '' }),
          el('span', { textContent: h % 3 === 0 ? lab : '' })));
      }
      bar.replaceChildren(...cells);
    }

    const rows = [];
    let prev = a, longest = 0;
    const tot = evs.reduce((s, x) => s + x.active, 0);
    const quiet = (t0, t1, more) => el('div', { className: 'ln-row quiet', dataset: { t: t0 } }, el('span', { className: 'ln-t', textContent: when({ t0, t1 }) }),
      el('span', { textContent: `quiet · ${dur(t1 - t0)}${more || ''}` }));
    for (const x of evs) {
      if (x.t0 - prev >= quietS) { rows.push(quiet(prev, x.t0)); longest = Math.max(longest, x.t0 - prev); }
      rows.push(el('div', { className: `ln-row ${x.g}${x.live ? ' live' : ''}`, dataset: { t: x.t0 } },
        el('span', { className: 'ln-t', textContent: x.live ? `${when({ t0: x.t0, t1: x.t0 })} – now` : when(x) }),
        el('span', {}, el('b', { textContent: boardsText(x.secs) }),
          el('span', { className: 'muted', textContent: ` · moving ${dur(x.active)}` })),
        el('span', { className: `ln-g ${x.g}`, textContent: x.g })));
      prev = Math.max(prev, x.t1);
    }
    if (b - prev >= quietS) rows.push(quiet(prev, b, b < b0 ? ' so far' : ''));
    // the activities you trained, and moments (Activity page: "In main log"), in their place by time
    for (const x of act.slice().sort((p, q) => p.t0 - q.t0)) {
      const r = el('div', { className: `ln-row act ${x.grade}${x.live ? ' live' : ''}` },
        el('span', { className: 'ln-t', textContent: x.live ? `${when({ t0: x.t0, t1: x.t0 })} – now` : when(x) }),
        el('span', {}, el('b', { textContent: x.text }), el('span', { className: 'muted', textContent: ` · ${x.name}${x.moment ? '' : ` · ${dur(x.s)}`}` })),
        el('span', { className: `ln-g ${x.grade}`, textContent: x.grade }));
      r.dataset.t = x.t0;
      const i = rows.findIndex((q) => +q.dataset.t > x.t0);
      rows.splice(i < 0 ? rows.length : i, 0, r);
    }
    const sum = $n('#ln-sum');
    if (sum) sum.textContent = evs.length || act.length ? `${evs.length} event${evs.length > 1 ? 's' : ''} · about ${dur(tot)} of movement`
      + (longest ? ` · longest quiet ${dur(longest)}` : '') + (act.length ? ` · ${act.length} activit${act.length > 1 ? 'ies' : 'y'}` : '') : '';
    box.replaceChildren(...(rows.length ? rows.reverse()
      : [el('p', { className: 'muted', textContent: 'No movement the boards were sure of in this range.' })]));
  }

  window.Night = { render };
}());
