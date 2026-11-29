/* Episodes: where movement was and when, in one list for the whole house.
   Every board logs its own periods (tools/sensors.py). One person walking about
   lights several boards at once, so the periods that overlap (or follow within
   GAP_S) are one episode. Each says where, as surely as the links allow and no
   surer:
     by <board>        most of that board's lines reacted together: right by it
     near <end>        every board's line to that router or device reacted: by it
     along <a> ↔ <b>   one board, one line: somewhere between its two ends
     A → B → C         several boards, one after another: someone moving between them
     seen by A and B   several boards at once, no common end: where their lines cross
     seen by <board>   one board, several lines: around it
   No floor plan or positions needed. Uses app.js's helpers (el, clock, fmtSpan). */
(function () {
  'use strict';
  const GAP_S = 30;          // periods closer than this are one episode
  const PATH_S = 5;          // boards that picked it up this far apart: a path, not one spot

  // periods: closed ones ({key, name, state, t0, t1, conf, grade, by, where}) and the open ones
  function build(periods, nowS) {
    const mv = periods.filter((e) => e.state === 'moving').sort((a, b) => a.t0 - b.t0);
    const eps = [];
    let cur = null;
    for (const e of mv) {
      const t1 = e.open ? nowS : e.t1;
      if (!cur || e.t0 > cur.t1 + GAP_S) {
        cur = { t0: e.t0, t1, open: !!e.open, boards: new Map(), conf: 0, grade: 'possible' };
        eps.push(cur);
      }
      cur.t1 = Math.max(cur.t1, t1);
      cur.open = cur.open || !!e.open;
      if ((e.conf || 0) > cur.conf) { cur.conf = e.conf || 0; cur.grade = e.grade || cur.grade; }
      const b = cur.boards.get(e.key) || { key: e.key, name: e.name, secs: 0, near: 0, ends: {}, links: {}, first: e.t0 };
      const secs = Math.max(0.5, t1 - e.t0);
      b.secs += secs;
      const w = e.where;
      if (w) {
        b.near += (w.near || 0) * secs;
        for (const [n, f] of w.ends || []) b.ends[n] = (b.ends[n] || 0) + f * secs;
        for (const [n, f] of w.links || []) b.links[n] = (b.links[n] || 0) + f * secs;
      } else {
        for (const n of e.by || []) b.links[n] = (b.links[n] || 0) + 0.5 * secs;
      }
      cur.boards.set(e.key, b);
    }
    for (const ep of eps) Object.assign(ep, where(ep));
    return eps.reverse();                                   // newest first
  }

  const top = (o) => Object.entries(o).sort((a, b) => b[1] - a[1])[0];
  function where(ep) {
    const bs = [...ep.boards.values()].sort((a, b) => b.secs - a.secs);
    const names = bs.map((b) => b.name);
    const near = bs.map((b) => [b, b.near / b.secs]).filter(([, f]) => f >= 0.5).sort((a, b) => b[1] - a[1]);
    if (near.length) return { kind: 'near', text: `by ${near[0][0].name}`, names };
    const ends = {};
    let all = 0;
    for (const b of bs) { all += b.secs; for (const [n, v] of Object.entries(b.ends)) ends[n] = (ends[n] || 0) + v; }
    const te = top(ends);
    if (te && te[1] / all >= 0.3) return { kind: 'end', text: `near ${te[0]}`, names };
    if (bs.length >= 2) {
      // the order the boards picked it up: someone walking from one to the next (a path), or all at once
      const byFirst = [...bs].sort((a, b) => a.first - b.first);
      const spread = byFirst[byFirst.length - 1].first - byFirst[0].first;
      if (spread >= PATH_S) {
        const path = byFirst.slice(0, 4).map((b) => b.name);
        return { kind: 'path', text: `${path.join(' → ')}${byFirst.length > 4 ? ' …' : ''}`, names: byFirst.map((b) => b.name) };
      }
      const ns = names.slice(0, 3), more = names.length > 3 ? ` +${names.length - 3}` : '';
      return { kind: 'multi', text: `seen by ${ns.length > 2 ? `${ns.slice(0, -1).join(', ')} and ${ns[ns.length - 1]}` : ns.join(' and ')}${more} at once`, names };
    }
    const b = bs[0];
    const links = Object.entries(b.links).filter(([, v]) => v / b.secs >= 0.25);
    if (links.length === 1) return { kind: 'line', text: `along ${b.name} ↔ ${links[0][0]}`, names };
    return { kind: 'board', text: `seen by ${b.name}`, names };
  }

  // one row per episode
  function row(ep, opt) {
    const nowS = Date.now() / 1000;
    const dur = Math.max(1, ep.t1 - ep.t0);
    const when = ep.open ? `${clock(ep.t0, false)} → now` : `${clock(ep.t0, false)} – ${clock(ep.t1, false)}`;
    return el('div', { className: `ep-row ${ep.kind}${ep.open ? ' open' : ''} ${ep.grade}` },
      el('span', { className: 'ep-dot' }),
      el('span', { className: 'ep-when' }, el('b', { textContent: when }),
        el('span', { className: 'muted small', textContent: ` ${fmtSpan(dur)}${opt && opt.ago && !ep.open ? ` · ${fmtSpan(nowS - ep.t1)} ago` : ''}` })),
      el('span', { className: 'ep-where', textContent: ep.text, title: HOW[ep.kind] }),
      el('span', { className: 'ep-boards' }, ...ep.names.map((n) => el('span', { className: 'ep-chip', textContent: n }))),
      el('span', { className: `sn-conf ${ep.grade}`, textContent: ep.grade, title: 'how sure: sure ≥ 80 %, likely ≥ 55 %, possible below' }));
  }
  const HOW = {
    near: 'most of this board\'s lines reacted together: someone right by it',
    end: 'the lines from every board to this router or device reacted: someone near it',
    line: 'one line reacted: someone somewhere between its two ends',
    multi: 'several boards saw it at once, with no common end: somewhere their lines cross',
    path: 'the boards picked it up one after another, in this order: someone moving between them',
    board: 'one board saw it on several lines: around that board',
  };

  // a strip: the episodes as blocks over the last hours, coloured by how surely we know where
  function strip(svg, eps, hours) {
    const SVGNS = 'http://www.w3.org/2000/svg';
    const sv = (tag, attrs = {}, ...kids) => {
      const e = document.createElementNS(SVGNS, tag);
      for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) e.setAttribute(k, v);
      for (const k of kids) if (k) e.append(k);
      return e;
    };
    const nowS = Date.now() / 1000, t0 = nowS - hours * 3600;
    const narrow = (svg.clientWidth || 1000) < 600;      // a phone: fewer units across, so the strip stays tall enough
    const W = narrow ? 360 : 1000, H = 44;
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const x = (t) => 10 + (W - 20) * (Math.max(t0, Math.min(nowS, t)) - t0) / (nowS - t0);
    const g = sv('g');
    g.append(sv('rect', { x: 10, y: 4, width: W - 20, height: 20, class: 'ep-bg', rx: 4 }));
    for (const ep of eps) {
      if (ep.t1 < t0) continue;
      const a = x(ep.t0), b = Math.max(x(ep.t1), a + 2);
      g.append(sv('rect', { x: a, y: 4, width: b - a, height: 20, class: `ep-blk ${ep.kind} ${ep.grade}` },
        sv('title', {}, document.createTextNode(`${clock(ep.t0, false)}–${clock(ep.t1, false)} · ${ep.text}`))));
    }
    const step = (hours <= 6 ? 1 : hours <= 24 ? 3 : 12) * (narrow ? 2 : 1);
    const d = new Date(t0 * 1000); d.setMinutes(0, 0, 0);
    for (let t = d.getTime() / 1000 + 3600; t < nowS; t += 3600) {
      const z = typeof zp === 'function' ? zp(t) : { h: new Date(t * 1000).getHours() };
      if (z.h % step) continue;
      g.append(sv('text', { x: x(t), y: H - 4, 'text-anchor': 'middle', class: 'sn-tlbl' }, document.createTextNode(typeof hourLabel === 'function' ? hourLabel(z.h) : `${String(z.h).padStart(2, '0')}:00`)));
    }
    svg.replaceChildren(g);
  }

  window.Episodes = { build, row, strip, GAP_S };
}());
