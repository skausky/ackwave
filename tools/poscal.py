"""The heat map corrected by your own walk-check taps.

The tracker's model of a link (track.sensitivity) is a clean ellipse. A real one is
bent by walls, furniture and reflections, always the same way for the same house. Each
walk-check tap (sessions/walks.jsonl) says what every link read with you at a known
spot, so the difference between the model and the house can be learned and kept:

  a tap at x, link k:   level_k = g * S_k(x) + e_k     (g: how much you moved, solved)
  the correction:       S'_k(p) = S_k(p) + sum w(p, x) g e_k / (sum w(p, x) g^2 + PRIOR)

w falls off over REACH metres, so a spot nobody tapped keeps the plain model, and one
tap is only half believed. It teaches the space you walked in, and nothing beyond it.

Used only when it earns it: check() hides every tap near the one being tested (within
HIDE_M or HIDE_S, so a tap's twin can't answer for it) and places it from the rest.
Worse, or not clearly better, than the plain model: not used.

    python3 poscal.py SESSIONS_FOLDER      # what it would do for this house (reads only)
"""
import json
import math
import os
import sys

import numpy as np

from track import End, G0, SIG0, SIG1, WG, sensitivity

REACH = 1.2           # m: how far a tap's correction reaches (one sigma)
PRIOR = 1.5           # a tap at vigour g counts g^2 against this
MIN_TAPS = 20         # fewer: not tried
MAX_TAPS = 150        # the newest this many (a fit takes seconds on the Pi, beside the tracker)
KEEP_DAYS = 60        # older taps no longer count
MOVED_M = 0.5         # a link end moved more than this since the tap: the tap says nothing of that link now
HIDE_M, HIDE_S = 0.75, 5.0
GAIN_MIN = 0.15       # the held-out median error must fall by at least this share
G_MIN, G_MAX = 0.3, 4.0


def ends_view(links):
    """{link key: [ax, ay, nx, ny]}: where a link's ends are (saved with a tap)."""
    out = {}
    for ln in links:
        a, n = ln['ends'][0]
        out[ln['key']] = [round(v, 2) for v in (a.x, a.y, n.x, n.y)]
    return out


def _excess(level, base):
    """As Tracker.excess: a level above the link's own idle one."""
    return max(0.0, level - base) / max(0.3, 1 - base)


