#!/usr/bin/env python3
"""Where a device is, from how long its answer takes (time of flight).

    python3 tof.py LOG [LOG ...] --map sessions/map.json [--hub MAC]

LOG: what the hub printed after TOF,<minutes> was sent to it and the other boards (the
dashboard's Settings, "Measure distances", does this and shows the answer by itself).
Each board hears another board's poke and then the device's ACK. The time between them is

    fixed parts  +  (poker to device + device to listener - poker to listener) / c

The fixed parts (the frames, the device's own turnaround, about 10 us) are the same for every
poker and listener, so they are solved for. Each poker-listener pair then puts the device on an
ellipse, and the ellipses cross at it. No walking, and how loud the device is doesn't matter.

The radio stamps whole microseconds, 300 m of light. That is no obstacle: the poker's clock and
the listener's drift past each other, so the average over N pokes is right to about
0.41 us / sqrt(N): 60 000 pokes (10 minutes at 100/s), half a metre of path or less.

Whether the S3's stamp is that clean is what the check is for: your boards poke each other too,
and their spots are known. Nothing is told about a device unless the boards' own answers fit
their spots (check). Reads files only; nothing here changes the map.

TOFRAW lines carry the radio's whole header: raw() looks in its reserved words for a clock that
runs faster than the microsecond one (Tschirschnitz et al., WiSec 2026, found one on the C3).
"""
import argparse
import json
import math
import sys

import numpy as np

C = 299.792458                   # m per us
MIN_N = 5000                     # pokes on a pair before it counts
SYS_M = 1.0                      # m of path: walls and the radio itself, beyond the average's own scatter
GOOD_M = 2.0                     # the boards' own answers must fit their spots this well
MIN_LINKS = 4                    # pairs for a spot: x, y and the fixed part are solved, one left to check with
CUT = 6.0                        # the likely spots: misfit within this of the best (as localize.py)
STEP = 0.25


class Totals:
    """The boards' TOFS lines: running totals per (listener, poker, target). A board that starts
    again counts from zero: what it had before is kept and added to."""

    def __init__(self):
        self.now, self.before = {}, {}

    def feed(self, line):
        f = line.strip().split(',')
        if f[0] != 'TOFS' or len(f) != 9 or not all(len(m) == 17 for m in f[1:4]):
            return False
        try:
            n, us, us2, _rp, ra = (int(v) for v in f[4:])
        except ValueError:                       # a line cut in half
            return False
        if not n or us < 0 or us2 < 0 or not 20 <= us / n <= 200 or us2 / n < (us / n) ** 2 * 0.999:
            return False                         # not what a board counts
        k, e = tuple(m.lower() for m in f[1:4]), dict(n=n, us=us, us2=us2, rssi=n * ra)
        old = self.now.get(k)
        if old and n < old['n']:
            b = self.before.setdefault(k, dict.fromkeys(old, 0))
            for q in b:
                b[q] += old[q]
        self.now[k] = e
        return True

    def got(self):
        return {k: {q: v + self.before.get(k, {}).get(q, 0) for q, v in e.items()} for k, e in self.now.items()}


def parse(lines, listener=None):
    """{(listener, poker, target): dict(n, us, us2, rssi)} summed, and [(target, poke bytes, ack bytes)]."""
    got, raw, tot = {}, [], Totals()
    for ln in lines:
        if tot.feed(ln):
            continue
        f = ln.strip().split(',')
        try:
            if f[0] == 'ME' and len(f) == 2:
                listener = f[1].lower()
            elif f[0] == 'TOF' and len(f) == 11 and listener:
                n, us, us2 = int(f[3]), int(f[4]), int(f[5])
                e = got.setdefault((listener, f[1].lower(), f[2].lower()), dict(n=0, us=0, us2=0, rssi=0))
                e['n'] += n
                e['us'] += us
                e['us2'] += us2
                e['rssi'] += n * int(f[10])
            elif f[0] == 'TOFRAW' and len(f) == 4:
                a, b = bytes.fromhex(f[2]), bytes.fromhex(f[3])
                if len(a) == len(b) and len(a) % 4 == 0 and a:
                    raw.append((f[1].lower(), a, b))
        except ValueError:                       # a line cut in half
            continue
    for k, t in tot.got().items():
        e = got.setdefault(k, dict.fromkeys(t, 0))
        for q in t:
            e[q] += t[q]
    return got, raw


