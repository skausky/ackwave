// ackwave, the simple app: is anyone moving, in which room, and roughly where in it.
// Reads the same live stream as the full dashboard (index.html) and changes nothing
// there. "Where" is only what the wires can back up (wires.py): right by the board,
// near the router, or between two rooms. No dot on a map: signal strength can't
// place one reliably, so it isn't shown.
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const el = (tag, props = {}, ...kids) => {
    const e = Object.assign(document.createElement(tag), props);
    for (const k of kids) if (k !== null && k !== undefined) e.append(k);
    return e;
  };
  let slow = null, history = [], historyAt = 0, scanAsked = false;
  // fast: the picked board's live activity (Teach); abo: that board ('hub' or a MAC)
  let fast = null, es = null, health = null, abo = null;
  try { abo = localStorage.getItem('ackwave-simple-abo') || null; } catch (e) { /* private mode */ }

  // ---------- talking to the server ----------
  async function cmd(body, quiet = false) {
    try {
      const r = await fetch('cmd', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Ackwave': '1' }, body: JSON.stringify(body) });
      const j = await r.json().catch(() => ({ ok: false }));
      if (!quiet || j.ok) toast(j.msg || (j.ok ? 'Done' : 'That didn\'t work'), !j.ok);
      return j.ok;
    } catch (e) { if (!quiet) toast('Can\'t reach ackwave on this computer', true); return false; }
  }
  async function loadHistory() {
    try {
      const r = await fetch('api/sensors?hours=24', { headers: { 'X-Ackwave': '1' } });
      if (r.ok) { history = (await r.json()).log || []; historyAt = Date.now(); render(); }
    } catch (e) { /* the live stream still works */ }
  }
  let toastT = 0;
  function toast(text, bad) {
    const t = $('#toast');
    t.textContent = text; t.classList.toggle('bad', !!bad); t.classList.add('show');
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('show'), 3200);
  }
  function connect() {
    if (es) es.close();
    es = new EventSource('events' + (abo ? `?abo=${encodeURIComponent(abo)}` : ''));
    es.addEventListener('slow', (e) => { slow = JSON.parse(e.data); $('#conn').classList.add('ok'); render(); });
    es.addEventListener('fast', (e) => {
      if (curView() !== 'teach') return;            // 4 a second: only the Teach screen needs it
      fast = JSON.parse(e.data).activity || null; renderTeachLive();
    });
    es.onerror = () => { $('#conn').classList.remove('ok'); };
  }
  // Board links (web.py _place_health via api/visits): with none, the map places nobody
  async function loadHealth() {
    try {
      const r = await fetch('api/visits?hours=1', { headers: { 'X-Ackwave': '1' } });
      if (r.ok) { health = (await r.json()).health || null; if (curView() === 'now') renderNow(); }
    } catch (e) { /* keep the last one */ }
  }

  // ---------- words ----------
  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  function ago(t) {
    const s = Date.now() / 1000 - t;
    if (s < 60) return 'just now';
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    return clock(t);
  }
  function dur(s) {
    if (s < 60) return `${Math.max(1, Math.round(s))} s`;
    if (s < 3600) return `${Math.round(s / 60)} min`;
    return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
  }
  const list = (a) => (a.length <= 1 ? a.join('') : `${a.slice(0, -1).join(', ')} and ${a[a.length - 1]}`);
  function endName(k) {
    const e = ((slow && slow.wires && slow.wires.ends) || {})[k] || {};
    if (e.kind === 'router') return 'the router';
    if (!e.name || e.name === 'unknown') return e.kind === 'board' ? 'another board' : 'a device';
    return e.name;
  }
  const kindOf = (k) => ((((slow && slow.wires && slow.wires.ends) || {})[k]) || {}).kind;

  // Where in a room, from the wires (wires.py words): only what they can back up.
  function whereNow(key, room = 'here') {
    const words = (slow && slow.wires && slow.wires.words) || [];
    for (const w of words) if (w.kind === 'near' && w.end === key) return 'right by the board';
    const wires = (slow && slow.wires && slow.wires.wires) || [];
    const linked = (e) => wires.some((w) => (w.a === key && w.b === e) || (w.b === key && w.a === e));
    for (const w of words) {
      if (w.kind === 'near' && w.end && linked(w.end)) return kindOf(w.end) === 'router' ? 'near the router' : `toward ${endName(w.end)}`;
    }
    for (const w of words) {
      if (w.kind !== 'between' || (w.a !== key && w.b !== key)) continue;
      const other = w.a === key ? w.b : w.a;
      return kindOf(other) === 'router' ? 'between the board and the router' : `between ${room} and ${endName(other)}`;
    }
    return null;
  }
  // The same for a finished movement (sensors.py's tally): near the board, or toward an end.
  function whereThen(e) {
    const w = e.where;
    if (!w) return null;
    if (w.near >= 0.5) return 'right by the board';
    const top = (w.ends || [])[0];
    if (top && top[1] >= 0.5) return /router/i.test(top[0]) || isRouterName(top[0]) ? 'near the router' : `toward ${top[0] === 'unknown' ? 'a device' : top[0]}`;
    return null;
  }
  function isRouterName(name) {
    const ends = (slow && slow.wires && slow.wires.ends) || {};
    return Object.values(ends).some((e) => e.kind === 'router' && e.name === name);
  }

  const STATES = {
    moving: ['Movement now', 'move'],
    still: ['Someone here, still', 'here'],
    empty: ['Quiet', 'quiet'],
    quiet: ['Quiet', 'quiet'],
    calibrating: ['Getting ready', 'off'],
    weak: ['Weak signal', 'warn'],
    gone: ['Not connected', 'warn'],
  };
  function lastMove(key) {
    let t = 0;
    for (const e of history) if (e.key === key && e.state === 'moving') t = Math.max(t, e.t1);
    for (const e of (slow && slow.sensors && slow.sensors.log) || []) if (e.key === key && e.state === 'moving') t = Math.max(t, e.t1);
    return t || null;
  }

  // ---------- Now ----------
  function renderNow() {
    const now = (slow && slow.sensors && slow.sensors.now) || [];
    const rooms = $('#rooms');
    $('#now-empty').hidden = !slow || now.length > 0;
    const moving = now.filter((s) => s.state === 'moving'), here = now.filter((s) => s.state === 'still');
    const hero = $('#hero');
    hero.className = 'hero ' + (moving.length ? 'move' : here.length ? 'here' : now.length ? 'quiet' : '');
    if (!slow) { $('#hero-word').textContent = 'Connecting…'; $('#hero-sub').textContent = ''; }
    else if (moving.length) {
      $('#hero-word').textContent = `Movement in ${list(moving.map((s) => s.name))}`;
      const w = moving.length === 1 ? whereNow(moving[0].key, moving[0].name) : null;
      $('#hero-sub').textContent = w ? w[0].toUpperCase() + w.slice(1) : '';
    } else if (now.every((s) => s.state === 'calibrating')) {
      $('#hero-word').textContent = 'Getting ready'; $('#hero-sub').textContent = 'Keep still for a few seconds';
    } else {
      $('#hero-word').textContent = here.length ? 'Someone home, still' : 'All quiet';
      let last = null;
      for (const s of now) { const t = lastMove(s.key); if (t && (!last || t > last.t)) last = { t, name: s.name }; }
      $('#hero-sub').textContent = last ? `Last movement ${ago(last.t)} in ${last.name}` : '';
    }
    rooms.replaceChildren(...now.map((s) => {
      const [word, cls] = STATES[s.state] || [s.word || s.state, 'off'];
      let sub = '';
      if (s.state === 'moving') sub = whereNow(s.key, s.name) || `since ${clock(s.since)}`;
      else if (s.state === 'weak') sub = 'Move it closer to the router';
      else if (s.state === 'gone') sub = 'Check that it has power';
      else if (s.state === 'calibrating') sub = 'Leave the room for 10 seconds';
      else { const t = lastMove(s.key); sub = t ? `Last movement ${ago(t)}` : ''; }
      const act = actNow(s.key);
      return el('div', { className: 'room ' + cls },
        el('span', { className: 'dot' }),
        el('div', { className: 'txt' },
          el('div', { className: 'name', textContent: s.name }),
          el('div', { className: 'state', textContent: act && s.state !== 'gone' ? `${word} · ${act}` : word }),
          sub ? el('div', { className: 'sub', textContent: sub }) : null),
        s.state === 'gone' ? null : el('button', { type: 'button', className: 'mini', textContent: 'Recalibrate',
          title: 'Measure its quiet level again: step away for 5 s', dataset: { cal: s.key, nm: s.name } }));
    }));
    // a warning only when it matters: two or more boards that stopped linking up (the map can't place anyone)
    const h = health, warn = $('#now-warn');
    const bad = h && h.boards >= 2 && h.board_links === 0 && h.peer_on !== false && (h.up_s || 0) >= 300;
    warn.hidden = !bad;
    if (bad) warn.textContent = 'Your boards aren\'t linked to each other right now, so the room positions are rough. They retry by themselves; a board that stays unlinked may need a restart.';
  }
  // what a board's trained model sees now ('In bed'...), only if it's something specific
  function actNow(key) {
    const a = (slow && slow.acts_now) || {};
    const n = a[key === 'hub' ? 'hub' : key.replace(/^sat:/, '')];
    return n && !['empty', 'still', 'moving'].includes(n.state) ? n.name : null;
  }
  // recalibrate: on pointerdown, as the cards are drawn again every second (a click could miss)
  $('#rooms').addEventListener('pointerdown', (e) => {
    const b = e.target.closest('[data-cal]');
    if (!b) return;
    e.preventDefault();
    const key = b.dataset.cal, nm = b.dataset.nm;
    setTimeout(() => {
      if (!confirm(`Recalibrate ${nm}?\n\nStep away from it for 5 seconds while it measures the quiet level again.`)) return;
      cmd(key === 'hub' ? { cmd: 'cal' } : { cmd: 'cal', board: key.replace(/^sat:/, '') });
    }, 0);
  });

  // ---------- Alerts ----------
  let alertsSig = '';
  const boardName = (k) => {
    for (const s of (slow && slow.sensors && slow.sensors.now) || []) if (s.key === k) return s.name;
    return k === 'hub' ? 'Hub' : k;
  };
  const isAway = (r) => /away/i.test(r.name || '');
  function ruleWhat(r) {
    const does = [];
    if (r.notify) does.push('phone');
    if (r.sound) does.push(`beep${(r.sound_on || []).length ? ` on ${list(r.sound_on.map(boardName))}` : ''}`);
    if (r.light) does.push((slow.rules && slow.rules.light_name) || 'light');
    if (r.buzz) does.push('buzzer');
    const who = r.lines ? 'a line between boards' : (r.boards || []).length ? list(r.boards.map(boardName)) : 'any board';
    return `${who} → ${does.length ? list(does) : 'log only'}`;
  }
  function saveRules(listOut) {
    alertsSig = '';                                   // a refused change is drawn back from the Pi's list
    return cmd({ cmd: 'rules', rules: listOut });
  }
  function renderAlerts() {
    if (!slow || !slow.rules) return;
    const R = slow.rules, rules = R.list || [], st = R.state || {}, set = slow.settings || {};
    const nowS = Date.now() / 1000, muted = (set.mute_until || 0) > nowS;
    const sig = JSON.stringify([rules, Object.entries(st).map(([k, v]) => [k, v.on, v.n_today, v.last_start]),
      set.mute_until, set.quiet, R.notify_ready, Math.floor(nowS / 30)]);
    const typing = document.activeElement && document.activeElement.closest('#v-alerts input[type=time]');
    if (sig === alertsSig || typing) return;
    alertsSig = sig;
    // away: every rule with "away" in its name, switched together
    const away = rules.filter(isAway), awayOn = away.length && away.every((r) => r.on);
    $('#away-card').hidden = !away.length;
    if (away.length) {
      $('#away-title').textContent = awayOn ? 'Away mode is on' : 'Away mode is off';
      $('#away-sub').textContent = `${list(away.map((r) => `"${r.name}"`))}. Alerts with "away" in their name switch together.`;
      $('#away-btn').textContent = awayOn ? 'I\'m home' : 'I\'m leaving';
      $('#away-btn').onclick = () => saveRules(rules.map((r) => (isAway(r) ? { ...r, on: !awayOn } : r)));
    }
    $('#mute-now').textContent = muted ? `Muted until ${clock(set.mute_until)}` : 'Not muted.';
    $('#unmute').hidden = !muted;
    $('#rules-empty').hidden = rules.length > 0;
    $('#rule-list').replaceChildren(...rules.map((r) => {
      const s = st[r.id] || {};
      const sw = el('input', { type: 'checkbox', checked: !!r.on, title: r.on ? 'On' : 'Off' });
      sw.onchange = () => saveRules(rules.map((x) => (x.id === r.id ? { ...x, on: sw.checked } : x)));
      const today = s.n_today ? `${s.n_today}× today, last ${ago(s.last_start)}` : 'not today';
      return el('li', { className: `rule${r.on ? '' : ' off'}${s.on ? ' firing' : ''}` },
        el('div', { className: 'grow' },
          el('div', { className: 'name', textContent: r.name || 'Alert' }),
          el('div', { className: 'note small', textContent: ruleWhat(r) }),
          el('div', { className: 'note small', textContent: s.on ? 'Going off now' : r.on ? today : 'Off' })),
        el('label', { className: 'sw' }, sw, el('span', {})));
    }));
    const q = set.quiet || {};
    $('#q-on').checked = !!q.on; $('#q-start').value = q.start || '22:00'; $('#q-end').value = q.end || '07:00'; $('#q-alerts').checked = !!q.alerts;
    $('#phone-now').textContent = R.notify_ready ? 'Alerts with "phone" send a notification.' : 'Phone notifications aren\'t set up. Set them up in the full dashboard (Settings → Where alerts go).';
    $('#phone-test').hidden = !R.notify_ready;
  }
  for (const b of document.querySelectorAll('[data-mute]')) {
    b.onclick = () => { alertsSig = ''; cmd({ cmd: 'mute', minutes: b.dataset.mute === 'morning' ? 'morning' : Number(b.dataset.mute) }); };
  }
  $('#q-save').onclick = () => {
    const q = (slow && slow.settings && slow.settings.quiet) || {};
    alertsSig = '';
    cmd({ cmd: 'quiet', quiet: { ...q, on: $('#q-on').checked, start: $('#q-start').value || '22:00', end: $('#q-end').value || '07:00', alerts: $('#q-alerts').checked } });
  };
  $('#phone-test').onclick = () => cmd({ cmd: 'notify_test' });

  // ---------- Teach ----------
  let teachSig = '';
  const pct = (p) => `${Math.round((p <= 1 ? p * 100 : p))}%`;
  function renderTeach() {
    const A = slow && slow.act;
    if (!A) return;
    if (!abo && A.board) abo = A.board;
    const boards = A.boards || [];
    const labels = (A.labels || []).filter((l) => l.kind !== 'event' || A.mode === 'csi');
    const sig = JSON.stringify([A.board, boards.map((b) => [b.key, b.name, b.clips]), labels.map((l) => [l.key, l.clips]),
      slow.teach && slow.teach.job]);
    renderTeachLive();
    if (sig === teachSig || (document.activeElement && document.activeElement.id === 't-fix')) return;
    teachSig = sig;
    $('#t-boards').replaceChildren(...boards.map((b) => {
      const btn = el('button', { type: 'button', className: b.key === A.board ? 'on' : '', textContent: b.name });
      btn.onclick = () => {
        abo = b.key; try { localStorage.setItem('ackwave-simple-abo', abo); } catch (e) { /* fine */ }
        teachSig = ''; fast = null; connect();
      };
      return btn;
    }));
    $('#t-labels').replaceChildren(...labels.map((l) => {
      const n = typeof l.clips === 'number' ? l.clips : 0;
      const b = el('button', { type: 'button', className: 'lbl-btn' },
        el('span', { className: 'nm', textContent: l.name }),
        el('span', { className: 'note small', textContent: n ? `${n} recording${n === 1 ? '' : 's'}` : (l.starter ? 'starter set' : 'not yet') }));
      b.onclick = () => {
        const wait = l.delay == null ? 3 : l.delay, secs = l.secs == null ? 10 : l.secs;
        if (!confirm(`${l.name} on ${A.name}\n\n${l.hint || 'Do it where you usually do.'}\n\nStarts in ${wait} s, records ${secs} s.`)) return;
        cmd({ cmd: 'train', label: l.key, abo: A.board });
      };
      return b;
    }));
    const states = labels.filter((l) => l.kind !== 'event');
    $('#t-fix').replaceChildren(...states.map((l) => el('option', { value: l.key, textContent: l.name })));
    const job = slow.teach && slow.teach.job;
    $('#t-job').textContent = job ? (job.busy ? 'Training…' : job.msg || '') : '';
    $('#t-train').disabled = !!(job && job.busy);
  }
  function renderTeachLive() {
    const n = fast && fast.now, rec = fast && fast.recording;
    const word = !n ? 'Waiting for the board…' : n.state === 'uncalibrated' ? 'Nothing taught yet'
      : n.state === 'no-data' ? 'No data from this board yet' : n.name || n.state;
    $('#t-now').textContent = word + (n && n.next && n.next !== n.state ? ' (changing…)' : '');
    const ch = ((n && n.chances) || []).slice(0, 3);
    const sig = ch.map((c) => c.key + pct(c.p)).join();
    const box = $('#t-chances');
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig;
      box.replaceChildren(...ch.map((c) => el('div', { className: 'chance' },
        el('span', { textContent: c.name }), el('i', { style: `width:${Math.min(100, (c.p <= 1 ? c.p * 100 : c.p)).toFixed(0)}%` }),
        el('b', { textContent: pct(c.p) }))));
    }
    $('#t-rec').hidden = !rec;
    if (rec) {
      const nm = ((slow && slow.act && slow.act.labels) || []).find((l) => l.key === rec.label);
      $('#t-rec-word').textContent = rec.phase === 'countdown' ? `Get ready: ${Math.ceil(rec.left)} s` : `Recording: ${Math.ceil(rec.left)} s left`;
      $('#t-rec-sub').textContent = `${nm ? nm.name : rec.label}${rec.phase === 'countdown' ? ' starts soon' : ''}`;
    }
  }
  $('#t-cancel').onclick = () => cmd({ cmd: 'act_cancel', abo: slow && slow.act ? slow.act.board : abo });
  $('#t-fix-btn').onclick = () => { const v = $('#t-fix').value; if (v) cmd({ cmd: 'act_fix', label: v, abo: slow && slow.act ? slow.act.board : abo }); };
  $('#t-train').onclick = () => { teachSig = ''; cmd({ cmd: 'teach_train' }); };

  // ---------- Today ----------
  function renderToday() {
    const day0 = new Date(); day0.setHours(0, 0, 0, 0);
    const t0 = day0.getTime() / 1000, nowS = Date.now() / 1000, span = 86400;
    const seen = new Set(), all = [];
    for (const e of [...((slow && slow.sensors && slow.sensors.log) || []), ...history]) {
      const id = `${e.key}|${e.t0}`;
      if (e.state !== 'moving' || e.t1 < t0 || seen.has(id)) continue;
      seen.add(id); all.push(e);
    }
    for (const s of (slow && slow.sensors && slow.sensors.now) || []) {   // a movement still going on
      if (s.state === 'moving') all.push({ key: s.key, name: s.name, state: 'moving', t0: s.since, t1: nowS, live: true, where: s.where });
    }
    all.sort((a, b) => b.t0 - a.t0);
    const names = new Map();
    for (const s of (slow && slow.sensors && slow.sensors.now) || []) names.set(s.key, s.name);
    for (const e of all) if (!names.has(e.key)) names.set(e.key, e.name);
    const strips = [...names].map(([key, name]) => {
      const mine = all.filter((e) => e.key === key);
      const total = mine.reduce((a, e) => a + (e.t1 - Math.max(e.t0, t0)), 0);
      const bar = el('div', { className: 'bar' });
      for (const e of mine) {
        const a = (Math.max(e.t0, t0) - t0) / span, b = (e.t1 - t0) / span;
        bar.append(el('i', { style: `left:${(100 * a).toFixed(2)}%;width:${(100 * (b - a)).toFixed(2)}%` }));
      }
      bar.append(el('b', { style: `left:${(100 * (nowS - t0) / span).toFixed(2)}%`, title: 'now' }));
      return el('div', { className: 'strip' },
        el('div', { className: 'lbl' }, el('span', { textContent: name }), el('span', { textContent: mine.length ? `${mine.length}× · ${dur(total)}` : 'no movement' })),
        bar);
    });
    if (strips.length) strips.push(el('div', { className: 'axis' }, ...['12 AM', '6 AM', '12 PM', '6 PM', '12 AM'].map((t) => el('span', { textContent: t }))));
    $('#strips').replaceChildren(...strips);
    $('#today-empty').hidden = all.length > 0;
    $('#events').replaceChildren(...all.slice(0, 60).map((e) => {
      const w = e.live ? whereNow(e.key, e.name) : whereThen(e);
      return el('li', {},
        el('span', { className: 't', textContent: clock(e.t0) }),
        el('div', {},
          el('div', { textContent: `${e.name}${e.live ? ' · now' : ` · ${dur(e.t1 - e.t0)}`}` }),
          w ? el('div', { className: 'w', textContent: w[0].toUpperCase() + w.slice(1) }) : null));
    }));
  }

  // ---------- Setup ----------
  const bars = (rssi) => (rssi >= -55 ? '▂▄▆█' : rssi >= -67 ? '▂▄▆' : rssi >= -78 ? '▂▄' : '▂');
  let boardsSig = '';
  function renderSetup() {
    const net = (slow && slow.network) || {};
    $('#wifi-now').textContent = net.name ? `Listening to: ${net.name}` : 'No network chosen yet.';
    const nets = (net.nets || []).filter((n) => n.name);
    const btn = $('#wifi-scan');
    btn.disabled = net.state === 'scanning';
    btn.textContent = net.state === 'scanning' ? 'Looking…' : nets.length ? 'Look again' : 'Find networks';
    $('#wifi-list').replaceChildren(...nets.sort((a, b) => b.rssi - a.rssi).map((n) => {
      const use = el('button', { type: 'button', className: n.name === net.name ? 'btn ghost' : 'btn', textContent: n.name === net.name ? 'In use' : 'Use' });
      use.disabled = n.name === net.name;
      use.onclick = () => {
        if (confirm(`Use "${n.name}"?\n\nOnly choose your own Wi-Fi. The boards restart and take about 15 seconds to get ready.`)) cmd({ cmd: 'use', name: n.name });
      };
      return el('li', {}, el('span', { className: 'bars', textContent: bars(n.rssi) }), el('span', { className: 'nm', textContent: n.name }), use);
    }));
    // rooms: rebuilt only when the boards change (an input being typed in stays put)
    const boards = [];
    if (slow && slow.hub_board && slow.hub_board.mac) boards.push({ mac: slow.hub_board.mac, name: slow.hub_board.nick || '', hub: true });
    for (const b of (slow && slow.boards) || []) boards.push({ mac: b.mac, name: b.nick || '', hub: false });
    const sig = JSON.stringify(boards);
    if (sig === boardsSig || document.activeElement && document.activeElement.closest('#board-list')) return;
    boardsSig = sig;
    $('#board-list').replaceChildren(...boards.map((b) => {
      const inp = el('input', { type: 'text', value: b.name, maxLength: 24, placeholder: b.hub ? 'e.g. Living room' : 'e.g. Bedroom' });
      const save = el('button', { type: 'button', className: 'btn ghost', textContent: 'Save' });
      save.onclick = async () => { if (await cmd({ cmd: 'board_name', mac: b.mac, name: inp.value.trim() })) boardsSig = ''; };
      inp.onkeydown = (e) => { if (e.key === 'Enter') save.click(); };
      return el('li', {}, inp, save);
    }));
    if (!boards.length) $('#board-list').append(el('li', { className: 'note', textContent: 'No boards found yet. Plug one into this computer.' }));
  }

  // ---------- screens ----------
  const VIEWS = ['now', 'today', 'alerts', 'teach', 'setup'];
  function curView() {
    const v = (location.hash || '#now').slice(1);
    return VIEWS.includes(v) ? v : 'now';
  }
  function view() {
    const name = curView();
    for (const s of VIEWS) $('#v-' + s).hidden = s !== name;
    if (name === 'alerts') alertsSig = '';
    if (name === 'teach') teachSig = '';
    for (const a of document.querySelectorAll('.tabs a')) a.classList.toggle('on', a.dataset.v === name);
    if (name === 'today' && Date.now() - historyAt > 60000) loadHistory();
    if (name === 'setup' && !scanAsked && slow && slow.network && !(slow.network.nets || []).length && slow.network.state === 'idle') {
      scanAsked = true; cmd({ cmd: 'scan' }, true);   // quietly: no board plugged in yet is normal here
    }
    render();
    return name;
  }
  function render() {
    const v = curView();
    if (v === 'today') renderToday();
    else if (v === 'alerts') renderAlerts();
    else if (v === 'teach') renderTeach();
    else if (v === 'setup') renderSetup();
    else renderNow();
  }
  $('#wifi-scan').onclick = () => { scanAsked = true; cmd({ cmd: 'scan' }); };
  window.addEventListener('hashchange', view);
  setInterval(render, 30000);                       // "5 min ago" keeps counting with nothing new
  setInterval(() => { if (Date.now() - historyAt > 300000) loadHistory(); }, 60000);
  window.AckSimple = { whereNow, whereThen };       // for tests
  setInterval(loadHealth, 60000);
  connect();
  loadHistory();
  loadHealth();
  view();
})();
