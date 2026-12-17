/* Daily brief and check-ins (tools/insights.py, GET /api/insights). The brief: last night,
   today so far, what deviates from this house's own baseline, and when a sensor wasn't heard.
   Compact on Home, with every time up and the last 7 days on History. The check-ins (Settings,
   Alerts): the phone is told when nothing has moved, each one run over the past days first.
   Uses app.js's el, cmd, clock, fmtSpan, dayLabel. Text only, never markup. */
(function () {
  'use strict';
  const H = { headers: { 'X-Ackwave': '1' } };
  const EVERY_S = 30;
  const $i = (q) => document.querySelector(q);
  const tm = (t) => clock(t, false);
  const dur = (s) => (s < 60 ? `${Math.round(s)} s` : s < 3570 ? `${Math.round(s / 60)} min`
    : `${Math.floor(Math.round(s / 60) / 60)} h ${String(Math.round(s / 60) % 60).padStart(2, '0')} min`);
  const p1 = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  let d = null, at = 0, busy = false, drawn = {};

  async function get(force) {
    const now = Date.now() / 1000;
    if (busy || (!force && now - at < EVERY_S)) return;
    busy = true;
    at = now;
    try {
      const r = await fetch('api/insights', H);
      if (r.ok) { d = await r.json(); drawn = {}; draw(); }
    } catch (e) { /* the last one stays */ }
    busy = false;
  }

  // ---------- the brief ----------
  const row = (k, v, more) => el('div', { className: 'br-row' }, el('span', { className: 'br-k', textContent: k }),
    el('span', { className: 'br-v' }, el('b', { textContent: v }), more ? el('span', { className: 'br-m', textContent: more }) : ''));

  function nightRows(n, full) {
    if (n.state === 'nodata') return [row('Status', 'No data', 'sensors not heard for most of the night')];
    if (n.state === 'unsettled') {
      return [row('Status', 'Never settled', 'no 3 h of rest between 8 PM and noon'),
        ...(n.longest ? [row('Longest still', dur(n.longest.t1 - n.longest.t0), `${tm(n.longest.t0)} – ${tm(n.longest.t1)}`)] : [])];
    }
    const ups = n.ups.map((u) => tm(u.t0));
    const some = full || ups.length <= 5 ? ups.join(' · ') : `${ups.slice(0, 5).join(' · ')} · +${ups.length - 5}`;
    const from = `${n.before ? 'before ' : ''}${tm(n.quiet)}`;
    return [...(full || !n.start ? [row('Quiet from', from, n.start ? `for ${dur(n.start - n.quiet)}` : 'ongoing'),
      row('Day start', n.start ? tm(n.start) : 'none yet', n.start ? '' : 'no sustained movement since')]
      : [row('Quiet', `${from} – ${tm(n.start)}`, dur(n.start - n.quiet))]),
      row('Up or moving', ups.length ? p1(ups.length, 'time') : 'none', some),
      ...(n.longest ? [row('Longest still', dur(n.longest.t1 - n.longest.t0), `${tm(n.longest.t0)} – ${tm(n.longest.t1)}`)] : [])];
  }

  function todayRows(t, now) {
    const u = t.usual, out = [];
    out.push(row('Movement', dur(t.secs), u ? `baseline ${dur(u.med)} by now (${dur(u.lo)} – ${dur(u.hi)})` : 'no baseline yet'));
    if (t.place) out.push(row('Busiest sensor', t.place.name, `${dur(t.place.secs)} · ${t.place.share} % of it · confidence ${t.place.conf} %`));
    if (t.hour) out.push(row('Busiest hour', `${tm(t.hour.t0)} – ${tm(t.hour.t0 + 3600)}`, dur(t.hour.secs)));
    out.push(row('Last movement', t.last ? (now - t.last < 90 ? 'now' : tm(t.last)) : 'none', t.last && now - t.last >= 90 ? `${dur(now - t.last)} ago` : ''));
    return out;
  }

  // movement per hour from 4 AM, with the baseline as a tick; the caption names the hour touched
  function hours(t, now) {
    const u = t.usual ? t.usual.hours : [];
    const top = Math.max(60, ...t.hours, ...u), cur = Math.floor((now - t.t0) / 3600);
    const idle = `Movement per hour · peak ${dur(Math.max(...t.hours))}${u.length ? ` · line: baseline, median of ${t.usual.n} ${t.usual.kind}` : ''}`;
    const cap = el('div', { className: 'br-cap', textContent: idle });
    const cols = t.hours.map((s, i) => {
      const t0 = t.t0 + i * 3600, blind = t.blind.includes(i);
      const say = `${tm(t0)} – ${tm(t0 + 3600)}: ${i > cur ? 'to come' : blind ? 'no data' : dur(s)}${u.length ? ` · baseline ${dur(u[i] || 0)}` : ''}`;
      const c = el('button', { type: 'button', className: `br-h${i === cur ? ' cur' : ''}${blind ? ' blind' : ''}`, title: say, 'aria-label': say,
        onpointerenter: () => { cap.textContent = say; }, onclick: () => { cap.textContent = say; }, onfocus: () => { cap.textContent = say; } },
      el('i', { style: `height:${s ? Math.max(3, 100 * s / top) : 0}%` }));
      if (u.length) c.append(el('em', { style: `bottom:${100 * (u[i] || 0) / top}%` }));
      return c;
    });
    const bars = el('div', { className: 'br-hours', onpointerleave: () => { cap.textContent = idle; } }, ...cols);
    const axis = el('div', { className: 'br-axis' }, ...[0, 6, 12, 18].map((i) => el('span', { textContent: tm(t.t0 + i * 3600).replace(':00', '') })));
    return el('div', { className: 'br-chart' }, bars, axis, cap);
  }

  const lines = (title, ls, none, cls) => el('section', { className: `br-sec ${ls.length ? cls : ''}` }, el('h3', { textContent: title }),
    ...(ls.length ? ls.map((x) => el('p', { className: 'br-line', textContent: x })) : [el('p', { className: 'br-line none', textContent: none })]));

  function table(heads, rows) {
    return el('div', { className: 'table-wrap' }, el('table', { className: 'br-table' },
      el('thead', {}, el('tr', {}, ...heads.map((h) => el('th', { textContent: h })))),
      el('tbody', {}, ...rows.map((r) => el('tr', {}, ...r.map((x) => el('td', { textContent: x })))))));
  }

  function brief(box, full) {
    const n = d.night, t = d.today, now = d.now;
    const known = d.days >= d.need ? `baseline ${d.days} days` : `no baseline yet (${d.days} of ${d.need} days)`;
    const kids = [el('div', { className: 'card-head' }, el('h2', {}, 'Daily brief ',
      el('span', { className: 'muted small', textContent: `${dayLabel(d.date)} · ${tm(now)} · ${known}` })),
    ...(full ? [] : [el('a', { href: '#/log', className: 'small', textContent: 'Full brief →' })])),
    el('div', { className: 'br-grid' },
      el('section', { className: 'br-sec' }, el('h3', { textContent: 'Last night' }), ...nightRows(n, full)),
      el('section', { className: 'br-sec' }, el('h3', { textContent: 'Today so far' }), ...todayRows(t, now))),
    hours(t, now),
    lines(`Deviation from baseline (${p1(d.days, 'day')})`, d.deviations, d.days >= d.need ? 'None.' : `Needs ${d.need} days of history; ${d.days} known.`, 'dev'),
    lines('Coverage gaps', full || d.gaps.length < 3 ? d.gaps : [...d.gaps.slice(0, 2), `${d.gaps.length - 2} more sensors with gaps: see the full brief.`], `None: every sensor heard since ${tm(n.t0)}.`, 'gap')];
    if (full) {
      if (n.ups.length) {
        kids.push(el('h3', { className: 'br-h3', textContent: 'Up or moving, last night' }),
          table(['Time', 'Span', 'Movement', 'Sensors', 'Confidence'], n.ups.map((u) => [tm(u.t0), dur(u.t1 - u.t0), dur(u.secs), u.who.join(', '), `${u.conf} %`])));
      }
      if (d.week.length) {
        const st = { nodata: 'no data', unsettled: 'never settled' };
        kids.push(el('h3', { className: 'br-h3', textContent: 'Last 7 days' }),
          table(['Day', 'Quiet from', 'Day start', 'Up', 'Movement', 'Baseline'], d.week.map((w) => [dayLabel(w.date),
            w.quiet ? tm(w.quiet) : st[w.night] || '–', w.start ? tm(w.start) : '–', w.night === 'ok' ? String(w.ups) : '–', dur(w.secs), w.why ? `no: ${w.why}` : 'yes'])));
      }
      kids.push(el('details', { className: 'how' }, el('summary', { textContent: 'How this works' }), el('p', { textContent:
        'From the periods every sensor logs, movement it was likely or sure about only. A day runs from 4 AM to 4 AM. Quiet from: the last movement before an hour '
        + 'with under a minute of it. Day start: the first 3 minutes of movement in one go after 4 AM. Up or moving: 30 s or more; less is a sleeper turning. Baseline: the '
        + 'same weekday with 4 or more of them known, else weekdays or weekend days, else every day; a deviation lies outside all of them, and clearly. A moved sensor keeps '
        + 'its old baseline until new days replace it. Days before Dec 9 2026 judged movement differently and are left out.' })));
    }
    kids.push(el('p', { className: 'br-foot', textContent: 'Senses movement only: quiet is not asleep, and people are not told apart.' }));
    box.replaceChildren(...kids);
    box.hidden = false;
  }

  // ---------- the check-ins ----------
  const hm = (s) => { const [h, m] = s.split(':').map(Number); return clock12 ? `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}` : s; };
  const place = (k) => (k === 'house' ? 'the house' : ((d.boards || []).find((b) => b.key === k) || { name: 'a sensor not here any more' }).name);
  const words = (r) => (r.kind === 'by' ? `No movement at ${place(r.where)} from ${hm(r.from)} to ${hm(r.to)}`
    : `No movement at ${place(r.where)} for ${r.hours} h between ${hm(r.from)} and ${hm(r.to)}`);
  function backText(b) {
    if (!b.known) return `Past ${b.of} days: none with enough data to run it over.`;
    const days = b.dates.length ? ` (${b.dates.slice(0, 4).map(dayLabel).join(', ')}${b.dates.length > 4 ? '…' : ''})` : '';
    return `Past ${b.of} days: would have told you on ${b.told} of ${b.known} with enough data${days}.${b.hint ? ` ${b.told ? 'On the others' : 'On all of them'}: ${b.hint}.` : ''}`;
  }
  let edit = null, trial = null;
  const STATE = { ok: 'clear', watching: 'watching', due: 'due', sent: 'sent', blocked: 'held back', unknown: "can't tell", off: 'off' };

  function editor(body) {
    const r = edit;
    const out = el('p', { className: 'ck-back', textContent: 'Running it over the past days…' });
    async function run() {
      const mine = trial = {};
      try {
        const q = await fetch(`api/insights?try=${encodeURIComponent(JSON.stringify(r))}`, H);
        const j = await q.json();
        if (mine === trial) out.textContent = j.trial ? backText(j.trial) : `Not possible: ${j.error}`;
      } catch (e) { out.textContent = 'Could not reach the dashboard.'; }
    }
    const set = (k, num) => (e) => { r[k] = num ? Number(e.target.value) : e.target.value; if (k === 'kind') checkins(true); else run(); };
    const time = (k, label) => el('input', { type: 'time', value: r[k], 'aria-label': label, onchange: set(k) });
    const pick = (k, label, opts, num) => el('select', { 'aria-label': label, onchange: set(k, num) },
      ...opts.map(([v, t]) => el('option', { value: v, textContent: t, selected: String(r[k]) === String(v) })));
    body.append(el('div', { className: 'ck-edit' },
      el('div', { className: 'ck-form' }, el('span', { textContent: 'Tell my phone if there is no movement at' }),
        pick('where', 'Where', [['house', 'the house'], ...(d.boards || []).map((b) => [b.key, b.name])]),
        pick('kind', 'Kind', [['by', 'in this window'], ['gap', 'for a time, within this window']]),
        ...(r.kind === 'gap' ? [pick('hours', 'Hours', [1, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20].map((h) => [h, `${h} h`]), true)] : []),
        el('span', { textContent: 'from' }), time('from', 'From'), el('span', { textContent: 'to' }), time('to', 'To')),
      out,
      el('div', { className: 'bz-row' },
        el('button', { type: 'button', className: 'primary', textContent: r.id ? 'Save' : 'Save and switch on', onclick: async () => {
          if (await cmd({ cmd: 'checkin_save', rule: r.id ? r : { ...r, on: true } })) { edit = null; get(true); }
        } }),
        el('button', { type: 'button', textContent: 'Cancel', onclick: () => { edit = null; checkins(true); } }))));
    run();
  }

  function checkins(force) {
    const body = $i('#ck-body');
    if (!body || !d || (edit && !force)) return;         // never redrawn under someone's fingers
    const kids = [];
    if (!d.phone.on) kids.push(el('p', { className: 'ck-warn', textContent: 'Phone notifications are off: nothing can be told. Set them up below, under "Where alerts go".' }));
    else if (d.phone.hours) kids.push(el('p', { className: 'ck-warn', textContent: `Your phone is only notified from ${hm(`${String(d.phone.hours[0]).padStart(2, '0')}:00`)} to ${hm(`${String(d.phone.hours[1]).padStart(2, '0')}:00`)}: a check-in due outside these hours is not sent.` }));
    for (const r of d.checkins) {
      if (edit && edit.id === r.id) continue;
      const bare = { id: r.id, kind: r.kind, on: r.on, where: r.where, from: r.from, to: r.to, hours: r.hours };
      kids.push(el('div', { className: `ck-rule ${r.state}` },
        el('div', { className: 'ck-top' }, el('b', { textContent: words(r) }), el('span', { className: `ck-st ${r.state}`, textContent: STATE[r.state] || r.state })),
        el('div', { className: 'ck-now', textContent: r.text }),
        el('div', { className: 'ck-back', textContent: backText(r.back) }),
        el('div', { className: 'bz-row' },
          el('button', { type: 'button', className: r.on ? '' : 'primary', textContent: r.on ? 'Switch off' : 'Switch on', onclick: async () => { if (await cmd({ cmd: 'checkin_save', rule: { ...bare, on: !r.on } })) get(true); } }),
          el('button', { type: 'button', textContent: 'Edit', onclick: () => { edit = bare; checkins(true); } }),
          el('button', { type: 'button', className: 'ghost', textContent: 'Delete', onclick: async () => { if (confirm('Delete this check-in?') && await cmd({ cmd: 'checkin_del', id: r.id })) get(true); } }))));
    }
    if (!d.checkins.length && !edit) kids.push(el('p', { className: 'muted', textContent: 'None set up.' }));
    body.replaceChildren(...kids);
    if (edit) editor(body);
    else if (d.checkins.length < 6) {
      body.append(el('button', { type: 'button', textContent: 'Add a check-in', onclick: () => {
        edit = { kind: 'by', on: false, where: 'house', from: '05:00', to: '10:00', hours: 4 };
        checkins(true);
      } }));
    }
  }

  // ---------- drawn once per answer, and when its page opens ----------
  function draw() {
    if (!d || d.error) return;
    for (const [id, f] of [['#br-home', (b) => brief(b, false)], ['#br-log', (b) => brief(b, true)], ['#ck-body', () => checkins()]]) {
      const box = $i(id);
      if (!box || drawn[id] || !box.closest('.page') || box.closest('.page').hidden) continue;
      drawn[id] = true;
      f(box);
    }
  }
  function render() { get(); draw(); }

  window.Insights = { render, backText };
}());