def spots(layout, hub=None, macs=()):
    """{mac: (x, y, z)} of everything you placed. hub: its MAC (else the one board heard that isn't in the map)."""
    fh, hf = layout.get('floor_h') or 3.0, layout.get('hub_floor') or 1
    out = {}
    for n in layout.get('nodes', []):
        if n.get('placed') and n.get('key') and n['key'] != 'light':
            out[n['key'].split(':', 1)[1].lower() if n['key'].startswith(('sat:', 'r:')) else n['key'].lower()] = \
                (float(n['x']), float(n['y']), ((n.get('floor') or hf) - 1) * fh)
    left = sorted({m for m in macs if m not in out})
    hub = (hub or (left[0] if len(left) == 1 else '')).lower()
    if hub:
        out[hub] = (0.0, 0.0, (hf - 1) * fh)
    return out


def links(got, at, target):
    """[(poker spot, listener spot, metres measured, their scatter)] for one target."""
    out = []
    for (li, po, ta), e in got.items():
        if ta != target or li not in at or po not in at or e['n'] < MIN_N or target in (li, po):
            continue
        mean = e['us'] / e['n']
        var = max(1 / 12, e['us2'] / e['n'] - mean * mean)
        out.append((at[po], at[li], mean * C, math.sqrt(var / e['n']) * C))
    return out


def _path(p, q, x, y, z):
    leg = lambda s: np.sqrt((x - s[0]) ** 2 + (y - s[1]) ** 2 + (z - s[2]) ** 2)
    return leg(p) + leg(q) - math.dist(p, q)


def misfit(ls, x, y, z, sys_m=SYS_M):
    """How badly the target at x, y explains its links, the fixed part solved: (misfit, residuals in m)."""
    w = np.array([1 / (s * s + sys_m * sys_m) for *_a, s in ls])
    r = np.array([m - _path(p, q, x, y, z) for p, q, m, _s in ls])
    wx = w.reshape((-1,) + (1,) * (r.ndim - 1))
    r = r - (wx * r).sum(0) / w.sum()
    return (wx * r * r).sum(0), r


def solve(ls, box, z=0.0, sys_m=SYS_M):
    """dict(x, y, err_m, links) or None. box: dict(x, y, w, h) it is searched in."""
    if len(ls) < MIN_LINKS:
        return None
    gx, gy = np.meshgrid(np.arange(box['x'] + STEP / 2, box['x'] + box['w'], STEP),
                         np.arange(box['y'] + STEP / 2, box['y'] + box['h'], STEP))
    J, _r = misfit(ls, gx, gy, z, sys_m)
    i = np.unravel_index(int(J.argmin()), J.shape)
    p = np.where(J - J[i] < CUT, np.exp(-(J - J[i]) / 2), 0.0)
    p /= p.sum()
    x, y = float((p * gx).sum()), float((p * gy).sum())
    return dict(x=round(x, 2), y=round(y, 2), links=len(ls),
                err_m=round(max(0.3, float(np.sqrt((p * ((gx - x) ** 2 + (gy - y) ** 2)).sum()))), 2))


def check(got, at):
    """The targets whose spot is known: how far each answer is from what the map says.
    dict(rows=[dict(key, links, rms)], rms, sys_m) or None when nothing can be checked."""
    rows, sq, dof = [], 0.0, 0
    for t in sorted({k[2] for k in got}):
        ls = links(got, at, t) if t in at else []
        if len(ls) < 2:
            continue
        _j, r = misfit(ls, *at[t])
        s = float((r ** 2).sum())
        rows.append(dict(key=t, links=len(ls), rms=round(math.sqrt(s / (len(ls) - 1)), 2)))
        sq, dof = sq + s, dof + len(ls) - 1
    if not rows:
        return None
    rms = math.sqrt(sq / dof)
    return dict(rows=rows, rms=round(rms, 2), ok=rms <= GOOD_M and dof >= 3, sys_m=max(0.3, rms), checks=dof)


