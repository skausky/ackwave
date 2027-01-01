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

The radio's documented stamp counts whole microseconds, 300 m of light. Its header also holds a 40 MHz
count (25 ns, 7.5 m; found on the S3 here, 2026-12-27), and the clocks drift past each other, so the
average over N pokes settles far below that: an ESP device answers on its own 1 us beat (0.29 us
of scatter), a router within 0.1 us.

The average isn't the best reading of it (2026-12-31): a board's answers fill one 1 us beat evenly,
a box whose edges say where it is several times more exactly than its middle, and a loud router's have
a tail of early ones. sharpen() fits that shape. A router's answers also come out a fixed time early or
late at each listener (14 m at the hub here); the two directions of a pair show it, and links() takes it
off. On this house the twelve timings of one router then agree within 0.1 m.

Whether the S3's stamp is that clean is what the check is for: your boards poke each other too,
and their spots are known. Nothing is told about a device unless the boards' own answers fit
their spots (check). Reads files only; nothing here changes the map.

TOFRAW lines carry the radio's whole header: raw() checks on them that the 25 ns count is there and
how much sharper it makes the times (Tschirschnitz et al., WiSec 2026, found one on the C3).
"""
import argparse
import json
import math
import sys

import numpy as np

C = 299.792458                   # m per us
TICKS = 40                       # the radio header's finer clock (csi_core.h tof_fine): 40 a us, 25 ns
MIN_N = 5000                     # pokes on a pair before its average counts
MIN_SHAPE = 1500                 # before its fitted shape does (sharpen)
SYS_M = 1.0                      # m of path: walls and the radio itself, beyond the average's own scatter
GOOD_M = 2.0                     # the boards' own answers must fit their spots this well
BETTER = 0.5                     # and miss by less than this much of what they would with no map at all
MIN_LINKS = 4                    # pairs for a spot: x, y and the fixed part are solved, one left to check with
CUT = 6.0                        # the likely spots: misfit within this of the best (as localize.py)
STEP = 0.25


class Totals:
    """The boards' TOFT lines: running totals per (listener, poker, target) in ticks of 25 ns, and
    TOFH lines: the whole spread, counts per tick. A board that starts again counts from zero:
    what it had before is kept and added to."""

    def __init__(self):
        self.now, self.before, self.bins, self.old_bins = {}, {}, {}, {}

    def feed(self, line):
        f = line.strip().split(',')
        if f[0] not in ('TOFT', 'TOFH') or not all(len(m) == 17 for m in f[1:4]):
            return False
        k = tuple(m.lower() for m in f[1:4])
        try:
            if f[0] == 'TOFH':
                base, c = int(f[4]), [int(v) for v in f[5].split(':')]
                if len(f) != 6 or len(c) != 48 or not 0 <= base < 65536 or not all(0 <= v < 65536 for v in c):
                    return False
                was = self.bins.setdefault(k, {})
                if sum(c) < sum(was.get(base + i, 0) for i in range(48)):    # it started again
                    o = self.old_bins.setdefault(k, {})
                    for q, v in was.items():
                        o[q] = o.get(q, 0) + v
                    was.clear()
                was.update((base + i, v) for i, v in enumerate(c))
                return True
            if len(f) != 9:
                return False
            n, s, s2, _rp, ra = (int(v) for v in f[4:])
        except (ValueError, IndexError):         # a line cut in half
            return False
        if not n or s < 0 or s2 < 0 or not 20 <= s / n / TICKS <= 200 or s2 / n < (s / n) ** 2 * 0.999:
            return False                         # not what a board counts
        e = dict(n=n, us=s / TICKS, us2=s2 / TICKS ** 2, rssi=n * ra)
        old = self.now.get(k)
        if old and n < old['n']:
            b = self.before.setdefault(k, dict.fromkeys(old, 0))
            for q in b:
                b[q] += old[q]
        self.now[k] = e
        return True

    def got(self):
        return {k: {q: v + self.before.get(k, {}).get(q, 0) for q, v in e.items()} for k, e in self.now.items()}

    def spread(self):
        """{(listener, poker, target): {tick: count}}, the empty ticks left out."""
        out = {}
        for k in set(self.bins) | set(self.old_bins):
            o = dict(self.old_bins.get(k, {}))
            for q, v in self.bins.get(k, {}).items():
                o[q] = o.get(q, 0) + v
            out[k] = {q: v for q, v in sorted(o.items()) if v}
        return out

    def lines(self):
        """Everything as lines that feed() reads again."""
        for (li, po, ta), e in sorted(self.got().items()):
            yield f"TOFT,{li},{po},{ta},{e['n']},{round(e['us'] * TICKS)},{round(e['us2'] * TICKS ** 2)},0,{round(e['rssi'] / e['n'])}"
        for (li, po, ta), h in sorted(self.spread().items()):
            for base in range(min(h), max(h) + 1, 48):
                yield f"TOFH,{li},{po},{ta},{base}," + ':'.join(str(min(65535, h.get(base + i, 0))) for i in range(48))


_Z = np.linspace(-9, 9, 3601)
_PHI = np.array([0.5 * (1 + math.erf(z / math.sqrt(2))) for z in _Z])
_INT = _Z * _PHI + np.exp(-_Z * _Z / 2) / math.sqrt(2 * math.pi)       # its integral


def _cdf(t, s, w):
    """Share of the answers before t (ticks from the middle): a box w wide blurred by s."""
    if not w:
        return np.interp(t / s, _Z, _PHI)
    g = lambda u: np.where(u > 9, u, np.interp(u, _Z, _INT))
    return (g((t + w / 2) / s) - g((t - w / 2) / s)) * s / w


def _shape(hists):
    """The spreads of one target, one per pair, by one shape: [middle in ticks] and its scatter in ticks.
    Blur and share of strays are the target's own, the same for all its pairs."""
    sets = []
    for h in hists:
        v = np.arange(min(h) - 2, max(h) + 3)
        c = np.array([h.get(int(q), 0) for q in v], float)
        mean = (v * c).sum() / c.sum() + 0.5
        sets.append((v, c, mean, math.sqrt((c * (v + 0.5 - mean) ** 2).sum() / c.sum())))
    w = TICKS if np.median([q[3] for q in sets]) > 8 else 0      # answers on its own 1 us beat, or not
    best = None
    for s in (0.3, 0.5, 0.8, 1.3, 2.0, 3.0):
        grids = []
        for v, c, mean, _sd in sets:
            mu = mean + np.arange(-6, 6.01, 0.1)
            cd = _cdf(np.append(v, v[-1] + 1)[None] - mu[:, None], s, w)
            grids.append((mu, np.maximum(np.diff(cd, axis=1), 0), c))
        for eps in (0.003, 0.02, 0.1):
            ll = [np.log((1 - eps) * p + eps / 90) @ c for _mu, p, c in grids]
            total = sum(float(q.max()) for q in ll)
            if best is None or total > best[0]:
                best = (total, [(g[0], q) for g, q in zip(grids, ll)])
    out = []
    for mu, q in best[1]:                        # its likeliest middle and how sharply that is known
        p = np.exp(q - q.max())
        p /= p.sum()
        m = float((p * mu).sum())
        out.append((m, math.sqrt(float((p * (mu - m) ** 2).sum()) + 0.03 ** 2)))
    return out


