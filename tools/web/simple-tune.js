// Sensitivity, light and buzzer of one board or all of them, in one place (the simple app: a
// sensor's page, and "Adjust all" on Now and in Setup). Saved on the boards. The light and the buzzer both
// follow the board's one verdict, so they share its sensitivity.
(() => {
  'use strict';
  const LOOKS = [['strength', 'Stronger = brighter'], ['steady', 'Steady'], ['pulse', 'Pulse'], ['blink', 'Blink'],
    ['speed', 'Strobe: faster with more movement'], ['ping', 'Radar ping'], ['heart', 'Heartbeat'], ['heat', 'Heat: blue to orange'], ['rainbow', 'Rainbow'], ['candle', 'Candle']];
  const PRES = [['off', 'Off'], ['live', 'Live breathing'], ['breathe', 'Slow breathe'], ['glow', 'Dim glow'], ['steady', 'Steady'], ['blink', 'Short blink'], ['heart', 'Heartbeat'], ['rainbow', 'Slow rainbow'], ['candle', 'Candle']];
  const FX = ['speed', 'ping', 'heart', 'heat', 'rainbow', 'candle'];   // they need the firmware that has them: the hub's own
  const FLASH = 'Warning: this can flash up to 20 times a second. Flashing lights can trigger seizures in people with photosensitive epilepsy. Don\'t use it where they, or guests you haven\'t asked, can see it.';
  const SWATCH = [['#ff6000', 'Orange'], ['#ffffff', 'White'], ['#ff0070', 'Pink'], ['#00ff50', 'Mint'], ['#0050ff', 'Blue'], ['#a0ff00', 'Lime']];
  const LOW = 110, HIGH = 300, REC = 140;              // the threshold x100 a board takes (SENS); the firmware's
  const D = { sound: { mode: 'off', vol: 10, hz: 2700 }, led: { mode: 'status', bright: 40, pattern: 'strength', color: '#ff0000' }, pres: { pattern: 'live', color: '#00ff50' } };
  const parsePres = (line) => {
    const m = /^LEDPRES,(\w+),([0-9a-fA-F]{6})$/.exec(line || '');
    return m ? { on: true, pattern: m[1], color: `#${m[2].toLowerCase()}` } : { on: false };
  };
  // right = more sensitive, so the slider runs against the threshold
  const toX = (pos) => LOW + HIGH - pos, toPos = (x) => LOW + HIGH - x;
  const sensWord = (x) => (x === REC ? 'Recommended' : x < 125 ? 'Very high: expect false alarms' : x < REC ? 'High' : x <= 165 ? 'A little lower' : x <= 220 ? 'Low' : 'Very low: only big movement');
  // what several boards share: the value, or undefined when they differ
  const same = (vals) => (vals.length && vals.every((v) => v === vals[0]) ? vals[0] : undefined);

  function panel(keys) {                               // [the controls, live()]
    const A = window.Ack, { el, chips, field, cmd, toast } = A, all = keys.length > 1;
    const cfg = new Map(keys.map((k) => {
      const c = A.boardCfg(k), e = k === 'hub' ? null : ((A.slow.sat_settings || {})[k.slice(4)] || {}).LEDPRES;
      return [k, { ...c, sound: { ...D.sound, ...(c.sound || {}) }, led: { ...D.led, ...(c.led || {}) }, knownLed: !!c.led, knownSound: !!c.sound,
        sens: c.sens === 'default' ? REC : +c.sens, pres: k === 'hub' ? A.slow.ledpres || { on: false } : parsePres(e && (e.have || e.line)) }];
    }));
    const get = (f, ks = keys) => same(ks.map((k) => f(cfg.get(k))));
    // a board on older firmware than the hub's refuses the effects: say so instead of sending them
    const old = (v) => (FX.includes(v) ? keys.filter((k) => k !== 'hub' && (((A.slow.boards || []).find((b) => `sat:${b.mac}` === k) || {}).build || { differs: true }).differs) : []);
    const canShow = (v) => { const o = old(v); if (o.length) toast(`Update ${A.list(o.map(A.nameOf))} first: press BOOT 3 times on the board, near the hub`, true); return !o.length; };
    const withBuzzer = keys.filter((k) => cfg.get(k).buzzer !== false);
    // one change to every board here, each keeping its other settings
    async function send(ks, make, keep) {
      const bad = [];
      for (const k of ks) {
        const to = k === 'hub' ? {} : { board: k.slice(4) };
        if (await cmd({ ...make(cfg.get(k)), ...to }, all ? 'silent' : undefined)) keep(cfg.get(k)); else bad.push(A.nameOf(k));
      }
      if (all) toast(bad.length ? `Not changed: ${A.list(bad)}` : `Saved for ${ks.length} boards`, bad.length > 0);
      return bad.length < ks.length;
    }
    const sound = (x) => send(withBuzzer, (c) => ({ cmd: 'sound', mode: c.sound.mode, vol: c.sound.vol, hz: c.sound.hz, ...x }), (c) => Object.assign(c.sound, x));
    const led = (x) => send(keys, (c) => ({ cmd: 'led', mode: c.led.mode, bright: c.led.bright, pattern: c.led.pattern, color: c.led.color, ...x }), (c) => Object.assign(c.led, x));
    const pres = (x) => send(keys, (c) => ({ cmd: 'ledpres', pattern: c.pres.on ? c.pres.pattern : D.pres.pattern, color: (c.pres.on && c.pres.color) || D.pres.color, ...x }),
      (c) => { c.pres = x.pattern === 'off' ? { on: false } : { on: true, pattern: c.pres.on ? c.pres.pattern : D.pres.pattern, color: (c.pres.on && c.pres.color) || D.pres.color, ...x }; });
    const slider = (label, min, max, step, val, say, done) => {
      const out = el('output', { textContent: val === undefined ? 'Different on each' : say(val) });
      const i = el('input', { type: 'range', min, max, step, value: val === undefined ? (min + max) / 2 : val, aria: { label } });
      i.oninput = () => { out.textContent = say(+i.value); };
      i.onchange = () => done(+i.value);
      return [el('div', { className: 'tune-s' }, i, out), i, out];
    };
    const colours = (label, cur, pick) => {
      const own = el('input', { type: 'color', value: cur || '#ffffff', aria: { label: `${label}: any colour` } });
      const mark = (v) => { for (const b of box.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.c === v)); own.value = v || '#ffffff'; };
      const take = async (v) => { const was = cur; cur = v; mark(v); if (!(await pick(v))) { cur = was; mark(was); } };
      const box = el('div', { className: 'swatches', aria: { role: 'group', label } }, ...SWATCH.map(([c, n]) => el('button', { type: 'button', className: 'swatch', title: n, dataset: { c }, style: `--c:${c}`, aria: { label: n }, onclick: () => take(c) })), own);
      own.onchange = () => take(own.value.toLowerCase());
      mark(cur);
      return box;
    };

    // how much each board sees now, against the point where it calls it movement
    const bars = new Map(keys.map((k) => [k, el('div', { className: 'tune-bar' }, el('i'), el('b'))]));
    const live = () => {
      for (const [k, b] of bars) {
        const s = ((A.slow && A.slow.bstates) || []).find((x) => x.key === k) || {}, v = Number(s.level) || 0;
        b.firstChild.style.width = `${Math.min(100, v * 50).toFixed(0)}%`;
        b.classList.toggle('over', s.state === 'moving' || v >= 1);
      }
    };
    const x0 = get((c) => c.sens);
    const [sBox, sIn, sOut] = slider('Sensitivity', LOW, HIGH, 5, x0 === undefined ? undefined : toPos(x0), (p) => sensWord(toX(p)),
      (p) => send(keys, () => ({ cmd: 'sens', x100: toX(p) === REC ? 'default' : toX(p) }), (c) => { c.sens = toX(p); }));
    const hz = slider('Pitch', 500, 6000, 100, get((c) => c.sound.hz, withBuzzer), (v) => `${v} Hz`, (v) => sound({ hz: v }))[0];
    const presNow = get((c) => (c.pres.on ? c.pres.pattern : 'off'));
    const presCol = field('Colour when someone is still', colours('Colour when someone is still', get((c) => (c.pres.on ? c.pres.color : D.pres.color)), (v) => pres({ color: v })));
    presCol.hidden = presNow === 'off';
    const lookNow = get((c) => c.led.pattern), flash = el('p', { className: 'warn-box', textContent: FLASH });
    flash.hidden = lookNow !== 'speed' && !keys.some((k) => cfg.get(k).led.pattern === 'speed');
    const kids = [
      el('h3', { textContent: 'Sensitivity' }),
      el('p', { className: 'note', textContent: 'Sets when a board says "movement". Its light, its buzzer and your alerts all follow that.' }),
      ...keys.map((k) => el('div', { className: 'tune-live' }, all ? el('span', { textContent: A.nameOf(k) }) : null, bars.get(k))),
      el('p', { className: 'note', textContent: 'Live: past the line it counts as movement. Walk around and watch.' }),
      sBox, el('div', { className: 'tune-ends note' }, el('span', { textContent: 'Fewer false alarms' }), el('span', { textContent: 'Catches more' })),
      el('button', { type: 'button', className: 'btn ghost', textContent: 'Use recommended', onclick: () => { sIn.value = toPos(REC); sOut.textContent = sensWord(REC); sIn.onchange(); } }),
      el('h3', { textContent: 'Light' }),
      field('Shows', chips([['status', 'Everything'], ['motion', 'Movement only'], ['off', 'Off']], get((c) => c.knownLed ? c.led.mode : null), (v) => led({ mode: v }), 'Light shows')),
      field('Colour for movement', colours('Colour for movement', get((c) => c.led.color), (v) => led({ color: v }))),
      field('How movement looks', chips(LOOKS, lookNow, async (v) => { const ok = canShow(v) && await led({ pattern: v }); if (ok) flash.hidden = v !== 'speed'; return ok; }, 'How movement looks')),
      flash,
      field('When someone is here but still', chips(PRES, presNow, async (v) => { const ok = canShow(v) && await pres({ pattern: v }); if (ok) presCol.hidden = v === 'off'; return ok; }, 'When someone is still')),
      presCol,
      field('Brightness', slider('Brightness', 1, 255, 1, get((c) => c.led.bright), (v) => `${Math.round(v / 2.55)}%`, (v) => led({ bright: v }))[0]),
      el('h3', { textContent: 'Buzzer' }),
      ...(!withBuzzer.length ? [el('p', { className: 'note', textContent: all ? 'No board here has a buzzer wired.' : 'This board has no buzzer wired.' })] : [
        field('On movement', chips([['off', 'Off'], ['beep', 'Beeps'], ['alarm', 'Alarm']], get((c) => c.knownSound ? c.sound.mode : null, withBuzzer), (v) => sound({ mode: v }), 'Buzzer')),
        withBuzzer.some((k) => cfg.get(k).held) ? el('p', { className: 'note', textContent: 'Saved, but quiet for now: buzzers are muted or in quiet hours.' }) : null,
        field('Volume', slider('Volume', 1, 50, 1, get((c) => c.sound.vol, withBuzzer), (v) => `${v * 2}%`, (v) => sound({ vol: v }))[0]),
        field('Pitch', hz),
        el('button', { type: 'button', className: 'btn ghost', style: 'margin-top:12px', textContent: 'Try the sound', onclick: () => send(withBuzzer, () => ({ cmd: 'sound', test: true }), () => {}) })])];
    return [kids.filter(Boolean), live];
  }
  function open() {                                    // every board that is heard, together
    const A = window.Ack, keys = A.now().filter((s) => s.state !== 'gone').map((s) => s.key);
    if (!keys.length) { A.toast('No boards heard yet', true); return; }
    const [kids, live] = panel(keys);
    A.sheet(keys.length > 1 ? 'All boards' : A.nameOf(keys[0]), [
      keys.length > 1 ? el0(A, 'p', 'A change here goes to every board. For just one, tap it under Sensors.') : null, ...kids].filter(Boolean), live);
  }
  const el0 = (A, tag, textContent) => A.el(tag, { className: 'note', textContent });
  window.SimpleTune = { panel, open, parsePres, toX, toPos, sensWord, same };
})();