def raw(rows):
    """Reserved words of the radio header that run in step with its microsecond stamp but faster:
    [dict(word, per_us, scatter_ns)], best first. The stamp is found by itself: poke to ACK it
    grows by some tens, the same every time to within 1."""
    if len(rows) < 30:
        return []
    A = np.array([np.frombuffer(a, '<u4') for _t, a, _b in rows], np.int64)
    B = np.array([np.frombuffer(b, '<u4') for _t, _a, b in rows], np.int64)
    D = (B - A) % 2 ** 32
    us = [w for w in range(D.shape[1]) if 20 <= np.median(D[:, w]) <= 200 and np.ptp(D[:, w]) <= 3
          and len(np.unique(A[:, w])) > len(A) // 2]
    out = []
    for u in us[:1]:
        for w in range(D.shape[1]):
            d = D[:, w]
            k = float(np.median(d) / np.median(D[:, u]))
            if w == u or k < 2 or len(np.unique(A[:, w])) <= len(A) // 2:
                continue
            sd = float(np.median(np.abs(d - np.median(d)))) * 1.48 / k * 1000
            if sd < 400:                         # the microsecond stamp's own is about this
                out.append(dict(word=w, per_us=round(k, 2), scatter_ns=round(sd, 1)))
    return sorted(out, key=lambda r: r['scatter_ns'])


def report(got, rows, layout, hub=None):
    at = spots(layout, hub, {m for k in got for m in k[:2]})
    hf, fh = layout.get('hub_floor') or 1, layout.get('floor_h') or 3.0
    c = check(got, at)
    out = [f"{len({k[0] for k in got})} listening, {len({k[1] for k in got})} poking, {len({k[2] for k in got})} poked, "
           f"{sum(e['n'] for e in got.values())} answers timed"]
    for r in raw(rows):
        out.append(f"finer clock: header word {r['word']}, about {r['per_us']} ticks a us, scatter {r['scatter_ns']} ns")
    if rows and not raw(rows):
        out.append('finer clock: none found in the radio header; the averaged microseconds are used')
    if c is None:
        return out + ['check: not possible yet: the boards must be placed on the map and poke each other '
                      f'(at least {MIN_N} answers a pair)'], {}
    out += [f"check: {r['key']}: its answers are {r['rms']} m from its spot on the map ({r['links']} pairs)" for r in c['rows']]
    if not c['ok']:
        return out + [f"check: {c['rms']} m over {c['checks']} comparisons: not good enough (needs {GOOD_M} m and 3 or more), so no device is placed"], {}
    out.append(f"check: {c['rms']} m of path: good")
    zones = [z for z in layout.get('zones', []) if z.get('w') and z.get('h')]
    z = next((z for z in zones if z.get('watch')), None)
    if z is None:
        return out + ['no watched area on the map: draw it first, devices are looked for inside it'], {}
    floors = {n['key'].split(':', 1)[-1].lower() if n['key'].startswith('r:') else n['key'].lower(): n.get('floor') for n in layout.get('nodes', []) if n.get('key')}
    found = {}
    for t in sorted({k[2] for k in got} - set(at)):
        ls = links(got, at, t)
        g = solve(ls, z, ((floors.get(t) or hf) - 1) * fh, c['sys_m'])
        if g:
            found[t] = g
            out.append(f"{t}: x {g['x']}, y {g['y']}, within {g['err_m']} m ({g['links']} pairs)")
        else:
            out.append(f'{t}: {len(ls)} pairs, {MIN_LINKS} needed')
    return out, found


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('log', nargs='+')
    ap.add_argument('--map', required=True)
    ap.add_argument('--hub', help="the hub's MAC, when it can't be told from the logs")
    a = ap.parse_args()
    got, rows = {}, []
    for path in a.log:
        with open(path, errors='replace') as f:
            g, r = parse(f)
        rows += r
        for k, e in g.items():
            o = got.setdefault(k, dict.fromkeys(e, 0))
            for q in e:
                o[q] += e[q]
    with open(a.map) as f:
        layout = json.load(f)
    if not got:
        sys.exit('No TOF lines: was TOF,<minutes> sent to the boards, and do they poke each other?')
    print('\n'.join(report(got, rows, layout, a.hub)[0]))


if __name__ == '__main__':
    main()
