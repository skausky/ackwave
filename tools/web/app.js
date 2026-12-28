'use strict';
// ackwave dashboard: one page with hash routes (#/home, #/graphs, …) sharing a
// single live connection: /events (Server-Sent Events: fast, slow and debug
// payloads), commands to /cmd, history from /api/stats. Switching pages only
// shows and hides sections, so no data is dropped.
// Charts are drawn on canvas by hand: labels live in the margins, never on the data.
// Everything from the board or the network (names, networks, labels) is put on
// the page as text (textContent), never as HTML.

const $ = (s) => document.querySelector(s);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
// Light, dark or the system's (Settings > Display): a choice of this browser only
const applyTheme = (t) => { if (window.AckTheme) window.AckTheme.set(t); themePick = window.AckTheme ? window.AckTheme.pick : 'auto'; };   // theme.js: shared with the simple app
let themePick = window.AckTheme ? window.AckTheme.pick : 'auto';
if (window.AckTheme) window.AckTheme.onchange = () => { if (typeof C === 'object') readColors(); };
const C = {};
function readColors() {                            // the charts' colours, from the theme in use
  Object.assign(C, {
    grid: css('--grid'), line: css('--line'), muted: css('--muted'), fg: css('--fg'),
    motion: css('--motion'), still: css('--still'), brief: css('--brief'), scan: css('--scan'),
    cal: css('--cal'), long: css('--long'), blue: css('--blue'), card: css('--card'), card2: css('--card2'),
  });
}
readColors();
try {
  window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { if (themePick === 'auto') readColors(); });
} catch (e) { /* an old browser: the colours at load */ }
const FONT = '11px ui-sans-serif, system-ui, sans-serif';
const MONO = '10.5px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';   // the Live charts' numbers
const ROUTES = ['home', 'log', 'classic', 'activity', 'graphs', 'stats', 'links', 'map', 'debug', 'settings'];

let win = 30, paused = false, es = null;
let graphWin = 30;                        // Live charts: how far back (past 10 min from /api/graphs; the stream stops at 10)
const GUT = { left: 34, right: 78 };     // Live charts: every panel's margins, so one time axis runs through them all (graphs.js)
let link = null;                         // per-link focus for breathing / Doppler (null = router)
let abo = 'hub';                         // the board the Activity page shows ('hub' or a board's MAC)
try { abo = localStorage.getItem('ackwave.abo') || 'hub'; } catch (e) { /* private mode */ }
let fast = null, slow = null, dbg = null, stats = null;   // latest payloads
let page = 'home';
// Charts glide between updates on a display clock that follows the newest data
// time smoothly: it never runs backwards, never passes the newest data, and
// stands still while the server's window does (the first seconds, before the
// window has filled). A big jump (board restart, clock correction) resets it.
const LAG = 0.35;                         // s behind the newest data: the right edge stays filled
const sync = { off: null, goal: 0, last: -Infinity, at: 0 };
function syncClock() {
  const now = performance.now() / 1000, goal = fast.window[1] - now + LAG;
  if (sync.off === null || Math.abs(goal - sync.off) > 2) {   // first data, or a jump: start over
    Object.assign(sync, { off: goal, goal, last: -Infinity, at: now });
  } else sync.goal = goal;
}
function liveWindow() {
  if (!fast || !fast.window) { const n = Date.now() / 1000; return [n - win, n]; }
  const [w0, w1] = fast.window;
  if (fast.filling) sync.off = null;                   // standing still: start over once it moves
  if (paused || sync.off === null) return [w0, w1];
  const now = performance.now() / 1000;
  sync.off += (sync.goal - sync.off) * Math.min(1, (now - sync.at) / 2);   // corrections spread over ~2 s
  sync.at = now;
  let t1 = Math.min(now + sync.off - LAG, w1 + 0.5);   // never far past the newest data
  t1 = Math.max(t1, sync.last);                        // never backwards
  sync.last = t1;
  return [t1 - (w1 - w0), t1];
}
let netScanned = false, statsTimer = null, tailFilter = '';

// ---------------------------------------------------------------- small DOM helpers
function el(tag, props = {}, ...kids) {
  const { dataset, ...rest } = props;
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(rest)) {
    if (k.includes('-')) e.setAttribute(k, v);      // aria-label and friends are attributes
    else e[k] = v;
  }
  if (dataset) Object.assign(e.dataset, dataset);
  for (const k of kids) if (k !== null && k !== undefined) e.append(k);
  return e;
}
// Fill a <tbody> with rows of plain-text cells
function fillRows(tbody, rows, empty) {
  tbody.replaceChildren();
  if (!rows.length && empty) {
    const td = el('td', { textContent: empty, className: 'muted' });
    td.colSpan = tbody.closest('table').querySelectorAll('th').length || 1;
    tbody.append(el('tr', {}, td));
  }
  for (const r of rows) {
    const tr = el('tr', r.cls ? { className: r.cls } : {});
    for (const c of r.cells || r) tr.append(c instanceof Node ? el('td', {}, c) : el('td', { textContent: String(c) }));
    tbody.append(tr);
  }
}

// ---------------------------------------------------------------- data link
let lastEvt = 0;                          // when the stream last spoke (the watchdog below)
function connect() {
  if (es) es.close();
  es = new EventSource(`events?win=${win}${link !== null ? `&link=${link}` : ''}&abo=${encodeURIComponent(abo)}`);
  lastEvt = Date.now();
  setLive('connecting');
  es.addEventListener('fast', (e) => {
    lastEvt = Date.now();
    fast = JSON.parse(e.data);
    if (fast.window) syncClock();                  // no window yet: the PC has no clock from the board (waiting, unplugged)
    document.body.classList.remove('offline');
    setLive(paused ? 'paused' : 'live');
    renderFast();
  });
  es.addEventListener('slow', (e) => { lastEvt = Date.now(); slow = JSON.parse(e.data); renderSlow(); });
  es.addEventListener('debug', (e) => { dbg = JSON.parse(e.data); if (page === 'debug' && !paused) renderDebug(); });
  es.onerror = () => {
    document.body.classList.add('offline');        // every page dims: what it shows is no longer live
    setLive('offline');
    setBadge({ word: 'OFFLINE', color: C.motion, sub: 'lost the dashboard server: retrying…' });
  };
}

window.ackCmd = (body) => cmd(body);      // the Map page names routers through it
// the same, giving back the reply's text too (the walk check reads the Pi's error from it)
window.ackCmdText = async (body) => {
  try {
    const r = await fetch('cmd', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Ackwave': '1' }, body: JSON.stringify(body) });
    const j = await r.json();
    toast(j.msg || (j.ok ? 'done' : 'failed'), !j.ok);
    return j;
  } catch (e) { toast('could not reach the dashboard server', true); return null; }
};
async function cmd(body) {
  try {
    const r = await fetch('cmd', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Ackwave': '1' },
      body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({ ok: false, msg: `the server answered ${r.status}` }));
    toast(j.msg || (j.ok ? 'done' : 'failed'), !j.ok);
    return j.ok;
  } catch (e) {
    toast('could not reach the dashboard server', true);
    return false;
  }
}

async function loadStats() {
  try {
    const r = await fetch('api/stats', { headers: { 'X-Ackwave': '1' } });
    if (!r.ok) throw new Error(r.status);
    stats = await r.json();
    $('#stats-state').textContent = `${stats.n_sessions} sessions · updated ${clock(Date.now() / 1000, true)}`;
  } catch (e) {
    $('#stats-state').textContent = 'could not load the sessions';
  }
  if (page === 'stats') renderStats();
}

// The stream can die without a word: a phone app (Home Assistant on an iPhone) sent to the
// background keeps the page but drops the connection, and nothing says so. Updates come 4 times
// a second, so 6 s of silence means it is gone: say "stale", then connect again; coming back to
// the front connects at once.
setInterval(() => {
  if (document.hidden || paused || !es) return;
  const quiet = Date.now() - lastEvt;
  if (quiet > 3000) { setLive('stale'); document.body.classList.add('offline'); }   // dimmed: not live (the next update undims)
  if (quiet > 6000) connect();
}, 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && es && Date.now() - lastEvt > 1500) connect();
});
window.addEventListener('pageshow', (e) => { if (e.persisted) connect(); });   // back from the browser's page cache
window.addEventListener('online', () => connect());
function setLive(state) {
  const e = $('#live');
  e.className = 'live ' + ({ live: 'on', paused: 'paused', offline: 'off', stale: 'stale' }[state] || '');
  e.querySelector('span').textContent = state;
}

let toastTimer = null;
function toast(text, err = false) {
  const t = $('#toast');
  t.textContent = text;
  t.classList.toggle('err', !!err);
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 4500);
}

// ---------------------------------------------------------------- header + home
function setBadge(b) {
  const e = $('#badge');
  e.textContent = b.word;
  e.style.color = b.color;
  e.classList.toggle('long', b.word.length > 8);
  $('#badge-sub').textContent = [b.head, b.sub].filter(Boolean).join(' · ');
  document.title = `${b.head || b.word} · ackwave`;
  const w = $('#home-word');
  w.textContent = b.word;
  w.style.color = b.color;
  w.classList.toggle('long', b.word.length > 8);
  $('#home-dot').style.setProperty('--c', b.color);
  $('#hero').dataset.state = b.word.toLowerCase();
  $('#home-head').textContent = b.head || b.sub || '';
  $('#home-since').textContent = b.head ? b.sub || '' : '';
  lastBadge = b;
  renderHomeStatus();
}
let lastBadge = null;

// Home's one line: is anyone here, how many, where, walking or not; then the
// boards as coloured chips. Words come from the map's tracking when it has
// someone, else from the boards' verdicts.
function renderHomeStatus() {
  const b = lastBadge, h = slow && slow.house, ms = window.AckMap && window.AckMap.status ? window.AckMap.status() : null;
  if (!b) return;
  const word = (b.word || '').toLowerCase();
  const motion = h && h.boards >= 2 ? h.motion : word === 'motion';
  const nameOf = (n) => (/^\d+$/.test(n) ? `board ${n}` : n);
  const lone = motion ? [] : ((slow && slow.boards) || []).filter((x) => x.state === 'motion').map((x) => nameOf(x.name));
  let line, sub = '';
  if (word === 'calibrating') { line = 'Getting ready'; sub = 'measuring the quiet level: keep still a moment'; }
  else if (word === 'waiting' || word === 'no data') { line = 'Waiting for the boards'; sub = b.sub || ''; }
  else if (word === 'unsure' && !motion) { line = 'Link weak: unsure'; sub = b.sub || ''; }
  else if (['offline', 'disconnected', 'input ended'].includes(word) || (fast && fast.header && fast.header.stale)) {
    line = 'No live data'; sub = b.sub || 'the dashboard lost the board or the server: what shows is from before';
  }
  else if (lone.length) {                          // a board sees it; the house rule waits for another
    line = ms && ms.people === 1 && ms.where.length ? `Maybe someone ${ms.where[0]}` : `Motion at ${lone.join(', ')}`;
    sub = `only ${lone.join(', ')} ${lone.length > 1 ? 'see' : 'sees'} it so far: the house counts it once another board agrees`;
  } else if (!motion && ms && (ms.people || ms.near)) {   // the tracker sees a little, the boards don't (yet)
    line = ms.people ? `Maybe someone ${ms.where[0] || 'nearby'}` : `Maybe something near ${ms.near}`;
    sub = 'faint movement, under the motion threshold';
  } else if (motion) {
    const n = ms ? ms.people : 0, where = ms && ms.where.length ? ms.where : [];
    if (n > 1) line = `${n} people moving`;
    else if (n === 1) line = `Someone ${where[0] || 'is moving'}`;
    else if (ms && ms.near) line = `Motion near ${ms.near}`;
    else line = 'Motion';
    if (n > 1 && where.length) sub = where.map((w, i) => `${i + 1}: ${w}`).join(' · ');
    else if (n === 1 && ms.moving) sub = 'walking';
    const by = h && h.by && h.by.length ? `seen by ${h.by.join(', ')}` : '';
    sub = [sub, by].filter(Boolean).join(' · ');
  } else {
    // nobody moving: someone still may be breathing near a board (presence)
    const br = Object.values((slow && slow.tracked && slow.tracked.breathing) || {});
    const sure = br.filter((x) => x.level === 'clear'), maybe = br.filter((x) => x.level === 'possible');
    if (sure.length || maybe.length) {
      const x = (sure[0] || maybe[0]);
      line = `${sure.length ? 'Someone still' : 'Maybe someone still'} near ${nameOf(x.name)}`;
      sub = `breathing about ${Math.round(x.rate)} a minute` + (br.length > 1 ? ` · also near ${br.filter((y) => y !== x).map((y) => nameOf(y.name)).join(', ')}` : '');
    } else {
      line = 'All quiet';
      sub = b.sub || b.head || '';
    }
  }
  const box = $('#home-status');
  const faint = !motion && ((ms && (ms.people || ms.near)) || lone.length);
  box.dataset.state = motion ? 'motion' : word === 'calibrating' ? 'calibrating' : 'still';
  $('#hs-dot').style.setProperty('--c', motion ? C.motion : word === 'calibrating' ? C.cal || b.color : faint ? C.brief : C.still);
  $('#hs-line').textContent = line;
  $('#hs-sub').textContent = sub;
  const bs = (slow && slow.boards) || [];
  const hubWord = word === 'motion' ? 'motion' : word === 'calibrating' ? 'calibrating' : 'still';
  const brk = (slow && slow.tracked && slow.tracked.breathing) || {};
  const chips = [['Hub', hubWord, !!brk.hub], ...bs.map((x) => [x.name, x.state, !!brk['sat:' + x.mac]])];
  const sig = JSON.stringify(chips);
  const hb = $('#hs-boards');
  if (hb.dataset.sig !== sig) {
    hb.dataset.sig = sig;
    const WORD = { motion: 'motion', still: 'quiet', calibrating: 'getting ready', gone: 'not heard', unpaired: 'needs its key', quiet: 'no reports' };
    hb.replaceChildren(...chips.map(([name, st, br]) => el('span', { className: `hs-board ${st}${br ? ' breath' : ''}`,
      title: (WORD[st] || st) + (br ? ', someone breathing near it' : '') },
      el('i'), el('span', { textContent: (/^\d+$/.test(name) ? `Board ${name}` : name) + (br ? ' · breathing' : '') }))));
  }
}

// Activity now, against the motion threshold: the bar's middle is the threshold
function renderMeter(a) {
  const fill = $('#meter-fill');
  $('#meter').classList.toggle('off', !a);
  if (!a) { fill.style.width = '0%'; $('#meter-word').textContent = 'waiting for a quiet level'; $('#meter-val').textContent = ''; return; }
  fill.style.width = `${Math.min(a.pct, 200) / 2}%`;
  fill.style.background = a.pct >= 100 ? C.motion : a.pct >= 50 ? C.brief : C.still;
  $('#meter-word').textContent = a.word;
  $('#meter-val').textContent = `${a.pct}% of the way to the threshold, on ${a.by}`;
  $('#meter').title = `fast (0.5 s) window ×${a.short.toFixed(1)} of the quiet level (threshold ×${a.on_s}); ` +
    `slow (4 s) window ×${a.long.toFixed(1)} (threshold ×${a.on_l})`;
}

// With several boards the top bar speaks for all of them (the same states as Home's cards),
// not for the hub's router link alone: it never says STILL while a board's card says Moving.
function allBoardsBadge() {
  const now = (slow && slow.sensors && slow.sensors.now) || [];
  if (now.length < 2) return false;
  const moving = now.filter((x) => x.state === 'moving');
  const gone = now.filter((x) => x.state === 'gone');
  const weak = now.filter((x) => x.state === 'weak');
  const e = $('#badge');
  // never blank: a weak router link can't say still, so with every board heard on a weak link it says so
  const unsure = !moving.length && weak.length && weak.length === now.length - gone.length;
  const word = moving.length ? 'MOVING' : unsure ? 'UNSURE' : 'STILL';
  e.textContent = word;
  e.style.color = moving.length ? '#ff5d55' : unsure ? '#f0a83a' : '#3ecf8e';
  e.classList.remove('long');
  const sub = moving.length ? moving.map((x) => `${x.name}${x.grade === 'possible' ? ' (possible)' : ''}`).join(', ')
    : unsure ? 'link weak: unsure' : `${now.length - gone.length - weak.length} of ${now.length} boards quiet`;
  $('#badge-sub').textContent = sub + (weak.length && !unsure ? ` · weak link (unsure): ${weak.map((x) => x.name).join(', ')}` : '')
    + (gone.length ? ` · not heard: ${gone.map((x) => x.name).join(', ')}` : '');
  document.title = `${moving.length ? 'Moving: ' + sub : 'Still'} · ackwave`;
  return true;
}
// Each board's own link to its router, not the hub's alone: h.link is only the hub's (the pill
// once said GOOD while another board's link was weak). One board: as before.
function boardLinks(link, hub, boards) {
  const row = (name, q, detail) => ({ name, q, detail });
  const rows = [row((hub && hub.name) || 'Hub', { GOOD: 'good', WEAK: 'weak' }[link.word] || 'poor', link.detail)];
  for (const b of boards || []) {
    const gone = b.state === 'gone' || b.state === 'quiet', unpaired = b.state === 'unpaired';
    rows.push(row(b.name, gone ? 'gone' : unpaired ? 'unpaired' : b.weak ? 'weak' : 'good',
      gone ? 'not reporting' : unpaired ? 'not paired' : `${b.acks}/s  ${b.router_rssi} dBm`));
  }
  if (rows.length < 2) return { rows, word: `link ${link.word}`, detail: link.detail, color: link.color };
  const bad = (q) => rows.filter((r) => r.q === q), names = (l) => l.map((r) => r.name).join(', ');
  const say = [['gone', 'not reporting'], ['unpaired', 'not paired'], ['poor', 'no good signal'], ['weak', 'weak']]
    .filter(([q]) => bad(q).length).map(([q, w]) => `${names(bad(q))} ${w}`);
  const ok = bad('good').length;
  return { rows, word: ok === rows.length ? `${ok} of ${ok} links good` : `${ok} of ${rows.length} good`, detail: say.join(' · '),
    color: bad('gone').length || bad('poor').length ? '#ff5d55' : ok === rows.length ? '#3ecf8e' : '#f0a83a' };
}
function renderHeader(h) {
  setBadge(h.badge);
  allBoardsBadge();
  renderMeter(h.activity);
  const lk = $('#link');
  const links = boardLinks(h.link, slow && slow.hub_board, slow && slow.boards);
  lk.querySelector('i').style.background = links.color;
  lk.querySelector('b').textContent = links.word;
  lk.querySelector('span').textContent = links.detail;
  $('#link-list').replaceChildren(...links.rows.map((r) => el('div', { className: 'll-row' }, el('i', { className: r.q }),
    el('b', { textContent: r.name }), el('span', { textContent: `${r.q === 'gone' || r.q === 'unpaired' ? '' : r.q + ' · '}${r.detail}` }))));
  const hl = $('#home-link');
  hl.querySelector('i').style.background = links.color;
  hl.querySelector('span').textContent = links.rows.length > 1 ? [links.word, links.detail].filter(Boolean).join(' · ') : `${{ GOOD: 'Signal good', WEAK: 'Signal weak', POOR: 'Signal poor' }[h.link.word] || h.link.word} · ${h.link.detail}`;
  for (const [k, id] of [['breathing', '#tile-breathing'], ['doppler', '#tile-doppler'], ['quiet', '#tile-quiet']]) {
    if (window.Graphs && !window.Graphs.isHub()) break;      // another board is picked: graphs.js writes its own
    const t = h.tiles[k], e = $(id);
    e.querySelector('.value').textContent = t.value;
    e.querySelector('.value').style.color = t.color;
    e.querySelector('.detail').textContent = t.detail;
  }
  $('#meter-board').textContent = (slow && slow.hub_board && slow.hub_board.name) || 'hub';
  const al = $('#home-alert'), names = h.alerting || [];
  al.hidden = !names.length;
  if (names.length) al.textContent = `Alert: motion near ${names.join(' + ')} (device link${names.length > 1 ? 's' : ''})`;
  const counts = $('#counts');
  counts.replaceChildren();
  for (const [n, label] of [[h.counts.motion, 'motion'], [h.counts.brief, 'brief'], [h.counts.scans, 'scans ignored']])
    counts.append(el('span', { className: 'chip' }, el('b', { textContent: n }), ` ${label}`));
  $('#foot-board').textContent = `board says ${h.board}`;
  $('#foot-dev').textContent = h.devices;
  $('#foot-log').textContent = h.log ? `logging to ${h.log}` : '';
  for (const id of ['#btn-cal', '#net-scan', '#net-default']) $(id).disabled = !h.board_connected;
  renderLight(h.light);
  renderNotify(h.notify);
  renderOut(h);
}

// ---------------------------------------------------------------- light on motion
function lightLast(l) {
  if (!l || !l.last) return '';
  const when = clock(l.last.t, true);
  return `last call: "${l.last.what}" at ${when} · ${l.last.ok ? 'OK' : 'failed'} (${l.last.msg})`;
}
function renderLight(l) {
  if (!l) return;
  const hl = $('#home-light');
  hl.hidden = !l.enabled;
  if (l.enabled) {
    const fail = l.last && !l.last.ok;
    const nm = l.name || 'Smart plug';
    hl.textContent = l.live === false ? `${nm}: waits for the board (no board, no switching)`
      : `${nm}: ${l.busy ? 'switching…' : l.state}` + (fail ? ` · last call failed (${l.last.msg})` : '');
    hl.style.color = fail ? 'var(--motion)' : '';
  }
  if (page !== 'settings') return;
  if (document.activeElement !== $('#light-on')) $('#light-on').checked = l.enabled;
  if (document.activeElement !== $('#light-name')) $('#light-name').value = l.name && l.name !== 'Smart plug' ? l.name : '';
  for (const [id, host] of [['#light-on-url', l.on_host], ['#light-off-url', l.off_host]]) {
    const e = $(id);
    e.dataset.saved = host ? `saved · goes to ${host} (paste a new one to replace it)` : '';
    if (!e.value) e.placeholder = e.dataset.saved || e.dataset.hint || e.placeholder;
  }
  const sel = $('#light-after');
  if (document.activeElement !== sel) {
    if (![...sel.options].some((o) => +o.value === l.off_after))
      sel.append(el('option', { value: l.off_after, textContent: `${l.off_after} s` }));
    sel.value = String(l.off_after);
  }
  $('#light-state').textContent = !l.enabled ? '' : l.live === false
    ? '· acts only while the board is connected (tests still work)' : `· ${l.name || 'it'} is ${l.state}`;
  $('#light-test-on').disabled = !l.on_host;
  $('#light-test-off').disabled = !l.off_host;
  const last = $('#light-last');
  last.textContent = lightLast(l);
  last.classList.toggle('err', !!(l.last && !l.last.ok));
}
for (const id of ['#light-on-url', '#light-off-url']) $(id).dataset.hint = $(id).placeholder;
$('#light-on').onchange = async (e) => {
  const body = { cmd: 'light', enabled: e.target.checked };
  const on = $('#light-on-url').value.trim(), off = $('#light-off-url').value.trim();
  if (on) body.on_url = on;
  if (off) body.off_url = off;
  if (!(await cmd(body))) e.target.checked = !e.target.checked;
  else { $('#light-on-url').value = ''; $('#light-off-url').value = ''; }
};
$('#light-save').onclick = async () => {
  const body = { cmd: 'light', off_after: +$('#light-after').value, name: $('#light-name').value.trim() };
  const on = $('#light-on-url').value.trim(), off = $('#light-off-url').value.trim();
  if (on) body.on_url = on;
  if (off) body.off_url = off;
  if (await cmd(body)) { $('#light-on-url').value = ''; $('#light-off-url').value = ''; }
};
$('#light-after').onchange = (e) => cmd({ cmd: 'light', off_after: +e.target.value });
$('#light-test-on').onclick = () => cmd({ cmd: 'light_test', what: 'on' });
$('#light-test-off').onclick = () => cmd({ cmd: 'light_test', what: 'off' });
$('#light-clear').onclick = async () => {
  if (await cmd({ cmd: 'light', enabled: false, on_url: '', off_url: '' }))
    for (const id of ['#light-on-url', '#light-off-url']) { $(id).dataset.saved = ''; $(id).placeholder = $(id).dataset.hint; }
};

