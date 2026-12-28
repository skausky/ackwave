// Board lights (Settings): each board's LED, motion in one colour and effect,
// presence (someone here, not moving) in another, on the boards you pick.
// Motion is the board's own LEDSET; presence is LEDPRES on the board, lit while
// the Pi says someone is here (PRES, presence.py). 'live' swells at the breathing
// rate the board itself hears; a dim glow while it hears none. Both are saved on the board.
(function () {
  'use strict';
  const MOTION_LOOKS = [['strength', 'Stronger = brighter'], ['steady', 'Steady'], ['pulse', 'Pulse'], ['blink', 'Blink']];
  const PRES_LOOKS = [['live', 'Live breathing'], ['breathe', 'Slow breathe'], ['glow', 'Dim glow'], ['steady', 'Steady'], ['blink', 'Short blink']];
  const PRES_DEFAULT = { pattern: 'live', color: '#00a0ff' };

  const parseLed = (line) => {
    const m = /^LEDSET,(status|motion|off),(\d+),(\w+),([0-9a-fA-F]{6})$/.exec(line || '');
    return m ? { mode: m[1], bright: +m[2], pattern: m[3], color: '#' + m[4].toLowerCase() } : null;
  };
  const parsePres = (line) => {
    if (line === 'LEDPRES,off') return { on: false };
    const m = /^LEDPRES,(\w+),([0-9a-fA-F]{6})$/.exec(line || '');
    return m ? { on: true, pattern: m[1], color: '#' + m[2].toLowerCase() } : null;
  };

  // every board: what its LED does now, as far as the Pi knows
  function boards(sl) {
    const out = [];
    for (const b of sl.bstates || []) {
      const mac = b.key.startsWith('sat:') ? b.key.slice(4) : null;
      let led, pres, note = '';
      if (!mac) {
        led = sl.led || null;
        pres = sl.ledpres || null;
        if (!pres) note = 'presence needs the new hub firmware';
        else if (sl.ledpres_refused) note = 'the hub refused it: flash the new firmware';
      } else {
        const ss = (sl.sat_settings || {})[mac] || {};
        led = parseLed(ss.LEDSET && (ss.LEDSET.have || ss.LEDSET.line));
        const e = ss.LEDPRES;
        pres = e ? parsePres(e.have || e.line) : { on: false };
        if (e && e.refused) note = 'refused: this board (or the hub) needs the new firmware';
        else if (e && e.line && e.state === 'pending') note = 'sending…';
        else if (e && e.state === 'failed') note = 'never confirmed: is the board heard?';
      }
      out.push({ key: b.key, mac, name: b.name, here: !!(b.presence && b.presence.here), moving: b.state === 'moving',
        gone: b.state === 'gone', led, pres, note });
    }
    return out;
  }

  function select(opts, cur, label, onpick) {
    const s = el('select', { 'aria-label': label });
    for (const [v, t] of opts) s.append(el('option', { value: v, textContent: t, selected: v === cur }));
    s.onchange = () => onpick(s.value);
    return s;
  }
  function colour(cur, label, onpick) {
    const c = el('input', { type: 'color', value: cur, 'aria-label': label });
    c.onchange = () => onpick(c.value);
    return c;
  }

  function row(b) {
    const base = b.mac ? { board: b.mac } : {};
    const led = b.led || { mode: 'status', bright: 40, pattern: 'strength', color: '#ff0000' };
    const sendLed = (ch) => cmd(Object.assign({ cmd: 'led', mode: led.mode, bright: led.bright, pattern: led.pattern, color: led.color }, base, ch));
    const pres = b.pres && b.pres.on ? b.pres : null;
    const sendPres = (ch) => cmd(Object.assign({ cmd: 'ledpres' }, base, pres || PRES_DEFAULT, ch));
    const off = b.led && b.led.mode === 'off';
    const now = b.gone ? 'not heard' : b.moving ? 'moving now' : b.here ? 'someone here' : 'nobody here';
    const sw = el('input', { type: 'checkbox', checked: !!pres, disabled: !b.pres && !b.mac });
    sw.onchange = () => sendPres(sw.checked ? {} : { pattern: 'off' });
    const swatch = (c, title, cls) => {
      const i = el('i', { className: `lt-dot ${cls || ''}`, title });
      if (i.style && i.style.setProperty) i.style.setProperty('--c', c);
      return i;
    };
    return el('div', { className: `lt-row${off ? ' off' : ''}` },
      el('div', { className: 'lt-name' },
        el('b', { textContent: b.name }),
        el('span', { className: `lt-now ${b.moving ? 'moving' : b.here ? 'here' : ''}` },
          swatch(b.moving ? led.color : pres && b.here ? pres.color : 'transparent', 'what its LED shows now', 'now'), now)),
      el('div', { className: 'lt-part' },
        el('span', { className: 'lt-label', textContent: 'Motion' }),
        off ? el('span', { className: 'muted small', textContent: 'LED off (Advanced)' })
          : el('span', { className: 'lt-ctl' }, colour(led.color, `${b.name}: motion colour`, (v) => sendLed({ color: v })),
            select(MOTION_LOOKS, led.pattern, `${b.name}: how motion looks`, (v) => sendLed({ pattern: v })))),
      el('div', { className: 'lt-part' },
        el('label', { className: 'switch inline lt-label' }, sw, el('span', { className: 'track' }, el('span', { className: 'knob' })),
          el('span', { textContent: 'Presence' })),
        pres ? el('span', { className: 'lt-ctl' }, colour(pres.color, `${b.name}: presence colour`, (v) => sendPres({ color: v })),
          select(PRES_LOOKS, pres.pattern, `${b.name}: how presence looks`, (v) => sendPres({ pattern: v })))
          : el('span', { className: 'muted small', textContent: b.note || 'off' })),
      pres && b.note ? el('div', { className: 'lt-note small warn', textContent: b.note }) : null);
  }

  function settings() {
    const box = document.getElementById('lt-body');
    if (!box || !slow) return;
    if (box.contains(document.activeElement) && document.activeElement.tagName !== 'BUTTON') return;   // picking a colour
    const list = boards(slow);
    const sig = JSON.stringify(list);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(...(list.length ? list.map(row) : [el('p', { className: 'muted small', textContent: 'Waiting for the boards…' })]));
  }

  window.Lights = { settings, parsePres };
}());
