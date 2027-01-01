// Find my devices: one button, and every router and device in a list and on the map, each with how far
// off it may be. Where that isn't known it says so, and what would help. The Pi works the spots out
// (web.py _locate_step); what you placed by hand is never touched.
(() => {
  'use strict';
  const { el, cmd, sheet, closeSheet, changed, list } = window.Ack, slow = () => window.Ack.slow || {};
  const CLOSE_M = 3, ROUGH_M = 6;                       // within this: a spot; within that: about there; past it: not known
  const layout = () => window.SimpleMap.layout || {};
  const zones = () => (layout().zones || []).filter((z) => 'w' in z);
  const zoneAt = (p) => zones().find((z) => p.x >= z.x && p.x <= z.x + z.w && p.y >= z.y && p.y <= z.y + z.h);
  const isBoard = (k) => k === 'hub' || k.startsWith('sat:');
  const plain = (n) => (!n || n === 'unknown' ? '' : n.replace(/,? (Inc|LLC|Ltd|Co|Corp|Technologies Inc)\.?$/i, ''));
  function nearest(p) {
    let best = null;
    for (const [k, q] of window.SimpleMap.spots()) {
      const d = isBoard(k) ? Math.hypot(q.x - p.x, q.y - p.y) : Infinity;
      if (!best || d < best.d) best = { d, name: window.Ack.nameOf(k) };
    }
    return best && best.d < ROUGH_M ? best.name : '';
  }
  // all the boards within a third of a turn, seen from there: the signal tells which way it is, hardly how far
  const ONE_SIDE = 2 * Math.PI / 3;
  function oneSided(g) {
    const to = [...window.SimpleMap.spots()].filter(([k]) => isBoard(k)).map(([, q]) => Math.atan2(q.y - g.y, q.x - g.x)).sort((a, b) => a - b);
    if (to.length < 2) return false;
    const gap = Math.max(to[0] + 2 * Math.PI - to[to.length - 1], ...to.slice(1).map((v, i) => v - to[i]));   // the widest way round without a board
    return 2 * Math.PI - gap < ONE_SIDE;
  }
  // Why it isn't sure, from what the boards really hear. A board closer by is only suggested in a house that has one.
  function help(g, z) {
    if (g.past) return g.elsewhere ? 'Not heard now: the boards listen to another Wi-Fi. This is its last spot.' : 'Not heard now. This is its last spot.';
    const n = g.heard_by || 0, ours = z && [...window.SimpleMap.spots()].some(([k, q]) => isBoard(k) && zoneAt(q) === z);
    const why = n === 0 ? '' : n < 3 ? `Only ${n === 1 ? 'one board hears' : 'two boards hear'} it.` : oneSided(g) ? 'Every board is on the same side of it, so how far away it is can only be guessed.' : 'Its signal fits more than one spot.';
    return why && ours ? `${why} A board closer to it would help.` : why;
  }
  // sure: a spot; about: roughly there; no: only which house, if that
  function rows() {
    const out = [], byHand = (layout().nodes || []).filter((n) => n.placed && !isBoard(n.key) && n.key !== 'light' && !n.key.startsWith('old:'));
    for (const n of byHand) out.push({ key: n.key, name: plain(n.name) || 'Device', grade: 'hand', err: 0, where: 'Where you placed it', x: n.x, y: n.y });
    for (const [k, g] of Object.entries(slow().located || {})) {
      if (isBoard(k) || g.name === 'private address' || !Number.isFinite(g.x)) continue;
      const z = zoneAt(g), grade = g.vague && !g.walk ? 'no' : g.err_m <= CLOSE_M ? 'sure' : g.err_m <= ROUGH_M ? 'about' : 'no';
      const by = grade === 'no' ? '' : nearest(g), at = [by && `near ${by}`, z && `in ${z.name.trim()}`].filter(Boolean).join(', ');
      out.push({ key: k, name: plain(g.name) || (k.startsWith('r:') ? 'Router' : 'Device'), router: k.startsWith('r:'), grade, err: g.err_m, x: g.x, y: g.y,
        margin: grade === 'sure' || grade === 'about' || (grade === 'no' && !g.vague && z && g.err_m < Math.hypot(z.w, z.h) / 2),   // (wider than its house: says nothing)
        where: grade === 'no' ? (z ? `Somewhere in ${z.name.trim()}` : 'Not known where') : window.Ack.cap(at) || 'On the map',
        help: grade === 'sure' && !g.past ? '' : help(g, z) });
    }
    const order = { hand: 0, sure: 1, about: 2, no: 3 }, seen = {};
    out.sort((a, b) => order[a.grade] - order[b.grade] || a.err - b.err || (a.name < b.name ? -1 : 1));
    for (const r of out) { seen[r.name] = (seen[r.name] || 0) + 1; if (seen[r.name] > 1) r.name += ` ${seen[r.name]}`; }   // two of a make
    return out;
  }
  const count = (rs) => {
    const n = (g) => rs.filter((r) => g.includes(r.grade)).length, a = n(['hand', 'sure']), b = n(['about']), c = n(['no']);
    return rs.length ? window.Ack.cap(list([a && `${a} found`, b && `${b} roughly`, c && `${c} not sure yet`].filter(Boolean))) : 'None heard yet';
  };
  const TAG = { hand: ['By hand', 'here'], sure: ['Found', 'quiet'], about: ['Roughly', 'warn'], no: ['Not sure', 'off'] };
  const row = (r) => el('li', { className: `find ${TAG[r.grade][1]}` }, el('i', {}), el('b', { textContent: r.name }), el('span', { className: 'st', textContent: TAG[r.grade][0] }),
    el('span', { className: 'sub', textContent: r.where + (r.margin ? `, give or take ${window.SimpleMap.len(r.err)}` : '') }),
    r.help ? el('span', { className: 'sub', textContent: r.help }) : null);

  let pressed = 0;
  function open() {
    window.SimpleMap.load();
    const head = el('p', { className: 'note', aria: { live: 'polite' }, textContent: 'Asking your boards…' }), ul = el('ul', { className: 'finds' });
    const show = el('button', { type: 'button', className: 'btn', textContent: 'Show on the map', onclick: () => { closeSheet(); window.SimpleMap.devices = true; window.Ack.toMap(); } });
    const again = el('button', { type: 'button', className: 'btn ghost', textContent: 'Look again', onclick: go });
    const t0 = slow().located_at || 0;
    pressed = Date.now();
    let was = t0, last = '';
    function go() { was = slow().located_at || 0; pressed = Date.now(); last = ''; head.textContent = 'Asking your boards…'; cmd({ cmd: 'find' }, 'silent'); }
    sheet('Find my devices', [head, ul, el('div', { className: 'btns', style: 'margin-top:16px' }, show, again)], () => {
      if (window.Ack.stale) { head.textContent = 'No connection to ackwave right now.'; return; }
      if ((slow().located_at || 0) === was && Date.now() - pressed < 8000) return;
      const rs = rows(), sig = JSON.stringify(rs);
      if (sig === last) return;
      last = sig;
      head.textContent = rs.length ? `${count(rs)}. The list keeps itself up to date.` : 'No router or device is heard yet. Give the boards a minute, or check the Wi-Fi in Setup.';
      ul.replaceChildren(...rs.map(row)); show.disabled = !rs.length;
    });
    go();
  }
  for (const b of document.querySelectorAll('.find-go')) b.onclick = open;
  window.SimpleFind = { open, rows, sum(box) { const rs = rows(), t = rs.length ? `${count(rs)}.` : 'ackwave works out where they are from how loudly your boards hear them.'; if (changed('find', t)) box.textContent = t; } };
})();
