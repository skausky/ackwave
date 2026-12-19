// The Links page's top: every link of every board in one grid, and every device any board hears,
// with why it isn't used when it isn't. All from the Pi's own list (web.py _link_table); the
// charts and tables under it are about the hub alone.
'use strict';
const LinkGrid = (() => {
  const STATE = { moving: ['Moving', 'mv'], brief: ['Blip', 'bl'], quiet: ['Quiet', 'qu'], learning: ['Learning', 'dim'], weak: ['Too slow', 'dim'], silent: ['No answer', 'dim'] };
  const KIND = { router: 'Router', board: 'Board', device: 'Device' };
  const ago = (s) => (s < 90 ? 'now' : s < 5400 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`);
  let sig = '', only = 'all';
  const tip = (b, e, l) => `${b.name} to ${e.name}: ${STATE[l.state][0].toLowerCase()}, ${Math.round(100 * l.level)} % of what counts as movement${e.heard[b.key] && e.heard[b.key][0] ? `, ${e.heard[b.key][0]} dBm` : ''}`;

  function cell(b, e) {
    const l = e.links[b.key], h = e.heard[b.key], td = el('td', {});
    if (b.key === e.key) { td.className = 'lg-self'; return td; }
    if (!l) { td.className = 'lg-none'; td.textContent = h ? h[0] ? `${h[0]} dBm` : 'Heard' : '–'; td.title = h ? `${b.name} hears ${e.name}, not linked` : `${b.name} doesn't hear ${e.name}`; return td; }
    const [word, cls] = STATE[l.state], bar = el('i', { className: 'lg-bar' }, el('i', {}));
    bar.firstChild.style.width = `${Math.min(100, Math.round(100 * l.level))}%`;
    td.className = `lg-${cls}`; td.title = tip(b, e, l); td.append(el('span', { textContent: word }), bar);
    return td;
  }
  function render(s) {
    const t = s && s.link_table, box = $('#lg');
    if (!t || !box) return;
    const linked = t.ends.filter((e) => Object.keys(e.links).length), devs = t.ends.filter((e) => e.kind === 'device'), used = devs.filter((e) => Object.keys(e.links).length);
    const live = linked.reduce((n, e) => n + Object.values(e.links).filter((l) => !['silent', 'weak'].includes(l.state)).length, 0);
    $('#lg-sum').textContent = `${live} links working · ${used.length} of ${devs.length} devices heard are used`;
    const old = t.boards.filter((b) => b.old);
    $('#lg-note').textContent = [t.mode === 'off' ? 'Device links are off.' : '', old.length ? `${old.map((b) => b.name).join(', ')}: older firmware, 4 links at most. Newer firmware gives more.` : '',
      `Only devices on ${t.net || 'your network'}, 2.4 GHz${t.channel ? ` channel ${t.channel}` : ''}, can be heard. One on 5 GHz, or on an extender using another channel, can't be.`].filter(Boolean).join(' ');
    const k = JSON.stringify([t, only]);
    if (k === sig || box.contains(document.activeElement) && box.matches(':active')) return;
    sig = k;
    const rows = linked.filter((e) => only === 'all' || Object.values(e.links).some((l) => ['moving', 'brief'].includes(l.state)));
    box.replaceChildren(el('table', { className: 'lg' }, el('thead', {}, el('tr', {}, el('th', { textContent: 'Link to' }), ...t.boards.map((b) => el('th', {}, el('span', { textContent: b.name }), el('small', { textContent: `${b.used} of ${b.slots} slots` }))))),
      el('tbody', {}, ...(rows.length ? rows.map((e) => el('tr', {}, el('th', {}, el('span', { textContent: e.name }), el('small', { textContent: KIND[e.kind] + (e.tail ? ` ${e.tail}` : '') })), ...t.boards.map((b) => cell(b, e))))
        : [el('tr', {}, el('td', { colSpan: t.boards.length + 1, className: 'muted', textContent: only === 'all' ? 'No links yet. They appear within a few minutes.' : 'No link sees movement right now.' }))]))));
    const idle = devs.filter((e) => !Object.keys(e.links).length);
    $('#lg-idle-n').textContent = `Heard, not used (${idle.length})`;
    $('#lg-idle').replaceChildren(...idle.map((e) => {
      const best = Object.entries(e.heard).sort((a, b) => (b[1][0] || -100) - (a[1][0] || -100))[0], by = best && t.boards.find((b) => b.key === best[0]);
      return el('li', {}, el('b', { textContent: `${e.name}${e.tail ? ` ${e.tail}` : ''}` }), el('span', { textContent: e.why }), el('small', { textContent: best ? `Best: ${by ? by.name : 'a board'}, ${best[1][0] ? `${best[1][0]} dBm, ` : ''}heard ${ago(best[1][1])}` : '' }));
    }));
  }
  for (const b of document.querySelectorAll('#lg-only button')) b.onclick = () => { only = b.dataset.v; for (const o of document.querySelectorAll('#lg-only button')) o.classList.toggle('on', o === b); sig = ''; render(slow); };
  return { render };
})();
window.LinkGrid = LinkGrid;
