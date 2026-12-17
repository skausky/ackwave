/* Live charts (Diagnostics): the motion score and the other readings of any board, or every
   board's motion score at once, as panels on one shared time axis.
   The history comes from /api/graphs, the same for every board (tools/graphs.py). The hub
   also has the stream's charts in app.js (a line per link, Doppler, breathing, the session):
   they are drawn only while the hub is picked, never under another board's name.
   The board is the one picked on the Activity page (app.js `abo`, pickBoard); "All boards"
   is remembered apart, so it never changes that page. Text only, never markup. */
(function () {
  'use strict';
  const FULL_S = 600;                          // the last 10 min are kept as they came
  const LAG_S = 1.6;                           // the right edge runs this far behind, so it stays filled between two requests
  const WORD = { moving: 'MOVING', still: 'SOMEONE STILL', empty: 'EMPTY', quiet: 'QUIET', weak: 'WEAK LINK', calibrating: 'CALIBRATING', gone: 'NOT HEARD' };
  let all = false;
  try { all = localStorage.getItem('ackwave.graphsAll') === '1'; } catch (e) { /* private mode */ }
  let data = null, dataFor = '', got = 0;      // the last answer, what it is for, when it came (performance clock)
  let day = null, dayFor = '', dayAt = -1e9;   // the longer view of a board without a session chart
  let asking = '', asked = -1e9, off = null, lastT1 = -Infinity, held = null, dirty = true, drawn = 0, look = '';

  const states = () => (slow && slow.bstates) || [];
  const keyOf = (b) => (b.key === 'hub' ? 'hub' : b.key.slice(4));
  function cur() {                             // 'all', 'hub' or a board's MAC
    if (all) return 'all';
    const bs = states();
    return abo === 'hub' || (bs.length && !bs.some((b) => keyOf(b) === abo)) ? 'hub' : abo;   // a board that went away: the hub
  }
  const isHub = () => cur() === 'hub';
  const want = () => `${cur()}|${graphWin}`;
  const long = () => graphWin > FULL_S;
  const fresh = () => data && dataFor === want();
  const board = () => (fresh() && data.boards[0]) || null;
  const abs = (d) => {                         // times as the clock's, not seconds after the window's start
    for (const b of d.boards) {
      b.t = b.t.map((x) => x + d.t0);
      for (const k of ['moving', 'cal', 'gone']) b[k] = b[k].map(([x, y]) => [x + d.t0, y + d.t0]);
      if (b.breath) b.breath = b.breath.map(([x, r, l]) => [x + d.t0, r === null ? 0 : r, l]);
    }
    return d;
  };

  // ------------------------------------------------------------------ asking for it
  const points = () => Math.max(60, Math.round((($(all ? '#gr-all' : '#gr-scope').clientWidth || 800) - GUT.left - GUT.right) / 2));   // 2 px each
  async function ask(force) {
    const w = want(), now = performance.now();
    const every = graphWin <= 30 ? 700 : graphWin <= 120 ? 1000 : graphWin <= FULL_S ? 2500 : graphWin <= 3600 ? 10000 : 30000;
    if (!force && (asking === w || (dataFor === w && now - asked < every))) return;
    asking = w; asked = now;
    try {
      const r = await fetch(`api/graphs?key=${encodeURIComponent(cur())}&win=${graphWin}&n=${points()}`, { headers: { 'X-Ackwave': '1' } });
      if (r.ok || r.status === 404) take(w, r.ok ? await r.json() : { now: Date.now() / 1000, t0: Date.now() / 1000 - graphWin, win: graphWin, boards: [] });
    } catch (e) { /* the server is away: the page says offline, the last picture stays */ }
    if (asking === w) asking = '';
  }
  function take(w, d) {
    if (w !== want()) return;                  // another board or window was picked meanwhile
    data = abs(d); dataFor = w; got = performance.now() / 1000;
    const goal = d.now - got;
    off = off === null || Math.abs(goal - off) > 2 ? goal : off + (goal - off) * 0.2;
    dirty = true;
    history();
  }
  async function askDay() {                    // everything kept, every half minute
    const k = cur(), b = board(), now = performance.now();
    if (k === 'hub' || k === 'all' || !b || (dayFor === k && now - dayAt < 30000)) return;
    dayFor = k; dayAt = now;
    if (day && day.key !== k) day = null;
    const span = Math.min(86400, Math.max(900, Math.ceil(data.now - (b.first || data.now)) + 10));
    try {
      const r = await fetch(`api/graphs?key=${encodeURIComponent(k)}&win=${span}&n=${points()}`, { headers: { 'X-Ackwave': '1' } });
      if (r.ok && cur() === k) { day = Object.assign(abs(await r.json()), { key: k }); dirty = true; }
    } catch (e) { /* next time */ }
  }

  // The window on screen. The hub's follows the stream's clock, so its panels line up with app.js's.
  function span() {
    if (paused && held) return held;
    if (isHub() && !long() && fast && fast.window) return (held = liveWindow());
    if (!data) return (held = [Date.now() / 1000 - graphWin, Date.now() / 1000]);
    let t1 = data.now;
    if (data.win <= 120) {                     // glides between two answers, never backwards
      t1 = Math.max(lastT1, Math.min(performance.now() / 1000 + off - LAG_S, data.now + 0.5));
      lastT1 = t1;
    }
    let t0 = t1 - data.win;
    if (long()) {                              // as far back as there is something, not an empty half
      const firsts = data.boards.map((b) => b.first).filter((x) => x);
      if (firsts.length) t0 = Math.max(t0, Math.min(Math.min(...firsts), t1 - FULL_S));
    }
    return (held = [t0, t1]);
  }

  // ------------------------------------------------------------------ drawing
  function clipTo(ctx, f, fn) {
    ctx.save();
    ctx.beginPath(); ctx.rect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t); ctx.clip();
    fn();
    ctx.restore();
  }
  function away(ctx, f, b) {                   // not heard: striped, so it never looks like a quiet board
    for (const [x, y] of b.gone) {
      const x0 = Math.max(f.X(x), f.r.l), x1 = Math.min(f.X(y), f.r.r);
      if (x1 <= x0) continue;
      ctx.save();
      ctx.beginPath(); ctx.rect(x0, f.r.t, x1 - x0, f.r.b - f.r.t); ctx.clip();
      ctx.strokeStyle = C.muted; ctx.globalAlpha = .28; ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x2 = x0 - (f.r.b - f.r.t); x2 < x1; x2 += 7) { ctx.moveTo(x2, f.r.b); ctx.lineTo(x2 + (f.r.b - f.r.t), f.r.t); }
      ctx.stroke();
      ctx.restore();
    }
  }
  const x2 = (v) => `×${v.toFixed(2)}`;
  const at = (b, t, tol) => nearest(t, b.t, Math.max(b.gap / 2, tol));
  const stateAt = (b, t) => (inSpan(b.gone, t) ? 'not heard' : inSpan(b.cal, t) ? 'calibrating' : inSpan(b.moving, t) ? 'MOVING' : '');
  function top(bs, t0) {                       // the scale: the highest score on screen, at least 2
    let m = 1.8;
    for (const b of bs) for (let i = 0; i < b.t.length; i++) if (b.t[i] >= t0) m = Math.max(m, b.fast[i] || 0, b.slow[i] || 0);
    return Math.min(m * 1.1, 12);              // a spike past 12 is cut there (the readout still says it)
  }
  function score(id, b, sp, o) {
    const { ctx, w, h } = canvasFor(id), msg = $(`${id}-msg`);
    const f = frame(ctx, w, h, { t0: sp[0], t1: sp[1], y0: 0, y1: o.ymax, yticks: niceTicks(o.ymax, o.ticks || 4), notime: o.notime, ...GUT });
    const any = b && b.t.some((t, i) => t >= sp[0] && b.fast[i] !== null);
    if (msg) msg.textContent = any ? '' : !fresh() ? 'loading…' : b && b.gone.length ? '' : b && b.cal.length ? 'calibrating: step away for a few seconds' : 'no readings from it in this window';
    if (!b) return;
    clipTo(ctx, f, () => {
      away(ctx, f, b);
      for (const [x, y] of b.cal) band(ctx, f, x, y, C.cal, .2);
      for (const [x, y] of b.moving) band(ctx, f, x, Math.max(y, x + (sp[1] - sp[0]) / (f.r.r - f.r.l)), C.motion, .16);
      ctx.strokeStyle = C.motion; ctx.globalAlpha = .8; ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
      const y = Math.round(f.Y(1)) + .5;
      ctx.beginPath(); ctx.moveTo(f.r.l, y); ctx.lineTo(f.r.r, y); ctx.stroke();
      ctx.setLineDash([]); ctx.globalAlpha = 1;
      ctx.strokeStyle = C.blue; ctx.lineWidth = 1.1; polyline(ctx, f, b.t, b.fast, b.gap, o.ymax);
      ctx.strokeStyle = C.long; ctx.lineWidth = long() || o.thin ? 1.2 : 1.8; polyline(ctx, f, b.t, b.slow, b.gap, o.ymax);
    });
    marginLabels(ctx, f, [{ v: 1, text: '1 = moving', color: C.motion }]);
    hoverable(id, f, (t) => {
      const i = at(b, t, (sp[1] - sp[0]) / 200), st = stateAt(b, t);
      if (i < 0 || b.fast[i] === null) return [st || 'no reading'];
      return [`fast ${x2(b.fast[i])}  slow ${x2(b.slow[i])}`, st];
    });
  }

  // One row per link: height and colour both say how close it is to its own threshold
  function fit(ctx, text, w) {
    if (ctx.measureText(text).width <= w) return text;
    while (text.length > 1 && ctx.measureText(`${text}…`).width > w) text = text.slice(0, -1);
    return `${text}…`;
  }
  const LANE = 20;
  function lanes(b, sp) {
    const id = '#gr-lanes', links = (b && b.links) || [];
    $(id).style.height = `${Math.max(links.length, 2) * LANE + 12}px`;
    const { ctx, w, h } = canvasFor(id), n = Math.max(links.length, 2);
    const f = frame(ctx, w, h, { t0: sp[0], t1: sp[1], y0: 0, y1: n, notime: true, ...GUT });
    $(`${id}-msg`).textContent = links.length ? '' : fresh() ? 'none of its links answered in this window' : 'loading…';
    const rowH = (f.r.b - f.r.t) / n;
    clipTo(ctx, f, () => links.forEach((ln, r) => {
      const y1 = f.r.t + (r + 1) * rowH - 1, full = rowH - 3;
      let i = 0;
      while (i < b.t.length) {                 // cells of the same step drawn as one
        const step = (k) => (ln.v[k] === null ? -1 : ln.v[k] >= 1 ? 10 : Math.floor(ln.v[k] * 10));
        const s = step(i), x0 = b.t[i];
        let j = i;
        while (j + 1 < b.t.length && b.t[j + 1] - b.t[j] <= b.gap && step(j + 1) === s) j++;
        const end = j + 1 < b.t.length && b.t[j + 1] - b.t[j] <= b.gap ? b.t[j + 1] : b.t[j] + Math.min(b.gap, Math.max(.5, (sp[1] - sp[0]) / 600));
        if (s >= 0 && end >= sp[0]) {
          const q = Math.max(0, (s - 6) / 3);    // a quiet link sits near 0.7 of its threshold: it stays faint
          const hh = s === 10 ? full : Math.max(2, full * (.16 + .42 * q));
          ctx.fillStyle = s === 10 ? C.motion : C.blue; ctx.globalAlpha = s === 10 ? .9 : .3 + .5 * q;
          ctx.fillRect(f.X(x0), y1 - hh, Math.max(1, f.X(end) - f.X(x0)), hh);
        }
        i = j + 1;
      }
      ctx.globalAlpha = 1;
    }));
    ctx.font = FONT; ctx.textAlign = 'left'; ctx.textBaseline = 'middle'; ctx.lineWidth = 1;
    links.forEach((ln, r) => {
      const y = f.r.t + (r + .5) * rowH;
      ctx.fillStyle = C.fg;
      ctx.fillText(fit(ctx, ln.name, GUT.right - 10), f.r.r + 6, y);
      if (r) { ctx.strokeStyle = C.grid; const ly = Math.round(f.r.t + r * rowH) + .5; ctx.beginPath(); ctx.moveTo(f.r.l, ly); ctx.lineTo(f.r.r, ly); ctx.stroke(); }
    });
    hoverable(id, f, (t, v) => {
      const i = b ? at(b, t, (sp[1] - sp[0]) / 200) : -1;
      if (i < 0) return ['no reading'];
      const say = (ln) => `${ln.name} ${ln.v[i] === null ? 'not answering' : x2(ln.v[i]) + (ln.v[i] >= 1 ? ' OVER' : '')}`;
      if ($(id).classList.contains('gr-cur')) { const ln = links[links.length ? Math.floor(n - v) : -1]; return [ln ? say(ln) : '']; }
      const over = links.filter((ln) => ln.v[i] >= 1);      // read from another panel: only what is over
      return [over.length ? over.slice(0, 2).map(say).join(', ') + (over.length > 2 ? ` +${over.length - 2}` : '') : 'no link over its threshold'];
    });
  }

  const KINDS = [['empty', 0, '--still'], ['still', 1, '--present'], ['moving', 2, '--motion']];
  function model(b, sp) {
    const id = '#gr-model', { ctx, w, h } = canvasFor(id);
    const f = frame(ctx, w, h, { t0: sp[0], t1: sp[1], y0: 0, y1: 100, yticks: [0, 50, 100], notime: true, ...GUT });
    const p = b && b.p;
    $(`${id}-msg`).textContent = p ? '' : fresh() ? 'no learned-model readings from this board in this window' : 'loading…';
    if (p) clipTo(ctx, f, () => {
      const runs = [];                         // unbroken stretches
      for (let i = 0; i < b.t.length; i++) {
        if (p[0][i] === null) continue;
        const r = runs[runs.length - 1];
        if (r && r[r.length - 1] === i - 1 && b.t[i] - b.t[i - 1] <= b.gap) r.push(i); else runs.push([i]);
      }
      const lo = (k, i) => (k ? p[0][i] : 0) + (k > 1 ? p[1][i] : 0);
      for (const r of runs) for (const [, k, col] of KINDS) {
        const x = (i) => f.X(b.t[i]);
        ctx.fillStyle = css(col); ctx.globalAlpha = .62;
        ctx.beginPath(); ctx.moveTo(x(r[0]), f.Y(lo(k, r[0])));
        for (const i of r) ctx.lineTo(x(i), f.Y(lo(k, i) + p[k][i]));
        ctx.lineTo(x(r[r.length - 1]) + 1, f.Y(lo(k, r[r.length - 1]) + p[k][r[r.length - 1]]));
        for (const i of [...r].reverse()) ctx.lineTo(x(i), f.Y(lo(k, i)));
        ctx.fill();
        if (k) {                               // a gap between the areas, so they part without the colour
          ctx.globalAlpha = 1; ctx.globalCompositeOperation = 'destination-out'; ctx.lineWidth = 1.5;
          ctx.beginPath(); r.forEach((i, n) => (n ? ctx.lineTo(x(i), f.Y(lo(k, i))) : ctx.moveTo(x(i), f.Y(lo(k, i))))); ctx.stroke();
          ctx.globalCompositeOperation = 'source-over';
        }
      }
      ctx.globalAlpha = 1;
    });
    if (p) {                                   // named where they end
      let e = b.t.length - 1;
      while (e > 0 && p[0][e] === null) e--;
      if (p[0][e] !== null) marginLabels(ctx, f, KINDS.map(([name, k], i) => ({ v: (i ? p[0][e] : 0) + (i > 1 ? p[1][e] : 0) + p[k][e] / 2, text: name, color: p[k][e] >= 10 ? C.fg : C.muted })));
    }
    hoverable(id, f, (t) => {
      const i = p ? at(b, t, (sp[1] - sp[0]) / 200) : -1;
      return [i < 0 || p[0][i] === null ? 'no reading' : KINDS.map(([name, k]) => `${name} ${p[k][i]}%`).join('  ')];
    });
  }

  function single(id, b, v, sp, o) {           // one thin line with its own axis
    const { ctx, w, h } = canvasFor(id), seen = b ? v.filter((x, i) => x !== null && b.t[i] >= sp[0]) : [];
    $(`${id}-msg`).textContent = seen.length ? '' : fresh() ? 'no readings in this window' : 'loading…';
    const [y0, y1, ticks] = o.axis(seen.length ? Math.min(...seen) : 0, seen.length ? Math.max(...seen) : 0);
    const f = frame(ctx, w, h, { t0: sp[0], t1: sp[1], y0, y1, yticks: ticks, notime: o.notime, ...GUT });
    if (b) clipTo(ctx, f, () => { away(ctx, f, b); ctx.strokeStyle = C.blue; ctx.lineWidth = 1.3; polyline(ctx, f, b.t, v, b.gap, y1); });
    hoverable(id, f, (t) => {
      const i = b ? at(b, t, (sp[1] - sp[0]) / 200) : -1;
      return [i < 0 || v[i] === null ? 'no reading' : `${v[i]}${o.unit}`];
    });
  }
  const upTo = (_lo, hi) => { const y1 = Math.max(10, hi * 1.15); return [0, y1, niceTicks(y1, 2)]; };
  const dbmAxis = (lo, hi) => {
    if (!lo) return [-90, -30, [-90, -60, -30]];
    const a = Math.floor((lo - 3) / 10) * 10, z = Math.max(a + 20, Math.ceil((hi + 3) / 10) * 10), st = z - a > 30 ? 20 : 10, out = [];
    for (let v = a; v <= z; v += st) out.push(v);
    return [a, z, out];
  };

  // Every board: a row each, made once and kept (the readouts hang on them)
  const rows = [];
  function stack(sp) {
    const bs = fresh() ? data.boards : [], none = $('#gr-all-msg');
    none.hidden = bs.length > 0;
    none.textContent = fresh() ? 'No board has reported yet.' : 'loading…';
    while (rows.length < bs.length) {
      const id = `gr-b${rows.length}`, r = {};
      r.name = el('button', { type: 'button', className: 'gr-name', onclick: () => pick(r.key) });
      r.state = el('span', { className: 'gr-st' });
      r.val = el('b', { className: 'gr-pv' });
      r.box = el('div', { className: 'gr-panel' }, el('div', { className: 'gr-ph' }, r.name, r.state, r.val),
        r.chart = el('div', { className: 'chart', id }, el('canvas'), el('div', { className: 'overlay', id: `${id}-msg` })));
      r.id = `#${id}`;
      $('#gr-stack').append(r.box);
      rows.push(r);
    }
    rows.forEach((r, i) => { r.box.hidden = i >= bs.length; });
    const ymax = top(bs, sp[0]);
    bs.forEach((b, i) => {
      const r = rows[i], last = i === bs.length - 1, st = stOf(b.key);
      r.key = b.key === 'hub' ? 'hub' : b.key.slice(4);
      if (r.name.textContent !== b.name) { r.name.textContent = b.name; r.name.title = `${b.name}: all its charts`; }
      r.state.textContent = WORD[st] || st; r.state.dataset.state = st;
      r.val.textContent = level(b.key);
      r.chart.className = `chart ${bs.length > 3 ? 'gr-low' : 'gr-mid'}${last ? ' gr-last' : ''}${r.chart.classList.contains('gr-cur') ? ' gr-cur' : ''}`;
      score(r.id, b, sp, { ymax, ticks: 2, notime: !last });
    });
  }

  const stOf = (key) => steadyOf(key).state;
  const liveOf = (key) => { const b = states().find((x) => x.key === key); return b && !['gone', 'calibrating'].includes(b.state) ? b : null; };
  const level = (key) => { const b = liveOf(key); return b && typeof b.level === 'number' ? `now ${x2(b.level)}` : '–'; };
  const val = (id, text) => { const e = $(`${id}-val`); if (e && e.textContent !== text) e.textContent = text; };

  function margins() {                         // one left and one right margin for every panel: the time axis lines up
    const w = $(all ? '#gr-all' : '#gr-scope').clientWidth;
    GUT.left = 36; GUT.right = w && w < 620 ? 76 : 128;
  }
  // From app.js's draw loop, before the hub's own charts
  function live() {
    const now = performance.now(), l = `${C.fg}${C.motion}${window.innerWidth}`;
    if (l !== look) { look = l; dirty = true; }            // the theme or the size changed
    margins();
    const glide = graphWin <= 120 && now - drawn > 66;     // 15 a second where the picture moves
    if (dirty || glide) draw();
    ask(); if (!all) askDay();
  }
  function draw() {
    drawn = performance.now(); dirty = false;
    margins();
    const sp = span();
    if (all) { stack(sp); return; }
    const b = board(), hub = isHub();
    if (!hub || long()) {
      score('#gr-score', b, sp, { ymax: top(b ? [b] : [], sp[0]) });
      drawBreath({ pts: (b && b.breath) || [], span: sp, none: fresh() ? 'no breathing readings in this window' : 'loading…' });
    }
    if (!hub) {
      const dop = !!(b && b.usb) && !long();
      $('#doppler').hidden = !dop;
      if (dop) drawDoppler({ d: b.doppler, span: sp });
      const no = $('#gr-dop-none');
      no.hidden = dop || !b;
      if (b) no.textContent = b.usb ? 'Doppler keeps the last 10 minutes: pick 10 min or less.'
        : `Doppler needs the board's full signal. ${b.name} is only heard over the air, as short reports: plug it in by USB here to see its Doppler.`;
      score('#gr-day', day ? day.boards[0] : null, day ? [Math.max(day.t0, Math.min(day.boards[0].first || day.t0, day.now - FULL_S)), day.now] : sp,
        { ymax: day ? top(day.boards, day.t0) : 2, ticks: 3, thin: true });
      if (!day) $('#gr-day-msg').textContent = 'loading…';
      $('#gr-day-span').textContent = day && day.boards[0].first ? `last ${fmtSpan(day.now - Math.max(day.t0, day.boards[0].first))}` : '';
    } else { $('#doppler').hidden = false; $('#gr-dop-none').hidden = true; }
    $('#gr-dop-span').textContent = hub && long() ? ' · last 10 minutes, on its own time axis' : '';
    lanes(b, sp);
    model(b, sp);
    single('#gr-acks', b, b ? b.acks : [], sp, { unit: '/s', axis: upTo, notime: true });
    single('#gr-dbm', b, b ? b.dbm : [], sp, { unit: ' dBm', axis: dbmAxis });
  }

  // ------------------------------------------------------------------ once a second: which board, its numbers
  function set(id, v, d, cls) {
    const e = $(id), x = e.querySelector('.value'), y = e.querySelector('.detail');
    if (x.textContent !== v) x.textContent = v;
    if (y.textContent !== d) y.textContent = d;
    e.dataset.state = cls || '';
    return x;
  }
  function tiles() {
    const hub = isHub(), key = hub ? 'hub' : `sat:${cur()}`, { s, b, state } = steadyOf(key);
    const gone = !b || state === 'gone', since = s && s.since ? s.since : b && b.since;
    set('#gt-now', WORD[state] || state, since ? `for ${fmtSpan(Math.max(0, Date.now() / 1000 - since))}` : '', state);
    const lv = !gone && b && b.state !== 'calibrating' && typeof b.level === 'number' ? b.level : null;
    set('#gt-level', lv === null ? '–' : x2(lv), lv === null ? '' : lv >= 1 ? 'over its threshold' : `${Math.round(lv * 100)}% of its threshold`, lv >= 1 ? 'moving' : '');
    set('#gt-acks', !gone && b.acks != null ? `${b.acks}/s` : '–', gone ? '' : b.weak ? 'weak link: unsure' : 'from its router', !gone && b.weak ? 'weak' : '');
    set('#gt-dbm', !gone && b.router_rssi ? `${b.router_rssi} dBm` : '–', gone ? '' : b.via === 'usb' ? 'board on USB' : `board over the air${b.heard_rssi ? `, ${b.heard_rssi} dBm` : ''}`);
    // each panel's value now, whatever window it draws
    const x = liveOf(key), y = gone ? null : b, on = x ? (x.wires || []).filter((w) => w.state !== 'off') : [];
    val('#gr-score', level(key)); val('#score', level(key));
    val('#gr-lanes', on.length ? `now ${on.filter((w) => w.level >= 1).length} of ${on.length} over` : '–');
    val('#gr-acks', y && y.acks != null ? `now ${y.acks}/s` : '–');     // these two also while it calibrates
    val('#gr-dbm', y && y.router_rssi ? `now ${y.router_rssi} dBm` : '–');
    val('#gr-model', x && x.p ? `now ${KINDS[x.p.indexOf(Math.max(...x.p))][0]} ${Math.max(...x.p)}%` : '–');
    if (hub) { const bv = $('#tile-breathing .value').textContent; val('#breath', bv && bv !== '…' && bv !== '–' ? `now ${bv}` : '–'); return; }
    const br = gone ? null : b.breathing, rate = br && b.breathing_rate ? `${Math.round(b.breathing_rate)}/min` : '';
    set('#tile-breathing', br === 'none' ? 'none' : rate || br || '–', !br ? 'no reading now' : br === 'none' ? 'no rhythm found' : br).style.color = '';
    val('#breath', br === 'none' ? 'now none' : rate ? `now ${rate} ${br}` : '–');
  }
  function history() {                         // how far back there is something, and the windows that reach it
    const firsts = data.boards.map((b) => b.first).filter((x) => x);
    const back = firsts.length ? data.now - Math.min(...firsts) : 0;
    for (const b of $('#win').children) {
      const w = +b.dataset.w, need = { 3600: FULL_S, 21600: 3600, 86400: 21600 }[w] || 0;
      b.disabled = w !== graphWin && back < need;
      b.title = b.disabled ? `not that much yet: ${fmtSpan(back)} kept since the dashboard started` : '';
    }
    $('#gr-note').textContent = back ? `history ${fmtSpan(Math.min(back, 86400))}` : '';
  }
  function picker() {
    const bs = states(), c = cur(), box = $('#gr-pick');
    const sig = JSON.stringify([c, bs.map((b) => [b.key, b.name, stOf(b.key)])]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const had = box.contains(document.activeElement) ? document.activeElement.dataset.k : null;
    const one = (k, name, st) => {
      const e = el('button', { type: 'button', className: k === c ? 'on' : '', dataset: { k, state: st || '' }, onclick: () => pick(k) },
        el('i'), el('span', { textContent: name }), el('small', { textContent: st ? WORD[st] || st : `${bs.length} boards` }));
      e.setAttribute('aria-pressed', String(k === c));
      return e;
    };
    box.replaceChildren(one('all', 'All boards', ''), ...bs.map((b) => one(keyOf(b), b.name, stOf(b.key))));
    if (had !== null) for (const e of box.children) if (e.dataset.k === had) e.focus();
  }
  function layout() {
    const hub = isHub();
    $('#gr-all').hidden = !all;
    $('#gr-one').hidden = all;
    $('#gr-rich').hidden = !hub || long();
    $('#gr-plain').hidden = hub && !long();
    $('#gr-day-card').hidden = hub || all;
    for (const e of document.querySelectorAll('[data-page="graphs"] .gr-hub')) e.hidden = !hub;
    if (hub) { const v = $('#tile-breathing'); v.dataset.state = ''; }
  }
  function slowTick() { picker(); layout(); if (!all) tiles(); }

  function changed() {                         // another board or window: ask at once, and go live
    if (paused) togglePause();
    data = null; dataFor = ''; off = null; lastT1 = -Infinity; held = null; dirty = true;
    if (page !== 'graphs') return;
    slowTick(); ask(true); draw();
  }
  function pick(k) {
    all = k === 'all';
    try { localStorage.setItem('ackwave.graphsAll', all ? '1' : ''); } catch (e) { /* private mode */ }
    if (!all && k !== abo) pickBoard(k);       // the Activity page shows the same board
    changed();
  }
  function open(k) { pick(k); go('graphs'); }  // from a board's card on Home

  // One crosshair through every panel: each reads out the same moment
  function across(e) {
    const scope = e.currentTarget, box = e.target.closest && e.target.closest('.chart');
    const leave = e.type === 'pointerleave' || e.type === 'pointercancel';
    if (leave && e.pointerType === 'touch' && e.type === 'pointerleave') return;       // a finger lifting keeps it, as on every chart
    const x = box && !leave ? e.clientX - box.getBoundingClientRect().left : null;
    for (const [id, h] of Object.entries(hov)) {
      const c = $(id);
      if (!c || !scope.contains(c) || !h.f) continue;
      c.classList.toggle('gr-cur', c === box);
      if (c === box) { if (id === '#gr-lanes') showHover(id); continue; }              // the one under the pointer follows it by itself
      h.x = c.offsetParent === null || (id === '#doppler' && isHub() && long()) ? null : x;
      h.y = (h.f.r.t + h.f.r.b) / 2;
      showHover(id);
    }
  }
  for (const id of ['#gr-scope', '#gr-all']) {
    const s = $(id);
    for (const ev of ['pointermove', 'pointerleave', 'pointercancel']) s.addEventListener(ev, across);
    s.addEventListener('pointerdown', (e) => { const x = { currentTarget: s, target: e.target, clientX: e.clientX, type: e.type }; setTimeout(() => across(x), 0); });
  }

  window.Graphs = { live, slow: slowTick, changed, pick, open, isHub };

  // ?shot (headless pictures, see app.js): one picture at once; &board=all|hub|<mac>
  if (params.has('shot') && page === 'graphs') {
    const k = params.get('board');
    if (k) { all = k === 'all'; if (!all) abo = k; }
    const get = (w) => { const x = new XMLHttpRequest(); x.open('GET', `api/graphs?key=${encodeURIComponent(cur())}&win=${w}`, false); x.setRequestHeader('X-Ackwave', '1'); x.send(); return JSON.parse(x.responseText); };
    slowTick();
    take(want(), get(graphWin)); lastT1 = data.now;
    if (!all && !isHub()) day = Object.assign(abs(get(Math.max(900, data.now - (board().first || 0)))), { key: cur() });
    renderPage(); draw();
  }
})();
