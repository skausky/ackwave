// ackwave, the simple app: is anyone moving, in which room, roughly where, and the settings
// people change. Reads the same live stream as the console (index.html). Text from the
// network or the boards only ever goes in as text. No browser pop-ups: Home Assistant's phone
// app may swallow them, so questions are asked in the page (ask).
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const el = (tag, props = {}, ...kids) => {
    const { dataset, aria, ...rest } = props;
    const e = Object.assign(document.createElement(tag), rest);
    if (dataset) Object.assign(e.dataset, dataset);
    for (const [k, v] of Object.entries(aria || {})) e.setAttribute(k === 'role' ? k : `aria-${k}`, v);
    for (const k of kids) if (k !== null && k !== undefined && k !== false) e.append(k);
    return e;
  };
  const HDR = { 'X-Ackwave': '1' };
  let slow = null, header = null, fast = null, es = null, seenAt = 0, heardAt = 0, health = null;

  // ---------- talking to the Pi ----------
  let toastT = 0;
  function toast(text, bad) {
    const t = $('#toast'), top = [...document.querySelectorAll('dialog[open]')].pop() || document.body;
    if (t.parentNode !== top) top.append(t);            // an open sheet covers the page: say it in there
    t.textContent = text; t.classList.toggle('bad', !!bad); t.classList.add('show');
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('show'), bad ? 6000 : 3200);
  }
  async function cmd(body, quiet) {
    try {
      const r = await fetch('cmd', { method: 'POST', headers: { 'Content-Type': 'application/json', ...HDR }, body: JSON.stringify(body) });
      const j = await r.json().catch(() => ({ ok: false }));
      if (quiet !== 'silent' && (!quiet || !j.ok)) toast(j.msg || (j.ok ? 'Saved' : 'That did not work. Try again.'), !j.ok);
      return j.ok;
    } catch (e) { toast('Can\'t reach ackwave. Is the add-on running?', true); return false; }
  }
  async function get(url) {
    try { const r = await fetch(url, { headers: HDR }); return r.ok ? await r.json() : null; } catch (e) { return null; }
  }
  function ask(title, text, ok, danger) {
    const d = $('#ask');
    $('#ask-title').textContent = title; $('#ask-text').textContent = text || '';
    const b = $('#ask-ok'); b.textContent = ok; b.className = `btn${danger ? ' danger' : ''}`;
    d.returnValue = 'no'; d.showModal();
    return new Promise((res) => { d.onclose = () => res(d.returnValue === 'yes'); });
  }
  for (const d of document.querySelectorAll('dialog')) d.addEventListener('close', () => {   // "Saved" stays readable when its sheet closes
    const t = $('#toast');
    if (t.parentNode === d) ([...document.querySelectorAll('dialog[open]')].pop() || document.body).append(t);
  });
  function connect() {
    if (es) es.close();
    heardAt = Date.now();                               // (or tried: the next try is a while after it)
    es = new EventSource('events?lite=1');
    es.addEventListener('slow', (e) => { slow = JSON.parse(e.data); seenAt = heardAt = Date.now(); conn(); if (!document.hidden || curView() === 'teach') render(); });
    es.addEventListener('fast', (e) => {                // several a second: only some screens need it, and once a second will do
      const v = curView();
      heardAt = Date.now();
      if (v === 'now' && mapKind === 'radar' && window.SimpleMap && !document.hidden) window.SimpleMap.feed(JSON.parse(e.data).people);
      if (fast && !(v === 'alerts' || v === 'teach')) return;
      if (fast && Date.now() - fast.at < 900) return;
      const f = JSON.parse(e.data); fast = { at: Date.now(), activity: f.activity }; header = f.header || header;
    });
    es.onerror = conn;
  }
  const STALE_MS = 6000, stale = () => seenAt > 0 && Date.now() - seenAt >= STALE_MS;   // what is on the page is no longer now
  let wasStale = false;
  function conn() {
    const ok = Date.now() - seenAt < STALE_MS, c = $('#conn');
    c.classList.toggle('ok', ok);
    const t = ok ? 'Live' : seenAt ? `No data since ${clock(seenAt / 1000)}` : 'Connecting';
    if (c.lastElementChild.textContent !== t) c.lastElementChild.textContent = t;
    if (stale() !== wasStale) { wasStale = stale(); if (wasStale) render(); }   // nothing else draws the page once the data stops
  }

  // ---------- words ----------
  const zone = () => (slow && slow.tz) || undefined;
  const fmt = (t, o) => { try { return new Date(t * 1000).toLocaleString('en-US', { timeZone: zone(), ...o }); } catch (e) { return new Date(t * 1000).toLocaleString('en-US', o); } };
  const clock = (t) => fmt(t, { hour: 'numeric', minute: '2-digit', hour12: !slow || slow.clock12 !== false });
  function dayStart(back) {                          // midnight in the house's time zone, `back` days ago
    const p = (t) => fmt(t, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).split(':').map(Number);
    const down = (t) => { const [h, m, s] = p(t); return Math.floor(t) - (h % 24) * 3600 - m * 60 - s; };
    let t = down(Date.now() / 1000);
    for (let i = 0; i < back; i++) t = down(t - 6 * 3600);   // (a day is 23 or 25 h when the clocks change)
    return t;
  }
  const dur = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} s` : s < 3570 ? `${Math.round(s / 60)} min` : `${Math.floor(Math.round(s / 60) / 60)} h ${Math.round(s / 60) % 60} min`);
  const ago = (t) => { const s = Date.now() / 1000 - t; return s < 60 ? 'just now' : s < 12 * 3600 ? `${dur(s)} ago` : `at ${clock(t)}`; };
  const list = (a) => (a.length <= 1 ? a.join('') : `${a.slice(0, -1).join(', ')} and ${a[a.length - 1]}`);
  const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '');
  const now = () => (slow && slow.sensors && slow.sensors.now) || [];
  const nameOf = (k) => (now().find((s) => s.key === k) || {}).name || (k === 'hub' ? 'Hub' : k);
  const ends = () => (slow && slow.wires && slow.wires.ends) || {};
  const endName = (k) => { const e = ends()[k] || {}; return e.kind === 'router' ? e.name || 'the router' : e.name && e.name !== 'unknown' ? e.name : e.kind === 'board' ? 'another board' : 'a device'; };

  // Where in a room, from the lines between boards, routers and devices: only what they back up.
  function whereNow(key, room) {
    const w = (slow && slow.wires) || {}, words = w.words || [], wires = w.wires || [];
    if (words.some((x) => x.kind === 'near' && x.end === key)) return `right by ${room}`;
    const linked = (e) => wires.some((x) => (x.a === key && x.b === e) || (x.b === key && x.a === e));
    const near = words.find((x) => x.kind === 'near' && x.end && linked(x.end));
    if (near) return `near ${endName(near.end)}`;
    const btw = words.find((x) => x.kind === 'between' && (x.a === key || x.b === key));
    if (btw) return `between ${room} and ${endName(btw.a === key ? btw.b : btw.a)}`;
    return null;
  }
  function whereThen(e) {
    const w = e.where, top = w && (w.ends || [])[0];
    if (!w) return null;
    if (w.near >= 0.5) return `right by ${nameOf(e.key) === e.key ? e.name : nameOf(e.key)}`;
    if (!top || top[1] < 0.5) return null;
    return `near ${top[0] === 'unknown' ? 'a device' : top[0]}`;
  }
  // Breathing is read on a board's line to its router, so that line is all that can be said of where.
  // With someone still there it counts; without, only a clear rhythm is shown, as unconfirmed
  // (an empty room has read as breathing before).
  const stateOf = (k) => ((slow && slow.bstates) || []).find((b) => b.key === k) || {};
  const routerOf = (k) => stateOf(k).router_name || 'its router';
  function breathOf(s) {
    const b = stateOf(s.key), lv = b.breathing;
    if (!['possible', 'clear'].includes(lv) || !b.breathing_rate || !['still', 'quiet', 'empty'].includes(s.state)) return null;
    const rate = `about ${Math.round(b.breathing_rate)} a minute`;
    if (s.state === 'still') return { sure: true, text: `breathing ${rate}${lv === 'possible' ? ' (faint)' : ''}` };
    return lv === 'clear' ? { sure: false, text: `possible breathing ${rate}, nobody confirmed` } : null;
  }
  // moving, but no one spot: at least which of its lines react
  function linesNow(s) {
    const by = [...new Set(stateOf(s.key).by || [])];
    return by.length ? `on the line${by.length > 1 ? 's' : ''} from ${s.name} to ${list(by.length > 3 ? [...by.slice(0, 2), `${by.length - 2} more`] : by)}` : null;
  }
  const lineOf = (s) => `on the line from ${s.name} to ${routerOf(s.key)}`;
  const STATES = { moving: ['Movement', 'move'], still: ['Probably still here', 'here'], empty: ['Quiet', 'quiet'], quiet: ['Quiet', 'quiet'],
    calibrating: ['Getting ready', 'off'], weak: ['Weak signal', 'warn'], gone: ['Not heard', 'off'] };
  const stateWord = (s) => (STATES[s.state] || [s.word || s.state])[0];
  function actOf(key) {                                 // a taught activity ("In bed"), only when it says more than the state
    const n = ((slow && slow.acts_now) || {})[key === 'hub' ? 'hub' : key.replace(/^sat:/, '')];
    return n && !['empty', 'still', 'moving'].includes(n.state) ? n.name : null;
  }
  const roomNow = () => { const r = slow && slow.teach && slow.teach.room && slow.teach.room.now; return r && r.label && r.label !== 'empty' ? r.name : null; };

  // ---------- what moved, by day ----------
  const days = new Map();                               // days back -> { at, t0, log }
  let back = 0, only = null, shown = 40;
  async function loadDay(b) {
    const t0 = dayStart(b), d = days.get(b);
    if (d && d.t0 === t0 && (d.busy || Date.now() - d.at < (d.failed ? 10e3 : b ? 3600e3 : 120e3))) return;
    const had = d && d.t0 === t0 ? d.log : null;
    days.set(b, { at: Date.now(), t0, log: had, busy: true, failed: !!(d && d.failed) });
    const got = await get(`api/sensors?hours=${((Date.now() / 1000 - t0) / 3600 + 0.05).toFixed(2)}`);
    const t1 = b ? dayStart(b - 1) : Infinity;
    days.set(b, { at: Date.now(), t0, failed: !got, log: got ? got.log.filter((e) => e.state === 'moving' && e.t1 > t0 && e.t0 < t1) : had });   // not loaded isn't "nothing moved"
    render();
  }
  function moves(b) {                                   // newest first; today's include what is still going on
    const d = days.get(b), t0 = d ? d.t0 : dayStart(b), seen = new Set(), out = [];
    for (const e of [...(b ? [] : (slow && slow.sensors && slow.sensors.log) || []), ...((d && d.log) || [])]) {
      const id = `${e.key}|${e.t0}`;
      if (e.state !== 'moving' || e.t1 <= t0 || seen.has(id)) continue;
      seen.add(id); out.push(e);
    }
    if (!b) for (const s of now()) if (s.state === 'moving') out.push({ key: s.key, name: s.name, t0: s.since, t1: (stale() ? seenAt : Date.now()) / 1000, live: !stale(), where: s.where });
    return out.sort((x, y) => y.t0 - x.t0);
  }
  function evRow(e) {
    const w = e.live ? whereNow(e.key, nameOf(e.key)) : whereThen(e);
    return el('li', {}, el('time', { textContent: clock(e.t0) }), el('b', { textContent: nameOf(e.key) === e.key ? e.name : nameOf(e.key) }),
      el('span', { className: 'd', textContent: e.live ? 'now' : dur(e.t1 - e.t0) }), w ? el('div', { className: 'w', textContent: cap(w) }) : null);
  }
  // A house full of movement is hundreds of short stretches. Less than GAP_S apart they are one visit:
  // when, for how long, and which sensors saw most of it. A tap opens the stretches.
  const GAP_S = 300, openV = new Set();
  function visitsOf(evs) {
    const out = [];
    for (const e of evs) {                              // newest first
      const g = out[out.length - 1];
      if (g && g.t0 - e.t1 <= GAP_S) { g.evs.push(e); g.t0 = Math.min(g.t0, e.t0); g.t1 = Math.max(g.t1, e.t1); g.live = g.live || e.live; } else out.push({ t0: e.t0, t1: e.t1, live: e.live, evs: [e] });
    }
    return out;
  }
  const evName = (e) => (nameOf(e.key) === e.key ? e.name : nameOf(e.key));
  function visitRow(g) {
    if (g.evs.length === 1) return evRow(g.evs[0]);
    const by = new Map(), at = new Map();
    for (const e of g.evs) { const s = e.t1 - e.t0, w = e.live ? null : whereThen(e); by.set(evName(e), (by.get(evName(e)) || 0) + s); if (w) at.set(w, (at.get(w) || 0) + s); }
    const top = [...by].sort((a, b) => b[1] - a[1]).map(([n]) => n), near = [...at].sort((a, b) => b[1] - a[1])[0];
    const id = Math.round(g.evs[g.evs.length - 1].t0), d = el('details', { open: openV.has(id) },
      el('summary', {}, el('time', { textContent: clock(g.t0) }), el('b', { textContent: list(top.slice(0, 3)) + (top.length > 3 ? ` +${top.length - 3}` : '') }), el('span', { className: 'd', textContent: g.live ? 'now' : dur(g.t1 - g.t0) }),
        el('div', { className: 'w', textContent: [g.live ? null : `Until ${clock(g.t1)}`, near && `mostly ${near[0]}`].filter(Boolean).join(', ').replace(/^m/, 'M') || `${g.evs.length} movements` })),
      el('ol', { className: 'events' }, ...g.evs.slice(0, 60).map(evRow), g.evs.length > 60 ? el('li', { className: 'empty', textContent: `And ${g.evs.length - 60} more` }) : null));
    d.ontoggle = () => { if (d.open) openV.add(id); else openV.delete(id); };
    return el('li', { className: 'visit' }, d);
  }
  const sigs = {};
  const changed = (k, v) => { const s = JSON.stringify(v); if (sigs[k] === s) return false; sigs[k] = s; return true; };

  // ---------- Now ----------
  function renderNow() {
    const ss = now(), mv = ss.filter((s) => s.state === 'moving'), here = ss.filter((s) => s.state === 'still');
    const all = moves(0), last = all.find((e) => !e.live), old = stale(), loaded = !!(days.get(0) || {}).log;
    let word = 'Connecting…', sub = '', cls = '';
    if (slow) {
      if (old) { word = 'No live data'; sub = `Last heard from ackwave at ${clock(seenAt / 1000)}. Trying again by itself.`; } else if (!ss.length) { word = 'No boards heard'; sub = 'Check that the hub is plugged in'; } else if (mv.length) {
        word = `${list(mv.map((s) => s.name))} ${mv.length > 1 ? 'see' : 'sees'} movement`; cls = 'move';   // the sensor is sure of this much: it sees through walls and floors, so not "in" that room
        const est = [mv.length === 1 && whereNow(mv[0].key, mv[0].name), roomNow()].filter(Boolean).join(', ');
        sub = `Since ${clock(Math.min(...mv.map((s) => s.since)))} · ${est ? `Probably ${est}` : (mv.length === 1 && cap(linesNow(mv[0]))) || 'Where exactly isn\'t known'}`;
      } else if (ss.every((s) => s.state === 'gone')) { word = 'No boards heard'; sub = 'Check their power and the hub\'s USB cable'; } else if (ss.every((s) => ['calibrating', 'gone'].includes(s.state))) { word = 'Getting ready'; sub = 'Keep still for a few seconds'; } else {
        word = here.length ? 'Probably someone, still' : 'All quiet'; cls = here.length ? 'here' : 'quiet';
        const br = here.map((s) => [s, breathOf(s)]).filter(([, b]) => b);
        const lost = ss.filter((s) => s.state === 'gone').map((s) => s.name);
        sub = [here.length ? `Near ${list(here.map((s) => s.name))}` : null, br.length ? cap(br.map(([s, b]) => `${b.text} at ${s.name}`).join('; ')) : null, roomNow(), last ? `Last movement ${ago(last.t1)}, seen by ${last.name}` : null, lost.length ? `${list(lost)} not heard` : null].filter(Boolean).join(' · ');
      }
    }
    if (changed('hero', [word, sub, cls])) { $('#hero').className = `hero ${cls}`; $('#hero-word').textContent = word; $('#hero-sub').textContent = sub; }
    if (!slow) return;
    const heard = ss.filter((s) => s.state !== 'gone').length, rules = ((slow.rules && slow.rules.list) || []).filter((r) => r.on).length, muted = ((slow.settings || {}).mute_until || 0) > Date.now() / 1000;
    const spans = all.map((e) => [Math.max(e.t0, dayStart(0)), e.t1]).sort((a, b) => a[0] - b[0]);   // the house's: boards at the same time count once
    let tot = 0, end = 0;
    for (const [a, b] of spans) { tot += Math.max(0, b - Math.max(a, end)); end = Math.max(end, b); }
    const facts = [['Sensors', old ? '–' : `${heard} of ${ss.length}`], ['Moving today', !loaded ? '…' : tot ? dur(tot) : 'none'], ['Alerts on', `${rules}${muted ? ', muted' : ''}`]];
    if (changed('facts', facts)) $('#facts').replaceChildren(...facts.map(([k, v]) => el('div', {}, el('dt', { textContent: k }), el('dd', { textContent: v }))));
    const rows = ss.map((s) => {
      if (old) return [s.key, s.name, 'No live data', 'off', `At ${clock(seenAt / 1000)}: ${stateWord(s).toLowerCase()}`];
      const st = STATES[s.state] || [s.word, 'off'], act = s.state === 'gone' ? null : actOf(s.key), prev = all.find((e) => e.key === s.key && !e.live);
      const note = s.state === 'moving' ? cap(whereNow(s.key, s.name) || linesNow(s)) || `Since ${clock(s.since)}` : s.state === 'gone' ? 'Check that it has power' : s.state === 'weak' ? 'Move it closer to the router'
        : s.state === 'calibrating' ? 'Leave the room for 10 seconds' : prev ? `Last movement ${ago(prev.t1)}${whereThen(prev) ? `, ${whereThen(prev)}` : ''}` : loaded ? 'No movement today' : 'Loading today…';
      const br = breathOf(s);                           // (a rhythm without anyone confirmed: on the sensor's own sheet)
      return [s.key, s.name, st[0], st[1], [act, br && br.sure && cap(br.text), note].filter(Boolean).join(' · ')];
    });
    $('#now-empty').hidden = ss.length > 0;
    if (changed('rooms', rows)) {
      const box = $('#rooms');
      for (const b of [...box.children]) if (!rows.some((r) => r[0] === b.dataset.k)) b.remove();
      rows.forEach(([k, nm, w, c, note], i) => {        // updated in place: a tap on a row being redrawn would be lost
        let b = [...box.children].find((x) => x.dataset.k === k);
        if (!b) { b = el('button', { type: 'button', dataset: { k }, onclick: () => boardSheet(k) }, el('i'), el('b'), el('span', { className: 'st' }), el('span', { className: 'sub' })); box.append(b); }
        if (box.children[i] !== b) box.insertBefore(b, box.children[i]);
        b.className = `room ${c}`; b.children[1].textContent = nm; b.children[2].textContent = w; b.children[3].textContent = note;
      });
    }
    const hp = health, warn = $('#now-warn');
    const bad = hp && hp.boards >= 2 && hp.board_links === 0 && hp.peer_on !== false && (hp.up_s || 0) >= 300;
    warn.hidden = !bad;
    if (bad) warn.textContent = 'The boards aren\'t linked to each other right now, so nobody can be placed on the map. They retry by themselves. If it stays this way, restart them from each sensor\'s page.';
    const ms = slow.map_state || {};
    $('#map-house').textContent = ms.house ? 'House' : 'Draw the house'; $('#map-house').hidden = false;
    if (window.SimpleMap) $('#map-box').hidden = !window.SimpleMap.render($('#map'), slow);
    fullMap();
    const top = visitsOf(all).slice(0, 4);
    if (changed('latest', [top.map((g) => [g.t0, g.live || Math.round(g.t1), g.evs.length, g.live && whereNow(g.evs[0].key, '')]), slow.clock12, loaded])) {
      $('#latest').replaceChildren(...(top.length ? top.map(visitRow) : [el('li', { className: 'empty', textContent: loaded ? 'No movement yet today.' : 'Loading…' })]));
    }
  }

  const isBig = () => $('#map-box').classList.contains('big');
  function setBig(on) {                                 // (not the browser's own full screen: Home Assistant's frame may refuse it)
    const b = $('#map-big');
    $('#map-box').classList.toggle('big', on);
    b.textContent = on ? 'Close' : 'Expand'; b.setAttribute('aria-pressed', String(on)); document.body.style.overflow = on ? 'hidden' : '';
    window.SimpleMap.redraw();
  }
  $('#map-big').onclick = () => setBig(!isBig());
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && isBig() && !document.querySelector('dialog[open]')) setBig(false); });   // (a sheet over it closes first)

  // ---------- one sensor ----------
  let sheetLive = null;
  function sheet(title, kids, live) {
    $('#sheet-body').replaceChildren(el('div', { className: 'sheet-top' }, el('h2', { id: 'sheet-title', textContent: title }),
      el('button', { type: 'button', className: 'btn ghost', textContent: 'Close', onclick: closeSheet })), ...kids);
    sheetLive = live || null;
    if (live) live();
    if (!$('#sheet').open) $('#sheet').showModal();
    $('#sheet').scrollTop = 0;
  }
  function closeSheet() { $('#sheet').close(); }
  $('#sheet').addEventListener('close', () => { sheetLive = null; });
  $('#sheet').addEventListener('click', (e) => { if (e.target === $('#sheet')) closeSheet(); });   // a tap beside it

  function chips(opts, cur, pick, label) {              // one of several
    const box = el('div', { className: 'seg', aria: { role: 'group', label } });
    const draw = (v) => { for (const b of box.children) b.setAttribute('aria-pressed', String(b.dataset.v === String(v))); };
    for (const [v, t] of opts) box.append(el('button', { type: 'button', className: 'chip', textContent: t, dataset: { v: String(v) }, onclick: async () => { const was = cur; cur = v; draw(v); if ((await pick(v)) === false) { cur = was; draw(was); } } }));
    draw(cur);
    return box;
  }
  function many(opts, picked, pick, label) {            // any of several (picked: an array, changed here)
    return el('div', { className: 'seg', aria: { role: 'group', label } }, ...opts.map(([v, t]) => el('button', { type: 'button', className: 'chip', textContent: t, aria: { pressed: String(picked.includes(v)) }, onclick: (e) => {
      const i = picked.indexOf(v);
      if (i < 0) picked.push(v); else picked.splice(i, 1);
      e.currentTarget.setAttribute('aria-pressed', String(i < 0));
      if (pick) pick(picked);
    } })));
  }
  function toggle(text, on, pick, note) {
    const i = el('input', { type: 'checkbox', checked: !!on, aria: { role: 'switch' } });
    i.onchange = async () => { if ((await pick(i.checked)) === false) i.checked = !i.checked; };
    return el('label', { className: 'sw' }, el('span', { textContent: text }, note ? el('div', { className: 'note', textContent: note }) : null), i);
  }
  const field = (label, ...kids) => el('div', { className: 'field' }, el('span', { textContent: label }), ...kids);

  function boardCfg(key) {                              // what the Pi knows of a board's own settings
    if (key === 'hub') {
      const se = (slow.settings || {}).sens;
      const w = (slow.settings || {}).sound, held = !!(w && w[0] !== 'off' && ((slow.sounds || {}).muted || []).includes('hub'));
      return { held, sound: held ? { mode: w[0], vol: w[1], hz: w[2] } : slow.sound, led: slow.led, buzzer: slow.sound ? slow.sound.buzzer !== false : null, sens: se || 'default' };
    }
    const c = ((slow.sat_settings || {})[key.slice(4)]) || {};
    const ln = (k) => ((c[k] && (c[k].have || c[k].line)) || '').split(',');
    const held = /^SOUND,(beep|alarm),/.test((c.SOUND || {}).held || '');
    const so = held ? c.SOUND.held.split(',') : ln('SOUND'), le = ln('LEDSET'), se = ln('SENS');
    return { held, sound: so.length === 4 ? { mode: so[1], vol: +so[2], hz: +so[3] } : null, led: le.length === 5 ? { mode: le[1], bright: +le[2], pattern: le[3], color: `#${le[4]}` } : null,
      buzzer: c.HW ? c.HW.buzzer : null, sens: se.length === 2 && se[1] !== 'default' ? +se[1] : 'default' };
  }
  function boardSheet(key) {
    const s = now().find((x) => x.key === key), to = key === 'hub' ? {} : { board: key.slice(4) };
    if (!s) return;
    const mac = key === 'hub' ? slow.hub_board && slow.hub_board.mac : key.slice(4);
    const kv = el('dl', { className: 'kv' });
    const live = () => {
      const b = (slow.bstates || []).find((x) => x.key === key) || {}, n = now().find((x) => x.key === key) || s;
      const br = breathOf(n), prev = moves(0).find((e) => e.key === key && !e.live);
      const where = n.state === 'moving' ? whereNow(key, n.name) || linesNow(n) : prev && whereThen(prev) ? `last moved ${whereThen(prev)}` : null;
      const rows = [['State', [stateWord(n), actOf(key)].filter(Boolean).join(' · ')], ['Where', where ? cap(where) : 'Not known'],
        ['Breathing', br ? `${cap(br.text)}, ${lineOf(n)}` : n.state === 'moving' ? 'Not read while someone moves' : b.breathing === 'none' || b.breathing === 'possible' ? 'None found' : 'No reading yet'], ['Movement level', b.level === undefined ? '–' : `${Number(b.level).toFixed(2)} of 1.00 needed`],
        ['Router signal', b.router_rssi ? `${b.router_rssi} dBm` : '–'], ['Answers', b.acks === undefined ? '–' : `${Math.round(b.acks)} a second`], ['Connection', b.via === 'usb' ? 'USB' : 'Over the air']];
      kv.replaceChildren(...rows.flatMap(([k, v]) => [el('dt', { textContent: k }), el('dd', { textContent: v })]));
    };
    const nm = el('input', { type: 'text', value: s.name, maxLength: 24, aria: { label: 'Name' } });
    const saveName = async () => { if (mac && await cmd({ cmd: 'board_name', mac, name: nm.value.trim() })) $('#sheet-body h2').textContent = nm.value.trim() || s.name; };
    nm.onkeydown = (e) => { if (e.key === 'Enter') saveName(); };
    const [tune, tuneLive] = window.SimpleTune.panel([key]);
    sheet(s.name, [kv,
      field('Name', el('div', { className: 'row' }, nm, el('button', { type: 'button', className: 'btn ghost', textContent: 'Save', onclick: saveName }))),
      ...tune,
      el('div', { className: 'btns', style: 'margin-top:20px' },
        el('button', { type: 'button', className: 'btn ghost', textContent: 'Recalibrate', onclick: async () => { if (await ask(`Recalibrate ${s.name}?`, 'Step away from it for 5 seconds while it measures the quiet level again.', 'Recalibrate')) cmd({ cmd: 'cal', ...to }); } }),
        el('button', { type: 'button', className: 'btn ghost', textContent: 'Restart', onclick: async () => { if (await ask(`Restart ${s.name}?`, 'It stops sensing for about 15 seconds. Its settings stay.', 'Restart')) cmd({ cmd: 'restart', ...to }); } }))], () => { live(); tuneLive(); });
  }

  // ---------- History ----------
  let brief = null, briefAt = 0;
  async function loadBrief() { if (Date.now() - briefAt < 60000) return; briefAt = Date.now(); const b = await get('api/insights'); if (b && !b.error) { brief = b; render(); } }
  function renderBrief() {
    const box = $('#brief'), b = brief;
    box.hidden = back !== 0 || !b || !b.night || !b.today;
    if (box.hidden || !changed('brief', [b.night, b.today, b.deviations, slow && slow.clock12])) return;
    const n = b.night, t = b.today, dd = (k, v, more) => el('div', {}, el('dt', { textContent: k }), el('dd', { textContent: v }, more ? el('small', { textContent: more }) : null));
    const night = n.state === 'nodata' ? dd('Last night', 'No data') : n.state === 'unsettled' ? dd('Last night', 'Never settled') : dd('Quiet last night', n.start ? `${clock(n.quiet)} – ${clock(n.start)}` : `From ${clock(n.quiet)}`, n.start ? dur(n.start - n.quiet) : '');
    box.replaceChildren(el('dl', {}, night, n.ups ? dd('Up or moving', n.ups.length ? `${n.ups.length} time${n.ups.length > 1 ? 's' : ''}` : 'Not once', n.ups.slice(0, 3).map((u) => clock(u.t0)).join(', ')) : null,
      dd('Movement today', dur(t.secs || 0).replace(/^1 s$/, t.secs ? '1 s' : 'none'), t.usual ? `usually ${dur(t.usual.med)} by now` : ''), t.place ? dd('Most of it', t.place.name, dur(t.place.secs)) : null),
    ...(b.deviations || []).slice(0, 2).map((x) => el('p', { textContent: x })));
  }
  function renderHistory() {
    loadDay(back);
    if (!back) loadBrief();
    const t0 = dayStart(back), t1 = back ? dayStart(back - 1) : t0 + 86400, all = moves(back), d = days.get(back), nowS = Date.now() / 1000;
    $('#day-name').textContent = back === 0 ? 'Today' : back === 1 ? 'Yesterday' : fmt(t0 + 43200, { weekday: 'long', month: 'short', day: 'numeric' });
    $('#day-next').disabled = back === 0; $('#day-prev').disabled = back >= 13;
    renderBrief();
    const names = new Map(now().map((s) => [s.key, s.name]));
    for (const e of all) if (!names.has(e.key)) names.set(e.key, e.name);
    if (changed('strips', [back, only, [...names], all.map((e) => [e.key, e.t0, Math.round(e.t1 / 20)]), Math.floor(nowS / 60)])) {
      $('#strips').replaceChildren(...[...names].map(([k, nm]) => {
        const mine = all.filter((e) => e.key === k), tot = mine.reduce((a, e) => a + Math.min(e.t1, t1) - Math.max(e.t0, t0), 0), x = (t) => (100 * (Math.min(Math.max(t, t0), t1) - t0) / (t1 - t0)).toFixed(2);
        return el('button', { type: 'button', className: `strip${only === k ? ' on' : ''}`, aria: { pressed: String(only === k) }, onclick: () => { only = only === k ? null : k; shown = 40; render(); } },
          el('span', { className: 'lbl' }, el('span', { textContent: nm }), el('span', { textContent: mine.length ? `${mine.length} × · ${dur(tot)}` : 'none' })),
          el('span', { className: 'bar' }, ...mine.map((e) => el('i', { style: `left:${x(e.t0)}%;width:${(x(e.t1) - x(e.t0)).toFixed(2)}%` })), back ? null : el('b', { style: `left:${x(nowS)}%` })));
      }), el('div', { className: 'axis' }, ...[0, 6, 12, 18, 24].map((h) => el('span', { textContent: slow && slow.clock12 === false ? `${String(h).padStart(2, '0')}:00` : ['12 AM', '6 AM', '12 PM', '6 PM', '12 AM'][h / 6] }))));
    }
    const got = all.filter((e) => !only || e.key === only);
    $('#ev-title').textContent = only ? `Movement: ${names.get(only) || ''}` : 'Movement'; $('#ev-all').hidden = !only;
    const miss = !(d && d.log);
    $('#day-empty').hidden = got.length > 0 && !miss; $('#day-empty').textContent = !miss ? 'No movement recorded.' : d && d.failed ? 'This day could not be loaded. Trying again.' : 'Loading…';
    const vis = visitsOf(got);
    $('#ev-more').hidden = vis.length <= shown;
    if (changed('events', [back, only, shown, got.length, got[0] && [got[0].t0, got[0].live, whereNow(got[0].key, '')], slow && slow.clock12])) $('#events').replaceChildren(...vis.slice(0, shown).map(visitRow));
  }
  $('#day-prev').onclick = () => { back = Math.min(13, back + 1); shown = 40; render(); };
  $('#day-next').onclick = () => { back = Math.max(0, back - 1); shown = 40; render(); };
  $('#ev-all').onclick = () => { only = null; render(); };
  $('#ev-more').onclick = () => { shown += 60; render(); };

  // ---------- Setup ----------
  let scanned = false, allNets = false;
  // What the walk check has found (devfit.py): progress per zone, what is placed, what it still needs
  function renderWalk() {
    const w = slow.walk_dev, m = window.SimpleMap && window.SimpleMap.unit === 'm';
    if (!changed('walk', [w, m])) return;
    const len = (x) => (m ? `${x.toFixed(1)} m` : `${Math.max(1, Math.round(x / 0.3048))} ft`);
    const row = (a, b) => el('li', { className: 'item' }, el('div', {}, el('b', { textContent: a }), el('div', { className: 'note', textContent: b })));
    const zones = w ? w.zones.map((z) => row(z.name, !z.taps ? 'Not walked yet' : z.taps < w.need ? `${z.taps} taps, ${w.need - z.taps} more to start` : z.taps < 40 ? `${z.taps} taps, 40 or more is better` : `${z.taps} taps`)) : [];
    $('#walk-box').replaceChildren(
      ...(w && w.placed.length ? [el('h3', { textContent: 'Found by your walk' }), el('ul', { className: 'list plain' }, ...w.placed.map((p) => row(p.name, `${p.zone ? `In ${p.zone}, ` : ''}give or take ${len(p.err_m)}`)))] : []),
      ...(w && w.waiting.length ? [el('h3', { style: 'margin-top:14px', textContent: 'Not found yet' }), el('ul', { className: 'list plain' }, ...w.waiting.map((p) => row(p.name, cap(p.why))))] : []),
      ...(w && w.check.length ? [el('p', { className: 'note', textContent: `Checked against what you set to exact: ${w.check.map((c) => `${c.name} ${len(c.err_m)} off`).join(', ')}.` })] : []),
      ...(zones.length ? [el('h3', { style: 'margin-top:14px', textContent: 'Walked so far' }), el('ul', { className: 'list plain' }, ...zones)] : []),
      ...(w ? [] : [el('p', { className: 'note', textContent: 'Let ackwave find where they are. On the map: 1. draw a zone around each area, 2. drop each router and device in its zone, 3. come back, start the walk check and tap where you stand, all over the zone.' })]),
      el('div', { className: 'btns', style: 'margin-top:12px' },
        el('a', { href: 'index.html#/map/walk', className: 'btn', textContent: 'Start walk check' }),
        el('a', { href: 'index.html#/map', className: 'btn ghost', textContent: 'Open the map' })));
  }
  function renderSetup() {
    if (!slow) return;
    renderTof();
    window.SimpleMap.load();                            // units and the house come from the layout, also when this screen opens first
    const boards = [];
    if (slow.hub_board && slow.hub_board.mac) boards.push(['hub', slow.hub_board.nick || slow.hub_board.name || 'Hub', true]);
    for (const b of slow.boards || []) boards.push([`sat:${b.mac}`, b.nick || b.name, false]);
    const rows = boards.map(([k, nm, hub]) => { const s = now().find((x) => x.key === k); return [k, nm, `${hub ? 'Hub, on USB' : 'Over the air'} · ${s ? stateWord(s) : 'Not heard yet'}`, !!s]; });
    if (changed('boards', rows)) {
      $('#board-list').replaceChildren(...(rows.length ? rows.map(([k, nm, note, ok]) => el('li', { className: 'item' }, el('button', { type: 'button', className: 'open', disabled: !ok, onclick: () => boardSheet(k) }, el('b', { textContent: nm }), el('span', { textContent: note })),
        ok ? el('button', { type: 'button', className: 'btn ghost', textContent: 'Change', onclick: () => boardSheet(k) }) : null)) : [el('li', { className: 'empty', textContent: 'No boards found. Plug the hub into this machine\'s USB.' })]));
    }
    if (window.SimpleHouse) window.SimpleHouse.card($('#house-box'));
    renderWalk();
    if (window.SimpleFind) window.SimpleFind.sum($('#find-sum'));
    const net = slow.network || {}, best = new Map();
    for (const n of net.nets || []) if (n.name && (!best.has(n.name) || best.get(n.name) < n.rssi)) best.set(n.name, n.rssi);
    const nets = [...best].sort((a, b) => (b[0] === net.name) - (a[0] === net.name) || b[1] - a[1]), busy = net.state === 'scanning';
    if (changed('net', [net.name, nets, busy, allNets])) {
      $('#wifi-now').textContent = net.name ? `Listening to ${net.name}` : 'No network chosen';
      $('#wifi-scan').disabled = busy; $('#wifi-scan').textContent = busy ? 'Looking…' : nets.length ? 'Look again' : 'Find networks';
      $('#wifi-list').replaceChildren(...(allNets ? nets : nets.slice(0, 5)).map(([n, rssi]) => el('li', { className: 'item' }, el('div', { className: 'grow' }, el('b', { textContent: n }), el('div', { className: 'note', textContent: `${rssi >= -60 ? 'Strong' : rssi >= -75 ? 'Good' : 'Weak'} signal` })),
        n === net.name ? el('span', { className: 'note', textContent: 'In use' }) : el('button', { type: 'button', className: 'btn ghost', textContent: 'Use', onclick: async () => {
          if (await ask(`Listen to ${n}?`, 'Only choose your own Wi-Fi. The boards restart and need about 15 seconds.', 'Use it')) cmd({ cmd: 'use', name: n });
        } }))), ...(nets.length > 5 ? [el('li', { className: 'item' }, el('button', { type: 'button', className: 'btn text', textContent: allNets ? 'Show fewer' : `Show all ${nets.length}`, onclick: () => { allNets = !allNets; render(); } }))] : []));
    }
    const T = window.AckTheme;
    if (T && changed('display', [slow.clock, T.pick, T.first(), window.SimpleMap.unit])) {
      $('#display-box').replaceChildren(
        el('div', { className: 'field', style: 'margin-top:0' }, el('span', { textContent: 'Theme' }), chips([['auto', T.inHA ? 'Same as Home Assistant' : 'Same as this device'], ['light', 'Light'], ['dark', 'Dark']], T.pick, (v) => T.set(v), 'Theme')),
        field('Distances', chips([['ft', 'Feet'], ['m', 'Metres']], window.SimpleMap.unit, (v) => window.SimpleMap.save({ unit: v }, ['unit']), 'Distances')),
        field('Clock', chips([['auto', 'Automatic'], ['12', '12-hour'], ['24', '24-hour']], slow.clock || 'auto', (v) => cmd({ cmd: 'clock', mode: v }), 'Clock')),
        field('Opens first on this device', chips([['simple', 'This app'], ['full', 'The console']], T.first(), (v) => { T.setFirst(v); toast(v === 'full' ? 'The console opens first on this device' : 'This app opens first on this device'); }, 'Opens first')));
    }
  }
  for (const b of document.querySelectorAll('.tune-all')) b.onclick = () => window.SimpleTune.open();
  $('#map-dev-off').onclick = () => { window.SimpleMap.devices = false; };
  $('#map-house').onclick = () => window.SimpleHouse.open();
  $('#map-photo').onclick = () => window.SimplePhoto.open();
  $('#wifi-scan').onclick = () => cmd({ cmd: 'scan' });

  // ---------- which map ----------
  // Full map: the console's Map page itself (index.html?embed=map), buttons and all. Radar: the heat map.
  // It is a second open page to the Pi, so it is only there while it is looked at.
  let mapKind = 'radar';                                 // (the simple one first; the detailed one is a tap away, and remembered)
  try { mapKind = localStorage.getItem('ackwave.map') === 'full' ? 'full' : 'radar'; } catch (e) { /* private mode */ }
  function fullMap() {
    const box = $('#map-full'), on = mapKind === 'full', want = on && curView() === 'now' && !document.hidden && !$('#map-box').hidden;
    $('#map-box').classList.toggle('full', on);
    box.hidden = !on;
    if (want && !box.firstChild) box.append(el('iframe', { src: 'index.html?embed=map#/map', title: 'Map' }));
    else if (!want && box.firstChild) box.replaceChildren();
  }
  function setMapKind(v) {
    mapKind = v;
    try { localStorage.setItem('ackwave.map', v); } catch (e) { /* private mode */ }
    fullMap();
    if (window.SimpleMap) window.SimpleMap.redraw();
  }
  function drawKind() { $('#map-kind').replaceChildren(chips([['radar', 'Simple'], ['full', 'Detailed']], mapKind, setMapKind, 'Which map')); }
  function toMap() {                                    // the map, in view (from the Find my devices list)
    if (mapKind !== 'radar') { setMapKind('radar'); drawKind(); }
    if (curView() !== 'now') location.hash = '#now';
    requestAnimationFrame(() => { $('#map-box').scrollIntoView({ block: 'start', behavior: 'smooth' }); window.SimpleMap.redraw(); });
  }
  function renderTof() {
    const t = slow.tof, left = t ? Math.ceil(t.until - Date.now() / 1000) : 0, on = left > 0;
    if (!changed('tof', [on, Math.ceil(left / 60), t && t.lines])) return;
    $('#tof-box').replaceChildren(
      el('p', { className: 'note', textContent: 'An experiment: times radio between your boards and devices to place them on the map. It checks itself on your boards first, and never moves what you placed.' }),
      el('div', { className: 'btns', style: 'margin-top:12px' }, el('button', { type: 'button', className: on ? 'btn ghost' : 'btn', textContent: on ? `Stop (${Math.ceil(left / 60)} min left)` : 'Measure for 30 minutes', onclick: () => cmd({ cmd: 'tof', minutes: on ? 0 : 30 }) })),
      ...(t && t.lines && t.lines.length ? [el('pre', { className: 'tof-out', textContent: t.lines.join('\n') })] : []));
  }

  // ---------- screens ----------
  const VIEWS = ['now', 'history', 'alerts', 'teach', 'setup'];
  function curView() { const v = (location.hash || '#now').slice(1); return v === 'today' ? 'history' : v === 'tune' ? 'setup' : VIEWS.includes(v) ? v : 'now'; }
  function view() {
    const v = curView();
    for (const s of VIEWS) $(`#v-${s}`).hidden = s !== v;
    for (const a of document.querySelectorAll('.tabs a')) if (a.dataset.v === v) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    if (v !== 'now' && isBig()) setBig(false);          // (the phone's Back button, from the expanded map)
    window.scrollTo(0, 0);
    fullMap();
    if (v === 'setup' && !scanned && slow && slow.network && !(slow.network.nets || []).length && slow.network.state === 'idle') { scanned = true; cmd({ cmd: 'scan' }, 'silent'); }
    render();
  }
  function render() {
    const v = curView();
    if (v === 'now') renderNow();
    else if (v === 'history') renderHistory();
    else if (v === 'alerts') { if (window.SimpleAlerts) window.SimpleAlerts.render(); } else if (v === 'teach') { if (window.SimpleTeach) window.SimpleTeach.render(); } else renderSetup();
    if (location.hash === '#tune' && now().length) { history.replaceState(null, '', '#setup'); window.SimpleTune.open(); }   // the console's link to it
    if (sheetLive && $('#sheet').open) sheetLive();
  }
  window.Ack = { $, el, cmd, ask, toast, get, sheet, closeSheet, chips, many, toggle, field, changed, clock, dur, ago, list, cap, now, nameOf, ends, endName, render, boardCfg, toMap,
    get slow() { return slow; }, get header() { return header; }, get at() { return seenAt; }, get stale() { return stale(); } };
  window.AckSimple = { whereNow, whereThen };           // for tests
  window.addEventListener('hashchange', view);
  window.addEventListener('DOMContentLoaded', () => {
    drawKind();
    $('#heat-mode').append(chips([['live', 'Live'], ['today', 'Today'], ['168', '7 days']], window.SimpleMap.mode, (v) => window.SimpleMap.setMode(v), 'Heat map'));
    connect(); loadDay(0); view();
    const h = async () => { const g = await get('api/visits?hours=1'); if (g) health = g.health || null; };
    h(); setInterval(h, 60000);
    setInterval(() => {
      conn();
      if (document.hidden) return;
      loadDay(0);
      if (Date.now() - heardAt > 12000) connect();      // a browser gives up for good when the add-on restarts (the proxy answers 502)
    }, 3000);
    document.addEventListener('visibilitychange', () => { fullMap(); if (document.hidden) return; if (Date.now() - seenAt > 5000) connect(); if (slow) { conn(); render(); } });   // a phone waking up: at once, not at the browser's next try
  });
})();
