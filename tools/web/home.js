/* Home: the whole house at a glance, with no map to set up.
   - one sentence: by your boards, away from them (routers / between), or quiet
   - a card per board: ONE state (moving / someone still / empty / quiet), from
     everything that board has (its verdict, every wire, its learned model,
     breathing), so a card never says 'still' while one of its wires moves
   - the web: every wire between your boards and the routers / devices, lit
     where the movement is along it (wires.py: from which wires share an end)
   - alerts: rules by board (one, some, all), where, and what they do
   Uses app.js's helpers (el, cmd, fmtSpan, slow). Text only, never markup: names come
   from the network. */
(function () {
  'use strict';
  const SVG = 'http://www.w3.org/2000/svg';
  const sv = (tag, attrs = {}, ...kids) => {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, v);
    for (const k of kids) if (k) e.append(k);
    return e;
  };
  const $h = (s) => document.querySelector(s);
  const WORD = { moving: 'Moving', still: 'Someone still', empty: 'Empty', quiet: 'Quiet', calibrating: 'Calibrating', gone: 'Not heard' };
  const HELP = {
    moving: 'someone moving on one of the lines this board listens along',
    still: 'someone there, not moving (learned model or breathing)',
    empty: 'its learned model says nobody is there',
    quiet: 'no movement; no learned model to say whether someone is there',
    calibrating: 'measuring the quiet level: keep still for ~10 s',
    gone: 'no report reaches the hub: power, range?',
  };
  let editing = null;                  // the rule being edited (a copy), or null

  // ---------------------------------------------------------------- headline
  function renderHead(w, bs) {
    const box = $h('#ov-head');
    const side = w ? w.side : 'quiet';
    box.className = `card ov-head ${side}`;
    const moving = bs.filter((b) => b.state === 'moving');
    const sub = !w ? 'waiting for the boards…'
      : w.words.length ? w.words[0].text
      : moving.length ? `${moving.map((b) => b.name).join(', ')} moving`
      : `${bs.filter((b) => b.state !== 'gone').length} of ${bs.length} boards reporting`;
    box.replaceChildren(
      el('div', { className: 'ov-head-dot' }),
      el('div', {}, el('div', { className: 'ov-head-text', textContent: w ? w.headline : 'Starting…' }),
        el('div', { className: 'ov-head-sub', textContent: sub })),
      el('div', { className: 'ov-head-more' }, ...((w && w.words.slice(1, 4)) || []).map((x) => el('div', { textContent: x.text }))));
  }

  // ---------------------------------------------------------------- places
  // One tile per alert that is on: the places you named ('Target house', 'Your house'),
  // movement now or quiet, the last movement and today's count (triggers.py's history)
  function renderPlaces(R, bs) {
    const box = $h('#ov-places');
    renderTrips(R);
    const list = ((R && R.list) || []).filter((r) => r.on && !r.wire);
    box.hidden = !list.length;
    $h('#ov-head').hidden = !!list.length;               // the places say it: no second headline
    document.body.classList.toggle('home-head', !list.length);   // ...and the top bar's verdict shows instead
    if (!list.length) { box.replaceChildren(); return; }
    const sig = JSON.stringify([list, R.state, plugName, bs.map((b) => [b.key, b.name]), Math.floor(Date.now() / 5000)]);
    if (box.dataset.sig === sig) return;                  // rebuilt only on a change (and every 5 s): hover text stays
    box.dataset.sig = sig;
    const names = Object.fromEntries(bs.map((b) => [b.key, b.name]));
    const nowS = Date.now() / 1000;
    const ago = (t) => (nowS - t < 60 ? 'just now' : `${fmtSpan(nowS - t)} ago`);
    box.replaceChildren(...list.map((r) => {
      const st = (R.state || {})[r.id] || {};
      const by = (st.boards || []).map((k) => names[k] || k);
      // a place that moved under 30 s ago says so, in amber, instead of flicking to Quiet between steps
      const recent = !st.on && st.last_end && nowS - st.last_end < 30;
      const main = st.on ? 'Movement now' : recent ? 'Just moved' : 'Quiet';
      const sub = st.on ? `for ${fmtSpan(nowS - (st.since || nowS))}${by.length ? ` · seen by ${by.join(', ')}` : ''}`
        : st.last_end ? `last movement ${clock(st.last_start || st.last_end, true)} · ${ago(st.last_end)}`
        : 'no movement since the dashboard started';
      const n = st.n_today || 0;
      const today = n ? `today: ${n} time${n > 1 ? 's' : ''}, ${fmtSpan(st.secs_today || 0)} in all` : 'nothing today';
      const does = [r.notify && 'phone', r.light && plugName, r.buzz && 'buzzer'].filter(Boolean);
      return el('div', { className: `card ov-place ${st.on ? 'on' : recent ? 'recent' : 'quiet'}`, title: ruleText(r, names) },
        el('div', { className: 'ov-place-name', textContent: r.name }),
        el('div', { className: 'ov-place-main' }, el('span', { className: 'ov-head-dot' }), el('span', { textContent: main })),
        el('div', { className: 'ov-place-sub', textContent: sub }),
        el('div', { className: 'ov-place-today muted small', textContent: today + (does.length ? ` · alerts: ${does.join(', ')}` : ' · no alert action') }));
    }));
  }

  // ---------------------------------------------------------------- tripwires
  // One row per tripwire (a rule on one line): crossed now / just now / quiet / the line
  // isn't answering, when it was last crossed, today's crossings and where in the day
  const lineName = (wire) => {
    const ends = (slow && slow.wires && slow.wires.ends) || {};
    const nm = (e) => (ends[e] && ends[e].name) || (e === 'hub' ? 'Hub' : e.replace(/^(sat|r):/, '').slice(-5));
    return wire.map(nm).join(' – ');
  };
  const lineState = (wire) => {
    const w = ((slow && slow.wires && slow.wires.wires) || []).find((x) => [x.a, x.b].sort().join('|') === [...wire].sort().join('|'));
    return w ? w.state : null;
  };
  function strip(times, nowS) {                     // the last 24 h, a tick per crossing
    const W = 480, H = 26, t0 = nowS - 86400;
    const kids = [sv('rect', { x: 0, y: 2, width: W, height: 16, rx: 3, class: 'bg' })];
    for (const t of times || []) {
      if (t < t0) continue;
      const x = ((t - t0) / 86400) * W;
      kids.push(sv('line', { x1: x, x2: x, y1: 3, y2: 17, class: 'tick' }, sv('title', {}, document.createTextNode(clock(t, true)))));
    }
    for (const h of [6, 12, 18]) {                   // hour labels, from now back
      const x = W - (h * 3600 / 86400) * W;
      kids.push(sv('text', { x, y: 25, 'text-anchor': 'middle' }, document.createTextNode(`${h} h ago`)));
    }
    kids.push(sv('line', { x1: W - 1, x2: W - 1, y1: 0, y2: 20, class: 'now' }));
    return sv('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', class: 'ov-strip', role: 'img',
      'aria-label': `${(times || []).filter((t) => t >= t0).length} crossings in the last 24 hours` }, ...kids);
  }
  function renderTrips(R) {
    const box = $h('#ov-trips');
    const list = ((R && R.list) || []).filter((r) => r.on && r.wire);
    box.hidden = !list.length;
    if (!list.length) { box.replaceChildren(); return; }
    const nowS = Date.now() / 1000;
    const rows = list.map((r) => {
      const st = (R.state || {})[r.id] || {}, ls = lineState(r.wire);
      const recent = !st.on && st.last_start && nowS - (st.last_end || st.last_start) < 30;
      const cls = st.on ? 'on' : ls === null || ls === 'off' ? 'off' : recent ? 'recent' : 'quiet';
      const word = st.on ? 'Crossed now' : cls === 'off' ? (ls === null ? 'Line not reported' : 'Line not answering') : recent ? 'Just crossed' : 'Quiet';
      const last = st.last_start ? `last ${clock(st.last_start, true)} · ${nowS - st.last_start < 60 ? 'just now' : `${fmtSpan(nowS - st.last_start)} ago`}` : 'not crossed yet';
      const n = st.n_today || 0;
      const does = [r.notify && 'phone', r.light && plugName, r.buzz && 'buzzer'].filter(Boolean);
      return [cls, el('div', { className: `ov-trip ${cls}`, title: `${lineName(r.wire)} · alerts: ${does.join(', ') || 'none (just counted)'}` },
        el('span', { className: 'ov-head-dot' }),
        el('div', { className: 'ov-trip-name' }, el('b', { textContent: r.name }), el('span', { className: 'muted small', textContent: lineName(r.wire) })),
        el('div', {}, el('div', { className: 'ov-trip-state', textContent: word }),
          el('div', { className: 'muted small', textContent: `${last} · today ${n}×` })),
        strip(st.times, nowS))];
    });
    const sig = JSON.stringify([list, rows.map((x) => x[0]), list.map((r) => ((R.state || {})[r.id] || {}).n_today), Math.floor(nowS / 30)]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(
      el('div', { className: 'card-head' }, el('h2', {}, document.createTextNode('Tripwires '),
        el('span', { className: 'muted small', textContent: 'a line between two ends, lit when someone crosses it' })),
        el('a', { href: '#/settings', className: 'muted small', textContent: 'Add or change' })),
      ...rows.map((x) => x[1]));
  }

  // ---------------------------------------------------------------- boards
  function boardCard(b) {
    const nowS = Date.now() / 1000;
    const lines = [];
    if (b.state === 'moving') {
      lines.push(b.where === 'yours' ? 'right by this board'
        : b.where === 'over' ? `away from your boards: by ${b.agree && b.agree.length ? b.agree.join(', ') : 'a router or device'}`
        : b.by.length ? `on its line to ${b.by.join(', ')} (where along it: unclear)` : 'on its line to its router (where along it: unclear)');
    }
    const p = b.p || [0, 0, 0];
    const tech = b.model ? `learned model: ${b.learned} (empty ${p[0]}% · still ${p[1]}% · moving ${p[2]}%)` : 'no learned model on this board';
    if (b.breathing && b.breathing !== 'none') lines.push(`breathing seen (${b.breathing})`);
    const wires = (b.wires || []).map((x) => el('span', { className: `ov-wchip ${x.state}`, title: `level ${x.level} (1 = its threshold)`, textContent: x.to }));
    const r = b.router_rssi;
    const sig = b.weak || (r && r < -80) ? 'weak' : r && r < -67 ? 'fair' : 'good';
    const health = b.state === 'gone' ? 'not heard: check its power' : `signal ${sig}${b.via === 'usb' ? ' · on USB' : ''}`;
    const healthTip = b.state === 'gone' ? '' : `${b.acks}/s from its router · ${r || '–'} dBm · ${tech}`;
    return el('div', { className: `ov-board ${b.state}`, title: HELP[b.state] || '' },
      el('div', { className: 'ov-board-top' },
        el('b', { textContent: b.name }),
        el('span', { className: 'ov-state', textContent: WORD[b.state] || b.state })),
      el('div', { className: 'ov-since muted small', textContent: b.since ? `for ${fmtSpan(nowS - b.since)}` : '' }),
      ...lines.map((t) => el('div', { className: 'small', textContent: t })),
      wires.length ? el('div', { className: 'ov-wchips' }, ...wires) : null,
      el('div', { className: 'muted small ov-health', textContent: health, title: healthTip }));
  }

  // ---------------------------------------------------------------- the web
  // Boards along the bottom (your side), the routers and devices along the top
  // (over there), each far end above the boards that reach it (fewest crossings).
  // Nothing has to be placed: this is the wires and what they share, not a map.
  // On a phone it turns sideways: boards in a column on the left, far ends on the right.
  function layout(w, bs, narrow) {
    const ends = w.ends || {};
    const boards = bs.map((b) => b.key).filter((k) => ends[k] || bs.length);
    const far = Object.keys(ends).filter((k) => (ends[k] || {}).kind !== 'board');
    const n = Math.max(boards.length, far.length, 1);
    const W = narrow ? Math.max(500, n * 90) : 1000, bx = new Map(), fx = new Map();
    boards.forEach((k, i) => bx.set(k, (i + 0.5) * W / Math.max(1, boards.length)));
    const bary = (k) => {
      const xs = w.wires.filter((x) => x.a === k || x.b === k).map((x) => bx.get(x.a === k ? x.b : x.a)).filter((v) => v !== undefined);
      return xs.length ? xs.reduce((s, v) => s + v, 0) / xs.length : W / 2;
    };
    far.sort((a, b) => bary(a) - bary(b) || a.localeCompare(b));
    far.forEach((k, i) => fx.set(k, (i + 0.5) * W / Math.max(1, far.length)));
    if (narrow) {                                  // x along the list becomes y; boards left, far ends right
      const pos = (k) => (bx.has(k) ? [170, bx.get(k)] : fx.has(k) ? [330, fx.get(k)] : null);
      return { W: 500, H: W, pos, boards, far, narrow };
    }
    const pos = (k) => (bx.has(k) ? [bx.get(k), 330] : fx.has(k) ? [fx.get(k), 70] : null);
    return { W, H: 420, pos, boards, far, narrow };
  }
  function renderWeb(w, bs) {
    const svg = $h('#ov-web');
    if (!w || !w.wires.length) {
      svg.replaceChildren(sv('text', { x: 500, y: 210, 'text-anchor': 'middle', class: 'ov-empty' },
        document.createTextNode(bs.length ? 'No wires yet: the boards report their links every few seconds' : 'Waiting for the boards…')));
      return;
    }
    const L = layout(w, bs, (svg.parentElement && svg.parentElement.clientWidth || 1000) < 620);
    const g = sv('g');
    const bstate = Object.fromEntries(bs.map((b) => [b.key, b]));
    const nowS = Date.now() / 1000;
    for (const x of w.wires) {
      const p = L.pos(x.a), q = L.pos(x.b);
      if (!p || !q) continue;
      const lit = x.state === 'moving' ? 1 : x.state === 'recent' ? Math.max(0.25, 1 - (x.ago || 0) / 6) : 0;
      // two boards: an arc below them (your side); else a straight wire up
      const both = (w.ends[x.a] || {}).kind === 'board' && (w.ends[x.b] || {}).kind === 'board';
      const d = !both ? `M${p[0]},${p[1]} L${q[0]},${q[1]}`
        : L.narrow ? `M${p[0]},${p[1]} Q${p[0] - 70},${(p[1] + q[1]) / 2} ${q[0]},${q[1]}`
        : `M${p[0]},${p[1]} Q${(p[0] + q[0]) / 2},${p[1] + 80} ${q[0]},${q[1]}`;
      g.append(sv('path', { d, class: `ov-wire ${x.state}${both ? ' side' : ''}`, style: lit ? `opacity:${0.35 + 0.65 * lit}` : null },
        sv('title', {}, document.createTextNode(`${(w.ends[x.a] || {}).name} – ${(w.ends[x.b] || {}).name}: ${x.state}, level ${x.level}`))));
      const hit = sv('path', { d, class: 'ov-wire-hit' }, sv('title', {}, document.createTextNode('Tap to make this line a tripwire')));
      hit.addEventListener('click', () => addTrip([x.a, x.b]));
      g.append(hit);
      if (lit && x.span && !both) {             // where on the wire: that stretch glows
        const [s0, s1] = x.span, at = (t) => [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t];
        const A = at(s0), B = at(s1);
        g.append(sv('line', { x1: A[0], y1: A[1], x2: B[0], y2: B[1], class: 'ov-span', style: `opacity:${lit}` }));
      }
    }
    for (const k of L.far) {
      const e = w.ends[k] || {}, [x, y] = L.pos(k);
      const grp = sv('g', { class: `ov-end ${e.kind}${e.hot ? ' hot' : ''}` });
      if (e.hot) grp.append(sv('circle', { cx: x, cy: y, r: 22, class: 'ov-halo' }));
      grp.append(e.kind === 'router' ? sv('circle', { cx: x, cy: y, r: 11 })
        : sv('rect', { x: x - 8, y: y - 8, width: 16, height: 16, rx: 3, transform: `rotate(45 ${x} ${y})` }));
      grp.append(L.narrow ? sv('text', { x: x + 18, y: y + 5, 'text-anchor': 'start' }, document.createTextNode(e.name || k))
        : sv('text', { x, y: y - 20, 'text-anchor': 'middle' }, document.createTextNode(e.name || k)));
      g.append(grp);
    }
    for (const k of L.boards) {
      const b = bstate[k] || {}, e = w.ends[k] || {}, p = L.pos(k);
      if (!p) continue;
      const [x, y] = p;
      const grp = sv('g', { class: `ov-end board ${b.state || ''}${e.hot ? ' hot' : ''}` });
      if (e.hot || b.state === 'moving') grp.append(sv('circle', { cx: x, cy: y, r: 26, class: 'ov-halo' }));
      grp.append(sv('rect', { x: x - 15, y: y - 15, width: 30, height: 30, rx: 7 }));
      const tx = L.narrow ? x - 22 : x, ty = L.narrow ? y - 2 : y + 34, anc = L.narrow ? 'end' : 'middle';
      grp.append(sv('text', { x: tx, y: ty, 'text-anchor': anc, class: 'nm' }, document.createTextNode(b.name || e.name || k)));
      grp.append(sv('text', { x: tx, y: ty + 17, 'text-anchor': anc, class: 'st' },
        document.createTextNode((WORD[b.state] || '') + (b.since && b.state === 'moving' ? '' : b.since ? ` · ${fmtSpan(nowS - b.since)}` : ''))));
      g.append(grp);
    }
    if (L.narrow) {
      g.append(sv('text', { x: 8, y: 16, class: 'ov-lab' }, document.createTextNode('your boards')));
      g.append(sv('text', { x: 492, y: 16, class: 'ov-lab', 'text-anchor': 'end' }, document.createTextNode('over there')));
    } else {
      g.append(sv('text', { x: 8, y: 22, class: 'ov-lab' }, document.createTextNode('over there: routers and devices')));
      g.append(sv('text', { x: 8, y: 410, class: 'ov-lab' }, document.createTextNode('your boards')));
    }
    svg.setAttribute('viewBox', `0 0 ${L.W} ${L.H}`);
    svg.replaceChildren(g);
  }

  // ---------------------------------------------------------------- alerts
  // from the web of wires: this line becomes a tripwire, in the editor (Settings), no
  // browser prompt (Home Assistant's phone app may block those)
  function addTrip(wire) {
    const R = slow && slow.rules, list = (R && R.list) || [];
    const key = [...wire].sort().join('|');
    const had = list.find((r) => r.wire && [...r.wire].sort().join('|') === key);
    editing = had ? { ...had, wire: [...had.wire] } : { id: null, name: '', wire: [...wire].sort(), notify: false, light: false, buzz: false, on: true };
    location.hash = '#/settings';
    renderEditor((slow && slow.bstates) || [], list);
    const box = $h('#ov-editor');
    if (box && box.scrollIntoView) box.scrollIntoView({ block: 'center' });
  }
  // every line the boards report, board-to-board first: the choices for a tripwire
  function lineChoices() {
    const w = (slow && slow.wires) || {}, ends = w.ends || {};
    const kind = (e) => (ends[e] || {}).kind;
    return (w.wires || []).map((x) => ({ wire: [x.a, x.b].sort(), name: lineName([x.a, x.b]),
      both: kind(x.a) === 'board' && kind(x.b) === 'board', state: x.state }))
      .sort((p, q) => (q.both - p.both) || p.name.localeCompare(q.name));
  }
  const needText = (r, n) => (r.need === 'all' ? (n > 1 ? `all ${n} of them` : '') : r.need === 'any' ? (n > 1 ? 'any of them' : '') : `at least ${r.need}`);
  const sureText = { possible: 'any hint of movement (more false alarms)', likely: 'likely movement (recommended)', sure: 'only sure movement (may miss small moves)' };
  const whereText = { any: 'anywhere', over: 'away from your boards (by the routers and devices, never while someone is right by a board)', yours: 'right by your boards' };
  function ruleText(r, names) {
    if (r.wire) return `tripwire: the line ${lineName(r.wire)} · each crossing counts`;
    const who = r.boards.length ? r.boards.map((k) => names[k] || k).join(', ') : 'any board';
    const nt = needText(r, r.boards.length);
    return `${who}${nt ? ` · ${nt}` : ''} · ${whereText[r.where]} · ${sureText[r.sure || 'likely']}`;
  }
  async function saveRules(list) {             // refused: the rows are drawn again from the Pi's list (a flipped switch flips back)
    if (!(await cmd({ cmd: 'rules', rules: list }))) { const b = $h('#ov-rules'); if (b) delete b.dataset.sig; }
  }
  let plugName = 'the smart plug';
  function renderRules(R, bs) {
    const box = $h('#ov-rules');
    if (!R) return;
    plugName = R.light_name || 'the smart plug';
    const names = Object.fromEntries(bs.map((b) => [b.key, b.name]));
    const list = R.list || [];
    const rows = list.map((r, i) => {
      const st = (R.state || {})[r.id] || {};
      const flip = (k) => { const c = list.map((x) => ({ ...x })); c[i][k] = !c[i][k]; saveRules(c); };
      const act = (k, label, ready) => el('button', { type: 'button', className: `ov-act${r[k] ? ' on' : ''}`, title: ready === false ? `${label}: set it up in Settings first` : label,
        textContent: label + (ready === false && r[k] ? ' (off in Settings)' : ''), onclick: () => flip(k) });
      return el('div', { className: `ov-rule${st.on ? ' firing' : ''}${r.on ? '' : ' off'}` },
        el('label', { className: 'switch inline' }, el('input', { type: 'checkbox', checked: r.on, onchange: () => flip('on') }),
          el('span', { className: 'track' }, el('span', { className: 'knob' }))),
        el('div', { className: 'ov-rule-main' }, el('b', { textContent: r.name + (st.on ? ' · ON now' : '') }),
          el('div', { className: 'muted small', textContent: ruleText(r, names) })),
        el('div', { className: 'ov-acts' }, act('notify', 'Phone', R.notify_ready), act('light', R.light_name || 'Smart plug', R.light_ready), act('buzz', 'Board LED + buzzer')),
        el('button', { type: 'button', className: 'ghost small', textContent: 'Edit', onclick: () => { editing = { ...r, boards: [...r.boards], wire: r.wire ? [...r.wire] : undefined }; renderEditor(bs, list); } }),
        el('button', { type: 'button', className: 'ghost small', textContent: '✕', title: 'Delete this alert',
          onclick: () => { if (confirm(`Delete the alert '${r.name}'?`)) saveRules(list.filter((x) => x.id !== r.id)); } }));
    });
    const add = el('button', { type: 'button', textContent: '+ Add an alert', onclick: () => {
      editing = { id: null, name: '', boards: [], need: 'any', where: 'any', sure: 'likely', notify: true, light: false, buzz: false, on: true };
      renderEditor(bs, list);
    } });
    const addT = el('button', { type: 'button', className: 'ghost', textContent: '+ Add a tripwire', onclick: () => window.Overview.newTrip() });
    const sig = JSON.stringify([list, R.state, R.notify_ready, R.light_ready, R.light_name, bs.map((b) => [b.key, b.name])]);
    if (box.dataset.sig === sig) return;        // a tap on a button being replaced is lost (phones)
    box.dataset.sig = sig;
    box.replaceChildren(...(rows.length ? rows : [el('p', { className: 'muted', textContent: 'No alerts: nothing notifies you or switches the smart plug.' })]),
      el('div', { className: 'dlg-tools' }, add, addT));
  }
  function renderEditor(bs, list) {
    const box = $h('#ov-editor');
    if (!editing) { box.hidden = true; box.replaceChildren(); return; }
    const r = editing;
    box.hidden = false;
    if (r.wire !== undefined) {                     // a tripwire: a name, one line, what it does
      const c = lineChoices();
      const cur = r.wire ? [...r.wire].sort().join('|') : '';
      if (r.wire && !c.some((x) => x.wire.join('|') === cur)) c.unshift({ wire: [...r.wire].sort(), name: `${lineName(r.wire)} (not reported now)`, both: false });
      const s = el('select', { onchange: (e) => { r.wire = e.target.value.split('|'); } });
      for (const x of c) s.append(el('option', { value: x.wire.join('|'), textContent: `${x.name}${x.both ? ' (between two boards)' : ''}`, selected: x.wire.join('|') === cur }));
      box.replaceChildren(
        el('h3', { textContent: r.id ? 'Edit tripwire' : 'New tripwire' }),
        el('label', { className: 'field' }, el('span', { textContent: 'Name' }),
          el('input', { type: 'text', value: r.name, maxLength: 40, placeholder: 'e.g. Hallway', oninput: (e) => { r.name = e.target.value; } })),
        c.length ? el('label', { className: 'field' }, el('span', { textContent: 'The line (crossing it counts)' }), s)
          : el('p', { className: 'muted', textContent: 'No lines reported yet: the boards report their links every few seconds.' }),
        el('p', { className: 'muted small', textContent: 'A line between two boards is the best tripwire: it lights when someone walks between them. Every crossing is counted on Home; tick below to be told too.' }),
        el('div', { className: 'ov-ed-acts' }, ...[['notify', 'Phone notification'], ['light', `Switch ${plugName}`], ['buzz', "Hub's LED + buzzer"]].map(([k, t]) =>
          el('label', {}, el('input', { type: 'checkbox', checked: r[k], onchange: (e) => { r[k] = e.target.checked; } }), el('span', { textContent: t })))),
        el('div', { className: 'ov-ed-btns' },
          el('button', { type: 'button', textContent: 'Save', disabled: !c.length, onclick: async () => {
            const out = list.map((x) => ({ ...x }));
            const i = out.findIndex((x) => x.id === r.id);
            const rule = { id: r.id || `t${Date.now() % 1e9}`, name: r.name.trim() || 'Tripwire', wire: r.wire, notify: r.notify, light: r.light, buzz: r.buzz, on: r.on };
            if (i >= 0) out[i] = rule; else out.push(rule);
            if (await cmd({ cmd: 'rules', rules: out })) { editing = null; renderEditor(bs, list); }
          } }),
          el('button', { type: 'button', className: 'ghost', textContent: 'Cancel', onclick: () => { editing = null; renderEditor(bs, list); } })));
      return;
    }
    const boardsBox = el('div', { className: 'ov-ed-boards' }, ...bs.map((b) => el('label', {},
      el('input', { type: 'checkbox', checked: r.boards.includes(b.key), onchange: (e) => {
        r.boards = e.target.checked ? [...new Set([...r.boards, b.key])] : r.boards.filter((k) => k !== b.key);
      } }), el('span', { textContent: b.name }))));
    const sel = (opts, cur, on) => {
      const s = el('select', { onchange: (e) => on(e.target.value) });
      for (const [v, t] of opts) s.append(el('option', { value: v, textContent: t, selected: String(cur) === String(v) }));
      return s;
    };
    const needOpts = [['any', 'any one of them'], ['all', 'all of them (within 3 s)'], ...[2, 3, 4].filter((n) => n <= Math.max(2, (r.boards && r.boards.length) || bs.length)).map((n) => [n, `at least ${n}`])];   // never more than the boards it watches
    box.replaceChildren(
      el('h3', { textContent: r.id ? 'Edit alert' : 'New alert' }),
      el('label', { className: 'field' }, el('span', { textContent: 'Name' }),
        el('input', { type: 'text', value: r.name, maxLength: 40, placeholder: 'e.g. Guest house', oninput: (e) => { r.name = e.target.value; } })),
      el('div', { className: 'field' }, el('span', { textContent: 'Boards (none ticked = any board)' }), boardsBox),
      el('label', { className: 'field' }, el('span', { textContent: 'How many must see it' }), sel(needOpts, r.need, (v) => { r.need = /^\d+$/.test(v) ? Number(v) : v; })),
      el('label', { className: 'field' }, el('span', { textContent: 'Where' }), sel(Object.entries(whereText), r.where, (v) => { r.where = v; })),
      el('label', { className: 'field' }, el('span', { textContent: 'How sure' }), sel(Object.entries(sureText), r.sure || 'likely', (v) => { r.sure = v; })),
      el('div', { className: 'ov-ed-acts' }, ...[['notify', 'Phone notification'], ['light', `Switch ${plugName}`], ['buzz', "Hub's LED + buzzer"]].map(([k, t]) =>
        el('label', {}, el('input', { type: 'checkbox', checked: r[k], onchange: (e) => { r[k] = e.target.checked; } }), el('span', { textContent: t })))),
      el('div', { className: 'ov-ed-btns' },
        el('button', { type: 'button', textContent: 'Save', onclick: async () => {
          const out = list.map((x) => ({ ...x }));
          const i = out.findIndex((x) => x.id === r.id);
          const rule = { ...r, name: r.name.trim() || 'Alert', id: r.id || `r${Date.now() % 1e9}` };
          if (i >= 0) out[i] = rule; else out.push(rule);
          if (await cmd({ cmd: 'rules', rules: out })) { editing = null; renderEditor(bs, list); }
        } }),
        el('button', { type: 'button', className: 'ghost', textContent: 'Cancel', onclick: () => { editing = null; renderEditor(bs, list); } })));
  }

  // ---------------------------------------------------------------- recent
  function renderRecent(evs) {
    const box = $h('#ov-recent');
    // alerts that fired and problems (a board not heard, a setting refused): the movement itself is in the log above
    const keep = (evs || []).filter((e) => e.type === 'automation' || (e.type === 'health' && e.important)
      || (e.type === 'sensor' && /not heard/.test(e.text))).slice(-10).reverse();
    box.replaceChildren(...(keep.length ? keep.map((e) => el('div', { className: `ov-ev ${e.type}${e.important ? ' imp' : ''}` },
      el('span', { className: 'muted', textContent: clock(e.t, true) }), el('span', { textContent: e.text })))
      : [el('p', { className: 'muted', textContent: 'No alerts or problems since the dashboard started.' })]));
  }

  window.Overview = {
    render() {
      if (!slow) return;
      const bs = slow.bstates || [], w = slow.wires || null;
      renderHead(w, bs);
      if (slow.rules) plugName = slow.rules.light_name || 'the smart plug';
      renderPlaces(slow.rules, bs);
      // redrawn when something in them changed (and every 5 s for the durations): a rebuild each
      // second drops hover text and taps on phones
      const cs = JSON.stringify([bs, (slow.sensors || {}).now, slow.sat_settings, slow.sat_cmds,
        (slow.boards || []).map((b) => [b.mac, b.pokes, b.policy, b.reports_cfg]), Math.floor(Date.now() / 5000)]);
      const bx = $h('#ov-boards');
      if (bx.dataset.sig !== cs) {
        bx.dataset.sig = cs;
        bx.replaceChildren(...(window.Sensors ? window.Sensors.cards(slow, { compact: true }) : bs.map(boardCard)));
      }
      if (window.Sensors) window.Sensors.homeLog(slow);
      const card = $h('#ov-web-card');                   // folded by default: drawn only while open
      if (!card.dataset.bound) {
        card.dataset.bound = '1';
        try { card.open = localStorage.getItem('ackwave.webOpen') === '1'; } catch (e) { /* private mode */ }
        card.addEventListener('toggle', () => {
          try { localStorage.setItem('ackwave.webOpen', card.open ? '1' : '0'); } catch (e) { /* private mode */ }
          $h('#ov-web').dataset.sig = '';
          if (card.open) window.Overview.render();
        });
      }
      const svg = $h('#ov-web'), ws = JSON.stringify([w, bs.map((b) => [b.key, b.state, b.near_me])]);
      if (card.open && svg.dataset.sig !== ws) { svg.dataset.sig = ws; renderWeb(w, bs); }
      renderRecent(slow.events);
    },
    addTrip,                                           // (the page test opens the tripwire editor with it)
    newTrip() {                                        // + Add a tripwire, as its button does
      const c = lineChoices();
      editing = { id: null, name: '', wire: c.length ? c[0].wire : null, notify: false, light: false, buzz: false, on: true };
      renderEditor((slow && slow.bstates) || [], (slow && slow.rules && slow.rules.list) || []);
    },
    rules() {                                          // the alert rules live in Settings
      if (!slow) return;
      if (slow.rules) plugName = slow.rules.light_name || 'the smart plug';
      renderRules(slow.rules, slow.bstates || []);
    },
  };
}());
