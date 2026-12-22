"""poscal.py: walk-check taps correct a bent house, are refused when they don't help, and never reach past where you walked."""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from poscal import PosCal, ends_view  # noqa: E402
from track import End, Tracker, sensitivity  # noqa: E402

P = [(0, 0), (12, 0), (0, 9), (12, 9), (6, 4.5)]
PAIRS = [(i, j) for i in range(5) for j in range(5) if i != j]
LINKS = [dict(key=f'{i}>{j}', end_keys=(str(i), str(j)), ends=[(End(*P[i]), End(*P[j]))]) for i, j in PAIRS]


def house(seed, bend):
    """level of every link with someone at (x, y): the model, bent by a smooth field of its own."""
    r = np.random.default_rng(seed)
    f = {}
    for i, j in PAIRS:
        f.setdefault((min(i, j), max(i, j)), (r.normal(0, 1 / 1.5, 2), r.uniform(0, 6.28)))

    def at(x, y, g):
        out = {}
        for i, j in PAIRS:
            k, ph = f[(min(i, j), max(i, j))]
            s = float(sensitivity(np.array([x]), np.array([y]), End(*P[i]), End(*P[j]), 0.125)[0])
            out[f'{i}>{j}'] = 0.1 + g * s * math.exp(bend * 1.4 * math.cos(k[0] * x + k[1] * y + ph)) + abs(r.normal(0, 0.05))
        return out
    return at, r


def taps(at, r, n, lie=False):
    out = []
    for i in range(n):
        x, y = r.uniform(1, 11), r.uniform(1, 8)
        lv = at(x, y, r.uniform(1, 2.4))
        if lie:
            x, y = r.uniform(1, 11), r.uniform(1, 8)
        out.append(dict(t=i * 8.0, x=x, y=y, links=lv, base={k: 0.1 for k in lv}, ends=ends_view(LINKS)))
    return out


def main():
    at, r = house(1, 1.0)
    T = taps(at, r, 80)
    c = PosCal()
    rep = c.fit(T, LINKS)
    assert rep['on'] and rep['corrected_m'] < 0.85 * rep['plain_m'], rep

    # far from every tap: the plain model, untouched
    px, py = np.array([40.0]), np.array([40.0])
    assert abs(c.correct('0>1', px, py, np.array([0.3]))[0] - 0.3) < 1e-9

    # taps in the wrong places: refused, and then nothing is corrected
    bad = PosCal()
    rep = bad.fit(taps(at, r, 80, lie=True), LINKS)
    assert not rep['on'] and bad.correct('0>1', px, py, np.array([0.3]))[0] == 0.3, rep

    # too few; and taps from before the boards moved
    assert not PosCal().fit(T[:10], LINKS)['on']
    moved = [dict(ln, ends=[(End(a.x + 2, a.y), End(n.x + 2, n.y)) for a, n in ln['ends']]) for ln in LINKS]
    assert PosCal().fit(T, moved)['taps'] == 0
    assert PosCal().fit(T, LINKS, now=1e9)['taps'] == 0      # and old ones

    # the tracker uses it, and picks up a new fit
    def track(cal):
        tr, t, errs = Tracker(), 1000.0, []
        tr.cal = cal
        rr = np.random.default_rng(5)
        for i in range(400):
            on = i >= 130
            x, y = 6 + 4 * math.cos(i / 25), 4.5 + 3 * math.sin(i / 17)
            lv = at(x, y, rr.uniform(1, 2.4)) if on else {ln['key']: 0.1 for ln in LINKS}
            tr.step([dict(ln, level=lv[ln['key']]) for ln in LINKS], t)
            t += 0.5
            if on and tr.people:
                errs.append(min(math.hypot(p.est['x'] - x, p.est['y'] - y) for p in tr.people))
        return float(np.median(errs))
    a, b = track(None), track(c)
    assert b < a, (a, b)
    print(f'poscal: ok (a bent house: {a:.2f} m -> {b:.2f} m)')


if __name__ == '__main__':
    main()
