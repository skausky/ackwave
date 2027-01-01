// The simple app's Teach: one guided run for every board (tools/guided.py). The Pi runs it,
// so the phone may sleep; this page shows the step, the score and what was set aside.
(() => {
  'use strict';
  const A = window.Ack, { $, el, cmd, ask, toggle, chips, many, changed } = A;
  const root = $('#t-main');
  let picked = ['empty', 'sitting', 'lying', 'walking'], rounds = 2, skip = [], beep = true, speak = false, own = [], said = '', mode = '';
  try { const s = JSON.parse(localStorage.getItem('ackwave.teach')); if (s) { picked = s.picked || picked; rounds = s.rounds || 2; skip = s.skip || []; beep = s.beep !== false; speak = !!s.speak; } } catch (e) { /* first visit */ }
  const keep = () => { try { localStorage.setItem('ackwave.teach', JSON.stringify({ picked, rounds, skip, beep, speak })); } catch (e) { /* private mode */ } };
  const nameFor = (k) => { const l = ((A.slow.act || {}).labels || []).find((x) => x.key === k); return l ? l.name : A.cap(k.replace(/_/g, ' ')); };
  const mins = () => {                                   // as guided.py counts it
    let s = 0, out = false;
    for (let r = 0; r < rounds; r++) for (const l of [...picked].sort((a, b) => (b === 'empty') - (a === 'empty'))) { s += (l === 'empty' ? 20 : out ? 15 : 7) + 25; out = l === 'empty'; }
    return Math.max(1, Math.round(s / 60));
  };
  function say(text) {
    if (!speak || text === said || !window.speechSynthesis) return;
    said = text;
    try { speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(text)); } catch (e) { /* silent here */ }
  }

  // ---------- while it runs ----------
  let parts = null;
  function running(g) {
    const c = g.cur;
    if (mode !== 'run') {
      mode = 'run';
      parts = { box: el('div', { className: 'cue' }), tag: el('p', { className: 'note', aria: { live: 'polite' } }), big: el('p', { className: 'big' }), hint: el('p'), count: el('p', { className: 'count' }), bar: el('i'), foot: el('p', { className: 'note' }), last: el('p', { className: 'note' }) };
      parts.box.append(parts.tag, parts.big, parts.hint, parts.count, el('div', { className: 'prog' }, parts.bar), parts.foot, parts.last);
      root.replaceChildren(parts.box, el('div', { className: 'btns', style: 'margin-top:14px' }, el('button', { type: 'button', className: 'btn ghost', textContent: 'Stop', onclick: async () => { if (await ask('Stop teaching?', 'The steps you finished are kept.', 'Stop')) cmd({ cmd: 'guide_stop' }); } })),
        el('p', { className: 'note', style: 'margin-top:14px', textContent: 'You can put the phone away. The Pi keeps going.' }));
    }
    if (!c) return;
    const rec = c.phase === 'rec', left = Math.max(0, Math.ceil(c.left - (Date.now() - A.at) / 1000));
    parts.box.className = `cue${rec ? ' rec' : ''}`;
    const put = (n, t) => { if (parts[n].textContent !== t) parts[n].textContent = t; };
    put('tag', rec ? 'Recording' : c.label === 'empty' ? 'Leave the room now' : 'Get ready'); put('big', c.label === 'empty' ? 'Nobody in the room' : c.name);
    put('hint', c.label === 'empty' ? 'Stay out until it ends.' : c.hint.replace(/ while it records/g, '')); put('count', `${left} s`);
    parts.bar.style.width = `${(100 * g.n / g.total).toFixed(0)}%`;
    put('foot', `Step ${Math.min(g.n + 1, g.total)} of ${g.total} · round ${c.round} of ${g.rounds} · about ${Math.max(1, Math.round(g.left / 60))} min left${g.next ? ` · next: ${g.next}` : ''}`);
    put('last', g.last && !g.last.ok ? `${g.last.name} was not learned: ${g.last.why}.${g.last.again ? ' It comes once more.' : ''}` : '');
    say(rec ? `Recording ${c.name}` : c.label === 'empty' ? 'Leave the room now' : `Next: ${c.name}`);
  }

  // ---------- before and after ----------
  const meter = (name, v, note, low) => el('div', { className: 'meter' }, el('span', { textContent: name }), el('div', { className: `t${low ? ' low' : ''}` }, el('i', { style: `width:${Math.round(100 * v)}%` })), el('span', { textContent: `${Math.round(100 * v)} %` }), note ? el('small', { textContent: note }) : null);
  const card = (...kids) => el('div', { className: 'card' }, ...kids);
  let perOpen = false;
  function scoreCard(T) {
    const r = T.room || {}, s = r.score, n = r.now;
    if (!s) return card(el('h2', { textContent: 'Not taught yet' }), el('p', { className: 'note', textContent: 'Do one guided run below and ackwave learns to tell your activities apart, from every sensor at once. No camera.' }));
    return card(el('h2', { textContent: s.ok ? (n ? `It sees: ${n.name}` : 'Waiting for every sensor') : 'Not sure enough to use yet' }),
      el('p', { className: 'note', textContent: Object.keys(s.per).length ? `Right ${Math.round(100 * s.right)} % of the time on a round it had not seen. Guessing would get ${Math.round(100 * s.chance)} %.${s.ok ? '' : ` It needs ${Math.round(100 * s.need)} %: do another run.`}` : 'One more round is needed before it can be checked.' }),
      el('details', { open: perOpen, ontoggle: (e) => { perOpen = e.target.open; } }, el('summary', { textContent: 'How each activity did' }), ...Object.values(s.per).map((p) => meter(p.name, p.right, p.right < 0.8 && p.mixed.length ? `Mixed up with ${A.list(p.mixed.map((m) => m[0].toLowerCase()))}` : '', p.right < 0.6))),
      el('div', { className: 'btns', style: 'margin-top:14px' }, el('button', { type: 'button', className: 'btn ghost', textContent: 'Start over', onclick: async () => { if (await ask('Forget what it learned?', 'Do this after moving a sensor or big furniture. The old examples are kept in a file.', 'Start over', true)) cmd({ cmd: 'guide_clear' }); } })));
  }
  function idle(T) {
    const base = ['empty', 'still', 'sitting', 'lying', 'standing', 'walking', 'moving'];
    const known = ((A.slow.act || {}).labels || []).filter((l) => l.kind !== 'event' && (base.includes(l.key) || l.clips)).map((l) => l.key);
    const keys = [...new Set([...base, ...known, ...own, ...picked])], auto = T.auto || { counts: {} }, job = T.job || {};
    if (root.contains(document.activeElement) && document.activeElement.tagName === 'INPUT' && document.activeElement.type === 'text') return;
    const heard = A.now().filter((s) => !['gone', 'calibrating'].includes(s.state));
    const room = T.room || {};
    if (!changed('teach', [mode, keys, picked, rounds, beep, speak, room.score, room.now && room.now.name, T.checks, auto, job, T.guide_last, skip, heard.map((s) => [s.key, s.name])])) return;
    mode = 'idle';
    const est = el('p', { className: 'note', style: 'margin-top:14px' }), go = el('button', { type: 'button', className: 'btn', textContent: 'Start' });
    const on = heard.filter((s) => !skip.includes(s.key)).map((s) => s.key);   // the ones that learn: all, unless you leave some out
    const upd = () => { keep(); est.textContent = picked.length < 2 ? 'Pick at least two activities.' : !on.length ? 'Pick at least one sensor.' : `About ${mins()} min with ${on.length} sensor${on.length === 1 ? '' : 's'}. Do each one where you usually do it.`; go.disabled = picked.length < 2 || !on.length; };
    go.onclick = () => cmd({ cmd: 'guide_start', labels: picked, rounds, beep, boards: on });
    const add = el('input', { type: 'text', className: 'grow', maxLength: 24, placeholder: 'Your own, like Cooking', aria: { label: 'Your own activity' } });
    const addIt = () => { const k = add.value.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, ''); if (!k) return; add.blur(); if (!own.includes(k)) own.push(k); if (!picked.includes(k)) picked.push(k); keep(); A.render(); };
    add.onkeydown = (e) => { if (e.key === 'Enter') addIt(); };
    upd();
    const tot = { empty: 0, still: 0, moving: 0 };
    for (const c of Object.values(auto.counts || {})) for (const k of Object.keys(tot)) tot[k] += c[k] || 0;
    root.replaceChildren(scoreCard(T),
      ...(T.guide_last && T.guide_last.bad.length && Date.now() / 1000 - T.guide_last.at < 3600 ? [el('p', { className: 'warn-box', style: 'margin-bottom:10px', textContent: `Last run left out ${A.list(T.guide_last.bad.map((b) => `${b.name.toLowerCase()} (${b.why})`))}.` })] : []),
      el('h2', { className: 'sec', textContent: 'Guided run' }),
      card(el('p', { className: 'note', textContent: 'It tells you what to do, a short step at a time. Every sensor you pick learns from the same moments, each in its own way. Two rounds let it check itself.' }),
        el('div', { className: 'field' }, el('span', { textContent: 'Activities' }), many(keys.map((k) => [k, k === 'empty' ? 'Nobody there' : nameFor(k)]), picked, upd, 'Activities')),
        el('div', { className: 'row', style: 'margin-top:8px' }, add, el('button', { type: 'button', className: 'btn ghost', textContent: 'Add', onclick: addIt })),
        heard.length > 1 ? el('div', { className: 'field' }, el('span', { textContent: 'Sensors that learn it' }), many(heard.map((s) => [s.key, s.name]), on, () => { skip = heard.filter((s) => !on.includes(s.key)).map((s) => s.key); upd(); }, 'Sensors that learn it')) : null,
        el('div', { className: 'field' }, el('span', { textContent: 'Rounds' }), chips([[1, '1'], [2, '2 (recommended)'], [3, '3, most reliable']], rounds, (v) => { rounds = v; upd(); }, 'Rounds')),
        el('div', { style: 'margin-top:10px' }, toggle('Sensors beep at the start and end of each step', beep, (v) => { beep = v; keep(); }),
          window.speechSynthesis ? toggle('Say each step aloud on this device', speak, (v) => { speak = v; keep(); }) : null),
        est, el('div', { className: 'btns', style: 'margin-top:10px' }, go)),
      ...((T.checks || []).length ? [el('h2', { className: 'sec', textContent: 'Left out' }), el('ul', { className: 'list' }, ...T.checks.map((x) => el('li', { className: 'item' }, el('div', { className: 'grow' }, el('b', { textContent: `${x.name} · ${x.board}` }), el('div', { className: 'note', textContent: `${A.clock(x.t)}: ${x.why}.` })),
        el('button', { type: 'button', className: 'btn ghost', textContent: 'Keep it', onclick: () => cmd({ cmd: 'teach_keep', id: x.id }) }))))] : []),
      el('h2', { className: 'sec', textContent: 'The sensors\' own model' }),
      card(el('p', { className: 'note', textContent: 'A small model on each board that tells empty, still and moving apart. It is only sent when it passes a test on recordings it has not seen.' }),
        job.msg ? el('p', { style: 'margin-top:10px', textContent: job.msg }) : null,
        el('div', { className: 'btns', style: 'margin:12px 0' }, el('button', { type: 'button', className: 'btn ghost', disabled: !!job.busy, textContent: job.busy ? 'Training…' : 'Train and test', onclick: () => cmd({ cmd: 'teach_train' }) })), el('hr'),
        toggle('Collect examples by itself', auto.on, (v) => cmd({ cmd: 'settings', self_learn: v }), `So far: ${tot.moving} moving, ${tot.still} still, ${tot.empty} empty. They are used only if they make the test better.`),
        (A.slow.rules && (A.slow.rules.list || []).some((r) => /away/i.test(r.name))) ? null : el('p', { className: 'note', textContent: 'Empty needs an alert with "away" in its name, switched on when everyone is out.' })),
      el('p', { className: 'foot-links' }, el('a', { href: 'index.html#/activity', textContent: 'Every clip and single recordings in the console' })));
  }
  function render() {
    const T = A.slow && A.slow.teach;
    if (!T) { if (!root.firstChild) root.append(el('p', { className: 'empty', textContent: 'Waiting for the sensors…' })); return; }
    if (T.guide) running(T.guide); else { if (mode === 'run') { mode = 'ended'; said = ''; } idle(T); }
  }
  setInterval(() => { if (mode === 'run' && !$('#v-teach').hidden) render(); }, 500);
  window.SimpleTeach = { render };
})();
