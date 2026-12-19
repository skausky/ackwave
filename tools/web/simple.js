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
    const es = new EventSource('events');
    es.addEventListener('slow', (e) => { slow = JSON.parse(e.data); $('#conn').classList.add('ok'); render(); });
    es.onerror = () => { $('#conn').classList.remove('ok'); };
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
      return el('div', { className: 'room ' + cls },
        el('span', { className: 'dot' }),
        el('div', { className: 'txt' },
          el('div', { className: 'name', textContent: s.name }),
          el('div', { className: 'state', textContent: word }),
          sub ? el('div', { className: 'sub', textContent: sub }) : null));
    }));
  }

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
  function view() {
    const v = (location.hash || '#now').slice(1);
    const name = ['now', 'today', 'setup'].includes(v) ? v : 'now';
    for (const s of ['now', 'today', 'setup']) $('#v-' + s).hidden = s !== name;
    for (const a of document.querySelectorAll('.tabs a')) a.classList.toggle('on', a.dataset.v === name);
    if (name === 'today' && Date.now() - historyAt > 60000) loadHistory();
    if (name === 'setup' && !scanAsked && slow && slow.network && !(slow.network.nets || []).length && slow.network.state === 'idle') {
      scanAsked = true; cmd({ cmd: 'scan' }, true);   // quietly: no board plugged in yet is normal here
    }
    render();
    return name;
  }
  function render() {
    const v = (location.hash || '#now').slice(1);
    if (v === 'today') renderToday();
    else if (v === 'setup') renderSetup();
    else renderNow();
  }
  $('#wifi-scan').onclick = () => { scanAsked = true; cmd({ cmd: 'scan' }); };
  window.addEventListener('hashchange', view);
  setInterval(render, 30000);                       // "5 min ago" keeps counting with nothing new
  setInterval(() => { if (Date.now() - historyAt > 300000) loadHistory(); }, 60000);
  window.AckSimple = { whereNow, whereThen };       // for tests
  connect();
  loadHistory();
  view();
})();