class PosCal:
    """fit(taps, links) learns; correct() is asked by the tracker for every link's grid."""

    def __init__(self, lam=0.125):
        self.lam, self.version, self.on = lam, 0, False
        self.by, self.report = {}, dict(taps=0, on=False, why='no taps yet')

    def _rows(self, taps, links):
        """The usable taps: [dict(t, x, y, a {key: excess})], ends that moved left out."""
        now = ends_view(links)
        lows = {}
        for r in taps:
            for k, v in r['links'].items():
                lows.setdefault(k, []).append(v)
        lows = {k: float(np.quantile(v, 0.1)) for k, v in lows.items()}   # older taps have no idle level: their own low
        rows = []
        for r in taps:
            was, base, a = r.get('ends') or {}, r.get('base') or {}, {}
            for k, v in r['links'].items():
                if k not in now:
                    continue
                e = was.get(k)
                if e and math.dist(e[:2], now[k][:2]) > MOVED_M:   # the board's end: the far one may only be placed better now
                    continue
                a[k] = _excess(v, base.get(k, lows[k]))
            if len(a) >= 3 and max(a.values()) >= 0.3:
                rows.append(dict(t=r['t'], x=r['x'], y=r['y'], a=a))
        return rows

    def _learn(self, rows, ends):
        """{key: arrays x, y, g, e}: each tap's miss on each link."""
        if not rows:
            return {}
        X, Y = np.array([r['x'] for r in rows]), np.array([r['y'] for r in rows])
        S = {k: np.mean([sensitivity(X, Y, a, n, self.lam) for a, n in e], axis=0) for k, e in ends.items()}
        by = {}
        for i, r in enumerate(rows):
            ks = list(r['a'])
            s, a = np.array([S[k][i] for k in ks]), np.array([r['a'][k] for k in ks])
            w = 1 / (SIG0 + SIG1 * a) ** 2
            g = float(np.clip((G0 * WG + (w * a) @ s) / (WG + (w * s) @ s), G_MIN, G_MAX))
            for k, sk, ak in zip(ks, s, a):
                by.setdefault(k, []).append((r['x'], r['y'], g, ak - g * sk))
        return {k: np.array(v).T for k, v in by.items()}

    @staticmethod
    def _apply(by, key, px, py, s):
        m = by.get(key)
        if m is None:
            return s
        sh = np.shape(px)
        p, q = np.ravel(px)[:, None], np.ravel(py)[:, None]
        w = np.exp(-((p - m[0]) ** 2 + (q - m[1]) ** 2) / (2 * REACH ** 2))
        d = (w @ (m[2] * m[3])) / (w @ m[2] ** 2 + PRIOR)
        return np.clip(s + d.reshape(sh), 0.0, 1.5)

    def correct(self, key, px, py, s):
        return self._apply(self.by, key, px, py, s) if self.on else s

    def _place(self, row, grid, S, by):
        PX, PY = grid
        ks = list(row['a'])
        M = np.stack([self._apply(by, k, PX, PY, S[k]) for k in ks])
        a = np.array([row['a'][k] for k in ks])
        w = 1 / (SIG0 + SIG1 * a) ** 2
        g = np.maximum(0, (G0 * WG + (w * a) @ M) / (WG + (w[:, None] * M * M).sum(0)))
        R = (g - G0) ** 2 * WG + (w[:, None] * (a[:, None] - g * M) ** 2).sum(0)
        p = np.exp(-(R - R.min()) / 2)
        i = int(np.argmin(R))
        near = np.hypot(PX - PX[i], PY - PY[i]) <= 1.2          # the peak's own hill, as the tracker's dot
        p = p * near / (p * near).sum()
        return float(p @ PX), float(p @ PY)

    def check(self, rows, ends):
        """(plain errors, corrected errors), each tap placed without the ones near it."""
        xs, ys = [r['x'] for r in rows], [r['y'] for r in rows]
        for e in ends.values():
            xs += [p.x for pair in e for p in pair]
            ys += [p.y for pair in e for p in pair]
        cs = max(0.5, math.sqrt((max(xs) - min(xs) + 2) * (max(ys) - min(ys) + 2) / 2500))   # a big map: coarser, never slow
        PX, PY = (v.ravel() for v in np.meshgrid(np.arange(min(xs) - 1, max(xs) + 1, cs), np.arange(min(ys) - 1, max(ys) + 1, cs)))
        S = {k: np.mean([sensitivity(PX, PY, a, n, self.lam) for a, n in e], axis=0) for k, e in ends.items()}
        plain, corr = [], []
        for r in rows:
            rest = [q for q in rows if math.dist((q['x'], q['y']), (r['x'], r['y'])) > HIDE_M and abs(q['t'] - r['t']) > HIDE_S]
            for out, by in ((plain, {}), (corr, self._learn(rest, ends))):
                out.append(math.dist(self._place(r, (PX, PY), S, by), (r['x'], r['y'])))
        return plain, corr

    def fit(self, taps, links, now=None):
        """taps: walks.jsonl rows; links: Dashboard._track_links()'s. Returns the report."""
        ends = {ln['key']: ln['ends'] for ln in links}
        if now is not None:
            taps = [r for r in taps if now - r.get('t', 0) <= KEEP_DAYS * 86400]
        rows = self._rows([r for r in taps if r.get('links')][-MAX_TAPS:], links)
        self.version += 1
        self.on, self.by = False, {}
        rep = dict(taps=len(rows), on=False)
        if len(rows) < MIN_TAPS:
            rep['why'] = f'{len(rows)} usable taps, {MIN_TAPS} needed'
        else:
            plain, corr = self.check(rows, ends)
            a, b = float(np.median(plain)), float(np.median(corr))
            rep.update(plain_m=round(a, 2), corrected_m=round(b, 2),
                       plain_80=round(float(np.quantile(plain, 0.8)), 2), corrected_80=round(float(np.quantile(corr, 0.8)), 2))
            if b <= (1 - GAIN_MIN) * a and rep['corrected_80'] <= rep['plain_80']:
                self.by, self.on, rep['on'] = self._learn(rows, ends), True, True
                rep['why'] = f'held-out taps: {a:.1f} m off before, {b:.1f} m after'
            else:
                rep['why'] = f'not clearly better on held-out taps ({a:.1f} m plain, {b:.1f} m corrected): not used'
        self.report = rep
        return rep


def main(folder):
    """The held-out check on a sessions folder, from the ends each tap was saved with."""
    taps = []
    with open(os.path.join(folder, 'walks.jsonl')) as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get('links'):
                taps.append(r)
    last = {}
    for r in taps:
        last.update(r.get('ends') or {})
    if not last:
        sys.exit(f'{len(taps)} taps, but none saved with its link ends: they were made before this version. '
                 'Do a new walk check, or let the dashboard fit them (it knows the map).')
    links = [dict(key=k, ends=[(End(*e[:2]), End(*e[2:]))]) for k, e in last.items()]
    print(json.dumps(PosCal().fit(taps, links), indent=1))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
