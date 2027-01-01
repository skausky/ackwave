"""localize.py: the house's fading fitted from the boards, a spot from signal strength, the check."""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from localize import check, fit_env, geometry_warnings, honesty, on_edge, solve  # noqa: E402

N, A, P_R = 2.8, -42.0, -36.0


def level(a, b, P, rng=None, sd=0.0):
    d = max(0.5, math.dist((a['x'], a['y']), (b['x'], b['y'])))
    return round(P - 10 * N * math.log10(d) + (rng.normal(0, sd) if rng is not None else 0.0), 1)


def house(rng=None, sd=0.0, router=(3.0, 2.0)):
    boards = {'hub': dict(key='hub', x=0.0, y=0.0), 'sat:a': dict(key='sat:a', x=7.0, y=0.5),
              'sat:b': dict(key='sat:b', x=0.5, y=6.0), 'sat:c': dict(key='sat:c', x=6.5, y=6.5)}
    hearings = {}
    for t, ta in boards.items():                 # boards hear each other (both ways)
        hearings[t] = [[o, level(oa, ta, A, rng, sd)] for o, oa in boards.items() if o != t]
    r = dict(x=router[0], y=router[1])
    hearings['r:x'] = [[o, level(oa, r, P_R, rng, sd)] for o, oa in boards.items()]
    layout = dict(floor_h=3.0, hub_floor=1, nodes=[dict(key=k, x=a['x'], y=a['y'], placed=True) for k, a in boards.items() if k != 'hub']
                  + [dict(key='r:x', x=router[0], y=router[1], placed=True)])
    return boards, hearings, layout


def quiet_devices():
    """A plug 14 dB quieter than a board is not put far off, and pinned ones teach how loud it is."""
    from localize import learn_power
    B = {k: dict(key=k, x=x, y=y, floor=1, facing=None) for k, x, y in (('hub', 0.0, 0.0), ('a', 10.0, 0.0), ('b', 0.0, 8.0), ('c', 10.0, 8.0))}
    r = np.random.default_rng(4)
    lv = lambda P, a, x, y: P - 30 * math.log10(max(0.5, math.dist((a['x'], a['y']), (x, y)))) + r.normal(0, 4)
    h = {k: [[o, lv(-40, B[o], a['x'], a['y'])] for o in B if o != k] for k, a in B.items()}
    env = fit_env(B, h)
    D = {f'd{i}': dict(x=r.uniform(0, 10), y=r.uniform(0, 8), floor=1) for i in range(40)}
    h.update({k: [[o, lv(-54, B[o], d['x'], d['y'])] for o in B] for k, d in D.items()})
    pins = {k: D[k] for k in list(D)[:4]}
    assert learn_power({'d0': D['d0']}, B, h, env) is None, 'one pinned device is not enough'
    pw = learn_power(pins, B, h, env)
    assert abs(pw['p0'] + 54) < 5 and pw['n'] == 4, pw

    def err(**kw):
        g = {k: solve([(B[o], v) for o, v in h[k]], env, step=0.5, **kw) for k in list(D)[4:]}
        return float(np.mean([math.dist((g[k]['x'], g[k]['y']), (D[k]['x'], D[k]['y'])) for k in g]))
    old, new = err(p0=env['A']), err(p0=pw['p0'], sigma_p=pw['sigma'], near=list(B.values()))
    assert new < old < 1.8, (old, new)          # (a device nobody pinned is among the boards too: most of the gain)


def floors():
    """A device whose floor nobody set: found, and the answer closer for it."""
    from localize import solve_floor
    B = {k: dict(key=k, x=x, y=y, floor=f, facing=None) for k, x, y, f in
         (('hub', 0.0, 0.0, 1), ('a', -3.1, 0.4, 2), ('b', -5.4, -2.6, 2), ('c', 0.5, -4.2, 2))}
    r = np.random.default_rng(2)

    def lv(P, o, t):
        d = max(0.5, math.dist((o['x'], o['y'], 3.0 * o['floor']), (t['x'], t['y'], 3.0 * t['floor'])))
        return P - 30 * math.log10(d) - 10 * abs(o['floor'] - t['floor']) + r.normal(0, 4)
    box, right, old, new = dict(x=-6.1, y=-6.8, w=14.0, h=7.9), 0, [], []
    for i in range(60):
        h = {k: [[o, lv(-40, B[o], a)] for o in B if o != k] for k, a in B.items()}
        env, t = fit_env(B, h), dict(x=r.uniform(-6, 2), y=r.uniform(-6.5, 1), floor=1 + i % 2)
        obs = [(o, lv(-44, o, t)) for o in B.values()]
        g, f1 = solve_floor(obs, env, p0=env['A'], box=box), solve(obs, env, p0=env['A'], box=box)
        right += g['floor'] == t['floor']
        if t['floor'] == 2:
            new.append(math.dist((g['x'], g['y']), (t['x'], t['y'])))
            old.append(math.dist((f1['x'], f1['y']), (t['x'], t['y'])))
    assert right >= 52 and np.median(new) < 0.75 * np.median(old), (right, np.median(new), np.median(old))
    assert solve_floor(obs[:2], env, now=2, box=box)['floor'] == 2, 'two boards say nothing about the floor'