$('#net-sync').onclick = () => cmd({ cmd: 'net_sync' });

// ---------------------------------------------------------------- light output (GPIO 5)
let outBoard = '';                                 // '' = the hub, else a board's MAC
function renderOut(h) {
  if (page !== 'settings') return;
  const o = h && h.out, bs = (slow && slow.boards) || [];
  const seg = $('#out-board'), sig = JSON.stringify(bs.map((b) => [b.mac, b.name]));
  if (seg.dataset.sig !== sig) {
    seg.dataset.sig = sig;
    seg.replaceChildren(...[['', 'Hub'], ...bs.map((b) => [b.mac, /^\d+$/.test(b.name) ? `Board ${b.name}` : b.name])].map(([k, n]) => {
      const b = el('button', { type: 'button', textContent: n });
      b.dataset.k = k;
      b.onclick = () => { outBoard = k; renderOut(h); };
      return b;
    }));
  }
  for (const b of seg.children) b.classList.toggle('on', b.dataset.k === outBoard);
  const hub = !outBoard;
  for (const b of $('#out-mode').children) b.classList.toggle('on', hub && o && o.known && b.dataset.m === o.mode);
  if (hub && o && o.known && document.activeElement !== $('#out-secs')) $('#out-secs').value = String(o.secs);
  $('#out-state').textContent = !hub ? 'sent through the hub; that board answers at its next report'
    : !o || (!o.known && !o.pin) ? 'waiting for the hub (new firmware needed)'
    : o.pin === 'nopin' ? 'this build has no light pin' : o.known ? `light is ${o.state}` : '';
}
const outCmd = (mode) => cmd(Object.assign({ cmd: 'out', mode, secs: +$('#out-secs').value }, outBoard ? { board: outBoard } : {}));
for (const b of $('#out-mode').children) b.onclick = () => outCmd(b.dataset.m);
$('#out-secs').onchange = () => { const on = [...$('#out-mode').children].find((b) => b.classList.contains('on')); if (on) outCmd(on.dataset.m); };

// ---------------------------------------------------------------- teach the boards (learned detector)
// ---------------------------------------------------------------- teach the boards
// One flow for the board picked at the top of the Activity page: record each
// state (a progress bar to the goal, a countdown first), train one model on
// every board's recordings, see how right it is per board, and watch it reach
// each board (sending / on it / failed).
const TEACH = [
  ['empty', 'Empty', 'leave the room: it counts down 15 s first'],
  ['still', 'Someone still', 'sit or lie where you usually do, and keep still'],
  ['moving', 'Moving', 'move about, walk around the room'],
];
const teachKey = () => (abo === 'hub' ? 'hub' : `sat:${abo}`);
const pct = (v) => `${Math.round(v * 100)}%`;
const qWord = (v) => (v >= 0.85 ? 'good' : v >= 0.65 ? 'fair' : 'poor');
function boardName(key) {
  const b = ((slow && slow.bstates) || []).find((x) => x.key === key);
  return b ? b.name : key === 'hub' ? 'Hub' : key.replace('sat:', '…');
}
function renderTeach() {
  const t = slow && slow.teach;
  if (!t) return;
  const key = teachKey(), goal = t.goal || 60, m = t.model, bb = (m && m.by_board) || {}, job = t.job || {};
  const verdict = $('#teach-verdict');
  if (m) {
    const worst = Object.entries(m.score).sort((x, y) => x[1] - y[1])[0];
    verdict.textContent = `Trained ${m.at ? clock(m.at, true) : ''} on ${m.n} s${m.n_base ? ' + the ESPectre base' : ''}: ` +
      Object.entries(m.score).map(([k, v]) => `${k} ${pct(v)}`).join(' · ') + (worst && worst[1] < 0.65 ? ` · ${worst[0]} needs more recordings` : '');
    verdict.className = `small q-${qWord(worst ? worst[1] : 1)}`;
  } else {
    verdict.textContent = t.base ? 'Not trained yet. It can start from the ESPectre base alone; your recordings make it this house.'
      : 'Not trained yet: record at least 20 s of moving and of empty or still first.';
    verdict.className = 'small muted';
  }
  const je = $('#teach-job');
  je.hidden = !job.busy && !(job.msg && Date.now() / 1000 - job.at < 600);
  je.textContent = job.busy ? `Training… ${Math.round(Date.now() / 1000 - job.at)} s` : job.msg || '';
  const all = [...new Set([...t.boards.map((x) => x.key), ...Object.keys(t.counts)])];
  fillRows($('#teach-boards'), all.map((k) => {
    const cc = t.counts[k] || { empty: 0, still: 0, moving: 0 };
    const recd = el('span', {}, ...TEACH.map(([l, nm], i) => el('span', { className: cc[l] >= goal ? 'ok' : cc[l] ? '' : 'miss',
      title: `${nm}: ${cc[l]} of ${goal} s`, textContent: `${i ? ' · ' : ''}${nm.split(' ').pop()} ${cc[l]}` })));
    const sc = bb[k] ? Object.entries(bb[k]).map(([l, v]) => `${l} ${pct(v)}`).join(' · ') : '–';
    const bd = t.boards.find((x) => x.key === k), ms = bd && bd.model;
    const on = !ms ? (bd ? '–' : 'not heard') : ms.state === 'on' ? `on since ${clock(ms.at, true)}`
      : ms.state === 'failed' ? 'failed: send again' : `sending… ${ms.total ? Math.round(100 * (1 - ms.left / ms.total)) : 0}%`;
    const nm = el('a', { href: '#/activity', textContent: boardName(k), onclick: (e) => { e.preventDefault(); pickBoard(k === 'hub' ? 'hub' : k.slice(4)); } });
    return { cls: k === key ? 'on' : '', cells: [nm, recd, sc, el('span', { className: ms ? `ms-${ms.state}` : 'muted', textContent: on })] };
  }), 'no board sends its features yet');
  const ss = t.sessions || [], lname = (l) => (TEACH.find((x) => x[0] === l) || [0, l])[1];
  $('#teach-recs-n').textContent = ss.length ? `(${ss.length})` : '';
  const rsig = JSON.stringify(ss.map((x) => [x.board, x.label, x.t0, x.n]));
  if ($('#teach-sessions').dataset.sig !== rsig) {
    $('#teach-sessions').dataset.sig = rsig;
    fillRows($('#teach-sessions'), ss.map((x) => ({ cls: x.board === key ? 'on' : '', cells: [
      `${dayLabel(x.t0)} ${clock(x.t0, false)}`, boardName(x.board), lname(x.label), `${x.n} s`,
      el('button', { type: 'button', className: 'ghost small', textContent: 'Delete',
        onclick: () => { if (confirm(`Delete ${x.n} s of "${lname(x.label)}" on ${boardName(x.board)} (${clock(x.t0, false)})?`)) cmd({ cmd: 'teach_delete', which: x.board, label: x.label, t0: x.t0, t1: x.t1 }); } })] })),
    'nothing recorded yet');
  }
  $('#teach-state').textContent = job.busy ? 'training the boards\u2019 model…' : t.sending.length ? `sending the model to ${t.sending.length} board${t.sending.length > 1 ? 's' : ''}…` : '';
  $('#teach-train').disabled = !!job.busy || !!t.rec;
  $('#teach-model').textContent = t.sent ? `Model (${(t.sent.labels || []).join(' / ')}) sent ${clock(t.sent.at, true)} to ${t.sent.to.join(', ') || 'no board'}.` : '';
}
$('#teach-train').onclick = () => cmd({ cmd: 'teach_train' });
$('#teach-send').onclick = () => cmd({ cmd: 'teach_send' });
$('#teach-clear').onclick = () => { if (confirm('Put every recording aside and start over? (They are kept as an .old file.)')) cmd({ cmd: 'teach_clear' }); };

// ---------------------------------------------------------------- phone notifications
function renderNotify(n) {
  if (!n || page !== 'settings') return;
  const keep = (id) => document.activeElement === $(id);
  if (!keep('#notify-on')) $('#notify-on').checked = n.enabled;
  for (const [id, has] of [['#notify-token', n.has_token], ['#notify-user', n.has_user]]) {
    const e = $(id);
    if (!e.value) e.placeholder = has ? 'saved (paste a new one to replace it)' : '30 letters and digits';
  }
  const pick = (id, v) => {
    const sel = $(id);
    if (keep(id)) return;
    if (![...sel.options].some((o) => o.value === String(v))) sel.append(el('option', { value: String(v), textContent: String(v) }));
    sel.value = String(v);
  };
  pick('#notify-quiet', n.quiet_min);
  pick('#notify-max', n.max_day);
  pick('#notify-hours', n.hours ? `${n.hours[0]}-${n.hours[1]}` : 'always');
  if (!keep('#notify-urgent')) $('#notify-urgent').checked = n.urgent;
  if (!keep('#notify-offline')) $('#notify-offline').checked = n.offline;
  if (!keep('#notify-zones')) $('#notify-zones').checked = !!n.zones_only;
  $('#notify-test').disabled = !(n.has_token && n.has_user);
  $('#notify-state').textContent = !n.enabled ? '' : n.live === false ? '· sends only while the board is connected'
    : `· ${n.sent_today} sent today` + (n.left !== null && n.left !== undefined ? ` · ${n.left} left this month` : '');
  const last = $('#notify-last');
  last.textContent = n.last ? `last: "${n.last.text}" at ${clock(n.last.t, true)} · ${n.last.ok ? 'OK' : 'failed'} (${n.last.msg})` : '';
  last.classList.toggle('err', !!(n.last && !n.last.ok));
}
const notifyKeys = () => {
  const body = {}, t = $('#notify-token').value.trim(), u = $('#notify-user').value.trim();
  if (t) body.token = t;
  if (u) body.user = u;
  return body;
};
const notifyClearInputs = () => { $('#notify-token').value = ''; $('#notify-user').value = ''; };
$('#notify-on').onchange = async (e) => {
  if (!(await cmd({ cmd: 'notify', enabled: e.target.checked, ...notifyKeys() }))) e.target.checked = !e.target.checked;
  else notifyClearInputs();
};
$('#notify-save').onclick = async () => { if (await cmd({ cmd: 'notify', ...notifyKeys() })) notifyClearInputs(); };
$('#notify-test').onclick = () => cmd({ cmd: 'notify_test' });
$('#notify-clear').onclick = () => cmd({ cmd: 'notify', enabled: false, token: '', user: '' });
$('#notify-quiet').onchange = (e) => cmd({ cmd: 'notify', quiet_min: +e.target.value });
$('#notify-max').onchange = (e) => cmd({ cmd: 'notify', max_day: +e.target.value });
$('#notify-hours').onchange = (e) => {
  const v = e.target.value;
  cmd({ cmd: 'notify', hours: v === 'always' ? 'always' : v.split('-').map(Number) });
};
$('#notify-urgent').onchange = (e) => cmd({ cmd: 'notify', urgent: e.target.checked });
$('#notify-offline').onchange = (e) => cmd({ cmd: 'notify', offline: e.target.checked });
$('#notify-zones').onchange = (e) => cmd({ cmd: 'notify', zones_only: e.target.checked });

// Recent motion as short sentences: when, what, how long, where
function renderRecent(rows) {
  const ol = $('#recent');
  ol.replaceChildren();
  if (!rows.length) ol.append(el('li', { className: 'muted empty', textContent: 'No motion yet. Walk between the board and the router to see it appear here.' }));
  for (const r of rows) {
    const cls = r.only ? 'only' : r.going ? 'going' : r.brief ? 'brief' : '';
    const li = el('li', { className: cls });
    li.dataset.strength = r.strength || (r.brief ? 'blip' : '');
    const ago = Math.max(0, (fast ? (fast.header.now || Date.now() / 1000) : Date.now() / 1000) - r.t);
    const what = r.going ? `${r.what}, still going` : r.what;
    const dur = r.going ? r.dur.replace('now ', '') : r.brief ? '' : r.dur;
    li.append(el('span', { className: 'when', textContent: r.at.slice(0, 5) }),
      el('span', { className: 'pip' }),
      el('span', { className: 'what' }, el('b', { textContent: what }),
        el('span', { className: 'muted', textContent: [dur, r.where && r.where !== 'router' ? r.where : ''].filter(Boolean).join(' · ') })),
      el('span', { className: 'ago muted', textContent: r.going ? 'now' : `${fmtAgo(ago)} ago` }));
    if (r.peak !== null) li.title = `peak ×${r.peak.toFixed(1)} of the quiet level (motion threshold ×2.8)`;
    if (r.only) li.title = "Seen by a device link only: the board's own verdict stayed still";
    ol.append(li);
  }
}
function fmtAgo(s) {
  s = Math.round(s);
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
}

// A board's name you can edit in place: click it (or ✎), type, Enter saves,
// Esc cancels, empty goes back to the default name. While one is open the
// card isn't redrawn under it.
let naming = null;                       // the MAC whose name is being edited
function nameEdit(mac, name, nick, onDone) {
  const wrap = el('span', { className: 'name-edit' });
  if (!mac) return el('b', { textContent: name });
  if (naming === mac) {
    const inp = el('input', { type: 'text', value: nick || '', maxLength: 24, placeholder: 'e.g. Bedroom',
      'aria-label': `Name for ${name}` });
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true;
      naming = null;
      if (save && inp.value.trim() !== (nick || '')) cmd({ cmd: 'board_name', mac, name: inp.value.trim() });
      if (onDone) onDone();
    };
    inp.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); finish(true); } else if (e.key === 'Escape') finish(false); };
    inp.onblur = () => finish(true);
    wrap.append(inp);
    setTimeout(() => { inp.focus(); inp.select(); }, 0);
    return wrap;
  }
  const start = (e) => { e.stopPropagation(); naming = mac; if (onDone) onDone(); };
  wrap.append(el('b', { textContent: name, title: `Rename (${mac})`, onclick: start }),
    el('button', { type: 'button', className: 'pen', title: `Rename ${name}`, 'aria-label': `Rename ${name}`, textContent: '✎', onclick: start }));
  return wrap;
}
const editingIn = (sel) => !!naming && document.activeElement?.tagName === 'INPUT' && !!document.activeElement.closest(sel);

// Every board: the hub (on this PC) first, then the others; each with its own
// verdict, the activity it recognises and a name you can change in place
function renderBoards() {
  if (editingIn('#boards')) return;
  const bs = (slow && slow.boards) || [], hub = slow && slow.hub_board;
  const acts = new Map(((slow && slow.act && slow.act.boards) || []).map((b) => [b.key === 'hub' ? 'hub' : b.mac, b]));
  const n = bs.filter((b) => b.state === 'motion').length + (hub && hub.state === 'motion' ? 1 : 0);
  $('#boards-state').textContent = `${bs.length + 1} board${bs.length ? 's' : ''}${n ? ` · ${n} see${n > 1 ? '' : 's'} motion` : ''}`;
  const WORD = { motion: 'Motion', still: 'Still', calibrating: 'Calibrating', gone: 'Not heard', unpaired: 'Needs its key',
    quiet: 'No reports', waiting: 'Waiting' };
  const nowS = Date.now() / 1000;
  const tile = (b, isHub) => {
    const pct = Math.max(0, Math.min(100, b.level * 50));            // 1.0 = threshold = middle
    const sub = isHub ? `on this PC's USB · router ${b.acks}/s`
      : b.state === 'quiet' ? 'paired, but no reports reach the hub: is it powered and in range? It finds the hub within ~10 s of starting'
      : b.state === 'unpaired' ? 'plug it into this PC once while the dashboard runs: it gets its key, then its reports show here'
      : b.state === 'gone' ? `last heard ${fmtSpan(b.heard_s)} ago`
      : b.state === 'calibrating' ? 'measuring the quiet level'
      : `${b.state === 'motion' ? 'moving' : 'still'} for ${fmtSpan(nowS - b.since)} · ${b.via === 'usb' ? 'on USB' : 'over the air'}`;
    const ac = acts.get(isHub ? 'hub' : b.mac);
    const actLine = el('a', { className: 'bt-act', href: '#/activity', onclick: () => pickBoard(isHub ? 'hub' : b.mac) },
      el('span', { className: 'muted', textContent: 'Activity ' }),
      el('b', { textContent: !ac ? 'no data yet' : ac.label || (ACT_STATES[ac.state] || [ac.state])[0] }),
      el('span', { className: 'muted', textContent: ' · teach ›' }));
    return el('div', { className: `board-tile ${b.state}${isHub ? ' hub' : ''}` },
      el('div', { className: 'name' }, el('span', {}, el('i', { className: 'dot' }), nameEdit(b.mac, b.name, b.nick, renderBoards),
        isHub ? el('span', { className: 'tag', textContent: 'hub' }) : null),
        el('span', { className: 'word', textContent: WORD[b.state] || b.state })),
      el('div', { className: 'bt-meter', title: 'How close its link is to the motion threshold (the mark)' },
        el('div', { className: 'bt-fill', style: `width:${pct}%` })),
      el('div', { className: 'muted small', textContent: sub }),
      isHub || ['unpaired', 'quiet'].includes(b.state) ? null : el('div', { className: 'muted small', textContent:
        `router ${b.acks}/s · ${b.router_rssi} dBm${b.weak ? (b.crowd ? ' · weak link: board links may be crowding the channel' : ' · weak link') : ''} · ${b.via === 'usb' ? 'on USB' : `heard at ${b.rssi} dBm, sealed`}` }),
      isHub || ['unpaired', 'quiet', 'gone'].includes(b.state) ? null : el('div', { className: 'small' + (b.policy ? ' warn' : ' muted'),
        title: 'What the board itself reports poking now (a poke that never answers is counted, but has no name)', textContent:
        (b.pokes && b.pokes.length ? `pokes ${b.pokes.join(', ')}` : 'pokes no devices or boards')
        + (b.links > (b.pokes || []).length ? ` · ${b.links - (b.pokes || []).length} slot${b.links - (b.pokes || []).length > 1 ? 's' : ''} not answering` : '')
        + (b.policy ? ` · being stopped (${b.policy})` : '') }),
      counterLines(b), buildLine(b),
      ['unpaired', 'quiet'].includes(b.state) ? null : actLine);
  };
  $('#boards').replaceChildren(...(hub ? [tile(hub, true)] : []), ...bs.map((b) => tile(b, false)));
}

