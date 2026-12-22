"""devfit.py: devices in a second building placed from a walk, boards all outside it."""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from devfit import fit  # noqa: E402
from track import End, sensitivity  # noqa: E402

AREA = dict(x=22.0, y=0.0, w=9.0, h=7.0)
BOARDS = {'hub': (1.0, 1.0), 'sat:a': (11.0, 1.0), 'sat:b': (1.0, 8.0), 'sat:c': (11.0, 8.0)}


def world(seed, n, devs, bend=0.7, dead=(), noise=0.25, area=None, t0=1000):
    r = np.random.default_rng(seed)
    f = {(b, d): (r.normal(0, 1 / 1.5, 2), r.uniform(0, 6.28), math.exp(r.normal(0, 0.3))) for b in BOARDS for d in devs}
    out = []
    for i in range(n):
        a = area or AREA
        x, y, L = r.uniform(a['x'] + 0.3, a['x'] + a['w'] - 0.3), r.uniform(a['y'] + 0.3, a['y'] + a['h'] - 0.3), {}
        g = r.uniform(1, 2.4)
        for (b, d), (k, ph, gn) in f.items():
            if b == 'hub':
                continue                         # the hub links to its router only
            s = float(sensitivity(np.array([x]), np.array([y]), End(*BOARDS[b]), End(*devs[d]), 0.125)[0])
            s = 0 if d in dead else min(1.3, s * gn * math.exp(bend * 1.4 * math.cos(k[0] * x + k[1] * y + ph)))
            L[f'{b}>{d}'] = round((0.1 + g * s * math.exp(r.normal(0, noise)) + abs(r.normal(0, 0.05))) * 20) / 20
        out.append(dict(t=t0 + i * 10, x=x + r.normal(0, 0.3), y=y + r.normal(0, 0.3), links=L,
                        ends={k: [*BOARDS[k.split('>')[0]], 0, 0] for k in L}))
    return out


def zones():
    """Two walked zones, one not: each device in its own, none in the wrong one."""
    Z = [dict(id='yard', x=22.0, y=0.0, w=9.0, h=7.0), dict(id='home', x=0.0, y=0.0, w=11.0, h=8.0), dict(id='shop', x=0.0, y=20.0, w=8.0, h=8.0)]
    right = wrong = beyond = told = 0
    errs = []
    for s in range(40):
        r = np.random.default_rng(500 + s)
        devs = {'yard': (r.uniform(23.5, 29.5), r.uniform(1.5, 5.5)), 'home': (r.uniform(1.5, 9.5), r.uniform(1.5, 6.5)), 'shop': (r.uniform(1.5, 6.5), r.uniform(21.5, 26.5))}
        T = world(s, 60, devs) + world(s, 60, devs, area=Z[1], t0=5000)
        rep = fit(T, BOARDS, dict.fromkeys(devs), Z)
        assert rep['zones']['yard'] >= 60 and rep['zones']['shop'] == 0, rep['zones']
        for k, g in rep['spots'].items():
            told += 1
            if k == 'shop':
                beyond += 1                          # it is where nobody walked: any spot is wrong
                continue
            z = Z[0] if k == 'yard' else Z[1]
            ok = z['x'] <= g['x'] <= z['x'] + z['w'] and z['y'] <= g['y'] <= z['y'] + z['h']
            right, wrong = right + ok, wrong + (not ok)
            errs.append(math.dist((g['x'], g['y']), devs[k]))
    print(f'two walked zones: {right}/80 in the right one, {wrong} in the wrong one, median {np.median(errs):.2f} m, 80 % within {np.quantile(errs, 0.8):.2f} m; '
          f'one in a zone nobody walked: placed wrongly {beyond}/40')
    return right, wrong, beyond


