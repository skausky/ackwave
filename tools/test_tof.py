"""tof.py: whole-microsecond stamps averaged into a distance, the spot, the check that must hold first."""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tof import C, TICKS, Totals, check, links, parse, raw, report, spots  # noqa: E402

M = {'hub': '24:0a:00:00:00:01', 'a': '24:0a:00:00:00:02', 'b': '24:0a:00:00:00:03', 'c': '24:0a:00:00:00:04'}
AT = {'hub': (0.0, 0.0, 0.0), 'a': (-3.1, 0.4, 3.0), 'b': (-5.4, -2.6, 3.0), 'c': (0.5, -4.2, 3.0)}
PLUG, REAL = '10:00:00:00:00:09', (-5.4, 0.15, 3.0)
MAP = dict(hub_floor=1, floor_h=3.0, zones=[dict(x=-6.5, y=-7.0, w=14.0, h=8.5, watch=True)],
           nodes=[dict(key='sat:' + M[k].upper(), x=AT[k][0], y=AT[k][1], floor=2, placed=True) for k in 'abc'] + [dict(key=PLUG, x=0, y=0, floor=2)])


def logs(seed, n=60000, wall=0.5, jitter=0.0, listeners=('hub', 'a', 'b', 'c')):
    """What each listener prints: every frame stamped by flooring that board's own clock."""
    r = np.random.default_rng(seed)
    ppm = {k: 1 + r.normal(0, 10) * 1e-6 for k in M}
    nlos = {frozenset((i, j)): r.exponential(wall) for i in M for j in list(M) + ['plug'] if i != j}
    out = []
    for li in listeners:
        got = [f'ME,{M[li]}']
        for ta in list(M) + ['plug']:
            for po in M:
                if len({li, po, ta}) < 3:
                    continue
                t, turn = REAL if ta == 'plug' else AT[ta], 10.4 if ta == 'plug' else 10.1
                way = lambda i, p, q: (math.dist(p, q) + nlos[frozenset(i)]) / C
                true = (64 * ppm[po] + turn + way((po, ta), AT[po], t) + way((li, ta), t, AT[li]) - way((po, li), AT[po], AT[li])) * ppm[li]
                t0 = r.uniform(0, 1, n)
                d = np.floor(t0 + true + r.normal(0, jitter, n) if jitter else t0 + true).astype(np.int64)
                mac = PLUG if ta == 'plug' else M[ta]
                for q in np.array_split(d, 6):
                    got.append(f'TOF,{M[po]},{mac},{len(q)},{q.sum()},{(q * q).sum()},0,0,240,-50,-60')
        out.append(got)
    return out


def join(ls):
    got = {}
    for g in ls:
        got.update(parse(g)[0])
    return got