// The firmware a board says it runs (BUILD / SATB): flagged when it isn't the hub's
function buildLine(b) {
  if (['unpaired', 'quiet'].includes(b.state)) return null;
  const f = b.build;
  if (!f) return el('div', { className: 'muted small', textContent: 'firmware: not reported (older firmware: reflash it over USB)' });
  return el('div', { className: 'small' + (f.differs ? ' warn' : ' muted'), title: 'git describe at build time (-dirty: built with uncommitted changes), and when it was compiled',
    textContent: `firmware ${f.ver} · compiled ${f.when}${f.differs ? ` · differs from the hub's (${f.hub}). To update it over the air, press its BOOT button 3 times` : ''}` });
}
// A board's counters per second (its STATS, or SATS from its reports), and the same
// with links between boards off vs on (kept on the Pi, last 10 min of each)
const CNT = [['poke', 'pokes'], ['ack', 'ACKs'], ['drop', 'dropped (not ours)'], ['qfull', 'queue full'], ['apcap', 'own frames thinned'], ['tx_err', 'send errors']];
function counterLines(b) {
  const c = b.counters, cm = b.cmp;
  if (!c && !cm) return null;
  const fmt = (o) => CNT.map(([k, t]) => `${t} ${o[k] ?? '–'}`).join(' · ');
  const rows = [];
  if (c) rows.push(el('div', { className: 'muted small', title: 'Per second, over the board\'s last 5 s', textContent: `/s: ${fmt(c)}${c.peer_hz ? ` · board links ≤ ${c.peer_hz}/s each` : ''}` }));
  if (cm) for (const k of ['off', 'on']) if (cm[k]) {
    rows.push(el('div', { className: 'muted small', textContent: `board links ${k} (${cm[k].n} samples): router ${cm[k].acks} ACK/s · ${fmt(cm[k])}` }));
  }
  return el('div', { className: 'bt-counters' }, ...rows);
}

// ---------------------------------------------------------------- the live stream
// What happened, newest first: motion on each board and link, the light
// switching, boards coming and going, calibration, new devices, the router's
// channel. Click one: the map flies to it.
const STREAM_ICON = {
  motion: 'M2 12h3l3-7 4 14 3-7h7',
  automation: 'M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.8.8 1 1.5 1 2.5h6c0-1 .2-1.7 1-2.5A6 6 0 0 0 12 3z',
  health: 'M3 12h4l2-5 4 10 2-5h6',
  calib: 'M12 3v3M12 18v3M3 12h3M18 12h3M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z',
  device: 'M12 5v14M5 12h14',
  network: 'M2 9a15 15 0 0 1 20 0M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0M12 19.5h.01',
  travel: 'M4 17h11M11 13l4 4-4 4M20 7H9M13 3 9 7l4 4',
};
const stream = { nodes: new Map(), seen: new Set(), first: true };
const stillMotion = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
const streamText = (g) => (g.type === 'motion' ? (g.house ? 'House: motion' : `Motion · ${g.text}`)
  : g.type === 'travel' ? `Walked ${g.text}` : g.text);
function streamGroups(evs) {        // repeats within 2 min: one row, x N
  const out = [];
  for (const e of [...evs].reverse()) {
    const g = out[out.length - 1];
    if (g && !e.open && !g.open && g.type === e.type && g.text === e.text && g.key === e.key && g.t - e.t < 120) {
      g.n++;
      continue;
    }
    out.push(Object.assign({ n: 1 }, e));
  }
  return out.slice(0, 40);
}
function ago(s) {
  s = Math.max(0, Math.round(s));
  return s < 60 ? `${s} s ago` : s < 3600 ? `${Math.floor(s / 60)} min ago` : clock(Date.now() / 1000 - s);
}
function typeIn(node, text) {        // a new entry types itself in (not with reduced motion)
  if (stillMotion.matches || text.length > 80) { node.textContent = text; return; }
  let i = 0;
  node.textContent = '';
  const step = Math.max(1, Math.round(text.length / 18));
  const iv = setInterval(() => {
    i = Math.min(text.length, i + step);
    node.textContent = text.slice(0, i);
    if (i >= text.length) clearInterval(iv);
  }, 16);
}
// Important: what you'd want a phone to say (the watched house, zones, alerts, the
// light, a board gone or back); Everything: every link's flicker too
let streamMode = 'imp';
try { streamMode = localStorage.getItem('ackwave.stream') || 'imp'; } catch (e) { /* private mode */ }
const importantEv = (e) => e.important || e.house || e.type === 'zone' || e.type === 'automation'
  || (e.type === 'health' && /not heard| back| joined/.test(e.text));
document.querySelectorAll('#stream-mode button').forEach((b) => {
  b.classList.toggle('on', b.dataset.m === streamMode);
  b.onclick = () => {
    streamMode = b.dataset.m;
    try { localStorage.setItem('ackwave.stream', streamMode); } catch (e) { /* private mode */ }
    document.querySelectorAll('#stream-mode button').forEach((x) => x.classList.toggle('on', x === b));
    for (const li of stream.nodes.values()) li.remove();
    stream.nodes.clear(); renderStream();
  };
});
function renderStream() {
  const list = $('#stream');
  if (!list || !slow || !slow.events) return;
  const evs = streamMode === 'imp' ? slow.events.filter(importantEv) : slow.events;
  const groups = streamGroups(evs), nowS = Date.now() / 1000, keep = new Set();
  if (!groups.length && !list.querySelector('.stream-empty'))
    list.append(el('li', { className: 'stream-empty muted small', textContent: streamMode === 'imp' ? 'Nothing important yet (Everything shows every flicker).' : 'Waiting for something to happen…' }));
  if (groups.length) { const em = list.querySelector('.stream-empty'); if (em) em.remove(); }
  let prev = null;
  for (const g of groups) {
    keep.add(g.id);
    let li = stream.nodes.get(g.id);
    const fresh = !li;
    if (fresh) {
      li = el('li', { className: `ev ${g.type}` });
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('viewBox', '0 0 24 24');
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', STREAM_ICON[g.type] || STREAM_ICON.device);
      svg.append(path);
      li.append(svg, el('span', { className: 'ev-text' }), el('span', { className: 'ev-meta' }), el('time', {}));
      li.onclick = () => {
        if (li.dataset.keys && window.AckMap.showPath) window.AckMap.showPath(li.dataset.keys.split(' '));
        else if (li.dataset.key && window.AckMap.focus) window.AckMap.focus(li.dataset.key);
      };
      stream.nodes.set(g.id, li);
      if (!stream.first && !stillMotion.matches) li.classList.add('new');
      typeIn(li.children[1], streamText(g));
      li.dataset.text = g.text;
    } else if (li.dataset.text !== g.text) {   // a walk that grew: its new path
      li.children[1].textContent = streamText(g);
      li.dataset.text = g.text;
    }
    li.dataset.keys = g.keys ? g.keys.join(' ') : '';
    li.dataset.key = g.key || '';
    li.classList.toggle('important', !!g.important);
    li.classList.toggle('open', !!g.open);
    li.classList.toggle('clickable', !!g.key);
    li.children[2].textContent = [g.n > 1 ? `×${g.n}` : '', g.type === 'motion' ? (g.open ? 'now' : fmtSpan(g.dur || 0))
      : g.type === 'travel' ? `over ${fmtSpan(g.dur || 0)}` : '']
      .filter(Boolean).join(' · ');
    const age = nowS - g.t;
    li.children[3].textContent = ago(age);
    li.style.setProperty('--age', Math.min(1, age / 1800).toFixed(3));   // older entries fade
    if (prev ? prev.nextSibling !== li : list.firstChild !== li) {
      if (prev) prev.after(li); else list.prepend(li);
    }
    prev = li;
  }
  for (const [id, li] of stream.nodes) if (!keep.has(id)) { li.remove(); stream.nodes.delete(id); }
  stream.first = false;
  const open = groups.filter((g) => g.open && g.type === 'motion').length;
  $('#stream-state').textContent = open ? `${open} moving now` : '';
}

// ---------------------------------------------------------------- motion history
// One row per board (and the watched house) for the last hours, then the
// stretches of motion in words: which boards saw it, which stayed quiet, how
// long it was clear afterwards. Boards firing together = one episode.
let histH = 3, histAt = 0, histData = null;
document.querySelectorAll('#hist-range button').forEach((b) => {
  b.onclick = () => { histH = +b.dataset.h; histAt = 0;
    document.querySelectorAll('#hist-range button').forEach((x) => x.classList.toggle('on', x === b)); loadHist(); };
});
async function loadHist() {
  if (Date.now() - histAt < 15000) return;
  histAt = Date.now();
  try {                                             // /api/ needs the header (without it: 403, and 'Loading…' for ever)
    const r = await fetch(`api/timeline?hours=${histH}`, { headers: { 'X-Ackwave': '1' } });
    if (!r.ok) throw new Error(String(r.status));
    histData = await r.json();
  } catch (e) {
    const list = $('#hist-list');
    if (!histData && list) list.replaceChildren(el('li', { className: 'muted small', textContent: "Couldn't load the motion history; trying again." }));
    histAt = 0;
    return;
  }
  renderHist();
}
const hhmm = (t) => clock(t, true);              // the PC's zone, like every other time on the page
function histEpisodes(spans, keys) {
  const ps = spans.filter((p) => keys.includes(p[2]) && p[1] - p[0] >= 2).sort((a, b) => a[0] - b[0]);
  const eps = [];
  for (const p of ps) {
    const e = eps[eps.length - 1];
    if (e && p[0] <= e.t1 + 20) { e.t1 = Math.max(e.t1, p[1]); e.on.add(p[2]); e.open = e.open || p[3]; }
    else eps.push({ t0: p[0], t1: p[1], on: new Set([p[2]]), open: p[3] });
  }
  return eps;
}
function renderHist() {
  const d = histData;
  if (!d || !d.lanes) return;
  const isBoard = (k) => k === 'board' || (k.startsWith('sat:') && !k.includes('>'));   // the hub too
  const hadMotion = new Set(d.spans.map((p) => p[2]));
  const boards = d.lanes.filter((l) => isBoard(l.key));
  const lanes = [...d.lanes.filter((l) => l.key === 'house')];
  for (const b of boards) {                     // each board, then its links that saw something (which path)
    lanes.push(b);
    lanes.push(...d.lanes.filter((l) => l.key.startsWith(b.key + '>') && hadMotion.has(l.key) && !/→ Hub$/.test(l.name)));
  }
  const name = Object.fromEntries(lanes.map((l) => [l.key, l.key === 'house' ? 'Watched house' : l.key.includes('>') ? '→ ' + l.name.split('→').pop().trim() : l.name]));
  const T0 = d.t0, T1 = d.t1, span = T1 - T0, pct = (t) => `${(100 * (t - T0) / span).toFixed(3)}%`;
  const box = $('#hist-lanes'); box.textContent = '';
  for (const l of lanes) {
    const row = el('div', { className: 'hist-row' + (l.key === 'house' ? ' house' : l.key.includes('>') ? ' link' : '') },
      el('span', { className: 'hist-name', textContent: name[l.key] }));
    const bar = el('div', { className: 'hist-bar' });
    for (const p of d.spans.filter((q) => q[2] === l.key)) {
      const s = el('i', { title: `${hhmm(p[0])} – ${p[3] ? 'now' : hhmm(p[1])} · ${fmtSpan(p[1] - p[0])}` });
      s.style.left = pct(Math.max(T0, p[0])); s.style.width = `max(2px, ${(100 * (p[1] - Math.max(T0, p[0])) / span).toFixed(3)}%)`;
      bar.append(s);
    }
    row.append(bar); box.append(row);
  }
  const axis = el('div', { className: 'hist-row axis' }, el('span', { className: 'hist-name' }));
  const ab = el('div', { className: 'hist-bar' });
  const stepS = histH <= 1 ? 900 : histH <= 3 ? 1800 : 3600;
  for (let t = Math.ceil(T0 / stepS) * stepS; t < T1; t += stepS) {
    const k = el('b', { textContent: clock(t) });     // the PC's clock, like every other time on the page
    k.style.left = pct(t); ab.append(k);
  }
  axis.append(ab); box.append(axis);
  // the stretches, newest first, in words
  const eps = histEpisodes(d.spans, boards.map((l) => l.key)), list = $('#hist-list');
  list.textContent = '';
  const houseSpans = d.spans.filter((p) => p[2] === 'house');
  const zoneEv = ((slow && slow.events) || []).filter((e) => e.type === 'zone');
  for (let i = eps.length - 1; i >= 0; i--) {
    const e = eps[i], next = eps[i + 1];
    const on = [...e.on].map((k) => name[k]), off = boards.filter((l) => !e.on.has(l.key)).map((l) => name[l.key]);
    const inHouse = houseSpans.some((p) => p[0] <= e.t1 + 5 && p[1] >= e.t0 - 5);
    const zones = [...new Set(zoneEv.filter((z) => z.t >= e.t0 - 5 && z.t <= e.t1 + 5).map((z) => z.text.replace(/^(Motion at|Someone in) /, '')))];
    const paths = [...new Set(d.spans.filter((p) => p[2].includes('>') && !/→ Hub$/.test(p[4]) && p[0] <= e.t1 + 3 && p[1] >= e.t0 - 3).map((p) => p[4]))];
    const where = zones.length ? `near ${zones.join(', ')}` : inHouse ? 'in the watched house'
      : off.length ? `${on.join(' + ')}'s side only` : 'seen by every board';
    const li = el('li', { className: 'hist-ep' + (e.open ? ' open' : '') + (inHouse ? ' house' : '') },
      el('time', { textContent: hhmm(e.t0) }),
      el('div', {},
        el('div', { className: 'hist-what', textContent: `${on.join(' + ')} · ${e.open ? 'moving now' : fmtSpan(e.t1 - e.t0)} · ${where}` }),
        paths.length ? el('div', { className: 'small hist-paths', textContent: `paths: ${paths.join(' · ')}` }) : '',
        el('div', { className: 'muted small', textContent: [off.length ? `quiet: ${off.join(', ')}` : '',
          next ? `then clear ${fmtSpan(next.t0 - e.t1)}` : e.open ? '' : `clear since (${fmtSpan(T1 - e.t1)})`].filter(Boolean).join(' · ') })));
    list.append(li);
  }
  if (!eps.length) list.append(el('li', { className: 'muted small', textContent: `No motion on the boards in the last ${histH} h.` }));
  $('#hist-state').textContent = eps.length ? `${eps.length} stretch${eps.length > 1 ? 'es' : ''} of motion` : '';
}
setInterval(() => { if (page === 'classic') loadHist(); }, 5000);

function renderHome() {
  renderBoards();
  renderHomeStatus();
  renderStream();
  const h = slow && slow.house, hh = $('#home-house');
  hh.hidden = !h || h.boards < 2;
  if (h && h.boards >= 2) hh.textContent = h.motion ? `House: motion · seen by ${h.by.join(', ')}` : `House: still · ${h.boards} boards watching`;
  // Where now: the links that see motion (with per-link analysis on)
  const mv = ((slow && slow.radio) || []).filter((r) => r.moving).map((r) => r.label);
  const wn = $('#home-where');
  wn.hidden = !mv.length;
  if (mv.length) wn.textContent = `Seen by ${mv.join(' · ')}`;
  const t = slow && slow.today;
  $('#home-n').textContent = t ? t.periods : '–';
  $('#home-min').textContent = t ? (t.motion_s / 60).toFixed(t.motion_s < 600 ? 1 : 0) : '–';
  $('#home-blips').textContent = t ? t.blips : '–';
}

// ---------------------------------------------------------------- where and when
// The timeline from /api/timeline: one lane per link over the last hours,
// and the same periods as a list (merged across links: one motion, the links
// that saw it). Loaded on Home every 20 s and when the range changes.
const where = { hours: 6, data: null, sel: null, timer: null };
let whereHours = 6;
try { whereHours = +localStorage.getItem('ackwave.where') || 6; } catch (e) { /* private mode */ }
const WHERE_HOURS = [0.008333, 0.083333, 0.5, 1, 6, 24, 168];   // 30 s, 5 min, 30 min, 1 h, 6 h, 24 h, 7 days
where.hours = WHERE_HOURS.includes(whereHours) ? whereHours : 6;
async function loadWhere() {
  try {
    const r = await fetch(`api/timeline?hours=${where.hours}`, { headers: { 'X-Ackwave': '1' } });
    if (!r.ok) throw new Error(r.status);
    where.data = await r.json();
    $('#where-state').textContent = `updated ${clock(Date.now() / 1000)}`;
  } catch (e) {
    $('#where-state').textContent = 'could not load';
  }
  if (page === 'classic') { drawWhere(); renderWhereList(); renderActList(); }
}
function whereRange(h) {
  where.hours = h; where.sel = null;
  try { localStorage.setItem('ackwave.where', String(h)); } catch (e) { /* private mode */ }
  for (const b of $('#where-range').children) b.classList.toggle('on', +b.dataset.h === h);
  loadWhere();
  clearInterval(where.timer);                       // short ranges move quickly: refresh them more often
  if (page === 'classic') where.timer = setInterval(loadWhere, h < 0.1 ? 2000 : h <= 1 ? 5000 : 20000);
}
for (const b of $('#where-range').children) b.onclick = () => whereRange(+b.dataset.h);
const isAct = (k) => k === 'activity' || k.startsWith('act:');   // an activity lane (hub, or act:<mac>)
function whereEvents() {
  // all lanes' periods merged into motions (gaps under 10 s join), newest first
  const d = where.data;
  if (!d) return [];
  const name = Object.fromEntries(d.lanes.map((l) => [l.key, l.name]));
  const ps = d.spans.slice().sort((a, b) => a[0] - b[0]);
  const out = [];
  for (const [a, b, key, going] of ps) {
    if (isAct(key)) continue;                      // activities aren't motion
    const e = out[out.length - 1];
    if (e && a <= e.t1 + 10) {
      e.t1 = Math.max(e.t1, b); e.keys.add(key); e.going = e.going || going;
    } else out.push({ t0: a, t1: b, keys: new Set([key]), going });
  }
  for (const e of out) e.names = [...e.keys].sort((x, y) => (x === 'board' ? -1 : y === 'board' ? 1 : 0)).map((k) => name[k] || k);
  return out.reverse();
}
function fmtSpan(s) {               // a motion's length: '45 s', '3 min 20 s', '1 h 5 min'
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s % 60 && s < 600 ? ` ${s % 60} s` : ''}`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
function dayClock(t) {                     // "14:32", or "Tue 14:32" when not today
  const z = zp(t), now = zp(Date.now() / 1000);
  return z.y === now.y && z.mo === now.mo && z.d === now.d ? clock(t) : `${DAY[z.wd]} ${clock(t)}`;
}
function renderWhereList() {
  const ev = whereEvents();
  $('#where-hint').hidden = !where.data || where.data.per_link;
  fillList($('#where-list'), ev.slice(0, 60).map((e) => {
    const li = el('li', { className: (e.going ? 'going' : '') + (where.sel === e.t0 ? ' on' : '') },
      el('b', { textContent: dayClock(e.t0) }),
      el('span', { textContent: e.going ? `${fmtSpan(e.t1 - e.t0)}, now` : fmtSpan(e.t1 - e.t0) }),
      el('span', { className: 'who', textContent: e.names.join(' · ') }));
    li.onclick = () => { where.sel = where.sel === e.t0 ? null : e.t0; drawWhere(); renderWhereList(); };
    return li;
  }), where.data ? 'no motion in this time' : 'loading…');
}
function drawWhere() {
  const d = where.data, box = $('#where'), cv = box.querySelector('canvas');
  if (!d) return;
  const dpr = window.devicePixelRatio || 1;
  const lanes = d.lanes, LH = 22, AX = 18, w = box.clientWidth, h = lanes.length * LH + AX;
  const G = Math.min(150, Math.max(84, w * 0.2));             // label gutter
  cv.style.height = `${h}px`;
  cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const t0 = d.t0, t1 = d.t1, X = (t) => G + (t - t0) / (t1 - t0) * (w - G);
  const row = Object.fromEntries(lanes.map((l, i) => [l.key, i]));
  const sel = where.sel !== null ? whereEvents().find((e) => e.t0 === where.sel) : null;
  if (sel) {                                                  // the period picked in the list
    ctx.fillStyle = C.blue; ctx.globalAlpha = .25;
    const xa = Math.max(G, X(sel.t0) - 3), xb = Math.min(w, X(sel.t1) + 3);
    ctx.fillRect(xa, 0, Math.max(6, xb - xa), lanes.length * LH);
    ctx.globalAlpha = 1;
  }
  ctx.font = '12px ui-sans-serif, system-ui, sans-serif';
  ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
  lanes.forEach((ln, i) => {
    const y = i * LH;
    ctx.fillStyle = C.grid; ctx.fillRect(G, y + 4, w - G, LH - 8);
    ctx.fillStyle = ln.key === 'board' || ln.key === 'house' ? C.fg : C.muted;
    let label = ln.name;
    while (label.length > 3 && ctx.measureText(label).width > G - 10) label = label.slice(0, -2) + '…';
    ctx.fillText(label, 0, y + LH / 2);
  });
  for (const [a, b, key] of d.spans) {
    const i = row[key];
    if (i === undefined) continue;
    const xa = Math.max(G, X(a)), xb = Math.min(w, X(b));
    if (xb < G || xa > w) continue;
    ctx.fillStyle = key === 'board' || key === 'house' ? C.motion : isAct(key) ? C.blue : C.brief;
    ctx.fillRect(xa, i * LH + 4, Math.max(2, xb - xa), LH - 8);   // at least 2 px: a short one still shows
  }
  ctx.font = '11px ui-sans-serif, system-ui, sans-serif'; ctx.fillStyle = C.bg || '#0d1116';
  for (const [a, b, key, , name] of d.spans) {    // an activity's name, where it fits
    if (!isAct(key) || row[key] === undefined) continue;
    const xa = Math.max(G, X(a)), xb = Math.min(w, X(b));
    if (xb - xa > ctx.measureText(name).width + 8) ctx.fillText(name, xa + 4, row[key] * LH + LH / 2 + 1);
  }
  ctx.font = FONT; ctx.fillStyle = C.muted; ctx.textBaseline = 'top'; ctx.textAlign = 'center';
  const { ticks, step } = timeTicks(t0, t1, w - G);
  for (const t of ticks) {
    const x = X(t), label = step >= 86400 ? dayClock(t) : clock(t, step < 60), tw = ctx.measureText(label).width;
    if (x - tw / 2 >= G && x + tw / 2 <= w) ctx.fillText(label, x, lanes.length * LH + 4);
  }
  ctx.textAlign = 'left';
  hoverable('#where', { r: { l: G, r: w, t: 0, b: lanes.length * LH }, o: { t0, t1, y0: 0, y1: 1 } }, (t) => {
    const tol = (t1 - t0) / (w - G) * 3;                      // 3 px either side: easy to hit with a finger
    const saw = lanes.filter((ln) => !isAct(ln.key) && d.spans.some(([a, b, k]) => k === ln.key && a - tol <= t && t <= b + tol));
    const acts = lanes.filter((ln) => isAct(ln.key)).map((ln) => [ln, d.spans.find(([a, b, k]) => k === ln.key && a <= t && t <= b)])
      .filter(([, sp]) => sp).map(([ln, sp]) => `${ln.name.replace(/^Activity( · )?/, '') || 'activity'}: ${sp[4]}`);
    return [saw.length ? `motion: ${saw.map((l) => l.name).join(', ')}` : 'no motion', ...acts];
  });
}

// ---------------------------------------------------------------- canvas helpers
function canvasFor(id) {
  const box = $(id), cv = box.querySelector('canvas');
  const dpr = window.devicePixelRatio || 1;
  const w = box.clientWidth, h = box.clientHeight;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.font = page === 'graphs' ? MONO : FONT;
  return { ctx, w, h };
}

const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600];
function timeTicks(t0, t1, px) {
  const want = Math.max(2, Math.floor(px / 95));
  const step = STEPS.find((s) => (t1 - t0) / s <= want) || STEPS[STEPS.length - 1];
  const out = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) out.push(t);
  return { ticks: out, step };
}
// Times are shown in the PC's time zone (the server says which), whatever
// device views the page; the browser's own zone until it is known.
let tzFmt = null, tzName = null, tzMemo = [NaN, null];
// How well signal strength places things here (localize.py check): Home's badge, the Map's line
function renderPlaceCheck(sel, badge) {
  const e = $(sel);
  if (!e || !window.AckMap || !window.AckMap.placeCheckText) return;
  const c = slow && slow.loc_check, t = window.AckMap.placeCheckText();
  e.hidden = !t;
  if (!t) return;
  const txt = badge ? `placement ±${window.AckMap.placeCheckMean()}` : `${t}. Tap Accuracy to see each check on the map.`;
  if (e.textContent !== txt) e.textContent = txt;
  e.title = t + (c && c.env ? ` · this house: signal fades with n = ${c.env.n.toFixed(1)} (${c.env.pairs} board pairs)` : '');
  e.classList.toggle('good', !!(c && c.mean_err !== null && c.mean_err <= 1.5));
}
// The Map's self-check (tools/selfcheck.py): how close the dot is when someone is right by a board
function renderSelfCheck() {
  const c = slow && slow.selfcheck, e = $('#map-check');
  if (!c || !e) return;
  const ft = (m) => (m == null ? '–' : `${Math.round(m / 0.3048)} ft`);
  const unitFt = !slow.map_unit || slow.map_unit === 'ft';
  const d = (m) => (unitFt ? ft(m) : `${m.toFixed(1)} m`);
  if (!c.moments && !c.moving_s) { e.textContent = 'Self-check: waiting for movement (it measures the dot by itself, no walking needed).'; return; }
  const parts = [];
  if (c.moments) parts.push(c.with_dot ? `when someone is right by a board, the dot is ${d(c.err)} from it (median; 80% within ${d(c.err80)})`
    : 'when someone is right by a board, no dot was shown');
  if (c.shown != null) parts.push(`the dot shows for ${Math.round(100 * c.shown)}% of the time something moves`);
  const per = (c.boards || []).filter((b) => b.err != null).map((b) => `${b.name} ${d(b.err)}`).join(' · ');
  e.replaceChildren(el('b', { textContent: 'Self-check: ' }), parts.join('; '),
    el('span', { className: 'muted', textContent: ` · ${c.moments} moments since ${clock(c.since, false)}${per ? ` · ${per}` : ''}` }));
}

// Settings: the house's time zone (the add-on writes alerts and logs in it too)
const TZ_COMMON = [['America/New_York', 'Eastern (New York)'], ['America/Chicago', 'Central (Chicago)'],
  ['America/Denver', 'Mountain (Denver)'], ['America/Phoenix', 'Arizona (Phoenix, no daylight saving)'],
  ['America/Los_Angeles', 'Pacific (Los Angeles, California)'], ['America/Anchorage', 'Alaska (Anchorage)'],
  ['Pacific/Honolulu', 'Hawaii (Honolulu)'], ['America/Toronto', 'Eastern, Canada (Toronto)'], ['America/Vancouver', 'Pacific, Canada (Vancouver)'],
  ['Europe/London', 'UK (London)'], ['Europe/Berlin', 'Central Europe (Berlin)'], ['Asia/Kolkata', 'India (Kolkata)'],
  ['Asia/Tokyo', 'Japan (Tokyo)'], ['Australia/Sydney', 'Australia, east (Sydney)']];
function renderTz() {
  const sel = $('#tz-sel');
  if (!slow || document.activeElement === sel) return;
  const auto = slow.tz_auto || '', cur = slow.tz_set || '';
  const sig = `${auto}|${cur}`;
  if (sel.dataset.sig !== sig) {
    sel.dataset.sig = sig;
    const common = new Set(TZ_COMMON.map(([z]) => z));
    let all = [];
    try { all = Intl.supportedValuesOf('timeZone').filter((z) => !common.has(z)); } catch (e) { /* older browser: the common ones */ }
    if (cur && !common.has(cur) && !all.includes(cur)) all.unshift(cur);
    sel.replaceChildren(el('option', { value: '', textContent: `Automatic: Home Assistant's${auto ? ` (${auto.replace(/_/g, ' ')})` : ''}` }),
      el('optgroup', { label: 'Common' }, ...TZ_COMMON.map(([z, n]) => el('option', { value: z, textContent: n }))),
      ...(all.length ? [el('optgroup', { label: 'Every zone' }, ...all.map((z) => el('option', { value: z, textContent: z.replace(/_/g, ' ') })))] : []));
    sel.value = cur;
  }
  const cs = $('#clock-sel');
  if (document.activeElement !== cs) {
    cs.value = slow.clock || 'auto';
    cs.options[0].textContent = `Automatic (${slow.clock12 === false ? '24-hour' : '12-hour'} for this zone)`;
  }
  $('#tz-now').textContent = `Now ${clock(Date.now() / 1000, false)}, ${dayLabel(Date.now() / 1000)} · ${(slow.tz || 'this device\'s zone').replace(/_/g, ' ')}`;
}
$('#tz-sel').onchange = (e) => cmd({ cmd: 'timezone', name: e.target.value });
$('#clock-sel').onchange = (e) => cmd({ cmd: 'clock', mode: e.target.value });