def sharpen(got, spread):
    """got, with m (metres) and s (its scatter) on every pair whose spread says enough."""
    per = {}
    for k, h in spread.items():
        if k in got and sum(h.values()) >= MIN_SHAPE:
            per.setdefault(k[2], []).append(k)
    for ks in per.values():
        for k, (m, s) in zip(ks, _shape([spread[k] for k in ks])):
            got[k].update(m=m / TICKS * C, s=s / TICKS * C)
    return got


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
    return sharpen(got, tot.spread()), raw


def read_run(path):
    """(head, got, raw) of one run the dashboard kept in tof-runs/: head says when, on which
    channels and where the boards stood ({mac: [x, y, z]})."""
    with open(path, errors='replace') as f:
        lines = f.readlines()
    if not lines or not lines[0].startswith('# {'):
        raise ValueError(f'{path}: no first line saying where the boards stood')
    return (json.loads(lines[0][2:]), *parse(lines[1:]))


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
    """[(one spot, other spot, metres, their scatter)] for one target, one per two boards that each
    heard the other's pokes. What each listener adds (the same whoever poked) is solved from the
    difference between the two directions and taken off."""
    one = {}
    for (li, po, ta), e in got.items():
        if ta != target or li not in at or po not in at or target in (li, po):
            continue
        if 'm' in e:
            one[li, po] = (e['m'], e['s'])
        elif e['n'] >= MIN_N:
            mean = e['us'] / e['n']
            one[li, po] = (mean * C, math.sqrt(max(1 / 12 / TICKS ** 2, e['us2'] / e['n'] - mean * mean) / e['n']) * C)
    both = sorted(k for k in one if k[0] < k[1] and k[::-1] in one)
    if not both:
        return []
    bs = sorted({b for k in both for b in k})
    A = np.array([[(b == li) - (b == po) for b in bs] for li, po in both], float)
    d = np.array([one[k][0] - one[k[::-1]][0] for k in both])
    o = np.linalg.lstsq(A, d, rcond=None)[0]     # (their mean is 0: a part all share is the fixed part)
    off = dict(zip(bs, o))
    return [(at[p], at[q], (one[p, q][0] + one[q, p][0] - off[p] - off[q]) / 2, math.hypot(one[p, q][1], one[q, p][1]) / 2)
            for p, q in both]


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
    return dict(x=round(x, 2), y=round(y, 2), links=len(ls), misfit=round(float(J[i]), 2),
                err_m=round(max(0.3, float(np.sqrt((p * ((gx - x) ** 2 + (gy - y) ** 2)).sum()))), 2))