def main():
    # the average of whole microseconds is a fraction of one: centimetres, not 300 m
    got = join(logs(1, wall=0.0))
    at = spots(MAP, None, {m for k in got for m in k[:2]})
    assert at[M['hub']] == (0.0, 0.0, 0.0), 'the hub: the one board that is not in the map'
    assert all(0.1 < s < 0.65 for *_x, s in links(got, at, PLUG))
    errs, held = [], 0
    for s in range(30):
        lines, found = report(join(logs(s)), [], MAP)
        if PLUG in found:
            held += 1
            errs.append(math.dist((found[PLUG]['x'], found[PLUG]['y']), REAL[:2]))
    assert held, 'nothing placed'
    print(f'all listening: {held}/30 told, median {np.median(errs):.2f} m, 80 % within {np.quantile(errs, 0.8):.2f} m')
    # (the check refuses a run whose boards don't fit much better than no map at all: fewer told, those right)
    assert held >= 18 and np.median(errs) < 1.0, (held, errs)
    # stamps that jump about by microseconds average out too, only slower; a stamp that lies is caught
    got = join(logs(3))
    k = next(k for k in got if k[2] == M['c'])
    got[k]['us'] += int(0.05 * got[k]['n'])           # 50 ns wrong on one pair: 15 m
    lines, found = report(got, [], MAP)
    assert not found and any('not good enough' in ln for ln in lines), lines
    # one board listening: no pair is timed both ways, so nothing can be checked, and nothing is told
    assert check(join(logs(5, listeners='a')), at) is None
    assert not report(join(logs(5, listeners='a')), [], MAP)[1]
    # too few answers, half lines, an unplaced house
    assert check(join(logs(5, n=600)), at) is None
    assert parse(['TOF,x', 'TOF,1,2,3', 'TOFRAW,a,zz,zz', '', 'ME,aa', 'TOF,a,b,x,1,1,1,1,1,1,1'])[0] == {}
    assert 'not possible' in report(join(logs(5)), [], dict(nodes=[]))[0][-1]
    short = report(join(logs(5, n=240)), [], MAP)[0][-1]
    assert 'not enough answers yet' in short and '240 a pair' in short, short
    # the 25 ns count in the header: found, and what it gains; noise in its place is not taken for it
    r, rows, junk = np.random.default_rng(0), [], []
    head = lambda x, w: struct.pack('<6I', 7, 0, w, int(x) % 2 ** 32, 0, 3)
    fine = lambda x: int(x % 1 * TICKS) << 25 | 0x10a0000
    for _ in range(300):
        t = r.uniform(0, 4e9)
        d = 80.0371 + r.normal(0, 0.02)
        rows.append((PLUG, head(t, fine(t)), head(t + d, fine(t + d))))
        junk.append((PLUG, head(t, int(r.integers(2 ** 32))), head(t + d, int(r.integers(2 ** 32)))))
    f = raw(rows)
    assert f and f['fine_ns'] < 40 < 150 < f['plain_ns'], f
    assert raw(junk) is None and raw(rows[:10]) is None
    # totals over the air: the newest line counts, a restarted board adds on, nonsense is refused
    A, B, T = M['a'], M['b'], PLUG
    ln = lambda n, mean=75: f'TOFT,{A},{B},{T},{n},{n * mean * TICKS},{n * (mean * TICKS) ** 2},-50,-60'
    g = parse([ln(1000), ln(6000), ln(100), ln(400)])[0]
    assert g[(A, B, T)] == dict(n=6400, us=6400 * 75, us2=6400 * 75 * 75, rssi=-60 * 6400), g
    assert parse([ln(0), ln(100, 5), ln(100, 900), f'TOFT,{A},{B},{T},10', f'TOFT,{A},{B},x,10,30000,90000000,-1,-1',
                  f'TOFT,{A},{B},{T},10,30000,1,-1,-1'])[0] == {}
    # the spread comes in halves; a restart adds on; written out and read again it is the same
    tot = Totals()
    half = lambda base, c: f'TOFH,{A},{B},{T},{base},' + ':'.join(str(v) for v in c + [0] * (48 - len(c)))
    for x in (half(3000, [1, 2]), half(3048, [5]), half(3000, [3, 4]), half(3000, [1])):
        assert tot.feed(x)
    assert not any(tot.feed(x) for x in (half(3000, [70000]), f'TOFH,{A},{B},{T},3000,1:2', f'TOFH,{A},{B},{T}', 'TOFH,a,b,c,1,1'))
    assert tot.spread() == {(A, B, T): {3000: 4, 3001: 4, 3048: 5}}, tot.spread()
    assert tot.feed(ln(6000))
    again = Totals()
    assert all(again.feed(x) for x in tot.lines())
    assert again.spread() == tot.spread() and again.got() == tot.got()
    tot = Totals()                               # a whole run over the air gives what USB logs give
    for lines in logs(1, wall=0.0):
        li = lines[0].split(',')[1]
        for k, e in parse(lines)[0].items():
            assert tot.feed(f"TOFT,{li},{k[1]},{k[2]},{e['n']},{e['us'] * TICKS},{e['us2'] * TICKS ** 2},-50,-60")
    assert report(tot.got(), [], MAP) == report(join(logs(1, wall=0.0)), [], MAP)
    # a device whose floor nobody set: found with it (it lives upstairs, the hub downstairs)
    free = dict(MAP, nodes=[dict(n, floor=None) if n['key'] == PLUG else n for n in MAP['nodes']])
    got_ = [report(join(logs(s)), [], free)[1].get(PLUG) for s in range(20)]
    off = sorted(math.dist((g['x'], g['y']), REAL[:2]) for g in got_ if g)
    up = sum(g['floor'] == 2 for g in got_ if g)
    print(f'floor not set: {len(off)}/20 told, {up} on the right floor, median {off[len(off) // 2]:.2f} m')
    assert len(off) >= 12 and up >= len(off) - 2 and off[len(off) // 2] < 1.0
    print('TOF TESTS PASSED')


if __name__ == '__main__':
    main()