function setTimeZone(name) {
  if (name === tzName) return;
  tzName = name; tzMemo = [NaN, null];
  try {
    tzFmt = new Intl.DateTimeFormat('en-US', { timeZone: name || undefined, hourCycle: 'h23', weekday: 'short',
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch (e) { tzFmt = null; }                    // an unknown zone: the browser's
}
setTimeZone(null);
const WD = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
function zp(t) {                                   // {y, mo, d, h, mi, s, wd} of wall time t in the PC's zone
  const k = Math.floor(t);
  if (tzMemo[0] === k) return tzMemo[1];
  const o = {};
  if (tzFmt) for (const { type, value } of tzFmt.formatToParts(new Date(k * 1000))) o[type] = value;
  const d = new Date(k * 1000);
  const z = tzFmt ? { y: +o.year, mo: +o.month, d: +o.day, h: +o.hour % 24, mi: +o.minute, s: +o.second, wd: WD[o.weekday] }
    : { y: d.getFullYear(), mo: d.getMonth() + 1, d: d.getDate(), h: d.getHours(), mi: d.getMinutes(), s: d.getSeconds(), wd: d.getDay() };
  tzMemo = [k, z];
  return z;
}
function clock(t, withSec) {
  const z = zp(t), p = (n) => String(n).padStart(2, '0');
  if (clock12) {                                  // 3:05 PM (Settings: 12-hour clock)
    const h = z.h % 12 || 12;
    return `${h}:${p(z.mi)}${withSec ? `:${p(z.s)}` : ''} ${z.h < 12 ? 'AM' : 'PM'}`;
  }
  return withSec ? `${p(z.h)}:${p(z.mi)}:${p(z.s)}` : `${p(z.h)}:${p(z.mi)}`;
}
let clock12 = true;                               // from Settings (slow.clock12); 12-hour until it says
function hourLabel(h) {                           // an hour mark on a chart: 3 PM or 15:00
  return clock12 ? `${h % 12 || 12} ${h < 12 ? 'AM' : 'PM'}` : `${String(h).padStart(2, '0')}:00`;
}

// A plot frame: margins for y labels (left), threshold labels (right), time labels (bottom).
function frame(ctx, w, h, o) {
  const r = { l: o.left ?? 40, r: w - (o.right ?? 12), t: 6, b: h - (o.notime ? 6 : 20) };
  const X = (t) => r.l + (t - o.t0) / (o.t1 - o.t0) * (r.r - r.l);
  const Y = (v) => r.b - (v - o.y0) / (o.y1 - o.y0) * (r.b - r.t);
  ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.fillStyle = C.muted;
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (const v of o.yticks || []) {
    const y = Math.round(Y(v)) + .5;
    ctx.beginPath(); ctx.moveTo(r.l, y); ctx.lineTo(r.r, y); ctx.stroke();
    ctx.fillText(String(v), r.l - 6, y);
  }
  const { ticks, step } = timeTicks(o.t0, o.t1, r.r - r.l);
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  for (const t of ticks) {
    const x = Math.round(X(t)) + .5;
    ctx.beginPath(); ctx.moveTo(x, r.t); ctx.lineTo(x, r.b); ctx.stroke();
    if (o.notime || x - r.l < 24 || r.r - x < 24) continue;   // too close to an edge: the label would collide
    ctx.fillText(clock(t, step < 60), x, r.b + 5);
  }
  ctx.strokeStyle = C.line;
  ctx.strokeRect(r.l + .5, r.t + .5, r.r - r.l - 1, r.b - r.t - 1);
  return { r, X, Y, o };
}

// ---------------------------------------------------------------- readout under the cursor
// Every chart shows the time and values under the mouse or finger: a line on
// the chart and a small box beside it (DOM, so the canvas isn't redrawn).
const hov = {};                          // chart id -> { x, y, f, info, line, tip }
function hoverable(id, f, info) {
  const box = $(id);
  let h = hov[id];
  if (!h) {
    h = hov[id] = { x: null, y: 0 };
    h.line = Object.assign(document.createElement('div'), { className: 'cross', hidden: true });
    h.tip = Object.assign(document.createElement('div'), { className: 'tip', hidden: true });
    box.append(h.line, h.tip);
    const move = (e) => {
      const b = box.getBoundingClientRect();
      h.x = e.clientX - b.left; h.y = e.clientY - b.top;
      showHover(id);
    };
    const hide = () => { h.x = null; showHover(id); };
    box.addEventListener('pointermove', move);
    box.addEventListener('pointerdown', move);
    // A mouse leaving hides the readout; a finger lifting keeps it (tap elsewhere hides it)
    box.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'touch') hide(); });
    box.addEventListener('pointercancel', hide);    // the page started scrolling instead
    document.addEventListener('pointerdown', (e) => { if (!box.contains(e.target)) hide(); });
  }
  h.f = f; h.info = info;
  showHover(id);
}
function showHover(id) {
  const h = hov[id], f = h.f;
  const on = h.x !== null && !!f && h.x >= f.r.l && h.x <= f.r.r;
  h.line.hidden = h.tip.hidden = !on;
  if (!on) return;
  const t = f.o.t0 + (h.x - f.r.l) / (f.r.r - f.r.l) * (f.o.t1 - f.o.t0);
  const v = f.o.y0 + (f.r.b - h.y) / (f.r.b - f.r.t) * (f.o.y1 - f.o.y0);
  h.line.style.cssText = `left:${h.x}px;top:${f.r.t}px;height:${f.r.b - f.r.t}px`;
  h.tip.replaceChildren(Object.assign(document.createElement('b'), { textContent: clock(t, true) }));
  for (const line of h.info(t, v)) if (line) h.tip.append(Object.assign(document.createElement('div'), { textContent: line }));
  const left = h.x < (f.r.l + f.r.r) / 2;      // beside the line, on the roomier side
  const bw = $(id).clientWidth;                // never wider than the room beside the line
  h.tip.style.cssText = `top:${f.r.t + 4}px;max-width:${Math.max(90, (left ? bw - h.x : h.x) - 14)}px;` +
    (left ? `left:${h.x + 10}px` : `right:${bw - h.x + 10}px`);
}
// Index of the value in the sorted array closest to t, or -1 if none within tol
function nearest(t, arr, tol) {
  let lo = 0, hi = arr.length - 1;
  if (hi < 0) return -1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] < t) lo = m + 1; else hi = m; }
  if (lo > 0 && t - arr[lo - 1] < arr[lo] - t) lo--;
  return Math.abs(arr[lo] - t) <= tol ? lo : -1;
}
const inSpan = (spans, t) => (spans || []).some(([a, b]) => a <= t && t <= b);

function band(ctx, f, a, b, color, alpha) {
  const x0 = Math.max(f.X(a), f.r.l), x1 = Math.min(f.X(b), f.r.r);
  if (x1 <= x0) return;
  ctx.globalAlpha = alpha; ctx.fillStyle = color;
  ctx.fillRect(x0, f.r.t, x1 - x0, f.r.b - f.r.t);
  ctx.globalAlpha = 1;
}

function polyline(ctx, f, t, v, gap, ymax) {
  ctx.beginPath();
  let pen = false;
  for (let i = 0; i < t.length; i++) {
    if (i && t[i] - t[i - 1] > gap) pen = false;
    if (v[i] === null) { pen = false; continue; }   // nothing known then: a gap, never a line to 0
    const x = f.X(t[i]), y = f.Y(Math.min(v[i], ymax));
    if (x < f.r.l - 1) { pen = false; continue; }
    if (pen) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    pen = true;
  }
  ctx.stroke();
}

// Labels in the right margin, pushed apart so they never overlap.
function marginLabels(ctx, f, items) {
  items = items.map((it) => ({ ...it, y: Math.max(f.Y(it.v), f.r.t + 5) })).sort((a, b) => a.y - b.y);
  for (let i = 1; i < items.length; i++) items[i].y = Math.max(items[i].y, items[i - 1].y + 13);
  ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
  for (const it of items) {
    ctx.fillStyle = it.color;
    ctx.fillText(it.text, f.r.r + 6, Math.min(Math.max(it.y, f.r.t + 5), f.r.b - 3));
  }
}

function niceTicks(max, n = 4) {
  const raw = max / n, p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw);
  const out = [];
  for (let v = 0; v <= max + 1e-9; v += step) out.push(+v.toFixed(2));
  return out;
}

// ---------------------------------------------------------------- charts
function drawScore(id = '#score', compact = false) {
  const { ctx, w, h } = canvasFor(id);
  const msg = $(`${id}-msg`);
  if (!fast || !fast.score) { msg.textContent = 'waiting for data…'; return; }
  const s = fast.score, [t0, t1] = liveWindow();
  let ymax = s.on_s * 1.6;
  for (const se of s.series) for (const v of se.v) ymax = Math.max(ymax, v * 1.12);
  if (s.long) for (const v of s.long.v) ymax = Math.max(ymax, v * 1.12);
  ymax = Math.min(ymax, 40);
  const f = frame(ctx, w, h, { t0, t1, y0: 0, y1: ymax, yticks: niceTicks(ymax), ...(compact ? { left: 34, right: 78 } : GUT) });
  ctx.save();
  ctx.beginPath(); ctx.rect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t); ctx.clip();
  for (const [a, b] of s.cal) band(ctx, f, a, b, C.cal, .14);
  for (const [a, b] of s.scans) band(ctx, f, a, b, C.scan, .18);
  for (const [a, b] of s.motion) band(ctx, f, a, b, C.motion, .14);
  ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
  for (const [v, col] of [[1, C.muted], [s.on_l, C.long], [s.on_s, C.motion]]) {
    ctx.strokeStyle = col; ctx.globalAlpha = .75;
    ctx.beginPath(); ctx.moveTo(f.r.l, f.Y(v)); ctx.lineTo(f.r.r, f.Y(v)); ctx.stroke();
  }
  ctx.globalAlpha = 1;
  for (const se of s.series) {
    ctx.strokeStyle = se.color; ctx.lineWidth = se.dash === 'solid' ? 1.4 : 1.1;
    ctx.setLineDash(se.dash === 'solid' ? [] : se.dash === 'dash' ? [5, 3] : [1.5, 3]);
    ctx.globalAlpha = se.dash === 'dot' ? .75 : .9;
    polyline(ctx, f, se.t, se.v, s.gap, ymax * 1.5);
  }
  ctx.globalAlpha = 1; ctx.setLineDash([]);
  if (s.long) { ctx.strokeStyle = C.long; ctx.lineWidth = 2.4; polyline(ctx, f, s.long.t, s.long.v, s.gap, ymax * 1.5); }
  for (const hop of s.hops) {                      // channel hop: a line + marker, no text
    const x = f.X(hop);
    ctx.strokeStyle = C.fg; ctx.globalAlpha = .45; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, f.r.t); ctx.lineTo(x, f.r.b); ctx.stroke();
    ctx.globalAlpha = 1; ctx.fillStyle = C.fg;
    ctx.beginPath(); ctx.moveTo(x - 4, f.r.t); ctx.lineTo(x + 4, f.r.t); ctx.lineTo(x, f.r.t + 6); ctx.fill();
  }
  for (const [t, m] of s.board) {                  // the board's own verdict: ticks on the floor
    ctx.fillStyle = m ? C.motion : C.still;
    ctx.fillRect(f.X(t) - 1, f.r.b - 7, 2, 7);
  }
  ctx.restore();
  marginLabels(ctx, f, [
    { v: s.on_s, text: `fast ×${s.on_s.toFixed(1)}`, color: C.motion },
    { v: s.on_l, text: `slow ×${s.on_l.toFixed(1)}`, color: C.long },
    { v: 1, text: 'quiet', color: C.muted },
  ]);
  msg.textContent = s.calibrating && compact ? 'calibrating: keep still' : '';
  if (!compact) {
    const st = $('#score-state');                  // status lives in the header, never on the data
    st.hidden = !s.calibrating;
    st.textContent = 'calibrating · keep still';
    renderLegend(s);
  }
  hoverable(id, f, (t) => {
    const tol = Math.max(s.gap, (t1 - t0) / 150), out = [];
    for (const se of s.series) {
      const i = nearest(t, se.t, tol);
      if (i >= 0) out.push(`${se.label} ×${se.v[i].toFixed(1)}`);
    }
    const i = s.long ? nearest(t, s.long.t, tol) : -1;
    if (i >= 0) out.push(`slow window ×${s.long.v[i].toFixed(1)}`);
    if (!out.length) out.push('no data');
    else out.push(`(motion at ×${s.on_s.toFixed(1)} fast or ×${s.on_l.toFixed(1)} slow)`);
    out.push(inSpan(s.motion, t) && 'motion', inSpan(s.scans, t) && 'router scan (ignored)', inSpan(s.cal, t) && 'calibrating');
    return out;
  });
}

let legendKey = '';
function renderLegend(s) {
  const items = s.series.map((se) => [se.label, se.color, se.dash]);
  items.push(['slow window (4 s)', C.long, 'solid-thick']);
  if (s.scans.length) items.push(['router scan (ignored)', C.scan, 'band']);
  if (s.hops.length) items.push(['channel hop ▼', C.fg, 'none']);
  items.push(['board verdict ▮', C.still, 'none']);
  const key = JSON.stringify(items);
  if (key === legendKey) return;
  legendKey = key;
  const box = $('#score-legend');
  box.replaceChildren();
  for (const [label, color, dash] of items) {
    const sp = document.createElement('span');
    if (dash !== 'none') {
      const i = document.createElement('i');
      i.style.color = color; i.style.background = color;
      i.className = dash === 'dash' ? 'dash' : dash === 'dot' ? 'dot' : dash === 'band' ? '' : 'line';
      if (dash === 'solid-thick') i.style.height = '4px';
      sp.append(i);
    }
    sp.append(label);
    box.append(sp);
  }
}

// magma-like colour map, 0..20 dB
const MAGMA = [[0, 0, 4], [40, 11, 84], [101, 21, 110], [159, 42, 99], [212, 72, 66], [245, 125, 21], [250, 193, 39], [252, 255, 164]];
function magma(x) {
  x = Math.max(0, Math.min(1, x)) * (MAGMA.length - 1);
  const i = Math.min(Math.floor(x), MAGMA.length - 2), f = x - i, a = MAGMA[i], b = MAGMA[i + 1];
  return `rgb(${a[0] + (b[0] - a[0]) * f | 0},${a[1] + (b[1] - a[1]) * f | 0},${a[2] + (b[2] - a[2]) * f | 0})`;
}

// The hub's, from the stream; or another board's on USB: src = { d, span } (graphs.js)
function drawDoppler(src = null) {
  const { ctx, w, h } = canvasFor('#doppler');
  const msg = $('#doppler-msg');
  if (!src && (!fast || !fast.window)) { msg.textContent = 'waiting for data…'; return; }
  const [t0, t1] = src ? src.span : liveWindow(), d = src ? src.d : slow && slow.doppler;
  const scans = !src && fast.score ? fast.score.scans : [];
  const fmax = d ? d.fmax : 50;
  const f = frame(ctx, w, h, { t0, t1, y0: 0, y1: fmax, yticks: [0, 10, 20, 30, 40, 50].filter((v) => v <= fmax), notime: graphWin <= 600, ...GUT });
  if (!d) { msg.textContent = 'collecting (needs the router\'s ACKs)'; return; }
  msg.textContent = '';
  ctx.save();
  ctx.beginPath(); ctx.rect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t); ctx.clip();
  ctx.fillStyle = '#05060a'; ctx.fillRect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t);
  const nb = d.db[0].length, bh = (f.r.b - f.r.t) / nb;
  for (let i = 0; i < d.t.length; i++) {
    const x0 = f.X(d.t[i]), x1 = f.X(d.t[i] + d.step) + 1;
    const row = d.db[i];
    for (let j = 0; j < nb; j++) {
      if (row[j] <= 0) continue;
      ctx.fillStyle = magma(row[j] / 20);
      ctx.fillRect(x0, f.r.b - (j + 1) * bh, x1 - x0, bh + .5);
    }
  }
  for (const [a, b] of scans) band(ctx, f, a, b, C.scan, .25);
  ctx.setLineDash([2, 3]); ctx.strokeStyle = C.muted;
  ctx.beginPath(); ctx.moveTo(f.r.l, f.Y(d.low)); ctx.lineTo(f.r.r, f.Y(d.low)); ctx.stroke();
  ctx.restore();
  hoverable('#doppler', f, (t, hz) => {
    const i = nearest(t - d.step / 2, d.t, d.step), j = Math.floor(hz / fmax * nb);
    if (i < 0 || j < 0 || j >= nb) return ['no data'];
    return [`${hz.toFixed(0)} Hz`, d.db[i][j] > 0 ? `${d.db[i][j]} dB over the quiet room` : 'as the quiet room',
      inSpan(scans, t) && 'router scan (ignored)'];
  });
}

// The hub's, from the stream; or any board's history: src = { pts, span } (graphs.js)
function drawBreath(src = null) {
  const { ctx, w, h } = canvasFor('#breath');
  if (!src && (!fast || !fast.window)) return;
  const [t0, t1] = src ? src.span : liveWindow();
  const pts = (src ? src.pts : fast.breathing) || [];
  const f = frame(ctx, w, h, { t0, t1, y0: 0, y1: 36, yticks: [0, 12, 24, 36], notime: true, ...GUT });
  ctx.fillStyle = C.still; ctx.globalAlpha = .07;
  ctx.fillRect(f.r.l, f.Y(20), f.r.r - f.r.l, f.Y(12) - f.Y(20));
  ctx.globalAlpha = 1;
  for (const [t, rate, level] of pts) {
    const x = f.X(t);
    if (x < f.r.l || x > f.r.r) continue;
    if (level === 'none') {
      ctx.fillStyle = C.muted; ctx.globalAlpha = .5;
      ctx.fillRect(x - 1, f.Y(1.2) - 1, 2, 2); ctx.globalAlpha = 1;
      continue;
    }
    ctx.beginPath(); ctx.arc(x, f.Y(rate), level === 'clear' ? 4 : 3.5, 0, Math.PI * 2);
    if (level === 'clear') { ctx.fillStyle = C.still; ctx.fill(); }
    else { ctx.strokeStyle = C.brief; ctx.lineWidth = 1.5; ctx.stroke(); }
  }
  $('#breath-msg').textContent = pts.length || !src ? '' : src.none;
  hoverable('#breath', f, (t) => {
    const i = nearest(t, pts.map((p) => p[0]), Math.max(3, (t1 - t0) / 150));
    if (i < 0) return ['no reading'];
    return [pts[i][2] === 'none' ? 'no breathing found' : `${pts[i][1].toFixed(0)} a minute (${pts[i][2]})`];
  });
}

function drawTimeline(id = '#timeline', compact = false) {
  const { ctx, w, h } = canvasFor(id);
  const tl = slow && slow.timeline;
  if (!tl) return;
  const ymax = tl.on_s * 1.8;
  const f = frame(ctx, w, h, { t0: tl.start, t1: tl.end, y0: 0, y1: ymax, yticks: compact ? [] : niceTicks(ymax, 3), left: compact ? 8 : GUT.left, right: compact ? 8 : GUT.right });
  ctx.save();
  ctx.beginPath(); ctx.rect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t); ctx.clip();
  for (const [a, b] of tl.cal) band(ctx, f, a, b, C.cal, .2);
  for (const [a, b, brief] of tl.motion) {
    if (brief) { ctx.fillStyle = C.brief; ctx.fillRect(f.X(a) - .75, f.Y(ymax * .22), 1.5, f.r.b - f.Y(ymax * .22)); }
    else band(ctx, f, a, Math.max(b, a + (tl.end - tl.start) / 600), C.motion, .33);
  }
  ctx.fillStyle = C.scan;
  for (const a of tl.scans) ctx.fillRect(f.X(a) - .75, f.r.t, 1.5, 10);
  ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
  for (const [v, col] of [[tl.on_l, C.long], [tl.on_s, C.motion]]) {
    ctx.strokeStyle = col; ctx.globalAlpha = .5;
    ctx.beginPath(); ctx.moveTo(f.r.l, f.Y(v)); ctx.lineTo(f.r.r, f.Y(v)); ctx.stroke();
  }
  ctx.globalAlpha = 1; ctx.setLineDash([]);
  if (tl.t && !compact) {
    const gap = Math.max(5, (tl.end - tl.start) / 300);
    ctx.strokeStyle = C.blue; ctx.lineWidth = .9; ctx.globalAlpha = .85;
    polyline(ctx, f, tl.t, tl.s, gap, ymax * .98);
    ctx.globalAlpha = 1; ctx.strokeStyle = C.long; ctx.lineWidth = 1.4;
    polyline(ctx, f, tl.t, tl.l, gap, ymax * .98);
  }
  ctx.restore();
  hoverable(id, f, (t) => {
    const i = tl.t ? nearest(t, tl.t, Math.max(3, (tl.end - tl.start) / 200)) : -1;
    const m = tl.motion.find(([a, b]) => a - 1 <= t && t <= b + 1);
    return [i >= 0 ? `fast ×${tl.s[i].toFixed(1)} · slow ×${tl.l[i].toFixed(1)}` : 'no data',
      m && (m[2] ? 'brief blip' : 'motion'), inSpan(tl.cal, t) && 'calibrating'];
  });
}

// ---------------------------------------------------------------- render loops
// Only the page on screen is drawn (hidden canvases have no size); switching
// pages draws the new one from the latest data at once.
function renderFast() {
  if (!fast) return;
  renderHeader(fast.header);
  renderActHome();
  if (page === 'activity') renderActNow();
  if (page === 'map' || page === 'classic' || page === 'home') window.AckMap.update(null, fast.header, true);   // the verdict pulses the router link (no list rebuild)
  if (!paused) drawLive(true);
}

