// Lengths as people type them, and lining a picture up without changing its size
const assert = require('assert');
const { parseLen, align, onPicture } = require('./web/planfit.js');
const near = (a, b, e = 1e-6) => assert(a !== null && Math.abs(a - b) < e, `${a} is not ${b}`);
for (const [t, u, m] of [['6.57 m', 'ft', 6.57], ['6,57m', 'ft', 6.57], ['10', 'ft', 3.048], ['10', 'm', 10], ["10'6\"", 'm', 3.2004], ['10 ft 6 in', 'm', 3.2004],
  ["10' 6", 'm', 3.2004], ['320cm', 'ft', 3.2], ['1 metre', 'ft', 1], ['126 in', 'm', 3.2004], ['.5 m', 'ft', 0.5], ["10''", 'm', 0.254]]) near(parseLen(t, u), m);
for (const t of ['', null, 'abc', '-3', '0', '3 miles', '10 m 6 in', '6 in 10 ft', '1 2 3', 'm', '1e9999']) assert.strictEqual(parseLen(t, 'ft'), null, `took ${t}`);
// a 1000 px plan at 1 cm a pixel, lined up on roof corners 15 % further apart
const a1 = [100, 100], a2 = [800, 100], d1 = [5, 5], d2 = [5, 5 + 7 * 1.15];
const k = align(a1, a2, d1, d2, 0.01, true), z = align(a1, a2, d1, d2, 0.01, false);
near(k.mpp, 0.01); near(k.off, 0.15); near(k.rot, Math.PI / 2); near(z.mpp, 0.0115);
const at = (r, p) => [r.x + (p[0] * Math.cos(r.rot) - p[1] * Math.sin(r.rot)) * r.mpp, r.y + (p[0] * Math.sin(r.rot) + p[1] * Math.cos(r.rot)) * r.mpp];
near(at(k, a1)[1], 5 + 7 * 0.075); near(at(k, a2)[1], 5 + 7 * 1.075); near(at(k, a1)[0], 5);       // the same overhang at both ends
near(at(z, a1)[1], 5); near(at(z, a2)[1], 5 + 7 * 1.15);
assert.strictEqual(align(a1, a1, d1, d2, 0.01, true), null);
const p = { x: 0, y: 0, w: 10, iw: 1000, ih: 500, rot: Math.PI / 2 };       // turned: it covers x -5..0, y 0..10
assert.deepStrictEqual(onPicture(p, [{ x: -1, y: 1, n: 1 }, { x: 1, y: 1, n: 2 }, { x: -4, y: 9, n: 3 }, { x: -6, y: 1, n: 4 }]).map((q) => q.n), [1, 3]);
console.log('PLAN TESTS PASSED');
