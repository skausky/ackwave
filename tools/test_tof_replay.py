"""The replay test itself (tof_replay.py), on made-up runs where the truth is known, and the files it reads."""
import json
import math
import os
import tempfile

import numpy as np

import tof
import tof_replay

mac = lambda *b: ':'.join(f'{v:02x}' for v in b)
B = {mac(0x24, 0x0a, 0, 0, 0, i): p for i, p in enumerate([(0, 0, 0), (-5, 1, 0), (-4, -6, 3), (4, -5, 0)], 1)}
DEV = mac(2, 0, 0, 0, 0, 9)


def run(dev, late=0.0, seed=1):
    """Lines of a run: every board times every other board's pokes of the device and of the boards."""
    rng, tot, at = np.random.default_rng(seed), tof.Totals(), {**B, DEV: dev}
    for li in B:
        for po in B:
            for ta in at:
                if len({li, po, ta}) < 3:
                    continue
                path = math.dist(at[po], at[ta]) + math.dist(at[ta], at[li]) - math.dist(at[po], at[li])
                n, us = 20000, 80 + (path + late * (li == min(B))) / tof.C + rng.normal(0, .0005)
                lvl = -38 - 30 * math.log10(max(.5, math.dist(at[ta], at[li])))
                tot.feed(f'TOFT,{li},{po},{ta},{n},{round(n * us * 40)},{round(n * (us * us + .08) * 1600)},0,{round(lvl)}')
    return list(tot.lines())


def main():
    dev = (-2.0, -2.5, 0.0)
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, 'a.log')
        head = dict(since=1, last=2, channels=[[1, 6]], hub=min(B), spots=B, moved=False, floor_h=3.0, hub_floor=1)
        open(p, 'w').write('# ' + json.dumps(head) + '\n' + '\n'.join(run(dev)) + '\n')
        h, got, raw = tof.read_run(p)
        assert h['channels'] == [[1, 6]] and len(got) == 4 * 3 * 3 and raw == []
        rows = tof_replay.replay(h, got, {DEV: dev})
        open(p, 'w').write('\n'.join(run(dev)))
        try:
            tof.read_run(p)
            raise AssertionError('a run that does not say where its boards stood must be refused')
        except ValueError:
            pass
    dv = next(r for r in rows if r['target'] == DEV)
    assert dv['pairs'] == 6 and dv['timing']['err'] < 1.0 and not dv['board'], dv
    bd = [r for r in rows if r['board']]
    assert len(bd) == 4 and all(r['pairs'] == 3 and 'why' in r['timing'] for r in bd), 'three boards left: three pairs at most, never scored'
    assert all('err' in r['signal'] for r in bd)
    # the answer never leaks in: the same timings against a wrong tape reading miss by as much as it is wrong
    off = tof_replay.replay(h, got, {DEV: (dev[0] + 6, dev[1], 0.0)})
    assert 5 < next(r for r in off if r['target'] == DEV)['timing']['err'] < 7
    b = sorted(B)[1]                             # and for a board: its own spot on the map changes nothing but the error
    lied = tof_replay.replay(dict(h, spots={**h['spots'], b: [30, 30, 0]}), got)
    was, now = (next(r for r in q if r['target'] == b) for q in (rows, lied))
    assert was['signal']['at'] == now['signal']['at'] and was['signal']['err'] != now['signal']['err']
    # a taped board replaces the map's for what is timed from it
    bad = dict(h, spots={**h['spots'], b: [3, 9, 0]})
    err = lambda t: next(r for r in tof_replay.replay(bad, got, t) if r['target'] == DEV)['timing']['err']
    assert err({DEV: dev, b: B[b]}) < 1.0 < err({DEV: dev})
    assert tof_replay.replay(dict(h, moved=True), got, {DEV: dev}) == []
    s = tof_replay.score(rows)
    assert s['timing']['n'] == 1 and s['signal']['n'] == 5 and s['guess']['n'] == 5
    print('TOF REPLAY TESTS PASSED')


if __name__ == '__main__':
    main()