// The moving charts, about 30 times a second while their page is on screen
let lastFrame = 0, lastDop = 0;
function drawLive(force = false) {
  if (!fast || document.hidden) return;
  const now = performance.now();
  if (!force && now - lastFrame < 33) return;
  lastFrame = now;
  if (page === 'classic') drawScore('#home-live', true);
  else if (page === 'graphs') {
    if (window.Graphs) window.Graphs.live();                  // margins, and every panel not from the stream
    const hub = !window.Graphs || window.Graphs.isHub();      // the stream's panels are the hub's only
    if (hub && graphWin <= 600) { drawScore(); drawBreath(); }
    if (hub && (force || now - lastDop > 100)) { drawDoppler(); lastDop = now; }   // the heavy one: 10 a second
  } else if (page === 'links' && slow && slow.links) drawLanes();
}
function frameLoop() {
  if (!paused) drawLive();
  requestAnimationFrame(frameLoop);
}

function renderSlow() {
  if (!slow) return;
  if (window.Insights && ['home', 'log', 'settings'].includes(page)) window.Insights.render();
  setTimeZone(slow.tz || null);
  if (typeof slow.clock12 === 'boolean' && slow.clock12 !== clock12) {   // the clock setting changed: every strip redrawn
    clock12 = slow.clock12;
    for (const e of document.querySelectorAll('[data-sig]')) e.dataset.sig = '';
  }
  const n = slow.network;
  $('#net').textContent = n && n.ap_list && n.ap_list.length ? `${n.ap_list.length} chosen access point${n.ap_list.length > 1 ? 's' : ''}`
    : n && n.name ? `${n.name}${n.how === 'default' ? '' : n.how === 'chosen' ? ' · chosen' : ''}` : '';
  if (page === 'home' && window.Overview) { window.Overview.render(); window.AckMap.update(slow, fast && fast.header); if (window.Buzzer) window.Buzzer.home(); renderPlaceCheck('#ov-map-acc', true); }
  else if (page === 'log' && window.Sensors) { window.Sensors.bindLog(); window.Sensors.logPage(slow); if (window.Visits) window.Visits.page(); if (window.Night) window.Night.render(); }
  else if (page === 'classic') { renderHome(); drawTimeline('#home-tl', true); drawWhere(); window.AckMap.update(slow, fast && fast.header); }
  else if (page === 'graphs') { if (window.Graphs) window.Graphs.slow(); if (!window.Graphs || window.Graphs.isHub()) drawTimeline(); }
  else if (page === 'links') { if (window.LinkGrid) window.LinkGrid.render(slow); renderLinks(); renderRates(); renderGates(); renderRouters(); renderDev(); renderAlerts(); }
  else if (page === 'map') { window.AckMap.update(slow, fast && fast.header); renderSelfCheck(); renderPlaceCheck('#map-place'); }
  else if (page === 'debug') renderRaw();
  else if (page === 'activity') { renderActBoards(); renderActNow(); renderTeach(); renderActCal(); }
  else if (page === 'settings') { if (window.Overview) window.Overview.rules(); if (window.Buzzer) window.Buzzer.settings(); if (window.Lights) window.Lights.settings(); if (window.Tof) window.Tof.settings(); renderTz(); renderHouse(); renderNet(); renderSound(); renderSens(); renderThresholds(); renderLed(); }
  if (page !== 'links') syncLinkFocus();
}

function renderPage() {
  renderFast();
  renderSlow();
  if (page === 'debug') renderDebug();
  if (page === 'stats') renderStats();
}

function renderRaw() {
  const d = slow.details, lines = [];
  if (d.channel) lines.push(`channel ${d.channel[0]} (${d.channel[1] || 'start'})   calibration ${d.phase} (${d.why})   quiet ${d.floor ? d.floor.toFixed(4) : '–'}`);
  if (d.stats) {
    const st = d.stats, ratio = st.poke ? Math.round(100 * st.ack / st.poke) : 0;
    lines.push(`pokes ${st.poke}   ACK CSI ${st.ack} (${ratio}%)   tx errors ${st.tx_err}   queue drops ${st.qfull}   lines lost on USB ${st.lost ?? 0}   router replies ${st.reply ?? 0}`);
  }
  $('#raw-text').textContent = lines.join('\n') || 'waiting…';
}

// ---------------------------------------------------------------- buzzer / detection
// Shows what this dashboard keeps the board at (or, if nothing, what the
// board reported); sliders aren't touched while being dragged.
function renderSound() {
  const board = slow && slow.sound, want = slow && slow.settings && slow.settings.sound;
  const cur = want ? { mode: want[0], vol: want[1], hz: want[2] } : board;
  const st = $('#snd-state');
  if (!board) st.textContent = 'waiting for the board (firmware too old?)';
  else if (!board.buzzer) st.textContent = 'no buzzer on this board (BUZZER_GPIO)';
  else if (want && board.mode !== want[0]) st.textContent = `the board has ${board.mode}; sending ${want[0]}…`;
  else st.textContent = want ? 'on the board · kept by this dashboard' : "the firmware's settings";
  const held = !!(want && want[0] !== 'off' && ((slow.sounds || {}).muted || []).includes('hub'));
  if (held && board && board.buzzer) st.textContent = 'saved · quiet now (mute or quiet hours)';
  const shown = held ? cur : board || cur;          // the button lit is what the board does, not what was asked (quiet for now: your choice)
  for (const b of $('#snd-mode').children) b.classList.toggle('on', !!shown && b.dataset.m === shown.mode);
  $('.snd').classList.toggle('off', !!cur && cur.mode === 'off');
  if (!cur) return;
  for (const [id, v] of [['#snd-vol', cur.vol], ['#snd-hz', cur.hz]])
    if (document.activeElement !== $(id) || !$(id).dataset.drag) $(id).value = v;
  showSoundValues();
}
// The board's LED: what it reported (saved on the board); controls being used aren't touched
function renderLed() {
  const l = slow && slow.led;
  $('#led-state').textContent = l ? 'saved on the board' : 'waiting for the board (firmware too old?)';
  $('#led-card').classList.toggle('off', !!l && l.mode === 'off');
  if (!l) return;
  for (const b of $('#led-mode').children) b.classList.toggle('on', b.dataset.m === l.mode);
  for (const b of $('#led-pattern').children) b.classList.toggle('on', b.dataset.p === l.pattern);
  if (!$('#led-bright').dataset.drag) $('#led-bright').value = l.bright;
  if (document.activeElement !== $('#led-color')) $('#led-color').value = l.color;
  showLedValues();
}
function showLedValues() {
  $('#led-bright-out').textContent = `${Math.round($('#led-bright').value / 2.55)}%`;
  $('#led-color-out').textContent = $('#led-color').value;
}
function setLed(change) {
  const l = (slow && slow.led) || { mode: 'status', pattern: 'strength', bright: 40, color: '#ff0000' };
  cmd(Object.assign({ cmd: 'led', mode: l.mode, pattern: l.pattern, bright: +$('#led-bright').value || l.bright,
    color: $('#led-color').value || l.color }, change));
}

function renderHouse() {
  const h = slow && slow.house;
  $('#house-card').hidden = !h || h.boards < 2;
  if (!h) return;
  const seg = $('#house-rule');
  if (!seg.childElementCount)
    for (const [k, text] of Object.entries(h.rules)) {
      const b = el('button', { type: 'button', textContent: text });
      b.dataset.r = k;
      b.onclick = () => cmd({ cmd: 'house_rule', rule: k });
      seg.append(b);
    }
  for (const b of seg.children) b.classList.toggle('on', b.dataset.r === h.rule);
  $('#house-state').textContent = `${h.boards} boards`;
  const devOff = !!(slow.devices && slow.devices.mode === 'off'), pl = $('#set-peer-links');
  const pa = $('#set-peer-auto'), auto = !!(slow.settings && slow.settings.peer_auto !== false);
  if (document.activeElement !== pa) pa.checked = auto;
  if (document.activeElement !== pl) pl.checked = !!slow.peer_on;   // what the boards do now (automatic or by hand)
  const phz = $('#set-peer-hz');
  if (document.activeElement !== phz) phz.value = String((slow.settings && slow.settings.peer_hz) || 20);
  const hd = $('#set-hub-devices');
  if (document.activeElement !== hd) hd.checked = !!(slow.settings && slow.settings.hub_devices);
  hd.disabled = devOff;
  $('#peer-links-note').textContent = auto ? (slow.peer_on ? (slow.map_tracks ? 'On: the map places people with them.' : 'On: an alert watches a line between two boards.')
    : 'Off: fewer than two boards are on the map and no alert watches a line between two boards.')
    : pl.checked ? (devOff ? 'Devices is Off: no phones or speakers are poked, but the boards still link to each other (the lines that tell where).' : '')
    : 'Off: the boards are told to stop poking each other, and are checked again whenever they report (after a restart too). Without them, "where" has only each board\'s router line.';
  // which boards count (their motion still shows on their tiles and the timeline)
  const box = $('#house-cmds');
  // rebuilt only when something in it changed: a tap on a button being replaced is lost (phones)
  const sset = (slow && slow.sat_settings) || {};
  const sig = JSON.stringify((h.sources || []).map((x) => [x.key, x.name, x.use, x.cmd && [x.cmd.what, x.cmd.state],
    sset[x.key] || {}]));
  if (box.dataset.sig === sig) return;
  // never rebuilt under a finger: a slider being dragged, a picker open (the next update does it)
  const ae = document.activeElement;
  if (box.dataset.drag || (ae && box.contains(ae) && /^(INPUT|SELECT)$/.test(ae.tagName))) return;
  box.dataset.sig = sig;
  box.replaceChildren(...(h.sources || []).map((src) => {
    const lab = el('span', { className: 'house-use' }, el('b', { textContent: src.name }));   // which boards alert: Home → Alerts
    if (src.key === 'board') {
      return el('div', { className: 'house-board' }, lab,
        el('span', { className: 'muted small', textContent: "the hub, on the Pi's USB" }), restartBtn(null, 'the hub'));
    }
    // the board's own controls, sent from the air through the hub
    const act = (text, body) => {
      const b = el('button', { type: 'button', className: 'ghost small', textContent: text });
      b.onclick = () => cmd(Object.assign({ board: src.key }, body));
      return b;
    };
    const hw = (sset[src.key] || {}).HW || {};
    const noBuzz = hw.buzzer === false;
    const c = src.cmd, st = !c ? '' : c.state === 'done' && c.what === 'sound' && noBuzz ? 'sound: sent, but no buzzer on this board'
      : c.state === 'done' ? `${c.what}: done` : c.state === 'failed'
      ? `${c.what}: no answer (needs the new firmware)` : c.state === 'error' ? `${c.what}: refused` : `${c.what}: sending…`;
    // its sensitivity (saved on the board; ✓ once the board shows it, … until then)
    const sv_ = (sset[src.key] || {}).SENS, cur = sv_ && /^SENS,(\d+)$/.test(sv_.line) ? sv_.line.slice(5) : '';
    const sens = el('select', { className: 'small', title: 'Sensitivity of this board (its slow window threshold); saved on the board',
      onchange: (ev) => cmd({ cmd: 'sens', board: src.key, x100: ev.target.value === 'default' ? 'default' : +ev.target.value }) },
      el('option', { value: '', textContent: 'Sensitivity…', disabled: true }),
      ...[['default', 'Sensitivity: recommended'], ['140', 'Sensitivity: high (more alerts)'], ['160', 'Sensitivity: medium'], ['180', 'Sensitivity: low (fewer false alarms)']].map(([v, t]) =>
        el('option', { value: v, textContent: t })));
    sens.value = cur || (sv_ && !sv_.yours ? 'default' : '');
    // its settings in words: recommended, or which ones are yours
    const KIND = { SENS: 'sensitivity', LEDSET: 'LED', SOUND: 'buzzer', OUT: 'wired light', DEVHZ: 'poke rate' };
    const ss = sset[src.key] || {};
    const yours = Object.keys(KIND).filter((k) => ss[k] && ss[k].yours);
    const bad = Object.keys(KIND).filter((k) => ss[k] && ss[k].state === 'failed');
    const sending = Object.keys(KIND).some((k) => ss[k] && ss[k].state === 'pending');
    const words = (yours.length ? `your settings: ${yours.map((k) => KIND[k]).join(', ')}` : 'recommended settings')
      + (sending ? ' · sending…' : '') + (bad.length ? ` · not confirmed: ${bad.map((k) => KIND[k]).join(', ')} (needs the new firmware?)` : '');
    const back = yours.length ? act('Back to recommended', { cmd: 'recommend' }) : null;
    return el('div', { className: 'house-board' }, lab,
      act('Recalibrate', { cmd: 'cal' }), act('Beep', { cmd: 'sound', test: true }),
      restartBtn(src.key, src.name),
      noBuzz ? el('span', { className: 'muted small err', textContent: 'no buzzer on this board' }) : null, sens, back,
      el('span', { className: 'muted small' + (bad.length ? ' err' : ''), textContent: words }),
      el('span', { className: 'muted small' + (c && c.state !== 'done' && c.state !== 'queued' && c.state !== 'sent' ? ' err' : ''), textContent: st }),
      boardHw(src, sset[src.key] || {}, box));
  }));
  const none = (h.sources || []).length && !(h.sources || []).some((x) => x.use);
  $('#house-none').hidden = !none;
}
// Restart a board (RESTART): asked first, since it stops sensing for ~15 s. Nothing it saved changes.
function restartBtn(board, name) {
  const b = el('button', { type: 'button', className: 'ghost small', textContent: 'Restart' });
  b.onclick = () => {
    if (!confirm(`Restart ${name}? It stops sensing for about 15 s and recalibrates; its settings stay as they are.`)) return;
    cmd(board ? { cmd: 'restart', board } : { cmd: 'restart' });
  };
  return b;
}
// A satellite's buzzer and LED, sent from the air through the hub (or straight over USB).
// Shown as the board reports them (SATC); folded away so the row stays short on a phone.
const hwOpen = new Set();                         // which boards' controls are unfolded (kept across rebuilds)
function boardHw(src, ss, box) {
  const board = src.key;
  const held = !!(ss.SOUND && /^SOUND,(beep|alarm),/.test(ss.SOUND.held || ''));   // quiet now: your choice is shown, and said
  const so = (ss.SOUND && ((held && ss.SOUND.held) || ss.SOUND.have || ss.SOUND.line)) || '', le = (ss.LEDSET && (ss.LEDSET.have || ss.LEDSET.line)) || '';
  const sp = /^SOUND,(off|beep|alarm),(\d+),(\d+)$/.exec(so), lp = /^LEDSET,(status|motion|off),(\d+),(\w+),([0-9a-fA-F]{6})$/.exec(le);
  const snd = sp ? { mode: sp[1], vol: +sp[2], hz: +sp[3] } : null;
  const led = lp ? { mode: lp[1], bright: +lp[2], pattern: lp[3], color: '#' + lp[4].toLowerCase() } : null;
  const noBuzz = (ss.HW || {}).buzzer === false;
  const shown = (e) => e && e.have ? 'as the board reports' : e && e.line ? 'sent, not confirmed yet' : 'not reported yet (firmware too old?)';
  // a slider sends once, when let go; while dragged the row isn't rebuilt
  const slider = (label, min, max, step, val, fmt, send) => {
    const out = el('output', { textContent: fmt(val) });
    const inp = el('input', { type: 'range', min, max, step, value: val, 'aria-label': label });
    inp.oninput = () => { box.dataset.drag = '1'; out.textContent = fmt(+inp.value); };
    inp.onchange = () => { delete box.dataset.drag; send(+inp.value); };
    inp.onblur = () => { delete box.dataset.drag; };
    return el('label', { className: 'slider' }, el('span', { textContent: label }), inp, out);
  };
  const seg = (opts, cur, pick) => el('div', { className: 'seg' }, ...opts.map(([v, t]) => {
    const b = el('button', { type: 'button', textContent: t, className: v === cur ? 'on' : '' });
    b.onclick = () => pick(v);
    return b;
  }));
  const s0 = snd || { mode: 'beep', vol: 1, hz: 2700 };
  const sendSnd = (ch) => cmd(Object.assign({ cmd: 'sound', board, mode: s0.mode, vol: s0.vol, hz: s0.hz }, ch));
  const l0 = led || { mode: 'status', bright: 40, pattern: 'strength', color: '#ff0000' };
  const sendLed = (ch) => cmd(Object.assign({ cmd: 'led', board, mode: l0.mode, bright: l0.bright, pattern: l0.pattern, color: l0.color }, ch));
  const btn = (t, f, cls = 'ghost small') => { const b = el('button', { type: 'button', className: cls, textContent: t }); b.onclick = f; return b; };
  const color = el('input', { type: 'color', value: l0.color, 'aria-label': 'Motion colour' });
  color.onchange = () => sendLed({ color: color.value });
  const det = el('details', { className: 'board-hw', open: hwOpen.has(board) },
    el('summary', { className: 'small', textContent: `Buzzer & LED settings (volume, pitch, colour): buzzer ${snd ? (snd.mode === 'off' ? 'off' : `${snd.mode === 'beep' ? 'beeps' : 'alarm'}, ${snd.vol * 2}%`) : '?'}${noBuzz ? ' (none wired)' : ''} · LED ${led ? led.mode : '?'}` }),
    el('div', { className: 'snd' + (snd && snd.mode === 'off' ? ' off' : '') },
      el('div', { className: 'snd-head' }, el('b', { textContent: 'Buzzer' }),
        el('span', { className: 'muted small' + (noBuzz ? ' err' : ''), textContent: noBuzz ? 'no buzzer on this board (wire one to GPIO 4)' : held ? 'saved · quiet now (mute or quiet hours)' : shown(ss.SOUND) })),
      seg([['off', 'Off'], ['beep', 'Beeps'], ['alarm', 'Alarm']], snd && snd.mode, (m) => sendSnd({ mode: m })),
      slider('Volume', 1, 50, 1, s0.vol, (v) => `${v * 2}%`, (v) => sendSnd({ vol: v })),
      slider('Pitch', 500, 6000, 100, s0.hz, (v) => `${v} Hz`, (v) => sendSnd({ hz: v })),
      el('div', { className: 'dlg-tools' }, btn('Test', () => cmd({ cmd: 'sound', board, test: true })),
        btn("Use the firmware's", () => cmd({ cmd: 'sound', board, mode: 'default' })))),
    el('div', { className: 'snd led' + (led && led.mode === 'off' ? ' off' : '') },
      el('div', { className: 'snd-head' }, el('b', { textContent: 'LED' }), el('span', { className: 'muted small', textContent: shown(ss.LEDSET) })),
      seg([['status', 'Status'], ['motion', 'Motion only'], ['off', 'Off']], led && led.mode, (m) => sendLed({ mode: m })),
      slider('Bright', 1, 255, 1, l0.bright, (v) => `${Math.round(v / 2.55)}%`, (v) => sendLed({ bright: v })),
      el('div', { className: 'led-row' }, el('span', { textContent: 'Looks' }),
        seg([['strength', 'Stronger = brighter'], ['steady', 'Steady'], ['pulse', 'Pulse'], ['blink', 'Blink']], led && led.pattern, (p) => sendLed({ pattern: p }))),
      el('label', { className: 'led-row' }, el('span', { textContent: 'Colour' }), color),
      el('div', { className: 'dlg-tools' }, btn("Use the firmware's", () => cmd({ cmd: 'led', board, mode: 'default' })))));
  det.ontoggle = () => { if (det.open) hwOpen.add(board); else hwOpen.delete(board); };
  return det;
}
function renderSens() {
  const board = slow && slow.sens, want = slow && slow.settings && slow.settings.sens;
  const cur = board || want;                        // lit: what the board uses
  $('#sens-state').textContent = !board ? 'waiting for the board (firmware too old?)'
    : want && want !== board ? `×${(board / 100).toFixed(1)} on the board; sending ×${(want / 100).toFixed(1)}…`
    : `×${(board / 100).toFixed(1)} on the board · ${want ? 'kept by this dashboard' : "the firmware's"}`;
  for (const b of $('#sens-level').children) b.classList.toggle('on', +b.dataset.x === cur);
}
function renderThresholds() {
  const t = slow && slow.thresholds;
  if (!t) return;
  const rows = [
    ['Fast window (0.5 s) starts motion at', `×${t.on_short.toFixed(1)}`, 'firmware'],
    ['…and ends it under', `×${t.off_short.toFixed(1)}`, 'firmware'],
    ['…but only while the slow window is over', `×${t.short_gate.toFixed(1)}`, 'firmware'],
    ['Slow window (4 s) starts motion at', `×${t.on_long.toFixed(1)}`, 'Sensitivity above'],
    ['…and ends it under', `×${t.off_long.toFixed(1)}`, 'follows Sensitivity'],
    ['Quiet level now', t.floor > 0 ? `${t.floor.toFixed(4)} (${t.phase})` : 'measuring', 'measured'],
  ];
  fillRows($('#thresholds'), rows.map(([k, v, how]) => ({ cells: [k, v, how] })));
}
function showSoundValues() {
  $('#snd-vol-out').textContent = `${$('#snd-vol').value * 2}%`;
  $('#snd-hz-out').textContent = `${$('#snd-hz').value} Hz`;
}
function setSound(mode) {
  const on = $('#snd-mode .on');
  cmd({ cmd: 'sound', mode: mode || (on ? on.dataset.m : 'beep'), vol: +$('#snd-vol').value, hz: +$('#snd-hz').value });
}

// ---------------------------------------------------------------- links
function syncLinkFocus() {
  const on = !!(slow && slow.settings && slow.settings.per_link);
  if (!on && link !== null) { link = null; connect(); }
  const rows = on ? (slow.links || []) : [];
  const cur = rows.find((r) => r.src === link);
  for (const e of document.querySelectorAll('.which')) e.textContent = cur ? cur.label : 'router';
  for (const e of document.querySelectorAll('.which-tile')) e.textContent = cur ? `· ${cur.label}` : '';
}

function linkCard(src) {
  const name = el('div', { className: 'name' }, el('span'), el('small'));
  const top = el('div', {}, el('span', { className: 'act' }), el('span', { className: 'state' }));
  const spark = el('div', { className: 'spark' }, el('canvas'));
  const meta = el('div', { className: 'meta' }, el('span', { className: 'br' }), el('span', { className: 'dop' }));
  const b = el('button', { type: 'button', className: 'link' }, name, top, spark, meta);
  b.dataset.src = src;
  b.onclick = () => { link = link === src ? null : src; connect(); renderLinks(); };
  return b;
}

