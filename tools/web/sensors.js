/* Sensors: what each board saw, from when to when, and how sure (tools/sensors.py).
   - cards: one per board: its state now, how sure (sure / likely / possible, with the
     evidence), since when, its router link's quality, and whether the settings you
     gave it are confirmed by the board (not just sent)
   - the log: a strip per board over the last hours (moving / still / empty / quiet /
     weak / not heard) and every period in words, newest first
   Uses app.js's helpers (el, cmd, fmtSpan, clock, slow). Text only, never markup:
   names come from the network. */
(function () {
  'use strict';
  const SVG = 'http://www.w3.org/2000/svg';
  const sv = (tag, attrs = {}, ...kids) => {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, v);
    for (const k of kids) if (k) e.append(k);
    return e;
  };
  const $s = (q) => document.querySelector(q);
  const WORD = { moving: 'Moving', still: 'Someone still', empty: 'Empty', quiet: 'Quiet', weak: 'Weak link',
    calibrating: 'Calibrating', gone: 'Not heard' };
  const HELP = {
    moving: 'its own sensor (what its buzzer follows) or its line to a router or device sees movement',
    still: 'it saw movement and has been quiet since: someone still there (people don\'t vanish). 15 min after the last movement, or up to an hour while small movements or breathing keep it',
    empty: 'its learned model said nobody was there (history from before 8 Dec 2026)',
    quiet: 'no movement here for 15 minutes or more',
    weak: 'its router answers too rarely or too faintly to judge movement',
    calibrating: 'measuring its quiet level: keep still for about 10 s',
    gone: 'no report reaches the hub: power or range?',
  };
  const SET_NAME = { SENS: 'sensitivity', LEDSET: 'LED', SOUND: 'buzzer', OUT: 'light output', DEVHZ: 'poke rate', POLICY: 'poke policy' };
  const SET_HOW = {
    verified: ['✓', 'the board reports this value itself'],
    done: ['✓', 'the board confirmed it got it'],
    pending: ['…', 'sent, not confirmed yet'],
    failed: ['✗', 'the board never confirmed it'],
    unknown: ['?', 'this board\'s firmware doesn\'t report it (reflash over USB for the check)'],
  };
  const STATE_ORDER = ['moving', 'still', 'empty', 'quiet', 'weak', 'calibrating', 'gone'];
  const WDN = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const zpart = (t) => (typeof zp === 'function' ? zp(t) : (() => { const d = new Date(t * 1000); return { y: d.getFullYear(), mo: d.getMonth() + 1, d: d.getDate(), h: d.getHours(), mi: d.getMinutes(), wd: d.getDay() }; })());
  const dayKey = (t) => { const z = zpart(t); return `${z.y}-${z.mo}-${z.d}`; };
  const dayLabel = (t) => { const z = zpart(t); return `${WDN[z.wd]} ${z.d}`; };
  // whole hours between t0 and t1 in the PC's zone (as the times on hover): [t, hour]
  function hourMarks(t0, t1) {
    const out = [];
    for (let t = Math.ceil(t0 / 1800) * 1800; t <= t1; t += 1800) {
      const z = zpart(t);
      if (z.mi === 0) out.push([t, z.h]);
    }
    return out;
  }
  const hhmm = (t) => (typeof clock === 'function' ? clock(t, true) : new Date(t * 1000).toLocaleTimeString());
  const hl = (h) => (typeof hourLabel === 'function' ? hourLabel(h) : `${String(h).padStart(2, '0')}:00`);
  const span = (s) => (typeof fmtSpan === 'function' ? fmtSpan(s) : `${Math.round(s)} s`);

  function quality(b) {
    if (b.state === 'gone') return { q: 'none', text: 'not heard' };
    const a = b.acks || 0, r = b.router_rssi || -100;
    const q = b.weak || a < 20 || r < -85 ? 'poor' : a >= 60 && r >= -75 ? 'good' : 'fair';
    return { q, text: `${a}/s answers · ${b.router_rssi || '–'} dBm · ${q}` };
  }

  // ------------------------------------------------------------ cards
  // Home's short card: the state, since when, where, and a line only when something is wrong;
  // the evidence is in its hover text, the rest on the Log page and in Settings
  function shortCard(b, s, st) {
    const nowS = Date.now() / 1000;
    const state = s ? s.state : b.state;
    const where = state !== 'moving' ? ''
      : b.where === 'yours' ? 'right by this board'
      : b.where === 'over' ? `away from your boards${b.agree && b.agree.length ? `: by ${b.agree.join(', ')}` : ''}`
      : b.by && b.by.length ? `on its line to ${b.by.join(', ')}` : 'on its line to its router';
    const qv = quality(b);
    const bad = Object.entries(st || {}).filter(([, v]) => v.state === 'failed').map(([k]) => SET_NAME[k] || k);
    const problem = state === 'gone' ? 'not heard: check its power and range'
      : (qv.q === 'poor' || state === 'weak') && b.crowd ? 'weak link to its router: links between boards may be crowding the channel (Settings > Your boards)'
      : qv.q === 'poor' && state !== 'weak' ? 'weak link to its router: movement may be missed'
      : bad.length ? `settings not confirmed: ${bad.join(', ')}`
      : b.reports_cfg === false ? 'older firmware: reflash it over USB' : '';
    const tip = [HELP[state] || '', ...((s && s.why) || []), `router link: ${qv.text}`].filter(Boolean).join('\n');
    return el('div', { className: `sn-card short ${state}`, title: tip },
      el('div', { className: 'sn-top' }, el('b', { textContent: b.name }),
        el('span', { className: `sn-state ${state}`, textContent: WORD[state] || state })),
      el('div', { className: 'muted small', textContent: s && s.since ? `for ${span(nowS - s.since)}${state === 'moving' && s.grade ? ` · ${s.grade}` : ''}` : '' }),
      where ? el('div', { className: 'small sn-where', textContent: where }) : null,
      breath(b) ? el('div', { className: 'small sn-breath', textContent: breath(b) }) : null,
      problem ? el('div', { className: 'small err', textContent: problem }) : null);
  }
  // what keeps someone 'here' on a board now (presence.py): small movements, breathing
  function keptBy(b) {
    const w = (b && b.presence && b.presence.why) || [];
    const parts = [w.includes('small') ? 'small movements' : '', w.includes('breathing') ? 'breathing' : '',
      w.includes('device') ? 'a device in use' : ''].filter(Boolean);
    return parts.length ? `kept by ${parts.join(' and ')}` : '';
  }
  // breathing on its router link: the strongest sign of a still person (shown while it is read)
  function breath(b) {
    if (!b || !['possible', 'clear'].includes(b.breathing) || b.state === 'moving' || b.state === 'gone') return '';
    return `breathing${b.breathing_rate ? ` ~${Math.round(b.breathing_rate)}/min` : ''}${b.breathing === 'possible' ? ' (faint)' : ''}`;
  }

  function card(b, s, st, cmdv) {
    const nowS = Date.now() / 1000;
    const state = s ? s.state : b.state;
    const top = el('div', { className: 'sn-top' },
      el('b', { textContent: b.name }),
      el('span', { className: `sn-state ${state}`, textContent: WORD[state] || state }));
    const conf = s ? el('span', { className: `sn-conf ${s.grade}`, title: 'how sure: sure ≥ 80 %, likely ≥ 55 %, possible below',
      textContent: `${s.grade} ${s.conf}%` }) : null;
    const since = s && s.since ? `since ${hhmm(s.since)} (${span(nowS - s.since)})` : '';
    const lines = [];
    if (s && s.pending && s.pending !== state) lines.push(el('div', { className: 'small muted', textContent: `changing to ${(WORD[s.pending] || s.pending).toLowerCase()}…` }));
    for (const w of ((s && s.why) || []).slice(0, 3)) lines.push(el('div', { className: 'small', textContent: w }));
    if (state === 'moving' && b.near_me) lines.push(el('div', { className: 'small sn-where', textContent: 'right by this board (most of its links react)' }));
    else if (state === 'moving' && b.by && b.by.length) lines.push(el('div', { className: 'small sn-where', textContent: `along: ${b.by.join(', ')}` }));
    const qv = quality(b);
    const wires = (b.wires || []).map((x) => el('span', { className: `ov-wchip ${x.state}`, title: `level ${x.level} (1 = its threshold)`, textContent: x.to }));
    const sets = Object.entries(st || {}).filter(([, v]) => !(b.reports_cfg === false && v.state === 'unknown')).map(([k, v]) => {
      const [mark, how] = SET_HOW[v.state] || SET_HOW.unknown;
      return el('span', { className: `sn-set ${v.state}`, title: `${v.line}: ${how}`, textContent: `${mark} ${SET_NAME[k] || k}` });
    });
    const inflight = cmdv && ['sent', 'queued'].includes(cmdv.state)
      ? el('div', { className: 'small muted', textContent: `sending ${cmdv.what} (${cmdv.age} s)${cmdv.waiting ? ` · ${cmdv.waiting} more waiting` : ''}` }) : null;
    return el('div', { className: `sn-card ${state}`, title: HELP[state] || '' },
      top,
      el('div', { className: 'sn-sub' }, conf, el('span', { className: 'muted small', textContent: since })),
      ...lines,
      wires.length ? el('div', { className: 'ov-wchips' }, ...wires) : null,
      el('div', { className: `small sn-q ${qv.q}`, textContent: `Router link: ${qv.text}${b.via === 'usb' ? ' · on USB' : ''}` }),
      b.crowd && qv.q === 'poor' ? el('div', { className: 'small err', textContent: 'links between boards may be crowding the channel: every board hears every board link (Settings > Your boards; Diagnostics compares on and off)' }) : null,
      b.pokes && b.pokes.length ? el('div', { className: 'small muted', textContent: `pokes: ${b.pokes.join(', ')}` }) : null,
      b.policy ? el('div', { className: 'small sn-policy', textContent: `being brought in line: ${b.policy}` }) : null,
      sets.length || b.reports_cfg === false ? el('div', { className: 'sn-sets' }, ...sets,
        b.reports_cfg === false && b.state !== 'gone' ? el('span', { className: 'sn-set unknown',
          title: 'Older firmware: it doesn\'t report its settings or what each slot pokes, so they can\'t be checked on the board. Reflash it over USB.',
          textContent: '⚠ older firmware' }) : null) : null,
      inflight);
  }

  // Home: one card per board in the classic hero's style (2026-12-09): the state big, how
  // sure, what it is doing (its trained activity), its motion meter against the threshold,
  // its last 12 hours in three numbers, and its own Recalibrate. Built when something in it
  // changes (home.js heroSig); the meter, the durations and the link line are updated in
  // place every second (heroLive), so taps and hover text survive.
  const HERO_STATE = { moving: 'motion', still: 'still', calibrating: 'calibrating', gone: 'gone', weak: 'gone' };
  const ACT_PLAIN = ['empty', 'still', 'moving', 'quiet'];
  function heroAct(b, state, sl) {
    // a trained activity only when it says more than the state word (sleeping, sitting, walked
    // into the bedroom...), and never from a board that isn't heard
    if (state === 'gone' || state === 'calibrating') return null;
    const a = ((sl && sl.acts_now) || {})[b.key.startsWith('sat:') ? b.key.slice(4) : 'hub'];
    return a && !ACT_PLAIN.includes(a.state) ? a : null;
  }
  function heroSig(sl) {                       // what a rebuild is for: not the numbers that tick
    const now = Object.fromEntries(((sl.sensors || {}).now || []).map((s) => [s.key, s]));
    return (sl.bstates || []).map((b) => {
      const s = now[b.key];
      const act = heroAct(b, s ? s.state : b.state, sl);
      return [b.key, b.name, s ? [s.state, s.grade, s.since] : b.state, b.where, b.near_me, b.agree, b.by, b.breathing,
        b.state === 'moving', quality(b).q, b.weak, act && [act.state, act.since]];
    });
  }
  function heroCard(b, s, st, sl) {
    const state = s ? s.state : b.state;
    const short = shortCard(b, s, st);                     // its where / breathing / problem lines
    const extra = [...short.children].slice(2).filter((n) => n.textContent);
    const mac = b.key.startsWith('sat:') ? b.key.slice(4) : null;
    const act = heroAct(b, state, sl);
    const p = b.p || null;
    const learned = b.model && b.learned && p ? `${b.learned} ${p[['empty', 'still', 'moving'].indexOf(b.learned)]}%` : '';
    const mv = periods(sl, 12).filter((e) => e.key === b.key && e.state === 'moving' && e.grade !== 'possible');
    if (state === 'moving' && s && s.since && !mv.some((e) => e.t0 === s.since)) mv.push({ t0: s.since, t1: Date.now() / 1000 });   // now counts too
    const mins = mv.reduce((a, e) => a + Math.max(0, e.t1 - e.t0), 0) / 60;
    const art = el('article', { className: `card hero bh-card ${state}`, dataset: { state: HERO_STATE[state] || 'quiet', key: b.key }, title: HELP[state] || '' },
      el('div', { className: 'bh-name', textContent: b.name }),
      el('div', { className: 'hero-top' }, el('span', { className: 'state-dot' }),
        el('span', { className: 'hero-word bh-word', textContent: (WORD[state] || state).toUpperCase() })),
      el('div', { className: 'hero-sub bh-sub' }),
      ...extra,
      act ? el('div', { className: 'bh-act', title: learned ? `its on-board model: ${learned}` : '' },
        el('span', { className: 'muted', textContent: 'Doing ' }), el('b', { textContent: act.name }),
        el('span', { className: 'muted bh-act-for' })) : null,
      el('div', { className: 'meter', title: 'How close this board is to its motion threshold right now' },
        el('div', { className: 'meter-label' }, el('span', { textContent: 'Motion level' }), el('b', { className: 'bh-lvl' })),
        el('div', { className: 'meter-track' }, el('div', { className: 'meter-fill' }), el('div', { className: 'meter-mark' })),
        el('div', { className: 'meter-scale muted' }, el('span', { textContent: 'quiet' }),
          el('span', { className: 'mark-label', textContent: 'threshold' }), el('span', { textContent: '2×' }))),
      el('div', { className: 'stats3 bh-stats' },
        el('div', { className: 'stat' }, el('b', { textContent: String(mv.length) }), el('span', { textContent: 'moves, 12 h' })),
        el('div', { className: 'stat' }, el('b', { textContent: mins < 10 ? mins.toFixed(1) : String(Math.round(mins)) }), el('span', { textContent: 'min moving' })),
        el('div', { className: 'stat' }, el('b', { className: 'bh-last', dataset: { t: mv.length ? String(Math.max(...mv.map((e) => e.t1))) : '' } }),
          el('span', { textContent: 'last move' }))),
      el('div', { className: 'hero-row bottom bh-foot' },
        el('span', { className: 'small sn-q bh-q' }),
        el('button', { type: 'button', className: 'ghost small bh-graphs', textContent: 'Graphs', title: `${b.name}'s motion score and its other charts`,
          onclick: () => { if (window.Graphs) window.Graphs.open(mac || 'hub'); } }),
        state === 'gone' ? null : el('button', { type: 'button', className: 'ghost small', textContent: 'Recalibrate',
          title: 'Measure its quiet level again: step away for 5 s',
          onclick: () => {
            if (typeof cmd !== 'function' || !window.confirm(`Recalibrate ${b.name}? Step away from it for 5 seconds.`)) return;
            cmd(mac ? { cmd: 'cal', board: mac } : { cmd: 'cal' });
          } })));
    heroLive(art, b, s, act);
    return art;
  }
  // the numbers that tick: how long, the motion level, the last move, the router link
  function heroLive(art, b, s, act) {
    const nowS = Date.now() / 1000;
    const state = s ? s.state : b.state;
    const set = (q, text) => { const n = art.querySelector(q); if (n && n.textContent !== text) n.textContent = text; };
    set('.bh-sub', [s && s.since ? `for ${span(nowS - s.since)}` : '', s && s.grade && state === 'moving' ? `${s.grade} ${s.conf}%` : '',
      state === 'still' ? keptBy(b) : ''].filter(Boolean).join(' · '));
    if (act) set('.bh-act-for', act.since ? ` · ${span(nowS - act.since)}` : '');
    const lvl = typeof b.level === 'number' && state !== 'gone' ? b.level : null;
    const meter = art.querySelector('.meter'), fill = art.querySelector('.meter-fill');
    if (meter) meter.classList.toggle('off', lvl === null);
    if (fill) {
      fill.style.width = `${lvl === null ? 0 : Math.min(100, lvl / 2 * 100)}%`;
      fill.style.background = lvl !== null && lvl >= 1 ? 'var(--motion)' : '';
    }
    set('.bh-lvl', lvl === null ? '–' : lvl >= 1 ? `×${lvl.toFixed(2)} · over` : `${Math.round(lvl * 100)}%`);
    const last = art.querySelector('.bh-last');
    if (last) set('.bh-last', state === 'moving' ? 'now' : last.dataset.t ? `${span(nowS - Number(last.dataset.t))} ago` : '–');
    const qv = quality(b);
    const q = art.querySelector('.bh-q');
    if (q) q.className = `small sn-q bh-q ${qv.q}`;
    set('.bh-q', `Router link: ${qv.text}${b.via === 'usb' ? ' · USB' : ''}`);
  }
  // every second on Home: the cards built last time, given this second's numbers
  function heroTick(box, sl) {
    const now = Object.fromEntries(((sl.sensors || {}).now || []).map((s) => [s.key, s]));
    const bs = Object.fromEntries((sl.bstates || []).map((b) => [b.key, b]));
    for (const art of box.querySelectorAll('.bh-card')) {
      const b = bs[art.dataset.key];
      if (b) heroLive(art, b, now[b.key], heroAct(b, now[b.key] ? now[b.key].state : b.state, sl));
    }
  }

  function cards(sl, opt) {
    const make = opt && opt.compact ? (b, s, st) => heroCard(b, s, st, sl) : card;
    const now = Object.fromEntries(((sl.sensors || {}).now || []).map((s) => [s.key, s]));
    const boards = Object.fromEntries((sl.boards || []).map((b) => [`sat:${b.mac}`, b]));
    return (sl.bstates || []).map((b) => {
      const mac = b.key.startsWith('sat:') ? b.key.slice(4) : null;
      const extra = mac ? boards[b.key] || {} : {};
      const crowd = mac ? extra.crowd : (sl.hub_board || {}).crowd;
      return make(Object.assign({}, b, { pokes: extra.pokes, policy: extra.policy, reports_cfg: mac ? extra.reports_cfg : undefined, crowd }), now[b.key],
        mac ? (sl.sat_settings || {})[mac] : null, mac ? (sl.sat_cmds || {})[mac] : null);
    });
  }

  // ------------------------------------------------------------ the log
  const cache = {};                     // hours -> { at, log } (Home asks for 12 h, the Log page for its range)
  const loading = {};
  let hist = { at: 0, log: [] };
  async function load(hours, force) {
    const c = cache[hours];
    hist = c || { at: 0, log: [] };
    if (loading[hours] || (!force && c && Date.now() - c.at < 60000)) return;
    loading[hours] = true;
    try {
      const r = await fetch(`api/sensors?hours=${hours}`, { headers: { 'X-Ackwave': '1' } });
      if (r.ok) cache[hours] = Object.assign(await r.json(), { at: Date.now() });
    } catch (e) { /* offline: keep the last */ }
    loading[hours] = false;
    hist = cache[hours] || hist;
  }
  function periods(sl, hours) {
    const t0 = Date.now() / 1000 - hours * 3600;
    const seen = new Set();
    const out = [];
    for (const e of [...((sl && sl.sensors && sl.sensors.log) || []), ...(hist.log || [])]) {
      const id = `${e.key}|${e.t0}|${e.state}`;
      if (seen.has(id) || e.t1 < t0) continue;
      seen.add(id); out.push(e);
    }
    return out.sort((a, b) => b.t0 - a.t0);
  }
  // closed periods and the open ones (open: true, up to now): what the episodes are built from
  function allPeriods(sl, hours) {
    const nowS = Date.now() / 1000;
    const open = ((sl && sl.sensors && sl.sensors.now) || []).map((s) => ({ key: s.key, name: s.name, state: s.state, t0: s.since,
      t1: nowS, conf: s.conf, grade: s.grade, by: s.by, where: s.where, open: true }));
    return [...periods(sl, hours), ...open];
  }
  function strips(svgSel, sl, hours) {
    const svg = $s(svgSel);
    if (!svg) return;
    const nowS = Date.now() / 1000, t0 = nowS - hours * 3600;
    const names = new Map();
    for (const b of (sl.bstates || [])) names.set(b.key, b.name);
    const all = periods(sl, hours);
    for (const e of all) if (!names.has(e.key)) names.set(e.key, e.name);
    const keys = [...names.keys()];
    const narrow = (svg.clientWidth || 1000) < 600;      // a phone: fewer units across, so the text stays readable
    const W = narrow ? 500 : 1000, LW = narrow ? 90 : 130, RH = 26, H = keys.length * RH + 22;
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const x = (t) => LW + (W - LW - 10) * (Math.max(t0, Math.min(nowS, t)) - t0) / (nowS - t0);
    const g = sv('g');
    keys.forEach((k, i) => {
      const y = i * RH + 4;
      g.append(sv('text', { x: 4, y: y + 15, class: 'sn-lbl' }, document.createTextNode(names.get(k))));
      g.append(sv('rect', { x: LW, y, width: W - LW - 10, height: RH - 8, class: 'sn-bg' }));
      const open = ((sl.sensors || {}).now || []).filter((s) => s.key === k).map((s) => ({ state: s.state, t0: s.since, t1: nowS, grade: s.grade, conf: s.conf, by: s.by }));
      for (const e of [...all.filter((e) => e.key === k), ...open]) {
        if (e.state === 'quiet') continue;        // the background is quiet
        if (e.state === 'gone' && e.t1 - e.t0 < 5) continue;   // a 1 s 'not heard' blip (the hub busy a moment): noise
        const a = x(e.t0), b = Math.max(x(e.t1), a + 1.5);
        g.append(sv('rect', { x: a, y, width: b - a, height: RH - 8, class: `sn-p ${e.state} ${e.grade || ''}` },
          sv('title', {}, document.createTextNode(`${names.get(k)}: ${(WORD[e.state] || e.state).toLowerCase()} ${hhmm(e.t0)} → ${hhmm(e.t1)} (${span(e.t1 - e.t0)}, ${e.grade || ''} ${e.conf != null ? e.conf + '%' : ''})${e.by && e.by.length ? ' · on ' + e.by.join(', ') : ''}`))));
      }
    });
    const step = (hours <= 6 ? 1 : hours <= 24 ? 3 : hours <= 72 ? 12 : 24) * (narrow ? 2 : 1);
    for (const [t, hr] of hourMarks(t0, nowS)) {
      if (hr % step) continue;
      g.append(sv('line', { x1: x(t), x2: x(t), y1: 0, y2: H - 18, class: 'sn-tick' }));
      g.append(sv('text', { x: x(t), y: H - 4, 'text-anchor': 'middle', class: 'sn-tlbl' }, document.createTextNode(hl(hr))));
    }
    svg.replaceChildren(g);
  }
  function row(e) {
    return el('div', { className: `sn-row ${e.state} ${e.grade || ''}` },
      el('span', { className: 'muted sn-when', textContent: `${hhmm(e.t0)} → ${hhmm(e.t1)}` }),
      el('b', { textContent: e.name }),
      el('span', { className: `sn-state ${e.state}`, textContent: (WORD[e.state] || e.state).toLowerCase() }),
      el('span', { textContent: span(e.t1 - e.t0) }),
      el('span', { className: `sn-conf ${e.grade}`, textContent: `${e.grade} ${e.conf}%` }),
      el('span', { className: 'muted small', textContent: [...(e.by && e.by.length ? [`on ${e.by.join(', ')}`] : []), ...(e.why || []).slice(0, 1)].join(' · ') }));
  }

  // Home: the episodes of the last 12 hours (where and when, whole house), each board's strip folded
  function homeLog(sl) {
    load(12);
    const box = $s('#ep-home-list');
    const sig = JSON.stringify([hist.at, (sl.sensors || {}).log && sl.sensors.log.length && sl.sensors.log[0].t0,
      ((sl.sensors || {}).now || []).map((x) => x.state + x.since), Math.floor(Date.now() / 10000)]);
    if (!box || box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    strips('#sn-home-strips', sl, 12);
    if (!window.Episodes) return;
    const eps = window.Episodes.build(allPeriods(sl, 12), Date.now() / 1000);
    window.Episodes.strip($s('#ep-home-strip'), eps, 12);
    const today = eps.filter((e) => e.t1 >= Date.now() / 1000 - 12 * 3600);
    $s('#ep-home-sum').textContent = today.length ? `${today.length} time${today.length > 1 ? 's' : ''}, ${span(today.reduce((a, e) => a + (e.t1 - e.t0), 0))} in all` : '';
    box.replaceChildren(...(today.length ? today.slice(0, 8).map((e) => window.Episodes.row(e, { ago: true }))
      : [el('p', { className: 'muted', textContent: 'No movement in the last 12 hours (or the log is still filling).' })]));
  }

  const LOG = { hours: 24, key: '', state: 'notquiet' };
  function logPage(sl) {
    if (!sl) return;
    load(LOG.hours);
    wiresChart(LOG.hours);
    routine();
    const all = periods(sl, LOG.hours);
    const keys = new Map((sl.bstates || []).map((b) => [b.key, b.name]));
    for (const e of all) if (!keys.has(e.key)) keys.set(e.key, e.name);   // boards only in the history too
    if (LOG.key && !keys.has(LOG.key)) LOG.key = '';
    const selK = $s('#sn-f-key');
    const ksig = JSON.stringify([...keys]);
    if (selK && selK.dataset.sig !== ksig) {
      selK.dataset.sig = ksig;
      selK.replaceChildren(el('option', { value: '', textContent: 'every board' }),
        ...[...keys].map(([k, n]) => el('option', { value: k, textContent: n })));
      selK.value = LOG.key;
    }
    // the page renders every second: redrawn only when something changed, or every 15 s (the strips
    // move with time) — a redraw drops the hover text and the list's scroll
    const open = ((sl.sensors || {}).now || []).map((x) => `${x.key}:${x.state}:${x.since}`).join();
    const sig = JSON.stringify([hist.at, all.length, all.length && all[0].t0, open, LOG, Math.floor(Date.now() / 15000)]);
    const listBox = $s('#sn-log-list');
    if (listBox.dataset.sig === sig) return;
    listBox.dataset.sig = sig;
    strips('#sn-log-strips', sl, LOG.hours);
    if (window.Episodes) {                            // the episodes: where and when, newest first, by day
      const nowS = Date.now() / 1000;
      const eps = window.Episodes.build(allPeriods(sl, LOG.hours), nowS)
        .filter((e) => e.t1 >= nowS - LOG.hours * 3600 && (!LOG.key || e.boards.has(LOG.key)));
      lastEps = eps;
      window.Episodes.strip($s('#ep-log-strip'), eps, LOG.hours);
      $s('#ep-log-sum').textContent = eps.length ? `· ${eps.length} episode${eps.length > 1 ? 's' : ''}, ${span(eps.reduce((a, e) => a + (e.t1 - e.t0), 0))} of movement` : '';
      const out = [];
      let day = null;
      for (const e of eps.slice(0, 500)) {
        const d = dayLabel(e.t0);
        if (d !== day) { day = d; out.push(el('div', { className: 'ep-day', textContent: d })); }
        out.push(window.Episodes.row(e));
      }
      $s('#ep-log-list').replaceChildren(...(out.length ? out : [el('p', { className: 'muted', textContent: 'No movement in this range.' })]));
    }
    const list = all.filter((e) => !(e.state === 'gone' && e.t1 - e.t0 < 5) && (!LOG.key || e.key === LOG.key)
      && (LOG.state === 'all' || (LOG.state === 'notquiet' ? e.state !== 'quiet' : e.state === LOG.state)));
    const tot = {};
    for (const e of list) tot[e.state] = (tot[e.state] || 0) + (e.t1 - e.t0);
    $s('#sn-log-sum').textContent = STATE_ORDER.filter((s) => tot[s]).map((s) => `${(WORD[s] || s).toLowerCase()} ${span(tot[s])}`).join(' · ') || 'nothing in this range';
    $s('#sn-log-list').replaceChildren(...(list.length ? list.slice(0, 400).map(row) : [el('p', { className: 'muted', textContent: 'Nothing in this range.' })]));
  }
  // ------------------------------------------------------------ where and when: every link
  let wh = { at: 0, hours: 0, data: null }, whLoading = false;
  async function loadWires(hours) {
    if (whLoading || (wh.hours === hours && Date.now() - wh.at < 120000)) return;
    whLoading = true;
    try {
      const r = await fetch(`api/wires?hours=${Math.max(1, hours)}`, { headers: { 'X-Ackwave': '1' } });
      if (r.ok) wh = { at: Date.now(), hours, data: await r.json() };
    } catch (e) { /* keep the last */ }
    whLoading = false;
  }
  function wiresChart(hours) {
    const svg = $s('#sn-wires');
    if (!svg) return;
    loadWires(hours).then(() => drawWires());
    drawWires();
  }
  let whDrawn = -1;
  function drawWires() {
    const svg = $s('#sn-wires'), d = wh.data;
    if (!svg || (d && whDrawn === wh.at)) return;   // drawn once per load (the page renders every second)
    if (d) whDrawn = wh.at;
    if (!d || !d.wires.length) {
      svg.setAttribute('viewBox', '0 0 1000 40');
      svg.replaceChildren(sv('text', { x: 10, y: 24, class: 'sn-tlbl' }, document.createTextNode(d ? 'No link history yet.' : 'Loading the link history… (a few seconds on the Pi)')));
      return;
    }
    const wires = d.wires.filter((w) => w.cells.some((c) => c !== null && c > 0));
    const W = 1000, LW = 250, RH = 13, top = 6;
    const rows = [{ name: 'House (the alert verdict)', cells: d.house || [], house: true }, ...wires.map((w) => ({ name: `${w.board_name} → ${w.far}`, cells: w.cells, board: w.board }))];
    const H = top + rows.length * RH + 24;
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const cw = (W - LW - 10) / d.n;
    const g = sv('g');
    let lastBoard = null;
    rows.forEach((r, i) => {
      const y = top + i * RH;
      if (r.board && r.board !== lastBoard) { g.append(sv('line', { x1: 0, x2: W, y1: y - 0.5, y2: y - 0.5, class: 'sn-wsep' })); lastBoard = r.board; }
      g.append(sv('text', { x: 4, y: y + RH - 3, class: 'sn-tlbl' }, document.createTextNode(r.name.length > 40 ? r.name.slice(0, 39) + '…' : r.name)));
      r.cells.forEach((c, j) => {
        if (c === null) return;
        const x = LW + j * cw;
        const t0 = d.t0 + j * d.bin;
        g.append(sv('rect', { x, y: y + 1, width: Math.max(cw - 0.3, 0.6), height: RH - 2, class: c > 0 ? 'sn-cell' : 'sn-cell none', style: c > 0 ? `opacity:${0.12 + 0.88 * c}` : null },
          sv('title', {}, document.createTextNode(`${r.name} · ${hhmm(t0)}–${hhmm(t0 + d.bin)}: ${Math.round(100 * c)}% of the time above its threshold`))));
      });
    });
    const t1 = d.t0 + d.n * d.bin, hours = (t1 - d.t0) / 3600;
    const step = hours <= 6 ? 1 : hours <= 24 ? 3 : hours <= 72 ? 12 : 24;
    for (const [t, hr] of hourMarks(d.t0 + 1, t1 - 1)) {
      if (hr % step) continue;
      const x = LW + (t - d.t0) / d.bin * cw;
      g.append(sv('line', { x1: x, x2: x, y1: top, y2: H - 18, class: 'sn-tick' }));
      g.append(sv('text', { x, y: H - 5, 'text-anchor': 'middle', class: 'sn-tlbl' },
        document.createTextNode(hr === 0 ? dayLabel(t) : hl(hr))));
    }
    svg.replaceChildren(g);
  }

  // ------------------------------------------------------------ routine: hour x day per board
  const rt = { at: 0, data: null, loading: false };
  async function routine() {
    const box = $s('#sn-routine');
    if (!box) return;
    if (Date.now() - rt.at > 600000 && !rt.loading) {
      rt.loading = true;
      try {
        const r = await fetch('api/timeline?hours=168', { headers: { 'X-Ackwave': '1' } });
        if (!r.ok) throw new Error(String(r.status));
        rt.data = await r.json();
        rt.at = Date.now();
      } catch (e) {
        rt.at = Date.now() - 540000;               // try again in a minute
        if (!rt.data) box.replaceChildren(el('p', { className: 'muted', textContent: "Couldn't load the last 7 days; trying again in a minute." }));
      }
      rt.loading = false;
    }
    const d = rt.data;
    if (!d || !Array.isArray(d.lanes) || box.dataset.drawn === String(rt.at)) return;
    box.dataset.drawn = String(rt.at);
    const lanes = d.lanes.filter((l) => l.key === 'house' || l.key === 'board' || (l.key.startsWith('sat:') && !l.key.includes('>')));
    // the last 7 days as the PC's clock counts them (a DST day has 23 or 25 hours)
    const days = [];
    for (let t = d.t1; days.length < 7 && t > d.t1 - 8 * 86400; t -= 3600) {
      const k = dayKey(t);
      if (!days.some((x) => x.k === k)) days.unshift({ k, t });
    }
    const label = (l) => (l.key === 'board' ? 'Hub' : l.name);
    box.replaceChildren(...lanes.map((l) => {
      const m = days.map(() => new Array(24).fill(0));
      for (const [a, b, k] of d.spans) {
        if (k !== l.key) continue;
        for (let t = a; t < b;) {
          const e = Math.min(b, (Math.floor(t / 900) + 1) * 900);   // quarter hours: right in half-hour zones too
          const z = zpart(t), di = days.findIndex((x) => x.k === `${z.y}-${z.mo}-${z.d}`);
          if (di >= 0) m[di][z.h] += (e - t) / 60;
          t = e;
        }
      }
      const W = 330, LW = 46, cw = (W - LW) / 24, rh = 14, H = days.length * rh + 16;
      const svg = sv('svg', { viewBox: `0 0 ${W} ${H}`, class: 'sn-strips' });
      m.forEach((row, i) => {
        svg.append(sv('text', { x: 0, y: i * rh + 11, class: 'sn-tlbl' }, document.createTextNode(dayLabel(days[i].t))));
        row.forEach((mins, h) => svg.append(sv('rect', { x: LW + h * cw, y: i * rh, width: cw - 1, height: rh - 2, class: mins > 0.05 ? 'sn-cell' : 'sn-cell none',
          style: mins > 0.05 ? `opacity:${0.15 + 0.85 * Math.min(1, mins / 20)}` : null },
          sv('title', {}, document.createTextNode(`${label(l)}, ${dayLabel(days[i].t)} ${hl(h)}: ${Math.round(mins)} min of movement`)))));
      });
      for (const h of [0, 6, 12, 18]) svg.append(sv('text', { x: LW + h * cw, y: H - 2, class: 'sn-tlbl' }, document.createTextNode(hl(h))));
      return el('div', {}, el('h3', { textContent: label(l) }), svg);
    }));
  }

  let lastEps = [];
  function exportCsv() {                              // the episodes on screen, as a file the operator keeps
    const q = (v) => `"${String(v).replace(/"/g, '""')}"`;
    const iso = (t) => new Date(t * 1000).toISOString();
    const rows = [['start', 'end', 'seconds', 'where', 'kind', 'boards', 'how_sure', 'confidence_pct'],
      ...lastEps.map((e) => [iso(e.t0), e.open ? '' : iso(e.t1), Math.round(e.t1 - e.t0), e.text, e.kind, e.names.join('; '), e.grade, e.conf])];
    const blob = new Blob([rows.map((r) => r.map(q).join(',')).join('\n') + '\n'], { type: 'text/csv' });
    const a = el('a', { href: URL.createObjectURL(blob), download: `ackwave-episodes-${new Date().toISOString().slice(0, 16).replace(':', '')}.csv` });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
  function bindLog() {
    const h = $s('#sn-f-hours'), k = $s('#sn-f-key'), st = $s('#sn-f-state');
    if (!h || h.dataset.bound) return;
    h.dataset.bound = '1';
    $s('#ep-export').onclick = exportCsv;
    h.onchange = () => { LOG.hours = Number(h.value) || 24; load(LOG.hours).then(() => logPage(slow)); };
    k.onchange = () => { LOG.key = k.value; logPage(slow); };
    st.onchange = () => { LOG.state = st.value; logPage(slow); };
  }

  window.Sensors = { cards, heroSig, heroTick, homeLog, logPage, bindLog, quality, allPeriods, load, breath };
}());
