// A photo of the house under the radar, at true scale, in three steps: upload, scale (two points
// you know the distance between) and line up (tap where two boards are on the photo). The
// photo is moved and turned to fit the boards, never the other way round: the tracking
// depends on where they are. Kept on the Pi with the layout (api/plan, api/map); the same
// picture layers as the console's Map page, which can do the rest.
(() => {
  'use strict';
  const A = window.Ack, R = window.SimpleMap, { el, ask, toast } = A, FT = 0.3048, IDS = ['p1', 'p2', 'p3', 'p4'];
  const plans = () => (R.layout && R.layout.plans) || [];
  const btn = (t, f, c = '') => el('button', { type: 'button', className: `btn ${c}`, textContent: t, onclick: f });

  // the photo with draggable marks; a magnifier while a finger covers the spot
  function board(bmp, want, changed) {
    const cv = el('canvas', { className: 'photo-cv', aria: { label: 'Your photo: tap to set a point' } }), pts = [];
    let hold = -1, g = null;
    const draw = () => {
      const W = cv.clientWidth, H = cv.clientHeight, d = Math.min(2, window.devicePixelRatio || 1), s = Math.min(W / bmp.width, H / bmp.height), x = cv.getContext('2d');
      if (!W) return;
      g = { s, ox: (W - bmp.width * s) / 2, oy: (H - bmp.height * s) / 2 };
      cv.width = W * d; cv.height = H * d; x.setTransform(d, 0, 0, d, 0, 0);
      x.drawImage(bmp, g.ox, g.oy, bmp.width * s, bmp.height * s);
      const P = pts.map((p) => [g.ox + p[0] * s, g.oy + p[1] * s]);
      for (const [c, w] of [['rgba(0,0,0,.7)', 5], ['#4fd6cf', 2]]) {
        x.strokeStyle = c; x.lineWidth = w;
        if (P.length === 2) { x.beginPath(); x.moveTo(...P[0]); x.lineTo(...P[1]); x.stroke(); }
        for (const [a, b] of P) { x.beginPath(); x.arc(a, b, 9, 0, 7); x.moveTo(a - 14, b); x.lineTo(a + 14, b); x.moveTo(a, b - 14); x.lineTo(a, b + 14); x.stroke(); }
      }
      x.font = '600 13px system-ui, sans-serif'; x.lineWidth = 4; x.strokeStyle = 'rgba(0,0,0,.8)'; x.fillStyle = '#fff';
      P.forEach(([a, b], i) => { x.strokeText(want[i], a + 14, b - 12); x.fillText(want[i], a + 14, b - 12); });
      if (hold >= 0) {
        const p = pts[hold], L = 110, left = P[hold][0] > W / 2, lx = left ? 8 : W - L - 8, z = Math.max(1.5, 3 * s);
        x.save(); x.beginPath(); x.rect(lx, 8, L, L); x.clip(); x.fillStyle = '#000'; x.fillRect(lx, 8, L, L);
        x.drawImage(bmp, lx + L / 2 - p[0] * z, 8 + L / 2 - p[1] * z, bmp.width * z, bmp.height * z);
        x.strokeStyle = '#4fd6cf'; x.lineWidth = 1.5; x.beginPath(); x.moveTo(lx + L / 2, 8); x.lineTo(lx + L / 2, 8 + L); x.moveTo(lx, 8 + L / 2); x.lineTo(lx + L, 8 + L / 2); x.stroke(); x.strokeRect(lx, 8, L, L); x.restore();
      }
    };
    const at = (e) => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left - g.ox) / g.s, (e.clientY - r.top - g.oy) / g.s].map((v, i) => Math.min(i ? bmp.height : bmp.width, Math.max(0, v))); };
    const put = (e) => { pts[hold] = at(e); draw(); changed(pts); };
    cv.onpointerdown = (e) => {
      if (!g) return;
      const p = at(e), d = pts.map((q) => Math.hypot(q[0] - p[0], q[1] - p[1]) * g.s), near = d.indexOf(Math.min(...d));
      hold = pts.length < want.length && !(d[near] < 24) ? pts.length : near;
      cv.setPointerCapture(e.pointerId); put(e);
    };
    cv.onpointermove = (e) => { if (hold >= 0) put(e); };
    cv.onpointerup = cv.onpointercancel = () => { hold = -1; draw(); };
    requestAnimationFrame(draw);
    return { cv, pts };
  }
  const size = (text) => { const v = parseFloat(String(text).replace(',', '.')); return v > 0 ? v * (R.unit === 'm' ? 1 : FT) : 0; };
  const unitName = () => (R.unit === 'm' ? 'metres' : 'feet');

  // ---------- step 1 ----------
  function open() {
    if (!R.layout) { toast('The map is still loading', true); return; }
    const file = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp' }), north = el('input', { type: 'checkbox', aria: { role: 'switch' } }), credit = el('input', { type: 'text', maxLength: 120, placeholder: 'Imagery © …' });
    const next = btn('Next', async () => {
      const f = file.files[0];
      if (!f) { toast('Pick a photo first', true); return; }
      next.disabled = true;
      try {                                           // made smaller here: plenty for a phone, quick on the Pi
        const full = await createImageBitmap(f), k = Math.min(1, 2400 / Math.max(full.width, full.height)), c = el('canvas', { width: Math.round(full.width * k), height: Math.round(full.height * k) });
        c.getContext('2d').drawImage(full, 0, 0, c.width, c.height);
        const blob = await new Promise((ok) => c.toBlob(ok, 'image/jpeg', 0.88));
        scale({ bmp: await createImageBitmap(blob), blob, name: f.name.replace(/\.[^.]+$/, '').slice(0, 64) || 'Photo', north: north.checked, credit: credit.value.trim() });
      } catch (e) { toast('That picture can\'t be read. Use a JPEG or PNG.', true); next.disabled = false; }
    });
    const bright = el('input', { type: 'range', min: 10, max: 100, value: Math.round(100 * R.dim), aria: { label: 'Photo brightness' }, oninput: (e) => { R.dim = +e.target.value / 100; } });
    A.sheet('House photo', [
      ...(plans().length ? [el('ul', { className: 'list', style: 'margin-top:14px' }, ...plans().map((p) => el('li', { className: 'item' }, el('b', { className: 'grow', textContent: p.name || p.id }),
        btn(p.hidden ? 'Show' : 'Hide', async () => { if (await R.save({ plans: plans().map((q) => (q.id === p.id ? { ...q, hidden: !q.hidden } : q)) }, ['plans'])) open(); }, 'ghost'),
        R.pics.has(p.id) ? btn('Line up', () => scale({ bmp: R.pics.get(p.id), old: p }), 'ghost') : null,
        btn('Remove', async () => {
          if (!await ask(`Remove ${p.name || 'this photo'}?`, 'It is deleted from the Pi.', 'Remove', true)) return;
          if (!await R.save({ plans: plans().filter((q) => q.id !== p.id) }, ['plans'])) return;
          R.pics.delete(p.id); await fetch(`api/plan?id=${p.id}`, { method: 'POST', headers: { 'X-Ackwave': '1' }, body: '' }).catch(() => null); open();
        }, 'danger')))), A.field('Photo brightness', bright)] : []),
      ...(plans().length < IDS.length ? [el('h3', { textContent: 'Step 1 of 3: pick a photo' }), el('p', { className: 'note', textContent: 'A photo from straight above, like a satellite picture, or a floor plan. It stays on your Pi.' }),
        A.field('Photo', file), el('label', { className: 'sw', style: 'margin-top:8px' }, el('span', { textContent: 'The top of the photo is north' }), north), A.field('Credit to show with it, if it needs one', credit), el('div', { className: 'btns end' }, next)] : [])]);
  }

  // ---------- step 2 ----------
  function scale(o) {
    const d = el('input', { type: 'text', inputMode: 'decimal', aria: { label: `Distance in ${unitName()}` } }), b = board(o.bmp, ['A', 'B'], () => upd());
    const next = btn('Next', () => { const [p, q] = b.pts; lineup({ ...o, mpp: size(d.value) / Math.hypot(p[0] - q[0], p[1] - q[1]) }); }), upd = () => { next.disabled = !(b.pts.length === 2 && size(d.value) && Math.hypot(b.pts[0][0] - b.pts[1][0], b.pts[0][1] - b.pts[1][1]) > 5); };
    d.oninput = upd; upd();
    A.sheet('House photo', [el('h3', { textContent: 'Step 2 of 3: scale' }), el('p', { className: 'note', textContent: 'Tap two points you know the distance between, as far apart as you can: the two ends of the house, or of a fence. Drag a point to move it.' }), b.cv,
      A.field(`Distance from A to B, in ${unitName()}`, d),
      el('div', { className: 'btns end' }, o.old ? btn('Keep its scale', () => lineup({ ...o, mpp: o.old.w / o.bmp.width }), 'ghost') : null, next)]);
  }

  // ---------- step 3 ----------
  function lineup(o) {
    const all = [...R.spots()].filter(([k]) => R.isBoard(k)), nm = ([k, p]) => (A.nameOf(k) === k ? p.name : A.nameOf(k)) || 'Board';
    let pair = [all[0], all[1]], best = -1;           // the two boards farthest apart turn it most exactly
    for (const a of all) for (const c of all) { const l = Math.hypot(a[1].x - c[1].x, a[1].y - c[1].y); if (l > best && a !== c) { best = l; pair = [a, c]; } }
    const note = el('p', { className: 'note', style: 'margin-top:10px' }), b = board(o.bmp, pair.map(nm), () => upd());
    const fit = () => {
      const [p, q] = b.pts, [P, Q] = pair.map((x) => x[1]), rot = Math.atan2(Q.y - P.y, Q.x - P.x) - Math.atan2(q[1] - p[1], q[0] - p[0]), c = Math.cos(rot), s = Math.sin(rot), mx = (p[0] + q[0]) / 2 * o.mpp, my = (p[1] + q[1]) / 2 * o.mpp;
      return { rot: Math.atan2(s, c), x: (P.x + Q.x) / 2 - (mx * c - my * s), y: (P.y + Q.y) / 2 - (mx * s + my * c), w: o.mpp * o.bmp.width };
    };
    const done = btn('Save', async () => {
      done.disabled = true;
      const id = o.old ? o.old.id : IDS.find((i) => !plans().some((p) => p.id === i)), p = { ...(o.old || { id, name: o.name, opacity: 1, hidden: false, ...(o.north ? { north: true } : {}), ...(o.credit ? { credit: o.credit } : {}) }), ...fit() };
      if (!o.old) {
        const r = await fetch(`api/plan?id=${id}`, { method: 'POST', headers: { 'X-Ackwave': '1' }, body: o.blob }).catch(() => null);
        if (!r || !r.ok) { toast('The Pi did not take the photo. Try again.', true); done.disabled = false; return; }
        R.pics.set(id, o.bmp);
      }
      if (await R.save({ plans: o.old ? plans().map((q) => (q.id === id ? p : q)) : [p, ...plans()] }, ['plans'])) A.closeSheet(); else done.disabled = false;
    });
    const upd = () => {
      done.disabled = b.pts.length < 2;
      if (b.pts.length < 2) { note.textContent = ''; return; }
      const there = Math.hypot(b.pts[0][0] - b.pts[1][0], b.pts[0][1] - b.pts[1][1]) * o.mpp, off = Math.abs(there - best);
      note.textContent = `On the photo they are ${R.len(there)} apart, on your map ${R.len(best)}.${off > Math.max(0.6, 0.15 * best) ? ' That doesn\'t match: check the two points, the scale, or where the boards are on the map.' : ' Good match.'}`;
    };
    upd();
    A.sheet('House photo', [el('h3', { textContent: 'Step 3 of 3: line up the boards' }), el('p', { className: 'note', textContent: `Tap where ${nm(pair[0])} is on the photo, then ${nm(pair[1])}. The photo is turned and moved to fit them.` }), b.cv, note, el('div', { className: 'btns end' }, btn('Back', () => scale(o), 'ghost'), done)]);
  }
  window.SimplePhoto = { open };
})();