function renderLinks() {
  const on = !!(slow.settings && slow.settings.per_link);
  $('#set-per-link').checked = on;
  $('#links-off').hidden = on;
  syncLinkFocus();
  const box = $('#links');
  const rows = on ? slow.links || [] : [];
  if (!on) { box.replaceChildren(); $('#lanes').hidden = $('#lanes-legend').hidden = true; return; }
  const seen = new Set();
  for (const r of rows) {                        // elements (and canvases) kept between updates
    seen.add(String(r.src));
    let e = box.querySelector(`[data-src="${r.src}"]`);
    if (!e) { e = linkCard(r.src); box.append(e); }
    e.classList.toggle('sel', link === r.src);
    e.querySelector('.name span').textContent = r.label + (r.ap ? '' : ' · device');
    e.querySelector('.name small').textContent = `${r.rate}/s ${r.rssi} dBm`;
    const act = e.querySelector('.act'), st = e.querySelector('.state');
    const judged = r.state === 'motion' || r.state === 'still';
    e.classList.toggle('dim', r.state === 'weak' || r.state === 'silent');
    act.textContent = judged ? `×${r.activity.toFixed(1)}` : '—';
    act.title = r.long === null ? '' : `fast (0.5 s) ×${r.activity.toFixed(2)} · slow (4 s) ×${r.long.toFixed(2)} of its quiet level`;
    act.style.color = r.moving ? C.motion : judged && r.activity > 1.6 ? C.brief : judged ? C.fg : C.muted;
    st.textContent = { motion: 'MOTION', still: 'still', calibrating: 'calibrating', weak: 'weak link', silent: 'no signal' }[r.state] || r.state;
    st.title = { weak: 'Too few ACKs a second to judge motion on this link (it needs about 20)', silent: 'Nothing from this device for over 2 s' }[r.state] || '';
    st.className = 'state' + (r.state === 'motion' ? ' motion' : judged ? '' : ' cal');
    const b = r.breathing, d = r.doppler;
    e.querySelector('.br').textContent = 'breathing ' + (!b ? '…' : b.level === 'none' ? '—' : `${b.rate.toFixed(0)}/min (${b.level})`);
    e.querySelector('.dop').textContent = 'Doppler ' + (d === null || d === undefined ? '…' : !Object.keys(d).length ? '—' : d.scan ? 'scan' : `${d.f.toFixed(1)} Hz`);
    drawSpark(e.querySelector('.spark'), r);
  }
  for (const n of [...box.childNodes]) if (!n.dataset || !seen.has(n.dataset.src)) n.remove();
  if (!rows.length) box.textContent = 'collecting: each link needs about a minute of data';
  drawLanes();
}

// Device links that drive the alerts besides the board (ticked here, saved on the PC)
function renderAlerts() {
  const keys = (slow.settings && slow.settings.alerts) || [], perLink = !!(slow.settings && slow.settings.per_link);
  const live = (slow.radio || []).filter((r) => !r.ap);
  const rows = live.map((r) => ({ key: r.key, label: r.label, sub: `${r.rssi} dBm · ${r.rate}/s`, r }))
    .concat(keys.filter((k) => !live.some((r) => r.key === k)).map((k) => ({ key: k, label: k, sub: 'not heard now' })));
  $('#alerts-state').textContent = !perLink ? 'switch on per-link analysis above for these to count'
    : keys.length ? `the board + ${keys.length} device link${keys.length > 1 ? 's' : ''}` : 'the board only';
  const box = $('#alert-list');
  box.replaceChildren();
  if (!rows.length) box.append(el('p', { className: 'muted small', textContent: 'No device links yet: poke a device (below) to add one.' }));
  for (const row of rows) {
    const cb = el('input', { type: 'checkbox', checked: keys.includes(row.key) });
    cb.onchange = () => {
      const next = new Set(keys);
      if (cb.checked) next.add(row.key); else next.delete(row.key);
      cmd({ cmd: 'alerts', keys: [...next] });
    };
    const state = row.r && row.r.alerting ? el('span', { className: 'chip motion', textContent: 'alerting' })
      : row.r && row.r.state ? el('span', { className: 'chip', textContent: row.r.state }) : null;
    box.append(el('label', { className: 'alert-row' }, cb, el('b', { textContent: row.label }),
      el('span', { className: 'muted small', textContent: row.sub }), state));
  }
}

function renderRates() {
  const d = slow.details;
  fillRows($('#rates'), (d.streams || []).map((s) => [s.label, `${s.rate.toFixed(0)}/s`, `${s.rssi} dBm`]), 'nothing heard yet');
}
function renderGates() {
  const why = { ok: 'poked', weak: 'weak: answers rarely', silent: 'silent: no answers', far: 'far: much weaker than the best' };
  fillRows($('#gates'), (slow.gates || []).map((g) => ({
    cls: g.state === 'ok' ? '' : 'dim',
    cells: [`${g.label}${g.ap ? '' : ' · device'}`, `${g.rssi} dBm`, g.answered < 0 ? '–' : `${g.answered}%`, g.sent, why[g.state] || g.state],
  })), 'no GATE lines yet (the board sends them every few seconds)');
}

