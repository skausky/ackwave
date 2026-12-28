// Pictures on the map: their real size, and lining one up without changing it. Pure
// functions (tools/test_planfit.js); map.js does the taps and the drawing.
// A plan whose size was set (p.scaled) keeps it when it is lined up: roofs in an aerial
// photo stick out past the walls, so corners tapped there once made a floor plan 15 % too big.
(function (root) {
  'use strict';
  const M_PER = { m: 1, cm: 0.01, mm: 0.001, ft: 0.3048, in: 0.0254 };
  const WORD = { "'": 'ft', '′': 'ft', '’': 'ft', feet: 'ft', foot: 'ft', ft: 'ft', '"': 'in', '″': 'in', '”': 'in', inches: 'in', inch: 'in', in: 'in',
    m: 'm', metre: 'm', metres: 'm', meter: 'm', meters: 'm', cm: 'cm', mm: 'mm' };
  // "6.57 m", "10 ft 6 in", "10'6\"", "320cm", "6,57": metres, or null. No unit: `unit` ('ft' or 'm')
  function parseLen(text, unit) {
    let s = String(text == null ? '' : text).trim().toLowerCase().replace(/''/g, '"').replace(/(\d),(\d)/g, '$1.$2');
    if (/^\d*\.?\d+$/.test(s)) s += unit === 'ft' ? ' ft' : ' m';
    let sum = 0, last = null;
    while (s) {
      const m = /^(\d*\.?\d+)\s*([a-z]+|['"′″’”])?\s*/.exec(s);
      if (!m) return null;
      const u = m[2] ? WORD[m[2]] : last === 'ft' ? 'in' : null;      // 10'6: the 6 is inches
      if (!u || (last !== null && !(last === 'ft' && u === 'in'))) return null;
      sum += parseFloat(m[1]) * M_PER[u];
      last = u;
      s = s.slice(m[0].length);
    }
    return sum > 0 && Number.isFinite(sum) ? sum : null;
  }
  // Two corners in the picture's pixels (a1, a2) and where they belong on the map (d1, d2, metres).
  // keep: metres per pixel to keep (its size is known), or null: the corners set it.
  // off: how much bigger the corners on the map say it is (0.15 = 15 %)
  function align(a1, a2, d1, d2, mppNow, keep) {
    const la = Math.hypot(a2[0] - a1[0], a2[1] - a1[1]), ld = Math.hypot(d2[0] - d1[0], d2[1] - d1[1]);
    if (!(la > 1 && ld > 0.05)) return null;
    const mpp = keep ? mppNow : ld / la;
    const rot = Math.atan2(d2[1] - d1[1], d2[0] - d1[0]) - Math.atan2(a2[1] - a1[1], a2[0] - a1[0]);
    const c = Math.cos(rot), s = Math.sin(rot);
    const am = [(a1[0] + a2[0]) / 2, (a1[1] + a2[1]) / 2], dm = [(d1[0] + d2[0]) / 2, (d1[1] + d2[1]) / 2];   // middle on middle
    return { rot: Math.atan2(s, c), mpp, x: dm[0] - (am[0] * c - am[1] * s) * mpp, y: dm[1] - (am[0] * s + am[1] * c) * mpp,
      off: ld / la / mppNow - 1 };
  }
  // What grows or shrinks with a picture around (ax, ay): the points standing on it
  function onPicture(p, pts) {
    const h = p.w * p.ih / p.iw, c = Math.cos(p.rot || 0), s = Math.sin(p.rot || 0);
    return pts.filter((q) => {
      const dx = q.x - p.x, dy = q.y - p.y, u = dx * c + dy * s, v = dy * c - dx * s;
      return u >= 0 && u <= p.w && v >= 0 && v <= h;
    });
  }
  const api = { parseLen, align, onPicture };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else root.AckPlan = api;
})(typeof window !== 'undefined' ? window : this);
