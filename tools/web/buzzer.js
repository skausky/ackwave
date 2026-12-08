/* Buzzer: a smarter buzzer, all from the Pi (tools/sounds.py). The Home strip (on / quiet
   until… · mute 1 h · until morning), the Settings card (quiet hours: which boards, which
   hours, alert sounds too; try each sound on any board), and the "play a sound" picker
   the alert editor and the named walks use. Uses app.js's el, cmd, slow. Text only. */
(function () {
  'use strict';
  const $b = (q) => document.querySelector(q);
  const S = () => (typeof slow !== 'undefined' && slow && slow.sounds) || null;
  const tm = (t) => (typeof clock === 'function' ? clock(t, false) : new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }));
  const name = (k) => ((S() && S().boards) || []).find((b) => b.key === k)?.name || k;
  const presetName = (k) => ((S() && S().presets) || []).find((p) => p.key === k)?.name || k;

  const h12 = (hm) => { const [h, m] = String(hm).split(':').map(Number); return `${(h % 12) || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
  // one line saying what the buzzers do now
  function status(s, now) {
    if (s.mute_until) return `Every buzzer quiet until ${tm(s.mute_until)}`;
    if (s.quiet_now && s.muted.length) return `Quiet hours until ${h12(s.quiet.end)}: ${s.muted.map(name).join(', ')} quiet`;
    if (s.quiet && s.quiet.on) return `Buzzers on · quiet hours ${h12(s.quiet.start)} – ${h12(s.quiet.end)}`;
    return 'Buzzers on (each board beeps when it sees movement)';
  }
  function muteBtns(s) {
    if (s.mute_until) return [el('button', { type: 'button', textContent: 'Buzzers back on', onclick: () => cmd({ cmd: 'mute', minutes: 0 }) })];
    return [el('button', { type: 'button', className: 'ghost small', textContent: 'Quiet 1 h', onclick: () => cmd({ cmd: 'mute', minutes: 60 }) }),
      el('button', { type: 'button', className: 'ghost small', textContent: 'Quiet until morning', onclick: () => cmd({ cmd: 'mute', minutes: 'morning' }) })];
  }
  function home() {
    const box = $b('#bz-home'), s = S();
    if (!box || !s) return;
    const sig = JSON.stringify([s.mute_until, s.muted, s.quiet, s.quiet_now]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.hidden = false;
    box.classList.toggle('quiet', !!(s.mute_until || (s.quiet_now && s.muted.length)));
    box.replaceChildren(el('span', { className: 'bz-ico', textContent: s.mute_until || (s.quiet_now && s.muted.length) ? '🔕' : '🔔' }),
      el('span', { className: 'bz-txt', textContent: status(s) }), el('span', { className: 'bz-btns' }, ...muteBtns(s)),
      el('a', { href: '#/settings', className: 'small', textContent: 'Buzzer settings' }));
  }

  // board checkboxes (none ticked: 'none' text says what that means)
  function boardPick(keys, onChange) {
    const s = S();
    return el('div', { className: 'bz-boards' }, ...((s && s.boards) || []).map((b) => el('label', {},
      el('input', { type: 'checkbox', checked: keys.includes(b.key), onchange: (e) => {
        const k = e.target.checked ? [...new Set([...keys, b.key])] : keys.filter((x) => x !== b.key);
        keys.splice(0, keys.length, ...k);
        if (onChange) onChange(keys);
      } }), el('span', { textContent: b.name }))));
  }
  // the picker: which sound, how loud, on which boards, and ▶ to try it. Edits o in place.
  function picker(o, opt = {}) {
    const s = S();
    if (!s) return el('p', { className: 'muted small', textContent: 'Sounds: waiting for the Pi…' });
    o.sound_on = o.sound_on && o.sound_on.length ? [...o.sound_on] : ['hub'];
    o.sound_vol = o.sound_vol || 0;
    const sel = el('select', { 'aria-label': 'Sound', onchange: (e) => { o.sound = e.target.value || null; draw(); if (opt.onChange) opt.onChange(o); } },
      el('option', { value: '', textContent: 'no sound', selected: !o.sound }),
      ...s.presets.map((p) => el('option', { value: p.key, textContent: p.name, selected: o.sound === p.key })));
    const vol = el('select', { 'aria-label': 'Volume', onchange: (e) => { o.sound_vol = Number(e.target.value); if (opt.onChange) opt.onChange(o); } },
      ...s.loud.map((v) => el('option', { value: v, textContent: v ? `${v * 2} %` : "board's volume", selected: o.sound_vol === v })));
    const test = el('button', { type: 'button', className: 'ghost small', textContent: '▶ Try', title: 'Play it now on the first board ticked',
      onclick: () => o.sound && cmd({ cmd: 'sound_test', sound: o.sound, on: o.sound_on[0] || 'hub', vol: o.sound_vol }) });
    const more = el('div', { className: 'bz-more' });
    const wrap = el('div', { className: 'bz-pick' }, el('div', { className: 'bz-row' }, sel, vol, test), more);
    function draw() {
      vol.hidden = test.hidden = !o.sound;
      more.replaceChildren(...(o.sound ? [el('span', { className: 'muted small', textContent: 'Play it on:' }), boardPick(o.sound_on, () => opt.onChange && opt.onChange(o))] : []));
    }
    draw();
    return wrap;
  }

  // Settings: quiet hours and the sounds
  function settings() {
    const box = $b('#bz-card-body'), s = S();
    if (!box || !s) return;
    const sig = JSON.stringify([s.quiet, s.mute_until, s.muted, s.boards]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    const q = { ...s.quiet, boards: [...s.quiet.boards] };
    const timeIn = (k) => el('input', { type: 'time', value: q[k], 'aria-label': k === 'start' ? 'Quiet from' : 'Quiet until', onchange: (e) => { q[k] = e.target.value; } });
    const tryOn = { sound: 'chime', sound_on: ['hub'], sound_vol: 0 };
    box.replaceChildren(
      el('div', { className: 'bz-now' }, el('b', { textContent: status(s) }), el('span', { className: 'bz-btns' }, ...muteBtns(s))),
      el('h3', { textContent: 'Quiet hours' }),
      el('p', { className: 'muted small', textContent: "The boards you tick stop their own motion beeps in these hours (every day), then go back to how you set them. Nothing else changes: detection, alerts and History keep going." }),
      el('label', { className: 'bz-row' }, el('input', { type: 'checkbox', checked: q.on, onchange: (e) => { q.on = e.target.checked; } }), el('span', { textContent: 'Quiet hours on' })),
      el('div', { className: 'bz-row' }, el('span', { textContent: 'From' }), timeIn('start'), el('span', { textContent: 'until' }), timeIn('end')),
      el('div', { className: 'muted small', textContent: 'Which boards (none ticked = every board):' }), boardPick(q.boards),
      el('label', { className: 'bz-row' }, el('input', { type: 'checkbox', checked: q.alerts, onchange: (e) => { q.alerts = e.target.checked; } }),
        el('span', { textContent: 'Alert and walk sounds quiet too (phone and smart plug still work)' })),
      el('div', { className: 'bz-row' }, el('button', { type: 'button', textContent: 'Save quiet hours', onclick: () => { box.dataset.sig = ''; cmd({ cmd: 'quiet', quiet: q }); } })),
      el('h3', { textContent: 'Sounds for events' }),
      el('p', { className: 'muted small', textContent: 'Any alert (above: a place or a tripwire line) and any named walk (Log page → Walks) can play a sound on the boards you pick, e.g. a rising chime at your desk when someone comes up the stairs, a siren only for the Nancy-router line. Try them here:' }),
      picker(tryOn),
      el('p', { className: 'muted small', textContent: "A board's own motion beep (what it does by itself) is set per board below, under Buzzer; to keep it from beeping for lines you don't care about, switch its own beep off and make an alert on the lines you do care about, with a sound." }));
  }

  // a short summary for an alert row / a walk chip
  function summary(o) {
    if (!o || !o.sound) return '';
    return `${presetName(o.sound).split(' (')[0].toLowerCase()} on ${(o.sound_on || ['hub']).map(name).join(', ')}`;
  }

  window.Buzzer = { home, settings, picker, summary };
}());