// Motion by link: one lane per link (plus the board's own verdict) over the
// window shown on Graphs. Names sit in a left gutter, never over the lanes.
function drawLanes() {
  const box = $('#lanes');
  const rows = (slow && slow.links) || [];
  const w0 = fast && fast.window && liveWindow();
  box.hidden = $('#lanes-legend').hidden = !rows.length || !w0;
  if (box.hidden) return;
  const lanes = [{ label: 'board verdict', spans: slow.board_spans || [], board: true }]
    .concat(rows.map((r) => ({ label: r.label + (r.ap ? '' : ' · device'), spans: r.spans, weak: r.weak, state: r.state })));
  const cv = box.querySelector('canvas'), dpr = window.devicePixelRatio || 1;
  const LH = 20, AX = 18, w = box.clientWidth, h = lanes.length * LH + AX;
  const G = Math.min(170, Math.max(110, w * 0.22));            // label gutter
  cv.style.height = `${h}px`;
  cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const [t0, t1] = w0, X = (t) => G + (t - t0) / (t1 - t0) * (w - G);
  ctx.font = '12px ui-sans-serif, system-ui, sans-serif';
  ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
  lanes.forEach((ln, i) => {
    const y = i * LH;
    ctx.fillStyle = C.grid; ctx.fillRect(G, y + 3, w - G, LH - 6);
    for (const [a, b] of ln.weak || []) {          // too weak to judge: no lane, a dashed line
      const xa = Math.max(G, X(a)), xb = Math.min(w, X(b));
      if (xb <= xa) continue;
      ctx.clearRect(xa, y + 3, xb - xa, LH - 6);
      ctx.strokeStyle = C.line; ctx.lineWidth = 1; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(xa, y + LH / 2 + .5); ctx.lineTo(xb, y + LH / 2 + .5); ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.fillStyle = ln.board || ln.state === 'motion' || ln.state === 'still' ? C.fg : C.muted;
    let label = ln.label;
    while (label.length > 3 && ctx.measureText(label).width > G - 10) label = label.slice(0, -2) + '…';
    ctx.fillText(label, 0, y + LH / 2);
    ctx.fillStyle = ln.board ? C.motion : C.brief;
    for (const [a, b] of ln.spans) {
      const xa = Math.max(G, X(a)), xb = Math.min(w, X(b));
      if (xb > xa) ctx.fillRect(xa, y + 3, Math.max(2, xb - xa), LH - 6);
    }
  });
  ctx.font = FONT; ctx.fillStyle = C.muted; ctx.textBaseline = 'top'; ctx.textAlign = 'center';
  const { ticks, step } = timeTicks(t0, t1, w - G);
  for (const t of ticks) {
    const x = X(t), label = clock(t, step < 60), tw = ctx.measureText(label).width;
    if (x - tw / 2 >= G && x + tw / 2 <= w) ctx.fillText(label, x, lanes.length * LH + 4);
  }
  ctx.textAlign = 'left';
  hoverable('#lanes', { r: { l: G, r: w, t: 0, b: lanes.length * LH }, o: { t0, t1, y0: 0, y1: 1 } }, (t) => {
    const saw = lanes.filter((ln) => inSpan(ln.spans, t)).map((ln) => ln.label);
    const weak = lanes.filter((ln) => inSpan(ln.weak, t)).map((ln) => ln.label);
    return [saw.length ? `motion: ${saw.join(', ')}` : 'no motion', weak.length && `too weak to judge: ${weak.join(', ')}`];
  });
}

function drawSpark(box, r) {
  const cv = box.querySelector('canvas'), dpr = window.devicePixelRatio || 1;
  const w = box.clientWidth, h = box.clientHeight;
  cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const t = r.spark.t, v = r.spark.v;
  if (t.length < 2) return;
  const ymax = Math.max(4, ...v), t0 = t[t.length - 1] - 30, t1 = t[t.length - 1];
  const X = (x) => (x - t0) / (t1 - t0) * w, Y = (y) => h - 2 - Math.min(y, ymax) / ymax * (h - 4);
  ctx.strokeStyle = C.motion; ctx.globalAlpha = .5; ctx.setLineDash([2, 3]);
  ctx.beginPath(); ctx.moveTo(0, Y(2.8)); ctx.lineTo(w, Y(2.8)); ctx.stroke();
  ctx.setLineDash([]); ctx.globalAlpha = 1;
  ctx.strokeStyle = r.moving ? C.motion : css('--accent'); ctx.lineWidth = 1.3;
  ctx.beginPath();
  t.forEach((x, i) => (i ? ctx.lineTo(X(x), Y(v[i])) : ctx.moveTo(X(x), Y(v[i]))));
  ctx.stroke();
}

// ---------------------------------------------------------------- stats
const DAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
function dayLabel(iso) {               // 'YYYY-MM-DD', or a wall time in seconds (the house's own clock)
  if (typeof iso === 'number') iso = localDay(iso);
  const d = new Date(`${iso}T12:00:00`);
  return `${DAY[d.getDay()]} ${d.getDate()}`;
}
function fmtMin(s) { return s < 60 ? `${Math.round(s)} s` : `${(s / 60).toFixed(s < 600 ? 1 : 0)} min`; }
function fmtLen(s) {
  s = Math.round(s);
  return s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)} h ${String(Math.floor(s % 3600 / 60)).padStart(2, '0')} min`;
}
// Sequential scale: one hue (the motion red), from the card colour up
function rgb(hex) { const n = parseInt(hex.slice(1), 16); return [n >> 16 & 255, n >> 8 & 255, n & 255]; }
function seq(x) {
  const a = rgb(C.card2), b = rgb(C.motion), f = Math.pow(Math.max(0, Math.min(1, x)), 0.6);
  return `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * f)).join(',')})`;
}
function hatch(ctx, x, y, w, h) {
  ctx.save(); ctx.beginPath(); ctx.rect(x, y, w, h); ctx.clip();
  ctx.strokeStyle = C.grid; ctx.lineWidth = 1;
  for (let k = -h; k < w; k += 5) { ctx.beginPath(); ctx.moveTo(x + k, y + h); ctx.lineTo(x + k + h, y); ctx.stroke(); }
  ctx.restore();
}
// A bar with a 4px rounded data end, anchored to the baseline
function bar(ctx, x, y, w, h) {
  if (h <= 0) return;
  const r = Math.min(4, w / 2, h);
  ctx.beginPath();
  ctx.moveTo(x, y + h); ctx.lineTo(x, y + r); ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.lineTo(x + w - r, y); ctx.quadraticCurveTo(x + w, y, x + w, y + r); ctx.lineTo(x + w, y + h);
  ctx.closePath(); ctx.fill();
}

function renderStats() {
  drawHeat(); drawHours(); drawDurs();
  if (!stats) return;
  fillRows($('#sess-list'), stats.sessions.map((s) => ({
    cls: s.live ? 'cur' : '',
    cells: [`${DAY[zp(s.start).wd]} ${zp(s.start).d} ${clock(s.start)}`, fmtLen(s.end - s.start),
      s.periods, fmtMin(s.motion_s), s.blips,
      s.live ? 'this session' : s.data_stopped ? `${s.name} · data stopped ${clock(s.data_stopped)}` : s.name],
  })), 'no sessions yet');
}

function drawHeat() {
  const { ctx, w } = canvasFor('#heat');
  const msg = $('#heat-msg');
  if (!stats) { msg.textContent = 'loading…'; return; }
  const hm = stats.heatmap, n = hm.days.length;
  if (!n) { msg.textContent = 'no sessions recorded yet'; return; }
  msg.textContent = '';
  const box = $('#heat'), CH = Math.max(14, Math.min(22, 320 / n)), G = 54, T = 4, B = 18;
  box.style.height = `${T + n * CH + B}px`;
  const again = canvasFor('#heat');                // resized: draw on the new size
  const c2 = again.ctx, cw = (again.w - G - 4) / 24;
  let max = 60;
  for (const row of hm.motion_s) for (const v of row) max = Math.max(max, v);
  const cells = [];
  hm.days.forEach((d, i) => {
    const y = T + i * CH;
    c2.fillStyle = C.muted; c2.font = FONT; c2.textAlign = 'right'; c2.textBaseline = 'middle';
    c2.fillText(dayLabel(d), G - 8, y + CH / 2);
    for (let hr = 0; hr < 24; hr++) {
      const x = G + hr * cw, rec = hm.recorded[i][hr], mot = hm.motion_s[i][hr];
      if (rec < 60) hatch(c2, x + 1, y + 1, cw - 2, CH - 2);
      else { c2.fillStyle = seq(mot / max); c2.fillRect(x + 1, y + 1, cw - 2, CH - 2); }
      cells.push({ x, y, d, hr, rec, mot });
    }
  });
  c2.fillStyle = C.muted; c2.textAlign = 'center'; c2.textBaseline = 'top';
  for (let hr = 0; hr < 24; hr += (cw < 22 ? 3 : 2)) c2.fillText(String(hr).padStart(2, '0'), G + (hr + .5) * cw, T + n * CH + 4);
  const lg = $('#heat-legend');
  lg.replaceChildren();
  for (const [x, label] of [[0, '0'], [.5, fmtMin(max / 2)], [1, fmtMin(max)]]) {
    const i = el('i'); i.style.background = seq(x); lg.append(el('span', {}, i, label));
  }
  const ih = el('i', { className: 'hatched' }); lg.append(el('span', {}, ih, 'not recorded'));
  heatHover(cells, cw, CH, G, T, n);
}
function heatHover(cells, cw, CH, G, T, n) {
  const box = $('#heat');
  let tip = box.querySelector('.tip');
  if (!tip) { tip = el('div', { className: 'tip', hidden: true }); box.append(tip); }
  box.onpointermove = (e) => {
    const b = box.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    const c = cells.find((k) => x >= k.x && x < k.x + cw && y >= k.y && y < k.y + CH);
    tip.hidden = !c;
    if (!c) return;
    tip.replaceChildren(el('b', { textContent: `${dayLabel(c.d)} · ${hourLabel(c.hr)}–${hourLabel((c.hr + 1) % 24)}` }),
      el('div', { textContent: c.rec < 60 ? 'not recorded' : `${fmtMin(c.mot)} of motion` }),
      c.rec >= 60 ? el('div', { textContent: `${fmtMin(c.rec)} recorded` }) : null);
    const left = x < b.width / 2;
    tip.style.cssText = `top:${Math.max(0, y - 10)}px;` + (left ? `left:${x + 14}px` : `right:${b.width - x + 14}px`);
  };
  box.onpointerleave = () => { tip.hidden = true; };
}

// Bars over categories (hours, duration buckets), one series: no legend box
function barChart(id, labels, values, tipFor, opts = {}) {
  const { ctx, w, h } = canvasFor(id);
  const L = 34, R = 8, T = 8, B = 20;
  const max = Math.max(opts.min || 1, ...values.map((v) => v || 0)) * 1.1;
  const ticks = niceTicks(max, 3);
  const Y = (v) => h - B - v / max * (h - B - T);
  ctx.strokeStyle = C.grid; ctx.fillStyle = C.muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (const v of ticks) {
    const y = Math.round(Y(v)) + .5;
    ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(w - R, y); ctx.stroke();
    ctx.fillText(opts.fmt ? opts.fmt(v) : String(v), L - 6, y);
  }
  const bw = (w - L - R) / labels.length;
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  const every = Math.ceil(labels.length / Math.max(1, Math.floor((w - L - R) / 34)));
  labels.forEach((lab, i) => {
    const x = L + i * bw;
    if (values[i] === null) hatch(ctx, x + 1, T, bw - 2, h - B - T);
    else { ctx.fillStyle = opts.color || C.motion; bar(ctx, x + 1, Y(values[i]), bw - 2, h - B - Y(values[i])); }
    if (i % every === 0) { ctx.fillStyle = C.muted; ctx.fillText(lab, x + bw / 2, h - B + 5); }
  });
  const box = $(id);
  let tip = box.querySelector('.tip');
  if (!tip) { tip = el('div', { className: 'tip', hidden: true }); box.append(tip); }
  box.onpointermove = (e) => {
    const b = box.getBoundingClientRect(), x = e.clientX - b.left, i = Math.floor((x - L) / bw);
    tip.hidden = i < 0 || i >= labels.length;
    if (tip.hidden) return;
    tip.replaceChildren(...tipFor(i).filter(Boolean).map((t, k) => el(k ? 'div' : 'b', { textContent: t })));
    const left = x < b.width / 2;
    tip.style.cssText = `top:${T}px;` + (left ? `left:${x + 12}px` : `right:${b.width - x + 12}px`);
  };
  box.onpointerleave = () => { tip.hidden = true; };
}

function drawHours() {
  if (!stats) { canvasFor('#hours'); return; }
  const hrs = stats.by_hour;
  barChart('#hours', hrs.map((r) => String(r.hour).padStart(2, '0')),
    hrs.map((r) => (r.per_hour_s === null ? null : r.per_hour_s / 60)),
    (i) => {
      const r = hrs[i];
      return [`${hourLabel(r.hour)}–${hourLabel((r.hour + 1) % 24)}`,
        r.per_hour_s === null ? 'not recorded' : `${(r.per_hour_s / 60).toFixed(1)} min of motion per hour`,
        r.per_hour_s === null ? null : `${r.recorded_h.toFixed(1)} h recorded · ${fmtMin(r.motion_s)} in all`];
    }, { min: 0.5, fmt: (v) => (v > 0 && v < 2 ? v.toFixed(1) : v.toFixed(0)) });
}

function drawDurs() {
  if (!stats) { canvasFor('#durs'); return; }
  const d = stats.durations;
  barChart('#durs', d.map((b) => b.label), d.map((b) => b.n),
    (i) => [d[i].label, `${d[i].n} period${d[i].n === 1 ? '' : 's'}`, i === 0 ? 'brief blips: often noise' : null],
    { color: C.blue, min: 1 });
}

// ---------------------------------------------------------------- debug
function renderDebug() {
  if (!dbg) return;
  drawTrace('#jump', 'jump', [[dbg.glitch, 'glitch limit', C.motion], [dbg.scan_shape, 'near a scan', C.brief]], 0.5, (v) => v.toFixed(2));
  drawTrace('#gap', 'gap', [[dbg.scan_gap_ms, 'scan gap', C.scan], [60, 'blips likelier', C.brief]], 150, (v) => `${v.toFixed(0)} ms`);
  fillRows($('#calibs'), [...dbg.calibs].reverse().map((c) => [clock(c.t, true), c.phase, c.why, c.floor > 0 ? c.floor.toFixed(4) : '–']), 'nothing yet');
  fillRows($('#sent'), [...dbg.sent].reverse().map(([t, c]) => [clock(t, true), c]), 'nothing sent yet');
  fillRows($('#policy'), [...(dbg.policy || [])].reverse().map(([t, b, c, why]) => [clock(t, true), b, c, why]), 'every board follows the settings');
  fillRows($('#refused'), [...dbg.refused].reverse().map(([t, line, last]) => [clock(t, true), line, last || '–']), 'none refused');
  const pre = $('#tail'), keep = tailFilter ? tailFilter.split(',') : null;
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4;
  pre.textContent = dbg.tail.filter(([, line]) => !keep || keep.some((k) => line.startsWith(k)))
    .map(([t, line]) => `${clock(t, true)}  ${line}`).join('\n') || 'nothing yet';
  if (atEnd) pre.scrollTop = pre.scrollHeight;
}

function drawTrace(id, key, refs, ymin, fmt) {
  const { ctx, w, h } = canvasFor(id);
  const msg = $(`${id}-msg`);
  if (!dbg.window || !dbg.traces || !dbg.traces.length) { msg.textContent = 'waiting for router ACKs…'; return; }
  msg.textContent = '';
  const [t0, t1] = dbg.window;
  let ymax = ymin;
  for (const tr of dbg.traces) for (const v of tr[key]) ymax = Math.max(ymax, v * 1.1);
  ymax = Math.min(ymax, key === 'gap' ? 2000 : 3);
  const f = frame(ctx, w, h, { t0, t1, y0: 0, y1: ymax, yticks: niceTicks(ymax, 3), left: 40, right: 96 });
  ctx.save(); ctx.beginPath(); ctx.rect(f.r.l, f.r.t, f.r.r - f.r.l, f.r.b - f.r.t); ctx.clip();
  ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
  for (const [v, , col] of refs) { ctx.strokeStyle = col; ctx.globalAlpha = .7; ctx.beginPath(); ctx.moveTo(f.r.l, f.Y(v)); ctx.lineTo(f.r.r, f.Y(v)); ctx.stroke(); }
  ctx.setLineDash([]); ctx.globalAlpha = 1;
  for (const tr of dbg.traces) {
    ctx.fillStyle = tr.color;
    for (let i = 0; i < tr.t.length; i++) ctx.fillRect(f.X(tr.t[i]) - 1, f.Y(Math.min(tr[key][i], ymax)) - 1, 2, 2);
  }
  ctx.restore();
  marginLabels(ctx, f, refs.map(([v, text, color]) => ({ v, text, color })));
  hoverable(id, f, (t) => {
    const out = [];
    for (const tr of dbg.traces) {
      const i = nearest(t, tr.t, Math.max(0.3, (t1 - t0) / 200));
      if (i >= 0) out.push(`${tr.label}: ${fmt(tr[key][i])}`);
    }
    return out.length ? out : ['no packets'];
  });
}

// ---------------------------------------------------------------- settings: network, devices
function bars(rssi) {
  const n = rssi > -55 ? 4 : rssi > -65 ? 3 : rssi > -75 ? 2 : 1;
  return '▮'.repeat(n) + '▯'.repeat(4 - n);
}

// Access points ticked on the Settings page (kept while the list is redrawn)
const apPick = new Set();
let apPickFrom = null;                   // the board's list the ticks were last set from

function apName(n, mac) {                // "network name · ch 6" for a BSSID heard in the scan
  for (const net of n.nets) for (const a of net.aps || []) if (a.bssid === mac) return { net: net.name, ch: a.ch, rssi: a.rssi };
  return null;
}

function renderNet() {
  const n = slow && slow.network;
  if (!n) return;
  const list = n.ap_list || [];
  const key = JSON.stringify(list);
  if (apPickFrom !== key) {              // the board's list changed: show it ticked
    apPickFrom = key;
    apPick.clear();
    for (const m of list) apPick.add(m);
  }
  $('#net-now').textContent = n.how === 'switching' ? 'Switching: the board restarts…'
    : list.length ? `Watching ${list.length} chosen access point${list.length > 1 ? 's' : ''}` +
      (n.channel ? ` on channel ${n.channel}` : '') + ': ' +
      list.map((m) => { const a = apName(n, m); return a ? `${a.net} (${m.slice(-5)}, ch ${a.ch})` : m; }).join(', ')
    : n.how === 'none' ? 'Not watching any network yet: pick one below.'
    : n.how === '?' ? 'Waiting for the board…'
    : `Watching "${n.name}"${n.how === 'default' ? ' (default)' : ' (chosen here)'}, every access point with that name`;
  $('#aps-clear').hidden = !list.length;
  renderApsBar(n);
  $('#net-state').textContent = n.state === 'scanning' ? 'scanning all channels (about 4 s)…'
    : n.state === 'done' ? `${n.nets.length} networks nearby` : 'press Scan to list the networks nearby';
  const body = $('#net-list');
  // rebuilt only when what it shows changed: a rebuild each second reset the list's scroll and
  // lost taps on its ticks (phones)
  const nsig = JSON.stringify([n.nets, n.name, list, [...apPick].sort(), slow.details && slow.details.channel ? slow.details.channel[0] : null,
    (slow.settings && slow.settings.router_names) || null]);
  if (body.dataset.sig === nsig) return;
  body.dataset.sig = nsig;
  body.replaceChildren();
  for (const net of n.nets) {
    const tr = el('tr', net.name === n.name && !list.length ? { className: 'cur' } : {});
    const name = el('td', { textContent: net.name });
    const aps = net.aps || [];
    if (aps.length) {                                // its access points (mesh nodes, extenders)
      const boardCh = slow.details && slow.details.channel ? slow.details.channel[0] : null;
      const box = el('div', { className: 'aps' }, el('div', { textContent: aps.length === 1 ? '1 access point' : `${aps.length} access points` }));
      for (const a of aps) {
        const used = list.length ? list.includes(a.bssid) && a.ch === boardCh
          : net.name === n.name && a.ch === boardCh;
        const cb = el('input', { type: 'checkbox', checked: apPick.has(a.bssid), title: 'combine this access point with others' });
        cb.onchange = () => { if (cb.checked) apPick.add(a.bssid); else apPick.delete(a.bssid); renderApsBar(n); };
        box.append(el('label', { className: used ? 'used' : '' }, cb,
          (routerNick(a.bssid) ? `${routerNick(a.bssid)} · ` : '') + `${a.bssid} · ch ${a.ch} · ${a.rssi} dBm` + (used ? ' · in use' : '')));
      }
      name.append(box);
    }
    const sig = el('td', {}, el('span', { className: 'bars', textContent: bars(net.rssi) + ' ' }), `${net.rssi} dBm`);
    const td = el('td');
    if (net.name !== n.name || list.length) {
      const b = el('button', { type: 'button', textContent: 'Watch' });
      b.onclick = () => {
        if (confirm(`Watch "${net.name}" from now on?\n\nThe board restarts and recalibrates (about 15 s). Only pick your own network.`))
          cmd({ cmd: 'use', name: net.name });
      };
      td.append(b);
    } else td.textContent = 'watching';
    tr.append(name, el('td', { textContent: net.ch }), sig, td);
    body.append(tr);
  }
}

// The button and note under the network list: how many are ticked, and
// whether they share a channel (the board listens on one)
function renderApsBar(n) {
  const picked = [...apPick], chans = new Set();
  for (const m of picked) { const a = apName(n, m); if (a) chans.add(a.ch); }
  const same = JSON.stringify([...picked].sort()) === JSON.stringify([...(n.ap_list || [])].sort());
  const btn = $('#aps-use');
  btn.disabled = !picked.length || picked.length > 8 || same || !(fast && fast.header.board_connected);
  btn.textContent = picked.length ? `Watch the ${picked.length} ticked access point${picked.length > 1 ? 's' : ''}` : 'Watch the ticked access points';
  const note = $('#aps-note');
  note.className = 'small ' + (chans.size > 1 || picked.length > 8 ? 'warn' : 'muted');
  note.textContent = picked.length > 8 ? 'At most 8 access points.'
    : chans.size > 1 ? `These are on channels ${[...chans].sort((a, b) => a - b).join(', ')}. The board listens on one channel: it will use the one with the most of them and skip the rest. Set those routers to the same 2.4 GHz channel to use them all.`
    : picked.length && !same ? 'Each one gets a share of the router pokes (about 94 a second in all); device links are not affected.'
    : !picked.length ? 'Tick access points (any network) to watch several routers at once.' : '';
}

function renderDev() {
  const d = slow && slow.devices;
  if (!d) return;
  const seg = $('#dev-mode');
  if (!seg.childElementCount) {
    const names = { auto: 'Auto', all: 'All active', manual: 'Manual', off: 'Off' };
    for (const m of d.modes) {
      const b = el('button', { type: 'button', textContent: names[m] || m });
      b.dataset.m = m;
      b.onclick = () => cmd({ cmd: 'mode', mode: m });
      seg.append(b);
    }
  }
  for (const b of seg.children) b.classList.toggle('on', b.dataset.m === d.mode);
  $('#dev-state').textContent = !d.seen ? 'waiting for the board…'
    : !d.rows.length ? 'no devices heard yet (2.4 GHz only; give it a minute)'
    : `${d.rows.length} heard · poking ${d.poking}/${d.max}`;
  const body = $('#dev-list');
  body.replaceChildren();
  for (const r of d.rows) {
    const tr = el('tr', { className: r.poked ? 'poked' : ['gone', 'quiet', 'random'].includes(r.status) ? 'dim' : '' });
    const cb = el('input', { type: 'checkbox', checked: r.poked || r.picked, title: 'poke this device' });
    cb.onchange = () => cmd({ cmd: 'toggle', mac: r.mac });
    tr.append(el('td', {}, cb));
    [`${r.name}  ${r.mac}`, r.router || (r.board ? 'another board' : '–'), r.rssi ? `${r.rssi} dBm` : '–', r.rate, r.heard, r.why, r.link]
      .forEach((v, i) => tr.append(el('td', { textContent: v, className: i === 5 ? 'why' : '' })));
    body.append(tr);
  }
}

// Routers the board learned: your name for each (kept on the PC by BSSID),
// its network, signal and the devices that talk through it
function routerNick(bssid) {
  const names = slow && slow.settings && slow.settings.router_names;
  return (names && names[String(bssid).toLowerCase()]) || '';
}
function renderRouters() {
  const rs = slow && slow.routers;
  if (!rs) return;
  $('#routers-state').textContent = rs.length ? `${rs.length} found` : 'waiting for the board…';
  const STATE = { ok: 'good', weak: 'weak', silent: 'not answering', far: 'too far' };
  fillRows($('#routers'), rs.map((r) => {
    // short: the poked ones by name, the rest as a count (the full list on hover)
    const poked = r.devices.filter((d) => d.poked).map((d) => d.name);
    const rest = r.devices.length - poked.length;
    const devs = el('span', { title: r.devices.map((d) => `${d.name} ${d.mac}`).join('\n'),
      textContent: !r.devices.length ? '–' : [poked.length ? `poking ${poked.join(', ')}` : '',
        rest ? `${rest}${poked.length ? ' more' : ''} heard` : ''].filter(Boolean).join(' · ') });
    const btn = el('button', { type: 'button', className: 'ghost', textContent: r.nick ? 'Rename' : 'Name it',
      onclick: () => {
        const name = prompt(`A name for ${r.name} (${r.bssid}). Leave empty to go back to "Router ${r.idx + 1}".`, r.nick);
        if (name !== null) cmd({ cmd: 'router_name', bssid: r.bssid, name });
      } });
    return [el('span', {}, el('b', { textContent: r.name }), el('span', { className: 'muted small', textContent: ` ${r.bssid}` })),
      r.network || '–', r.ch ?? '–', r.rssi ? `${r.rssi} dBm${r.state ? ' · ' + (STATE[r.state] || r.state) : ''}` : '–',
      r.rate || '–', devs, btn];
  }), 'none yet');
}

// ---------------------------------------------------------------- activity
// Activity recognition by example (tools/activity.py), one model per board.
// Pick the board at the top; everything below is that board's: what it
// recognises now, recording, its clips. A board on USB (or the hub) has the
// full model; one heard only over the air has the basic one (its motion
// scores: states like empty / still / moving, no postures or moments).
// The ESPectre starter set fills in until you record your own.
const ACT_STATES = {
  uncalibrated: ['Not taught yet', 'record a clip of an activity below, or turn on the starter set'],
  'no-data': ['No data', 'waiting for this board'],
  unknown: ['Unknown', 'nothing looks like what it was taught'],
};
const ACT_WHY = {
  'weak link': 'its router link is too weak to judge', starting: 'collecting the first seconds',
  'router glitch': 'the router changed its signal: ignored', 'nothing close': 'nothing looks like what it was taught',
  changing: 'changing…', 'no states calibrated': 'only moments are taught: add a state (empty, still, walking)',
};
const ACT_BASE = ['empty', 'still', 'moving', 'walking'];   // what a board tells by itself; the rest are yours
const ACT_IDEAS = ['sitting', 'lying', 'sleeping', 'at_desk', 'cooking', 'exercising'];   // offered until you have your own
const actKey = (t) => t.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 24);
let actPicking = false;
function pickBoard(key) {
  if (key === abo) return;
  abo = key;
  actPicking = false;
  try { localStorage.setItem('ackwave.abo', key); } catch (e) { /* private mode */ }
  connect();
  if (page === 'activity' && slow) { renderActBoards(); renderActNow(); renderTeach(); }   // at once, not at the next update
}
function actName(key) {
  const l = slow && slow.act && slow.act.labels.find((x) => x.key === key);
  return l ? l.name : key.replace(/_/g, ' ');
}
function renderActHome() {
  const a = fast.activity, e = $('#home-act');
  const n = a && a.now;
  if (!n || a.board !== 'hub' || ['uncalibrated', 'no-data'].includes(n.state)) { e.hidden = true; return; }
  e.hidden = false;
  e.replaceChildren('Activity: ', el('b', { textContent: n.name || ACT_STATES[n.state]?.[0] || n.state }),
    n.conf ? ` · ${n.conf} match` : '');
}
// The board picker: every board, its steadied state (the same as Home's cards) and what it learned
const SWORD = { moving: 'Moving', still: 'Someone still', empty: 'Empty', quiet: 'Quiet', weak: 'Weak link', calibrating: 'Calibrating', gone: 'Not heard' };
function steadyOf(key) {
  const s = ((slow && slow.sensors && slow.sensors.now) || []).find((x) => x.key === key);
  const b = ((slow && slow.bstates) || []).find((x) => x.key === key);
  return { s, b, state: s ? s.state : b ? b.state : 'gone' };
}
function renderActBoards() {
  if (!slow || editingIn('#act-boards')) return;
  const bs = slow.bstates || [];
  if (bs.length && !bs.some((b) => b.key === teachKey())) abo = 'hub';      // a board that went away
  const acts = (slow.act && slow.act.boards) || [];
  const box = $('#act-boards');
  const sig = JSON.stringify([abo, naming, bs.map((b) => [b.key, b.name, steadyOf(b.key).state]), acts.map((x) => [x.key, x.label, x.recording])]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.replaceChildren(...bs.map((b) => {
    const k = b.key === 'hub' ? 'hub' : b.key.slice(4);
    const on = k === abo, st = steadyOf(b.key).state;
    const ab = acts.find((x) => x.key === k) || {};
    const mac = b.key === 'hub' ? ab.mac || (slow.primary || null) : k;
    const nick = b.key === 'hub' ? (slow.hub_board && slow.hub_board.nick) : ((slow.boards || []).find((x) => x.mac === k) || {}).nick;
    return el('div', { className: `act-board${on ? ' on' : ''}`, role: 'button', tabIndex: 0, dataset: { state: st },
      onclick: () => pickBoard(k), onkeydown: (e) => { if (e.key === 'Enter') pickBoard(k); } },
      el('div', { className: 'ab-top' }, nameEdit(mac, b.name, nick, () => { box.dataset.sig = ''; renderActBoards(); }),
        ab.recording ? el('span', { className: 'tag rec', textContent: 'recording' }) : null),
      el('div', { className: 'ab-state', textContent: SWORD[st] || st }),
      el('div', { className: 'muted small', textContent: ab.label && !['uncalibrated', 'no-data', 'unknown'].includes(ab.state) ? ab.label : ' ' }));
  }));
}
// Now: the board's steadied state as the big word (what Home says), the activity
// it recognises under it (held 8 s, never against the board's verdict), and its
// learned model's three chances, live
function renderActNow() {
  if (!slow) return;
  renderTrainWith();
  const key = teachKey(), { s, b, state } = steadyOf(key);
  const nowS = Date.now() / 1000;
  $('#act-board-name').textContent = boardName(key);
  $('#act-now').dataset.state = state;
  $('#act-word').textContent = SWORD[state] || state;
  $('#act-sub').textContent = s && s.since ? `since ${clock(s.since, true)} (${fmtSpan(nowS - s.since)})${state === 'moving' && s.grade ? ` · ${s.grade}` : ''}` : '';
  $('#act-meta').textContent = b && b.acks != null && state !== 'gone' ? `${b.acks} answers/s${b.router_rssi ? ` · ${b.router_rssi} dBm` : ''}` : '';
  renderActBars(fast && fast.activity && fast.activity.board === abo ? fast.activity.now : null);
  const pr = $('#act-probs');
  if (b && b.model && b.p) {
    pr.hidden = false;
    pr.replaceChildren(...[['empty', 0], ['still', 1], ['moving', 2]].map(([l, i]) => el('div', { className: `act-prob ${l}` },
        el('span', { className: 'small', textContent: l }),
        el('div', { className: 'meter-track' }, el('div', { className: 'meter-fill', style: `width:${b.p[i]}%` })),
        el('span', { className: 'small', textContent: `${b.p[i]}%` }))));
  } else { pr.hidden = true; }
  const bt = window.Sensors && b ? window.Sensors.breath(b) : '';
  $('#act-breath').hidden = !bt;
  $('#act-breath').textContent = bt ? `${bt[0].toUpperCase()}${bt.slice(1)} · a still person breathes, an empty room doesn't` : '';
  // the card and the learned model can differ: say why, in words
  const why = $('#act-why');
  const guess = b && b.model && b.p ? ['empty', 'still', 'moving'][b.p.indexOf(Math.max(...b.p))] : null;
  const ms = slow.teach && slow.teach.model && slow.teach.model.score;
  let wt = '';
  if (guess && state === 'moving' && guess !== 'moving') {
    wt = !b.moving ? 'Holding "moving" for 3 s after the last movement, so a step\'s pause doesn\'t flip it; the learned model already sees none.'
      : `Its motion detector sees movement; the learned model doesn't${ms && ms.moving != null && ms.moving < 0.7 ? ` (it is right on moving only ${pct(ms.moving)} of the time: record more Moving and train)` : ''}.`;
  } else if (guess === 'moving' && state !== 'moving' && ['still', 'empty', 'quiet'].includes(state)) {
    wt = 'The learned model sees movement its motion detector doesn\'t: the detector decides the card (the model is a second opinion).';
  } else if (guess && ['still', 'empty'].includes(state) && guess !== state && guess !== 'moving') {
    wt = `The learned model now leans ${guess}; the card changes once that holds 45 s.`;
  }
  why.textContent = wt;
  why.hidden = !wt;
  // the activity (the Pi's model for this board)
  const a = fast && fast.activity;
  const mine = a && a.board === abo;
  const n = mine ? a.now || { state: 'uncalibrated' } : { state: 'no-data' };
  const known = mine && !ACT_STATES[n.state];
  const line = $('#act-line');
  const same = known && (n.name || n.state).toLowerCase() === (SWORD[state] || '').toLowerCase();   // "Moving" under "Moving": say it once
  if (known && same) {
    line.replaceChildren(el('span', { className: 'muted small', textContent: `Activity agrees${n.since ? ` · since ${clock(n.since, true)}` : ''}` }));
  } else if (known) {
    line.replaceChildren('Activity: ', el('b', { textContent: n.name || n.state }),
      el('span', { className: `al-g ${n.own ? n.conf : ''}`, textContent: n.own ? ` ${n.conf}` : '' }),
      el('span', { className: 'muted small', textContent: (n.since ? ` · since ${clock(n.since, true)}` : '') + (n.next ? ` · maybe ${actName(n.next).toLowerCase()}…` : '') }));
  } else {
    line.replaceChildren(el('span', { className: 'muted small', textContent: n.state === 'uncalibrated' ? 'Activity: nothing trained yet'
      : n.state === 'unknown' ? 'Activity: nothing it was taught' : '' }));
  }
  const lite = mine && a.mode === 'lite';
  const ax = $('#act-axes'), hasAxes = known && 'movement' in n && !lite && n.posture;
  ax.hidden = !hasAxes;
  if (hasAxes) ax.replaceChildren('Posture: ', el('b', { textContent: n.posture }));
  $('#act-fix').hidden = actPicking || !(known || n.state === 'unknown');
  $('#act-yes').hidden = !known;
  $('#act-pick').hidden = !actPicking;
  renderActRec(mine ? a : null);
}
// A bar for every trained activity, in a fixed order (so they don't jump about): what the board
// tells by itself first, then yours. The one it says now is lit.
function renderActBars(n) {
  const box = $('#act-bars'), ch = (n && n.chances) || [], at = (k) => { const i = ACT_BASE.indexOf(k); return i < 0 ? 9 : i; };
  const order = ch.slice().sort((x, y) => at(x.key) - at(y.key) || x.name.localeCompare(y.name));
  const sig = order.map((c) => c.key + c.grade).join() || (n && n.state === 'unknown' ? 'none' : 'wait');
  if (box.dataset.sig !== sig) {
    box.dataset.sig = sig;
    box.replaceChildren(...(order.length ? order.map((c) => el('div', { className: `act-bar${c.own ? ' own' : ''}`, dataset: { k: c.key } },
      el('span', { className: 'ab-n', textContent: c.name }), el('div', { className: 'meter-track' }, el('div', { className: 'meter-fill' })),
      el('span', { className: 'ab-p mono' }), el('span', { className: `al-g ${c.grade}`, title: 'how often it is right on your recordings', textContent: c.own ? c.grade : '' })))
      : [el('p', { className: 'muted small', textContent: n && n.state === 'unknown' ? 'Nothing it was trained on fits what it senses now.' : 'Waiting for this sensor\u2019s signal.' })]));
  }
  for (const c of order) {
    const row = box.querySelector(`[data-k="${c.key}"]`);
    row.classList.toggle('on', n.state === c.key);
    row.querySelector('.meter-fill').style.width = `${Math.round(100 * c.p)}%`;
    row.querySelector('.ab-p').textContent = `${Math.round(100 * c.p)}%`;
  }
}
// The recording running now
function renderActRec(a) {
  const r = a && a.recording, card = $('#act-rec-card');
  card.dataset.phase = r ? r.phase : '';
  $('#act-rec-live').hidden = !r;
  $('#act-cancel').hidden = !r;
  $('#act-own-go').disabled = !!r;
  if (r) {
    const info = slow && slow.act && slow.act.labels.find((x) => x.key === r.label);
    $('#act-rec-label').textContent = actName(r.label);
    $('#act-rec-hint').textContent = r.label === 'empty' && r.phase === 'countdown' ? 'Leave this sensor\u2019s area now.' : (info && info.hint) || 'Do it where you usually do it, the way you usually do it.';
    $('#act-rec-phase').textContent = r.phase === 'countdown' ? 'Starts in' : 'Recording';
    $('#act-rec-left').textContent = ` ${Math.ceil(r.left)} s `;
    const frac = r.phase === 'countdown' ? 0 : 1 - r.left / r.total;
    $('#act-rec-bar').style.width = `${Math.round(100 * Math.min(1, Math.max(0, frac)))}%`;
  }
  const sv = a && a.saved, fresh = sv && Date.now() / 1000 - sv.t < 60 && !r;
  $('#act-saved').className = `small ${fresh ? (sv.ok ? 'ok' : 'err') : ''}`;
  $('#act-saved').textContent = !fresh ? '' : sv.ok ? `Saved: ${actName(sv.label)}, ${sv.windows} samples. Record it again at another time: different days teach it most.`
    : `Nothing usable was recorded for ${actName(sv.label)}. Was the link weak? Try again.`;
}
// Which sensors a recording is for: all that are heard, unless you leave some out. One recording,
// and each sensor learns it from its own signal (they see the same moment from different places)
let trainOff = [];
try { trainOff = JSON.parse(localStorage.getItem('ackwave.trainoff')) || []; } catch (e) { /* private mode */ }
const trainReady = () => ((slow && slow.bstates) || []).filter((b) => !['gone', 'calibrating'].includes(steadyOf(b.key).state));
const aboOf = (k) => (k === 'hub' ? 'hub' : k.slice(4));
function renderTrainWith() {
  const box = $('#act-with'), bs = trainReady(), on = bs.filter((b) => !trainOff.includes(b.key));
  const sig = JSON.stringify([bs.map((b) => [b.key, b.name]), trainOff]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  const set = (v) => { trainOff = v; try { localStorage.setItem('ackwave.trainoff', JSON.stringify(v)); } catch (e) { /* private mode */ } renderTrainWith(); };
  const chip = (t, sel, f) => el('button', { type: 'button', className: sel ? 'on' : '', 'aria-pressed': String(sel), textContent: t, onclick: f });
  box.replaceChildren(...(bs.length ? [chip('All', on.length === bs.length, () => set([])),
    ...bs.map((b) => chip(b.name, !trainOff.includes(b.key), () => set(trainOff.includes(b.key) ? trainOff.filter((k) => k !== b.key) : [...trainOff, b.key])))]
    : [el('span', { className: 'muted small', textContent: 'No sensor is ready.' })]));
}
function trainAct(key) {
  const a = slow && slow.act, l = a && a.labels.find((x) => x.key === key);
  const who = trainReady().filter((b) => !trainOff.includes(b.key)).map((b) => aboOf(b.key));
  if (!who.length) { toast('Pick at least one sensor that is heard', true); return; }
  const c = { cmd: 'train', label: key, abo: who };
  if (!l || l.kind !== 'event') c.secs = +$('#act-own-secs').value;
  cmd(c);
  $('#act-train').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}
function localDay(t) {                   // YYYY-MM-DD of a wall time, in local time
  const z = zp(t), p = (n) => String(n).padStart(2, '0');
  return `${z.y}-${p(z.mo)}-${p(z.d)}`;
}
function fillList(ul, items, empty) {
  ul.replaceChildren(...(items.length ? items : [el('li', { className: 'muted', textContent: empty })]));
}
function starterText(st, a) {
  if (!st.on) return 'Starter set off: only your own clips are used.';
  if (st.building) return `Getting the starter set ready from the public ESPectre dataset${st.pct != null ? ` (${st.pct}%)` : ''}… ${st.msg || ''}`;
  if (!st.ready) return st.failed ? `The starter set couldn't be built (${st.msg}). It needs the internet once; it tries again when the dashboard restarts.`
    : 'The starter set will be built the next time the dashboard starts with internet access.';
  const used = a.labels.filter((l) => l.starter === true).map((l) => l.name.toLowerCase());
  const replaced = a.labels.filter((l) => l.starter === false).map((l) => l.name.toLowerCase());
  return `Starter set (ESPectre dataset, empty · still · moving) ${used.length ? `fills in for ${used.join(', ')}` : 'no longer needed'}` +
    (replaced.length ? `; your own clips replaced ${replaced.join(', ')}` : '') + '. Record an activity to make it yours: a few clips on different days work best.';
}
function renderActCal() {
  const a = slow.act;
  if (!a) return;
  const lite = a.mode === 'lite', q = a.quality || {}, off = a.log_off || [];
  for (const id of ['#act-teach-name', '#act-tab-name', '#act-clips-name']) $(id).textContent = a.name;
  const st = a.starter || {};
  if (document.activeElement !== $('#act-starter-on')) $('#act-starter-on').checked = !!st.on;
  $('#act-starter').textContent = starterText(st, a);
  const pc = a.posture_check || {}, keys = Object.keys(pc);
  $('#act-moved').hidden = lite;
  $('#act-trust').textContent = lite || !keys.length ? ''
    : 'Built-in postures shown: ' + (a.posture_ok.length ? a.posture_ok.join(', ') : 'none yet') +
      (keys.filter((k) => !a.posture_ok.includes(k)).length
        ? ` · need more recordings: ${keys.filter((k) => !a.posture_ok.includes(k)).map((k) => `${k} (${pc[k][1] ? Math.round(100 * pc[k][0] / pc[k][1]) + '% right' : 'never picked'})`).join(', ')}` : '');
  $('#act-how').textContent = `Press Record, then do it where ${a.name} senses you. Empty counts down 15 s so you can leave. ` +
    (lite ? 'This sensor is heard over the air: moments (sitting down, getting up) need one on USB.' : 'Moments such as sitting down work here too.');
  const oldN = a.clips.length && a.sends_x ? Math.max(0, a.clips.length - a.with_x) : 0;
  $('#act-x').hidden = !oldN;
  $('#act-x').textContent = oldN ? `${a.with_x} of ${a.clips.length} recordings carry this sensor's full signal features. The older ones hold two motion scores only, which is why alike activities get confused: record those again.` : '';
  const recording = fast && fast.activity && fast.activity.recording;
  const trained = a.labels.filter((l) => l.clips), have = new Set(trained.map((l) => l.key));
  // quick picks: what the board tells by itself, then yours, then ideas
  const ideas = [...ACT_BASE, ...trained.filter((l) => !ACT_BASE.includes(l.key)).map((l) => l.key), ...ACT_IDEAS.filter((k) => !have.has(k)),
    ...a.labels.filter((l) => l.kind === 'event' && !l.clips).map((l) => l.key)];
  const sig = JSON.stringify([a.board, ideas, !!recording]);
  if ($('#act-sugg').dataset.sig !== sig) {
    $('#act-sugg').dataset.sig = sig;
    $('#act-sugg').replaceChildren(...[...new Set(ideas)].map((k) => el('button', { type: 'button', className: have.has(k) ? 'has' : '', textContent: actName(k),
      disabled: !!recording, onclick: () => { $('#act-own-name').value = actName(k); } })));
    $('#act-own-list').replaceChildren(...a.labels.map((l) => el('option', { value: l.name })));
  }
  // the table: one line per trained activity, the weakest of yours first is no help: yours, then the base
  const row = (l) => {
    const x = q[l.key], base = ACT_BASE.includes(l.key), few = l.clips < 3;
    const right = l.kind === 'event' ? 'moment' : a.checking && !x ? 'measuring…' : !x || few ? `needs ${Math.max(1, 3 - l.clips)} more` : x.said ? `${pct(x.right)} (${x.found}/${x.said})` : 'never said';
    const sw = el('input', { type: 'checkbox', checked: !off.includes(l.key), 'aria-label': `${l.name} in the main log`,
      onchange: (e) => cmd({ cmd: 'act_log', label: l.key, on: e.target.checked, abo: a.board }) });
    const others = trained.filter((y) => y.key !== l.key && y.kind === l.kind);
    const more = el('select', { className: 'small', 'aria-label': `Change ${l.name}` }, el('option', { value: '', textContent: 'Change…' }),
      el('option', { value: 'name', textContent: 'Rename' }), ...others.map((y) => el('option', { value: `to:${y.key}`, textContent: `Merge into ${y.name}` })),
      el('option', { value: 'del', textContent: 'Delete' }));
    more.onchange = () => {
      const v = more.value;
      more.value = '';
      if (v === 'del' && confirm(`Delete every recording of ${l.name} for ${a.name}?`)) cmd({ cmd: 'act_clear', label: l.key, abo: a.board });
      if (v === 'name') { const to = actKey(prompt('New name', l.name) || ''); if (to && to !== l.key) cmd({ cmd: 'act_rename', label: l.key, to, abo: a.board }); }
      if (v.startsWith('to:') && confirm(`Move every recording of ${l.name} into ${actName(v.slice(3))}?`)) cmd({ cmd: 'act_rename', label: l.key, to: v.slice(3), abo: a.board });
    };
    return { cls: base ? 'base' : '', cells: [el('b', { textContent: l.name }), `${l.clips} · ${fmtAgo(Date.now() / 1000 - l.last)} ago`,
      x ? `${x.found}/${x.clips}` : '–', el('span', { className: `al-g ${x && !few ? x.grade : 'maybe'}`, textContent: right }),
      x && x.mixed.length ? x.mixed.map(([, n, k]) => `${n} (${k})`).join(', ') : '–',
      base ? el('span', { className: 'muted small', textContent: 'as state' }) : sw,
      el('span', { className: 'act-btns' }, el('button', { type: 'button', className: 'small', textContent: 'Record', disabled: !!recording, onclick: () => trainAct(l.key) }), more)] };
  };
  if (!editingIn('#act-labels')) {
    const own = trained.filter((l) => !ACT_BASE.includes(l.key)).sort((x, y) => ((q[y.key] || {}).right || 0) - ((q[x.key] || {}).right || 0));
    fillRows($('#act-labels'), [...own, ...trained.filter((l) => ACT_BASE.includes(l.key))].map(row), 'Nothing trained on this sensor yet. Record an activity above.');
    $('#act-tab-n').textContent = own.length ? `${own.length} of your own${a.use_x ? ' · using the full signal features' : ''}` : '';
  }
  fillRows($('#act-clips'), a.clips.map((c) => [`${dayLabel(localDay(c.t))} ${clock(c.t, false)}`,
    c.name, c.ch ?? '–', c.source,
    el('button', { type: 'button', className: 'ghost small', textContent: 'Delete',
      onclick: () => cmd({ cmd: 'act_delete', id: c.id, abo: a.board }) })]), 'no recordings yet');
  // "Wrong": every lasting activity it knows (yours or the starter's)
  const know = a.labels.filter((l) => (l.clips || l.starter) && l.kind === 'state');
  $('#act-pick-list').replaceChildren(...know.map((l) => el('button', { type: 'button', textContent: l.name,
    onclick: () => { actPicking = false; cmd({ cmd: 'act_fix', label: l.key, abo: a.board }); } })),
    el('button', { type: 'button', className: 'ghost', textContent: 'Cancel', onclick: () => { actPicking = false; renderActNow(); } }));
  renderActLog();
}
// The activity log: what was recognised, on this sensor or all of them
const AL = { hours: 24, all: true, every: false, at: 0, busy: false, sig: '' };
async function renderActLog(now) {
  if (AL.busy || page !== 'activity') return;
  const key = `${AL.hours}|${AL.every}`;
  if (!now && AL.key === key && Date.now() - AL.at < 10000) { drawActLog(); return; }
  AL.busy = true;
  try {
    const r = await fetch(`api/activities?hours=${AL.hours}&all=${AL.every ? 1 : 0}`, { headers: { 'X-Ackwave': '1' } });
    if (r.ok) { AL.d = await r.json(); AL.at = Date.now(); AL.key = key; }
  } catch (e) { /* keep the last */ }
  AL.busy = false;
  drawActLog();
}
function drawActLog() {
  const seg = (id, items, cur, pick) => {
    const box = $(id), sig = JSON.stringify([items, cur]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(...items.map(([v, t]) => el('button', { type: 'button', className: v === cur ? 'on' : '', 'aria-pressed': v === cur, textContent: t,
      onclick: () => { pick(v); drawActLog(); renderActLog(true); } })));
  };
  seg('#al-range', [[1, '1 h'], [24, '24 h'], [168, '7 days']], AL.hours, (v) => { AL.hours = v; });
  seg('#al-board', [[true, 'All sensors'], [false, boardName(teachKey())]], AL.all, (v) => { AL.all = v; });
  seg('#al-what', [[false, 'Yours'], [true, 'Everything']], AL.every, (v) => { AL.every = v; });
  if (!AL.d) return;
  const rows = AL.d.log.filter((r) => AL.all || r.board === abo);
  $('#al-sum').textContent = rows.length ? `${rows.length} entr${rows.length > 1 ? 'ies' : 'y'}` : '';
  const sig = JSON.stringify([abo, AL.all, AL.every, AL.hours, rows.length, rows[0], Math.floor(Date.now() / 60000)]);
  if (AL.sig === sig) return;
  AL.sig = sig;
  fillRows($('#al-list'), rows.slice(0, 300).map((r) => ({ cls: r.live ? 'running' : '', cells: [
    `${dayLabel(localDay(r.t0))} ${clock(r.t0, true)}${r.live ? ' – now' : ''}`, el('b', { textContent: r.text }), r.name,
    r.moment ? 'moment' : fmtSpan(r.s) + (r.n > 1 ? ` in ${r.n} parts` : ''), el('span', { className: `al-g ${r.grade}`, textContent: r.own ? r.grade : '–' })] })),
  AL.every ? 'nothing recognised in this range' : 'None of your own activities were recognised in this range.');
}
$('#act-yes').onclick = () => {
  const n = fast && fast.activity && fast.activity.now;
  if (n && n.state && !ACT_STATES[n.state]) cmd({ cmd: 'act_fix', label: n.state, abo: fast.activity.board });
};
$('#act-no').onclick = () => { actPicking = true; if (slow) renderActCal(); renderActNow(); };
$('#act-cancel').onclick = () => {                     // on every sensor that is recording it, not just the one shown
  const rec = ((slow && slow.act && slow.act.boards) || []).filter((x) => x.recording).map((x) => x.key);
  cmd({ cmd: 'act_cancel', abo: rec.length ? rec : fast && fast.activity ? fast.activity.board : abo });
};
$('#act-moved').onclick = () => {
  if (confirm('Did you move this board or its router? Movement keeps working; postures (sitting, lying…) need a short new clip of each here.')) cmd({ cmd: 'act_moved' });
};
$('#act-clear').onclick = () => {
  const a = slow && slow.act;
  if (a && confirm(`Delete every activity clip of ${a.name}? The starter set (if on) still fills in.`)) cmd({ cmd: 'act_clear', abo: a.board });
};
$('#act-starter-on').onchange = (e) => cmd({ cmd: 'act_prior', on: e.target.checked });
$('#act-own').onsubmit = (e) => {
  e.preventDefault();
  const a = slow && slow.act, typed = $('#act-own-name').value.trim();
  const known = a && a.labels.find((l) => l.name.toLowerCase() === typed.toLowerCase());
  const key = known ? known.key : actKey(typed);
  if (!key) { toast('Type or pick an activity first', true); $('#act-own-name').focus(); return; }
  trainAct(key);
};

// ---------------------------------------------------------------- pages
const DIAG = ['graphs', 'links', 'stats', 'debug', 'classic'];   // one Diagnostics entry, these as its tabs
function route() {
  let name = (location.hash.match(/^#\/(\w+)/) || [])[1];
  if (name === 'diag') {                                   // the Diagnostics entry: the tab used last
    let last = 'graphs';
    try { last = localStorage.getItem('ackwave.diag') || 'graphs'; } catch (e) { /* private mode */ }
    location.replace(`#/${DIAG.includes(last) ? last : 'graphs'}`);
    return;
  }
  page = ROUTES.includes(name) ? name : 'home';
  if (DIAG.includes(page)) try { localStorage.setItem('ackwave.diag', page); } catch (e) { /* private mode */ }
  for (const s of document.querySelectorAll('.page')) s.hidden = s.dataset.page !== page;
  $('#diag-tabs').hidden = !DIAG.includes(page);
  for (const a of document.querySelectorAll('#diag-tabs a')) a.classList.toggle('on', a.dataset.route === page);
  for (const a of document.querySelectorAll('#nav a')) {
    const on = a.dataset.route === page || (a.dataset.route === 'diag' && DIAG.includes(page));
    a.classList.toggle('on', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  document.body.dataset.page = page;
  // The map you set up on the Map page also shows on Home, view only
  if (page === 'map') {
    window.AckMap.mount(null, false); window.AckMap.show();
    if (/^#\/map\/walk/.test(location.hash)) { history.replaceState(null, '', '#/map'); window.AckMap.walkStart(); }   // once: a reload doesn't start it again
  }
  else if (page === 'classic') { window.AckMap.mount('#home-map-slot', true); window.AckMap.setDetails(mapFlag('ackwave.mapDetails')); window.AckMap.show(); }
  else if (page === 'home') { window.AckMap.mount('#ov-map-slot', true); window.AckMap.setDetails(false); window.AckMap.show(); }
  else window.AckMap.hide();
  clearInterval(statsTimer);
  if (page === 'stats') { loadStats(); statsTimer = setInterval(loadStats, 60000); }
  clearInterval(where.timer);
  if (page === 'classic') whereRange(where.hours);
  if (page === 'settings' && !netScanned && fast && fast.header.board_connected &&
      slow && slow.network && slow.network.state === 'idle') { netScanned = true; cmd({ cmd: 'scan' }); }
  renderPage();
}
function go(name) { location.hash = `#/${name}`; }

// Simple mode (default) hides the Graphs, Links and Debug pages from the
// menu; Advanced shows them. Remembered per browser.
function setAdvanced(on, save = true) {
  document.body.classList.toggle('simple', !on);
  $('#btn-adv').setAttribute('aria-pressed', String(on));
  $('#btn-adv2').textContent = on ? 'Hide advanced settings' : 'Show advanced settings';
  if (save) try { localStorage.setItem('ackwave.advanced', on ? '1' : '0'); } catch (e) { /* private mode */ }
  // Advanced now only shows the advanced settings: every page stays in the menu
}
$('#btn-adv').onclick = () => setAdvanced(document.body.classList.contains('simple'));
$('#btn-adv2').onclick = () => setAdvanced(document.body.classList.contains('simple'));   // the same, on Settings (phones have no room in the tab bar)
let advSaved = null;
try { advSaved = localStorage.getItem('ackwave.advanced'); } catch (e) { /* private mode */ }
setAdvanced(advSaved === '1', false);

// ---------------------------------------------------------------- controls
function setWinButtons(w) {
  graphWin = w;
  win = Math.min(w, 600);                          // the stream keeps 10 minutes
  $('#home-live-win').textContent = win < 60 ? `last ${win} s` : `last ${win / 60} min`;
  for (const b of $('#win').children) b.classList.toggle('on', +b.dataset.w === w);
}
function setWin(w) {
  const was = win;
  setWinButtons(w);
  if (win !== was) connect();
  if (window.Graphs) window.Graphs.changed();
}
function togglePause() {
  paused = !paused;
  $('#btn-pause').textContent = paused ? 'Live' : 'Pause';
  $('#btn-pause').classList.toggle('on', paused);
  setLive(paused ? 'paused' : 'live');
  if (!paused) renderPage();
}

$('#win').addEventListener('click', (e) => { if (e.target.dataset.w) setWin(+e.target.dataset.w); });
$('#btn-pause').onclick = togglePause;
$('#btn-cal').onclick = () => cmd({ cmd: 'cal' });
$('#btn-help').onclick = () => $('#dlg-help').showModal();
for (const b of $('#sens-level').children) b.onclick = () => cmd({ cmd: 'sens', x100: +b.dataset.x });
$('#sens-default').onclick = () => cmd({ cmd: 'sens', x100: 'default' });
for (const b of $('#snd-mode').children) b.onclick = () => setSound(b.dataset.m);
for (const id of ['#snd-vol', '#snd-hz']) {
  const e = $(id);
  e.oninput = () => { e.dataset.drag = '1'; showSoundValues(); };
  e.onchange = () => { delete e.dataset.drag; setSound(); };
}
$('#snd-test').onclick = () => cmd({ cmd: 'sound', test: true });
for (const b of $('#led-mode').children) b.onclick = () => setLed({ mode: b.dataset.m });
for (const b of $('#led-pattern').children) b.onclick = () => setLed({ pattern: b.dataset.p });
$('#led-bright').oninput = () => { $('#led-bright').dataset.drag = '1'; showLedValues(); };
$('#led-bright').onchange = () => { delete $('#led-bright').dataset.drag; setLed({}); };
{
  const b = $('#link'), box = $('#link-list');
  const show = (on) => { box.hidden = !on; b.setAttribute('aria-expanded', String(on)); };
  b.onclick = (e) => { e.stopPropagation(); show(box.hidden); };
  document.addEventListener('click', (e) => { if (!box.hidden && !box.contains(e.target)) show(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') show(false); });
}
$('#led-color').oninput = showLedValues;
$('#led-color').onchange = () => setLed({});
$('#led-default').onclick = () => cmd({ cmd: 'led', mode: 'default' });
for (const b of $('#theme-seg').children) b.onclick = () => { applyTheme(b.dataset.t); showTheme(); };
function showTheme() { for (const b of $('#theme-seg').children) b.classList.toggle('on', b.dataset.t === themePick); }
showTheme();
$('#set-peer-hz').onchange = (ev) => cmd({ cmd: 'peer_hz', hz: +ev.target.value });
$('#snd-default').onclick = () => cmd({ cmd: 'sound', mode: 'default' });
$('#set-per-link').onchange = (e) => cmd({ cmd: 'settings', per_link: e.target.checked });
$('#set-peer-links').onchange = (e) => cmd({ cmd: 'settings', peer_links: e.target.checked });
$('#set-peer-auto').onchange = (e) => cmd({ cmd: 'settings', peer_auto: e.target.checked });
$('#set-hub-devices').onchange = (e) => cmd({ cmd: 'settings', hub_devices: e.target.checked });
$('#rec-all').onclick = () => { if (confirm('Every board back to the recommended settings? Your own sensitivity and wired-light choices are forgotten (the buzzer and LED stay as they are).')) cmd({ cmd: 'recommend', board: 'all' }); };
$('#net-scan').onclick = () => { netScanned = true; cmd({ cmd: 'scan' }); };
$('#aps-use').onclick = () => {
  const macs = [...apPick];
  if (confirm(`Watch these ${macs.length} access point${macs.length > 1 ? 's' : ''} from now on?\n\n${macs.join('\n')}\n\nThe board restarts and recalibrates (about 15 s). Only pick your own routers.`))
    cmd({ cmd: 'aps', macs });
};
$('#aps-clear').onclick = () => {
  if (confirm('Go back to watching every access point of the network by name?\n\nThe board restarts (about 15 s).'))
    cmd({ cmd: 'aps_clear' });
};
$('#net-default').onclick = () => {
  if (confirm('Go back to the network built into the firmware (main/my_network.h)?\n\nThe board restarts (about 15 s).'))
    cmd({ cmd: 'use_default' });
};
$('#tail-filter').addEventListener('click', (e) => {
  if (e.target.dataset.f === undefined) return;
  tailFilter = e.target.dataset.f;
  for (const b of $('#tail-filter').children) b.classList.toggle('on', b === e.target);
  if (dbg) renderDebug();
});
document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, textarea, select, button, [contenteditable]') || document.querySelector('dialog[open]') || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key;
  const pages = { h: 'home', a: 'activity', y: 'log', m: 'map', ',': 'settings', g: 'graphs', s: 'stats', l: 'links', d: 'debug' };
  if (k === ' ' && page === 'graphs') { e.preventDefault(); togglePause(); }
  else if (k === '1' || k === '2' || k === '3') setWin([30, 120, 600][+k - 1]);
  else if (k === 'c') $('#btn-cal').click();
  else if (pages[k]) go(pages[k]);
  else if (k === '?') $('#dlg-help').showModal();
});
let resizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(renderPage, 80);
});
window.addEventListener('hashchange', route);

// ?shot: render one snapshot synchronously (headless screenshots), on the
// page in the hash; &hover=<0..1> shows the readout that far across every chart
const params = new URLSearchParams(location.search);
if (params.has('shot')) {
  document.body.classList.add('shot');
  setLive('snapshot');
  const get = (url) => {
    const x = new XMLHttpRequest();
    x.open('GET', url, false);
    x.setRequestHeader('X-Ackwave', '1');
    x.send();
    return JSON.parse(x.responseText);
  };
  ({ fast, slow, debug: dbg } = get(`snapshot?win=${+params.get('win') || 30}${params.get('link') ? `&link=${+params.get('link')}` : ''}`));
  if (location.hash.startsWith('#/stats')) stats = get('api/stats');
  if (params.get('win')) setWinButtons(+params.get('win'));
  if (params.get('link')) link = +params.get('link');
  const name = (location.hash.match(/^#\/(\w+)/) || [])[1];
  page = ROUTES.includes(name) ? name : 'home';
  for (const s of document.querySelectorAll('.page')) s.hidden = s.dataset.page !== page;
  for (const a of document.querySelectorAll('#nav a')) a.classList.toggle('on', a.dataset.route === page);
  document.body.dataset.page = page;
  renderPage();
  if (page === 'map') window.AckMap.snapshot(get('api/map'), slow, fast.header);
  if (params.get('hover')) {
    for (const [id, h] of Object.entries(hov)) {
      h.x = h.f.r.l + (h.f.r.r - h.f.r.l) * +params.get('hover'); h.y = (h.f.r.t + h.f.r.b) / 2;
      showHover(id);
    }
  }
} else {
  route();
  window.addEventListener('load', connect);
  requestAnimationFrame(frameLoop);
}

// A press leaves a ripple where you pressed (style.css .ripple); not with reduced motion
(() => {
  const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
  document.addEventListener('pointerdown', (e) => {
    if (still && still.matches) return;
    const t = e.target.closest && e.target.closest('button, .board-tile, .map-link');
    if (!t) return;
    const r = t.getBoundingClientRect(), size = Math.max(r.width, r.height) * 2.2;
    const s = document.createElement('span');
    s.className = 'ripple';
    s.style.cssText = `width:${size}px;height:${size}px;left:${e.clientX - r.left - size / 2}px;top:${e.clientY - r.top - size / 2}px`;
    t.append(s);
    setTimeout(() => s.remove(), 600);
  }, { passive: true });
})();

// Home's map: the clean view (Details shows the technical layers)
function syncMapFlags() {
  const f = window.AckMap && window.AckMap.viewFlags ? window.AckMap.viewFlags() : { details: false };
  $('#hm-details').classList.toggle('on', f.details);
}
const mapFlag = (k, v) => { try { if (v === undefined) return localStorage.getItem(k) === '1'; localStorage.setItem(k, v ? '1' : ''); } catch (e) { /* private mode */ } return false; };
$('#ovm-in').onclick = () => window.AckMap.zoomBy(1.4);
$('#ovm-out').onclick = () => window.AckMap.zoomBy(1 / 1.4);
$('#ovm-fit').onclick = () => window.AckMap.refit();
$('#hm-details').onclick = () => { const on = !window.AckMap.viewFlags().details; window.AckMap.setDetails(on); mapFlag('ackwave.mapDetails', on); syncMapFlags(); };
setTimeout(() => {
  if (window.AckMap) {
    window.AckMap.setDetails(mapFlag('ackwave.mapDetails'));
    let h = null;                                   // the hot spots' range
    try { h = localStorage.getItem('ackwave.hot'); } catch (e) { /* private mode */ }
    if (h) window.AckMap.setHot(h);
    window.AckMap.onHot = (v) => { try { localStorage.setItem('ackwave.hot', v); } catch (e) { /* private mode */ } };
  }
  syncMapFlags();
}, 0);

// Home's folded details: its charts measure themselves when it opens
$('#home-more').addEventListener('toggle', () => {
  try { localStorage.setItem('ackwave.more', $('#home-more').open ? '1' : ''); } catch (e) { /* private mode */ }
  if ($('#home-more').open) { window.dispatchEvent(new Event('resize')); if (typeof renderPage === 'function') renderPage(); }
});
try { if (localStorage.getItem('ackwave.more')) $('#home-more').open = true; } catch (e) { /* private mode */ }