def main():
    boards, hearings, layout = house()
    env = fit_env(boards, hearings)
    # (pulled a little towards what houses are like: four boards can't fit it freely)
    assert env and abs(env['n'] - N) < 0.3 and abs(env['A'] - A) < 2.5 and env['rms'] < 0.3, env
    assert fit_env({'hub': boards['hub'], 'sat:a': boards['sat:a']}, hearings) is None, "one pair can't fit"
    # exact levels: the exact spot
    obs = [(boards[o], r) for o, r in hearings['r:x']]
    got = solve(obs, env, p0=env['A'])
    assert math.dist((got['x'], got['y']), (3.0, 2.0)) <= 0.25 and got['err_m'] < 4, got
    assert got['heard_by'] == 4 and all(abs(v) < 0.5 for v in got['resid'].values()), got
    # with no area, a louder radio far outside fits too: the one among the boards is taken, and it is said
    assert any('look alike' in w for w in got['warn']), got
    # the map's arrows are not antennas: they never change a spot
    from localize import anchors_of
    turned = dict(layout, hub_facing=1.0, nodes=[dict(n, facing=2.0) for n in layout['nodes']])
    assert anchors_of(turned) == anchors_of(layout)
    # a pair heard both ways is one reading
    assert solve(obs + obs, env, p0=env['A']) == got
    # in the area you drew around the house: that far spot is ruled out
    zone = dict(x=-1.0, y=-1.0, w=9.0, h=9.0)
    inz = solve(obs, env, p0=env['A'], box=zone)
    assert math.dist((inz['x'], inz['y']), (3.0, 2.0)) <= 0.25 and inz['alt'] is None and inz['warn'] == [], inz
    assert solve(obs, env, box=dict(x=0, y=0, w=0, h=0)) is None
    # noisy levels (6 dB of indoor scatter): still near, and the error radius says how near
    errs, inside = [], 0
    for seed in range(20):
        b, h, _l = house(np.random.default_rng(seed), 6.0)
        g = solve([(b[o], r) for o, r in h['r:x']], fit_env(b, h), box=dict(x=-1.0, y=-1.0, w=9.0, h=9.0))
        e = math.dist((g['x'], g['y']), (3.0, 2.0))
        errs.append(e)
        inside += e <= 2 * g['err_m']
    assert np.median(errs) < 3.0, errs
    assert inside >= 14, f"the radius should cover the real spot most of the time ({inside}/20)"
    # the check: every board from the others, and the placed router
    c = check(layout, hearings)
    keys = {r['key'] for r in c['rows']}
    assert keys == {'hub', 'sat:a', 'sat:b', 'sat:c', 'r:x'}, keys
    assert all(r['err_m'] < 1.0 for r in c['rows']), c['rows']
    assert c['mean_err'] < 0.6 and c['env']['pairs'] == 12
    rr = next(r for r in c['rows'] if r['key'] == 'r:x')
    assert rr['kind'] == 'router' and rr['real'] == [3.0, 2.0] and set(rr['resid']) == {'hub', 'sat:a', 'sat:b', 'sat:c'}
    # an unplaced router is not checked (its real spot isn't known)
    layout2 = dict(layout, nodes=[dict(n, placed=False) if n['key'] == 'r:x' else n for n in layout['nodes']])
    assert 'r:x' not in {r['key'] for r in check(layout2, hearings)['rows']}
    # what the layout can't tell
    line = [dict(x=float(i), y=0.05 * i) for i in range(4)]
    assert any('in a line' in w for w in geometry_warnings(line, 1.0, 3.0))
    assert any('mirror' in w for w in geometry_warnings(line[:2], 0.5, 1.0))
    assert any('one board' in w for w in geometry_warnings(line[:1]))
    sq = [dict(x=0.0, y=0.0), dict(x=6.0, y=0.0), dict(x=0.0, y=6.0), dict(x=6.0, y=6.0)]
    assert geometry_warnings(sq, 3.0, 3.0) == []
    assert any('outside' in w for w in geometry_warnings(sq, 12.0, 3.0))
    far_obs = [(boards[o], level(boards[o], dict(x=14.0, y=3.0), P_R)) for o in boards]
    far = solve(far_obs, env, p0=P_R, sigma_p=1.0)              # its power known: the spot outside
    assert math.dist((far['x'], far['y']), (14.0, 3.0)) < 2.0 and any('outside' in w for w in far['warn']), far
    vague = solve(far_obs, env, p0=env['A'])                     # its power a guess: said, not hidden
    assert vague['err_m'] > 2 and any('look alike' in w for w in vague['warn']), vague
    # floors: a board upstairs, the fit measures the floor's loss when pairs cross floors
    up = {k: dict(a, floor=2 if k in ('sat:b', 'sat:c') else 1) for k, a in boards.items()}
    h2 = {}
    for t, ta in up.items():
        h2[t] = []
        for o, oa in up.items():
            if o == t:
                continue
            d = math.dist((oa['x'], oa['y'], (oa['floor'] - 1) * 3), (ta['x'], ta['y'], (ta['floor'] - 1) * 3))
            h2[t].append([o, A - 10 * N * math.log10(d) - 14.0 * abs(oa['floor'] - ta['floor'])])
    e2 = fit_env(up, h2)
    assert e2['measured_lf'] and 8.0 < e2['lf'] < 14.5 and abs(e2['n'] - N) < 0.4, e2
    # honesty: the radii grow to what the check measured; a far-off board is a suspect, left out
    rows = [dict(key='hub', err_m=3.47, radius=4.62), dict(key='a', err_m=10.25, radius=2.37),
            dict(key='b', err_m=1.85, radius=0.79), dict(key='c', err_m=1.65, radius=2.98)]
    w, sus = honesty(rows)
    assert sus == ['a'] and 1.3 < w < 1.6, (w, sus)
    assert honesty(rows[:2]) == (1.0, []), 'too few checks'
    # live, the next run: Stairs 10.1 m, the rest 2.4-4 m: flagged (2.5x the median)
    live2 = [dict(key='hub', err_m=4.0, radius=4.25), dict(key='st', err_m=10.14, radius=2.94),
             dict(key='nb', err_m=2.38, radius=1.08), dict(key='mb', err_m=3.0, radius=2.76)]
    assert honesty(live2)[1] == ['st']
    # flagged before: stays while over 2x the median, not flapping at the line
    near = [dict(r, err_m=7.5) if r['key'] == 'st' else r for r in live2]
    assert honesty(near)[1] == [] and honesty(near, was={'st'})[1] == ['st']
    assert honesty([dict(key=k, err_m=0.5, radius=2.0) for k in 'xyz']) == (1.0, []), 'never narrower'
    # a board flagged as far off (as Stairs was live): named, left out of the mean and of the others' checks
    import localize as L
    real_h = L.honesty
    L.honesty = lambda rows, was=(): (1.0, ['sat:c']) if any(r['key'] == 'sat:c' for r in rows) else real_h(rows, was)
    try:
        boards, hearings, layout = house()
        for t, obs in hearings.items():           # sat:c behind something: heard 15 dB weaker by all
            for o in obs:
                if t == 'sat:c' or o[0] == 'sat:c':
                    o[1] -= 15.0
        c = check(layout, hearings, dict(x=-1.0, y=-1.0, w=9.0, h=9.0))
    finally:
        L.honesty = real_h
    assert c['suspect'] == ['sat:c'] and 'sat:c' in {r['key'] for r in c['rows']}, c
    others = [r for r in c['rows'] if r['key'] != 'sat:c']
    assert all(r['err_m'] < 1.0 for r in others), others      # checked without it: exact again
    assert c['mean_err'] < 1.0 and c['mean_all'] >= c['mean_err'], (c['mean_err'], c['mean_all'])
    # the edge of the box: outside it most likely
    box = dict(x=0.0, y=0.0, w=10.0, h=6.0)
    assert on_edge(dict(x=9.6, y=3.0), box) and not on_edge(dict(x=5.0, y=3.0), box) and not on_edge(None, box)
    quiet_devices()
    floors()
    print('LOCALIZE TESTS PASSED')


if __name__ == '__main__':
    main()