def main():
    right, wrong, beyond = zones()
    assert right >= 45 and wrong == 0 and beyond <= 2, (right, wrong, beyond)
    # put roughly in a zone: looked for in that zone only, wherever in it you dropped it
    Z = [dict(id='yard', x=22.0, y=0.0, w=9.0, h=7.0), dict(id='home', x=0.0, y=0.0, w=11.0, h=8.0)]
    n, errs = 0, []
    for s in range(40):
        r = np.random.default_rng(900 + s)
        d = {'r': (r.uniform(22.5, 30.5), r.uniform(0.5, 6.5))}
        T = world(s, 60, d) + world(s, 60, d, area=Z[1], t0=5000)
        g = fit(T, BOARDS, dict(r=None), Z, rough=dict(r=(26.5, 3.5)))['spots'].get('r')
        if g:
            n += 1
            errs.append(math.dist((g['x'], g['y']), d['r']))
        if s < 5:
            rep = fit(world(s, 60, d, area=Z[1]), BOARDS, dict(r=None), Z, rough=dict(r=(26.5, 3.5)))
            assert not rep['spots'], 'its zone was never walked: not guessed from the other one'
    print(f'put roughly in its zone: {n}/40 placed, median {np.median(errs):.2f} m, 80 % within {np.quantile(errs, 0.8):.2f} m')
    assert n >= 28 and np.median(errs) < 1.0
    for n in (20, 40, 80):
        errs, told = [], 0
        for s in range(30):
            r = np.random.default_rng(100 + s)
            devs = {f'd{i}': (r.uniform(22.5, 30.5), r.uniform(0.5, 6.5)) for i in range(4)}
            got = fit(world(s, n, devs), BOARDS, dict.fromkeys(devs), AREA)['spots']
            told += len(got)
            errs += [math.dist((g['x'], g['y']), devs[k]) for k, g in got.items()]
        print(f'{n} taps: {told}/120 placed, median {np.median(errs):.2f} m, 80 % within {np.quantile(errs, 0.8):.2f} m')
    assert told >= 80 and np.median(errs) < 1.0 and np.quantile(errs, 0.8) < 1.8
    devs = {'plug': (29.0, 5.0), 'sonos': (24.0, 2.0)}
    for seed in range(1, 9):                                  # (a walk may honestly not settle: the first that does)
        T = world(seed, 60, devs, dead=('plug',))
        rep = fit(T, BOARDS, dict(plug=None, sonos=(24.0, 2.0)), AREA)
        assert 'plug' not in rep['spots'], rep
        if rep['check']:
            break
    assert 'plug' in rep['why'] and not rep['spots'], rep     # a link that never reacted says nothing
    assert rep['check'][0]['key'] == 'sonos' and rep['check'][0]['err_m'] < 2, rep   # yours: only checked
    assert fit(T[:10], BOARDS, dict(sonos=None), AREA)['spots'] == {}
    assert fit(T, BOARDS, dict(sonos=None), AREA, now=1e9)['taps'] == 0
    assert fit(T, {k: (x + 3, y) for k, (x, y) in BOARDS.items()}, dict(sonos=None), AREA)['spots'] == {}   # boards moved
    r = np.random.default_rng(3)                              # taps that lie: mostly not told
    lie = [dict(t, x=r.uniform(22, 31), y=r.uniform(0, 7)) for t in world(2, 40, devs)]
    print('lying taps:', fit(lie, BOARDS, dict.fromkeys(devs), AREA)['spots'])
    # the dashboard says it in names, by zone
    from types import SimpleNamespace as N
    from web import Dashboard
    Z = [dict(id='y', name='Yard', x=22.0, y=0.0, w=9.0, h=7.0), dict(id='g', name='Garage', x=0.0, y=20.0, w=5.0, h=5.0)]
    rep = dict(taps=50, need=16, zones={'y': 50, 'g': 0}, spots={'r:1': dict(x=25.0, y=3.0, err_m=0.8)}, why={'plug': 'more taps'}, check=[])
    me = N(walk_dev=rep, wv=dict(ends={'r:1': dict(name='Shed')}), _layout=lambda: dict(zones=Z, nodes=[dict(key='plug', name='Lamp plug')]))
    v = Dashboard._walk_view(me)
    assert v['placed'] == [dict(name='Shed', err_m=0.8, zone='Yard')] and v['waiting'][0]['name'] == 'Lamp plug', v
    assert v['zones'] == [dict(name='Yard', taps=50), dict(name='Garage', taps=0)], v
    assert Dashboard._walk_view(N(walk_dev=None)) is None
    # many taps in one zone never push out another's: the newest MAX_TAPS of each
    import devfit
    Z = [dict(id='yard', x=22.0, y=0.0, w=9.0, h=7.0), dict(id='home', x=0.0, y=0.0, w=11.0, h=8.0)]
    d = {'r': (26.0, 3.0)}
    T = world(3, 100, d) + world(3, 400, d, area=Z[1], t0=9000)
    use = devfit._usable(T, BOARDS, Z, None)
    yard = [t for t in use if t['x'] > 15]
    assert len(yard) == 100 and len(use) == 100 + devfit.MAX_TAPS and use == sorted(use, key=lambda t: t['t']), (len(yard), len(use))
    assert min(t['t'] for t in use if t['x'] < 15) > 9000 + 200 * 10, 'the newest ones'
    print('DEVFIT TESTS PASSED')


if __name__ == '__main__':
    main()