def solve_floor(ls, box, floors, hub_floor=1, floor_h=3.0, sys_m=SYS_M):
    """solve() on each of these floors: the one its answers fit best, with 'floor'."""
    best = None
    for f in sorted(floors):
        g = solve(ls, box, (f - 1) * floor_h, sys_m)
        if g and (best is None or g['misfit'] < best['misfit']):
            best = dict(g, floor=f)
    return best


def check(got, at):
    """The targets whose spot is known: how far each answer is from what the map says.
    dict(rows=[dict(key, links, rms)], rms, flat, ok, sys_m, checks, sums) or None when nothing can be
    checked. flat: the miss with no map at all, so a fit that says nothing isn't taken for a good one.
    checks: how many things are really compared. With four boards every board's answers say the same
    two: how the three ways to split them in pairs compare (sums: how much too long the map has each)."""
    rows, sq, fsq, dof, M, sums = [], 0.0, 0.0, 0, [], {}
    for t in sorted({k[2] for k in got}):
        ls = links(got, at, t) if t in at else []
        if len(ls) < 2:
            continue
        _j, r = misfit(ls, *at[t])
        y = np.array([q[2] for q in ls])
        rows.append(dict(key=t, links=len(ls), rms=round(math.sqrt(float((r ** 2).sum()) / (len(ls) - 1)), 2)))
        sq, fsq, dof = sq + float((r ** 2).sum()), fsq + float(((y - y.mean()) ** 2).sum()), dof + len(ls) - 1
        name = {v: k for k, v in at.items()}
        legs = []
        for (p, q, _m, _s), e in zip(ls, r):
            p, q = name[p], name[q]
            legs.append({frozenset((t, p)): 1, frozenset((t, q)): 1, frozenset((p, q)): -1})
            other = [b for b in {k[0] for k in got} & set(at) if b not in (t, p, q)]
            if len(other) == 1 and len(ls) == 3:
                sums.setdefault(frozenset((frozenset((p, q)), frozenset((t, other[0])))), []).append(float(e))
        M.append(legs)
    if not rows:
        return None
    cols = sorted({c for legs in M for q in legs for c in q}, key=sorted)
    rank = np.linalg.matrix_rank(np.vstack([(lambda a: a - a.mean(0))(np.array([[q.get(c, 0) for c in cols] for q in legs], float)) for legs in M]))
    rms, flat = math.sqrt(sq / dof), math.sqrt(fsq / dof)
    return dict(rows=rows, rms=round(rms, 2), flat=round(flat, 2), ok=rms <= GOOD_M and rms <= BETTER * flat and rank >= 2,
                sys_m=max(0.3, rms), checks=int(rank), sums=[(k, sum(v) / len(v)) for k, v in sums.items()])


def raw(rows):
    """The 25 ns count, checked on whole headers: dict(plain_ns, fine_ns), the scatter of one time
    without and with it (the targets' medians taken off), or None: not there, or too few."""
    if len(rows) < 30:
        return None
    A = np.array([np.frombuffer(a, '<u4')[:4] for _t, a, _b in rows], np.int64)
    B = np.array([np.frombuffer(b, '<u4')[:4] for _t, _a, b in rows], np.int64)
    fa, fb = A[:, 2] >> 25 & 63, B[:, 2] >> 25 & 63
    if max(fa.max(), fb.max()) >= TICKS or len(np.unique(np.r_[fa, fb])) < TICKS // 2:
        return None
    us = ((B[:, 3] - A[:, 3]) % 2 ** 32).astype(float)
    T = np.array([t for t, _a, _b in rows])
    out = []
    for d in (us, us + (fb - fa) / TICKS):
        d = d.copy()
        for t in set(T):
            d[T == t] -= np.median(d[T == t])
        out.append(float(np.std(d[np.abs(d) < 3])) * 1000)
    return dict(plain_ns=round(out[0]), fine_ns=round(out[1]))


