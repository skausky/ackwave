// The simple app's Alerts: make, change, switch and delete alerts, away, mute, quiet hours,
// the phone and the smart plug. The rules are the console's own (tools/triggers.py): what this
// form doesn't show is kept as it was.
(() => {
  'use strict';
  const A = window.Ack, { $, el, cmd, ask, toggle, chips, many, field, list, changed } = A;
  const rules = () => ((A.slow && A.slow.rules) || {}).list || [];
  const save = (l, quiet) => cmd({ cmd: 'rules', rules: l }, quiet);
  const isAway = (r) => /away/i.test(r.name || '');
  const isB = (k) => k === 'hub' || k.startsWith('sat:');
  const lineName = (ln) => ln.map((e) => (isB(e) ? A.nameOf(e) : (A.ends()[e] || {}).name || 'a device')).join(' to ');
  const lkey = (ln) => [...ln].sort().join('|');
  const plug = () => ((A.slow.rules || {}).light_name) || 'Smart plug';
  const inPage = (box) => box.contains(document.activeElement) && /^(INPUT|SELECT)$/.test(document.activeElement.tagName) && document.activeElement.type !== 'checkbox';

  function summary(r) {
    const does = [r.notify && 'phone', r.light && plug(), r.sound && `sound on ${list((r.sound_on || []).map(A.nameOf)) || 'the hub'}`, r.buzz && 'hub buzzer'].filter(Boolean);
    const who = r.lines ? r.lines.map(lineName).join(', ') : (r.boards || []).length ? list(r.boards.map(A.nameOf)) : 'Any sensor';
    return `${who}. ${does.length ? A.cap(list(does)) : 'Only in the log'}`;
  }

  // ---------- one alert ----------
  function lineChoices(have) {
    const seen = new Map(), bs = A.now().map((s) => s.key);
    for (const ln of have) seen.set(lkey(ln), [...ln].sort());
    for (let i = 0; i < bs.length; i++) for (let j = i + 1; j < bs.length; j++) seen.set(lkey([bs[i], bs[j]]), [bs[i], bs[j]].sort());
    for (const w of ((A.slow.wires || {}).wires) || []) seen.set(lkey([w.a, w.b]), [w.a, w.b].sort());
    return [...seen].map(([k, ln]) => ({ k, ln, nm: lineName(ln), both: ln.every(isB) })).sort((a, b) => b.both - a.both || a.nm.localeCompare(b.nm));
  }
  function edit(orig) {
    const r = orig ? JSON.parse(JSON.stringify(orig)) : { id: null, name: '', boards: [], need: 'any', where: 'any', sure: 'likely', notify: true, light: false, buzz: false, on: true, sound: null, sound_on: [], sound_vol: 0 };
    const S = A.slow.sounds || { presets: [], boards: [] }, body = el('div'), err = el('p', { className: 'warn-box', hidden: true });
    const nm = el('input', { type: 'text', value: r.name, maxLength: 40, placeholder: 'Back door at night', oninput: () => { r.name = nm.value; } });
    let picked = r.lines ? r.lines.map(lkey) : [];
    const draw = () => {
      const bs = A.now().map((s) => [s.key, s.name]), cs = r.lines ? lineChoices(r.lines) : [];
      body.replaceChildren(
        field('What it watches', chips([['boards', 'Sensors'], ['lines', 'Crossing a line']], r.lines ? 'lines' : 'boards', (v) => {
          if (v === 'lines') { r.lines = r.lines || []; r.near = null; } else { delete r.lines; delete r.near; r.boards = r.boards || []; r.need = r.need || 'any'; r.where = r.where || 'any'; r.sure = r.sure || 'likely'; }
          draw();
        }, 'What it watches')),
        ...(r.lines ? [field('Lines: between two boards, or a board and a router or device', many(cs.map((c) => [c.k, c.nm]), picked, () => {
          r.lines = cs.filter((c) => picked.includes(c.k)).map((c) => c.ln);
          if (r.near && !r.lines.every((ln) => ln.includes(r.near))) r.near = null;
        }, 'Lines'))]
          : [field('Sensors (none picked: any of them)', many(bs, r.boards, draw, 'Sensors')),
            r.boards.length > 1 ? field('How many must see it', chips([['any', 'Any one'], ...(r.boards.length > 2 ? [[2, 'At least 2']] : []), ['all', 'All of them'], ...(typeof r.need === 'number' && (r.need !== 2 || r.boards.length < 3) ? [[r.need, `At least ${r.need}`]] : [])], r.need, (v) => { r.need = v; }, 'How many')) : null,
            field('Where', chips([['any', 'Anywhere'], ['yours', 'Right by the sensor'], ['over', 'Away from the sensors']], r.where, (v) => { r.where = v; }, 'Where')),
            field('How sure it must be', chips([['sure', 'Only sure'], ['likely', 'Likely (recommended)'], ['possible', 'Any hint']], r.sure || 'likely', (v) => { r.sure = v; }, 'How sure'))]).filter(Boolean),
        el('h3', { textContent: 'What it does' }),
        toggle('Notify my phone', r.notify, (v) => { r.notify = v; }, A.slow.rules.notify_ready ? '' : 'Set up the phone first, under Delivery.'),
        toggle(`Switch on ${plug()}`, r.light, (v) => { r.light = v; }, A.slow.rules.light_ready ? '' : 'Set up the plug first, under Delivery.'),
        toggle('Hub\'s light and buzzer while it lasts', r.buzz, (v) => { r.buzz = v; }),
        toggle('Play a sound', !!r.sound, (v) => { r.sound = v ? (S.presets[0] || {}).key || null : null; if (v && !r.sound_on.length) r.sound_on = ['hub']; draw(); }),
        ...(r.sound ? [field('Sound', el('div', { className: 'row' }, el('select', { className: 'grow', aria: { label: 'Sound' }, onchange: (e) => { r.sound = e.target.value; } }, ...S.presets.map((p) => el('option', { value: p.key, textContent: p.name, selected: p.key === r.sound }))),
          el('button', { type: 'button', className: 'btn ghost', textContent: 'Try', onclick: () => cmd({ cmd: 'sound_test', sound: r.sound, on: r.sound_on[0] || 'hub', vol: r.sound_vol || 0 }) }))),
        field('On these sensors', many(S.boards.map((b) => [b.key, b.name]), r.sound_on, null, 'Sound on'))] : []));
    };
    draw();
    const done = async () => {
      if (r.lines && !r.lines.length) { err.textContent = 'Pick at least one line.'; err.hidden = false; return; }
      if (typeof r.need === 'number' && r.need > (r.boards || []).length) r.need = 'any';
      const out = rules().map((x) => ({ ...x })), one = { ...r, name: r.name.trim() || 'Alert', id: r.id || `s${Date.now() % 1e9}` };
      const i = out.findIndex((x) => x.id === one.id);
      if (i >= 0) out[i] = one; else out.push(one);
      if (await save(out)) A.closeSheet();
    };
    A.sheet(orig ? 'Change alert' : 'New alert', [field('Name', nm), body, err, el('div', { className: 'btns end' },
      orig ? el('button', { type: 'button', className: 'btn danger', textContent: 'Delete', onclick: async () => { if (await ask(`Delete ${orig.name}?`, 'It can\'t be brought back.', 'Delete', true) && await save(rules().filter((x) => x.id !== orig.id))) A.closeSheet(); } }) : null,
      el('button', { type: 'button', className: 'btn', textContent: 'Save alert', onclick: done }))]);
  }
  $('#rule-new').onclick = () => { if (A.slow) edit(null); };

  // ---------- the screen ----------
  const opt = (v, t, cur) => el('option', { value: v, textContent: t, selected: String(v) === String(cur) });
  const select = (label, opts, cur, pick) => { if (!opts.some(([v]) => String(v) === String(cur))) opts = [[cur, `${cur}`], ...opts]; return field(label, el('select', { onchange: (e) => pick(e.target.value) }, ...opts.map(([v, t]) => opt(v, t, cur)))); };
  let open = { phone: false, plug: false };
  function phone(n) {
    const box = $('#phone-box'), ready = n.has_token && n.has_user;
    if (inPage(box) || !changed('phone', [n.enabled, n.has_token, n.has_user, n.quiet_min, n.max_day, n.hours, n.urgent, n.offline, open.phone, A.slow.clock12])) return;
    const set = (x) => cmd({ cmd: 'notify', ...x }), tok = el('input', { type: 'password', autocomplete: 'off', placeholder: n.has_token ? 'Saved' : '30 letters and digits' }), usr = el('input', { type: 'password', autocomplete: 'off', placeholder: n.has_user ? 'Saved' : '30 letters and digits' });
    const hr = (h) => (A.slow.clock12 === false ? `${String(h).padStart(2, '0')}:00` : `${h % 12 || 12} ${h < 12 ? 'AM' : 'PM'}`), hrs = [[22, 7], [23, 6], [8, 18]];
    if (n.hours && !hrs.some((h) => h.join() === n.hours.join())) hrs.unshift(n.hours);
    box.replaceChildren(toggle('Phone notifications', n.enabled, (v) => { if (v && !ready) { open.phone = true; A.render(); } return set({ enabled: v }); }, ready ? `${n.sent_today || 0} sent today` : 'Needs a Pushover account (pushover.net)'),
      el('div', { className: 'btns' }, el('button', { type: 'button', className: 'btn ghost', textContent: open.phone ? 'Less' : 'Change', aria: { expanded: String(open.phone) }, onclick: () => { open.phone = !open.phone; A.render(); } }),
        ready ? el('button', { type: 'button', className: 'btn ghost', textContent: 'Send a test', onclick: () => cmd({ cmd: 'notify_test' }) }) : null),
      ...(!open.phone ? [] : [
        select('When', [['always', 'Any time'], ...hrs.map((h) => [h.join(), `${hr(h[0])} to ${hr(h[1])}`])], n.hours ? n.hours.join() : 'always', (v) => set({ hours: v === 'always' ? v : v.split(',').map(Number) })),
        select('A new message only after it was quiet for', [[0, 'No wait'], [2, '2 min'], [5, '5 min'], [10, '10 min'], [20, '20 min'], [30, '30 min'], [60, '1 hour'], [120, '2 hours']], n.quiet_min, (v) => set({ quiet_min: +v })),
        select('At most a day', [10, 25, 50, 100, 300].map((v) => [v, `${v}`]), n.max_day, (v) => set({ max_day: +v })),
        toggle('High priority', n.urgent, (v) => set({ urgent: v }), 'Gets through Pushover\'s own quiet hours'),
        toggle('Tell me when a sensor stops being heard', n.offline, (v) => set({ offline: v })),
        field('Pushover API token', tok), field('Pushover user key', usr),
        el('div', { className: 'btns end' }, el('button', { type: 'button', className: 'btn', textContent: 'Save keys', onclick: async () => {
          const x = {}; if (tok.value.trim()) x.token = tok.value.trim(); if (usr.value.trim()) x.user = usr.value.trim();
          if (!Object.keys(x).length) { A.toast('Type a token or a key first', true); return; }
          if (await set({ ...x, ...(!ready && (x.token || n.has_token) && (x.user || n.has_user) ? { enabled: true } : {}) })) { tok.value = usr.value = ''; document.activeElement.blur(); }
        } }))]));
  }
  function plugBox(l) {
    const box = $('#plug-box');
    if (inPage(box) || !changed('plug', [l.enabled, l.name, l.on_host, l.off_host, l.off_after, l.state, open.plug])) return;
    const set = (x) => cmd({ cmd: 'light', ...x }), nm = el('input', { type: 'text', maxLength: 30, value: l.name || '' }), on = el('input', { type: 'password', autocomplete: 'off', placeholder: l.on_host ? `Saved (${l.on_host})` : 'https://' }), off = el('input', { type: 'password', autocomplete: 'off', placeholder: l.off_host ? `Saved (${l.off_host})` : 'https://' });
    box.replaceChildren(toggle(l.name || 'Smart plug', l.enabled, (v) => { if (v && !l.on_host) { open.plug = true; A.render(); } return set({ enabled: v }); }, l.on_host ? `Now ${l.state}` : 'Anything a web address can switch'),
      el('div', { className: 'btns' }, el('button', { type: 'button', className: 'btn ghost', textContent: open.plug ? 'Less' : 'Change', aria: { expanded: String(open.plug) }, onclick: () => { open.plug = !open.plug; A.render(); } }),
        ...(l.on_host ? [el('button', { type: 'button', className: 'btn ghost', textContent: 'Try on', onclick: () => cmd({ cmd: 'light_test', what: 'on' }) }), el('button', { type: 'button', className: 'btn ghost', textContent: 'Try off', onclick: () => cmd({ cmd: 'light_test', what: 'off' }) })] : [])),
      ...(!open.plug ? [] : [
        select('Switch off after its alerts were quiet for', [[0, 'Right away'], [5, '5 s'], [10, '10 s'], [30, '30 s'], [60, '1 min'], [120, '2 min'], [300, '5 min'], [600, '10 min'], [1800, '30 min']], l.off_after, (v) => set({ off_after: +v })),
        field('Name', nm), field('Web address that turns it on', on), field('Web address that turns it off', off),
        el('div', { className: 'btns end' }, el('button', { type: 'button', className: 'btn', textContent: 'Save plug', onclick: async () => {
          const x = { name: nm.value.trim() }; if (on.value.trim()) x.on_url = on.value.trim(); if (off.value.trim()) x.off_url = off.value.trim();
          if (await set(x)) { on.value = off.value = ''; document.activeElement.blur(); }
        } }))]));
  }
  function render() {
    const s = A.slow;
    if (!s || !s.rules) return;
    const R = s.rules, rs = rules(), st = R.state || {}, set = s.settings || {}, nowS = Date.now() / 1000, away = rs.filter(isAway), awayOn = away.length > 0 && away.every((r) => r.on);
    const muted = (set.mute_until || 0) > nowS;
    if (changed('rules', [rs, rs.map((r) => { const x = st[r.id] || {}; return [x.on, x.n_today, x.last_start]; }), A.now().map((x) => x.name), R.light_name, Math.floor(nowS / 60), s.clock12])) {
      $('#away-card').hidden = !away.length;
      $('#away-title').textContent = awayOn ? 'Away' : 'Home';
      $('#away-sub').textContent = `Switches ${list(away.map((r) => r.name))}`;
      $('#away-btn').textContent = awayOn ? 'I\'m home' : 'I\'m leaving';
      $('#away-btn').onclick = () => save(rules().map((r) => (isAway(r) ? { ...r, on: !awayOn } : r)));
      $('#rules-empty').hidden = rs.length > 0;
      $('#rule-list').replaceChildren(...rs.map((r) => {
        const x = st[r.id] || {};
        const sw = toggle('', r.on, (v) => save(rules().map((q) => (q.id === r.id ? { ...q, on: v } : q))));
        sw.querySelector('input').setAttribute('aria-label', r.name);
        sw.firstChild.remove();
        return el('li', { className: `item${r.on ? '' : ' off'}${x.on ? ' firing' : ''}` }, el('button', { type: 'button', className: 'open', onclick: () => edit(r) }, el('b', { textContent: r.name }), el('span', { textContent: summary(r) }),
          !r.on && !x.on ? null : el('span', { textContent: x.on ? 'Going off now' : x.n_today ? `${x.n_today} × today, last ${A.ago(x.last_start)}` : 'Not today' })), sw);
      }));
    }
    $('#mute-now').textContent = muted ? `Every buzzer is quiet until ${A.clock(set.mute_until)}` : 'Buzzers can sound. Muting leaves your phone on.';
    $('#unmute').hidden = !muted;
    const q = set.quiet || {}, qb = $('#quiet-box');
    if (!inPage(qb) && changed('quiet', [q, s.sounds && s.sounds.boards])) {
      const put = (x) => cmd({ cmd: 'quiet', quiet: { ...((A.slow.settings || {}).quiet || {}), ...x } });
      const time = (k, d, label) => el('input', { type: 'time', value: q[k] || d, aria: { label }, onchange: (e) => e.target.value && put({ [k]: e.target.value }) });
      qb.replaceChildren(toggle('Quiet hours', q.on, (v) => put({ on: v }), 'The sensors\' own beeps stop between these times'),
        ...(q.on ? [el('div', { className: 'row' }, time('start', '22:00', 'From'), el('span', { textContent: 'to' }), time('end', '07:00', 'To')), toggle('Alert sounds stop too', q.alerts, (v) => put({ alerts: v }))] : []));
    }
    const h = A.header || {};
    if (h.notify) phone(h.notify);
    if (h.light) plugBox(h.light);
  }
  for (const b of document.querySelectorAll('[data-mute]')) b.onclick = () => cmd({ cmd: 'mute', minutes: b.dataset.mute === 'morning' ? 'morning' : Number(b.dataset.mute) });
  window.SimpleAlerts = { render, edit };
})();