def report(got, rows, layout, hub=None, spread=True):
    at = spots(layout, hub, {m for k in got for m in k[:2]})
    hf, fh = layout.get('hub_floor') or 1, layout.get('floor_h') or 3.0
    c = check(got, at)
    out = [f"{len({k[0] for k in got})} listening, {len({k[1] for k in got})} poking, {len({k[2] for k in got})} poked, "
           f"{sum(e['n'] for e in got.values())} answers timed"]
    r = raw(rows)
    if r:
        out.append(f"the radio's 25 ns clock: one time scatters {r['fine_ns']} ns with it, {r['plain_ns']} ns without")
    if c is None:
        per = {}
        for (li, po, ta), e in got.items():
            if {li, po, ta} <= set(at):
                per.setdefault(ta, []).append(e['n'])
        ns = [sorted(v)[-2] for v in per.values() if len(v) > 1]     # check() needs two pairs on one board
        need = MIN_SHAPE if spread else MIN_N
        if ns:                                   # placed and poking each other: only time is missing
            return out + [f'check: not enough answers yet: your boards have about {max(ns)} a pair, {need} needed. '
                          'Let it run: it takes about 5 minutes or more'], {}
        return out + ['check: not possible yet: the boards must be placed on the map and poke each other '
                      f'(at least {MIN_N} answers a pair)'], {}
    out += [f"check: {r['key']}: its answers are {r['rms']} m from its spot on the map ({r['links']} pairs)" for r in c['rows']]
    if not c['ok']:
        out.append(f"check: {c['rms']} m off the map over {c['checks']} comparisons ({c['flat']} m with no map at all): "
                   f"not good enough (needs {GOOD_M} m, at most {BETTER:g} of that, and 2 or more), so no device is placed")
        if c['sums']:
            out.append('what the boards say about their own spots, each against the other two:')
            for k, off in sorted(c['sums'], key=lambda q: -abs(q[1])):
                a, b = sorted(' to '.join(sorted(p)) for p in k)
                out.append(f"  {a} plus {b}: the map has it {abs(off):.1f} m too {'long' if off > 0 else 'short'}")
            out.append('a board drawn in the wrong spot does this, or a thick wall: measure those with a tape and fix the map')
        return out, {}
    out.append(f"check: {c['rms']} m of path: good")
    zones = [z for z in layout.get('zones', []) if z.get('w') and z.get('h')]
    z = next((z for z in zones if z.get('watch')), None)
    if z is None:
        return out + ['no watched area on the map: draw it first, devices are looked for inside it'], {}
    floors = {n['key'].split(':', 1)[-1].lower() if n['key'].startswith('r:') else n['key'].lower(): n.get('floor') for n in layout.get('nodes', []) if n.get('key')}
    storeys = {hf} | {n.get('floor') or hf for n in layout.get('nodes', []) if n.get('placed') and str(n.get('key', '')).startswith('sat:')}
    found = {}
    for t in sorted({k[2] for k in got} - set(at)):
        ls = links(got, at, t)
        g = solve_floor(ls, z, {floors[t]} if floors.get(t) else storeys, hf, fh, c['sys_m'])
        edge = g and min(g['x'] - z['x'], z['x'] + z['w'] - g['x'], g['y'] - z['y'], z['y'] + z['h'] - g['y']) < 2 * STEP
        if g and (edge or g['misfit'] > 3 * max(1, g['links'] - 3)):
            out.append(f"{t}: {'at the edge of the watched area, so probably beyond it' if edge else 'its timings fit no one spot'}: not placed")
        elif g:
            found[t] = g
            out.append(f"{t}: x {g['x']}, y {g['y']}, floor {g['floor']}, within {g['err_m']} m ({g['links']} pairs)")
        else:
            out.append(f'{t}: {len(ls)} pairs, {MIN_LINKS} needed')
    return out, found


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('log', nargs='+')
    ap.add_argument('--map', required=True)
    ap.add_argument('--hub', help="the hub's MAC, when it can't be told from the logs")
    a = ap.parse_args()
    lines = []
    for path in a.log:
        with open(path, errors='replace') as f:
            lines += f.readlines()
    got, rows = parse(lines)
    with open(a.map) as f:
        layout = json.load(f)
    if not got:
        sys.exit('No TOF lines: was TOF,<minutes> sent to the boards, and do they poke each other?')
    print('\n'.join(report(got, rows, layout, a.hub)[0]))


if __name__ == '__main__':
    main()
