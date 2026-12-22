"""hotspots.py: positions as a heat map and a list of spots. Made-up house and people."""
import json
import math
import os
import random
import tempfile
import threading
import time

import hotspots
from hotspots import HotSpots

BOARDS = [dict(name='Hub', x=0.0, y=0.0), dict(name='Stairs', x=8.0, y=-4.0), dict(name='Attic', x=-7.0, y=5.0)]
ZONES = [dict(id='d', name='Desk', x=-1.5, y=5.5, w=3.0, h=3.0)]


def main():
    now = time.mktime((2026, 12, 10, 18, 30, 0, 0, 0, -1))
    rnd = random.Random(1)
    d = tempfile.mkdtemp()

    # the shortest busy stretch, over midnight too; spread over the day: none
    assert hotspots.busy([0] * 17 + [50, 40] + [1] * 5) == (17, 19)
    assert hotspots.busy([30] + [0] * 22 + [30]) == (23, 1) and hotspots.busy([1] * 24) is None and hotspots.busy([0] * 24) is None

    # an old log: 40 min at the desk yesterday 5 PM, 20 min by the stairs this morning,
    # a line's midpoint over and over (no one's place) and some very unsure positions
    def row(t, x, y, r, *more):
        return json.dumps(dict(t=round(t, 2), links={'a' * 40: 1.0}, people=[[round(x, 2), round(y, 2), r, *more]])) + '\n'
    a, b = now - 25 * 3600, now - 9 * 3600
    with open(os.path.join(d, 'track.jsonl.old'), 'w') as f:
        for i in range(2400):
            f.write(row(a + i, rnd.gauss(0, 0.4), rnd.gauss(7, 0.4), 2.6))
    with open(os.path.join(d, 'track.jsonl'), 'w') as f:
        for i in range(1200):
            f.write(row(b + i, rnd.gauss(7.6, 0.4), rnd.gauss(-3.8, 0.4), 2.7))
        for i in range(3000):
            f.write(row(b + 2000 + i, 4.0, -2.0, 4.6))
        for i in range(10):
            f.write(row(b + 5100 + i, -6 + i / 50, -8, 2.6, 'line'))     # marked, as new rows are
        for i in range(300):
            f.write(row(b + 5200 + i, rnd.uniform(-9, 9), rnd.uniform(-9, 9), 9.0))
        f.write('{"t": 12')
    hs = HotSpots(d)
    hs.load(2.46, now)
    v = hs.view(now - 48 * 3600, now, BOARDS, ZONES, 2.46, 34, now - 86400)
    assert [s['name'] for s in v['spots']] == ['Desk', 'Near Stairs'], v['spots']
    s = v['spots'][0]
    assert s['secs'] == 2400 and abs(s['share'] - 2 / 3) < 0.01 and v['secs'] == 3600, s
    assert math.hypot(s['x'], s['y'] - 7) < 0.6 and s['busy'] == (17, 18) and abs(s['last'] - a - 2399) < 2, s
    assert 2.46 <= s['pm'] < 3.2, 'never finer than the walk check'
    assert v['line_s'] == 3010 and v['wide_s'] == 300, v
    g = v['grid']
    assert len(g['v']) == g['w'] * g['h'] and max(g['v']) == 99
    at = lambda x, y: g['v'][int((y - g['y0']) / g['cs']) * g['w'] + int((x - g['x0']) / g['cs'])]
    assert at(0, 7) > 80 and 30 < at(7.6, -3.8) < 70 and at(4.0, 2.0) < 10, 'the line midpoint is not hot'
    # a shorter range: the stairs alone; nothing: no spots, no grid
    assert [s['name'] for s in hs.view(now - 12 * 3600, now, BOARDS, ZONES, 2.46, 34)['spots']] == ['Near Stairs']
    e = hs.view(now - 3600, now, BOARDS, ZONES)
    assert e['spots'] == [] and e['grid'] is None and e['err'] == dict(m=hotspots.ERR_GUESS, measured=False, taps=0, at=None), e

    # two places closer than the error are one spot
    two = HotSpots()
    for i in range(1200):
        two.add(now + i / 2, [(0.0 if i % 400 < 200 else 1.5, 3.0, 2.6, False)], 2.46)
    got = two.view(now, now + 700, BOARDS, [], 2.46, 34)['spots']
    assert len(got) == 1 and abs(got[0]['secs'] - 600) <= 1 and got[0]['x'] in (0.25, 0.75, 1.25), got

    # a lesser place 4.5 m from a busy one: a shoulder in the heat, still listed
    by = HotSpots()
    for i in range(4000):
        by.add(now + i / 2, [(0.0, 0.0, 2.6, False) if i % 4 else (4.5, 0.0, 2.6, False)], 2.46)
    got = by.view(now, now + 2000, [], [], 2.46, 34)['spots']
    assert len(got) == 2 and abs(got[1]['x'] - 4.5) < 0.6 and abs(got[1]['share'] - 0.25) < 0.01, got

    # live: the seconds between steps (a pause isn't time spent), two people at once, saved and read again;
    # the log rows that the live feed already counted are not read twice
    hs = HotSpots(d)
    for i in range(1300):                                        # 650 s: one save on the way
        hs.add(now + i / 2, [(7.5, -4.0, 2.6, False), (4.0, -2.0, 4.6, True)], 2.46)
    for t in [t for t in threading.enumerate() if t is not threading.current_thread()]:
        t.join(20)
    with open(os.path.join(d, 'track.jsonl'), 'a') as f:
        f.write('\n' + ''.join(row(now + i, 7.5, -4.0, 2.6) for i in range(650)))
    hs.load(2.46, now + 650)
    v = hs.view(now - 48 * 3600, now + 650, BOARDS, ZONES, 2.46, 34)
    assert [s['name'] for s in v['spots']] == ['Desk', 'Near Stairs'] and abs(v['spots'][1]['secs'] - 1850) <= 2, v['spots']
    hs.save(now + 650)
    for n in range(2):                                           # a restart, and one more
        hs = HotSpots(d)
        hs.load(2.46, now + 651)
        w = hs.view(now - 48 * 3600, now + 651, BOARDS, ZONES, 2.46, 34)
        assert abs(w['secs'] - v['secs']) <= 2 and abs(w['line_s'] - v['line_s']) <= 2, (n, w['secs'], v['secs'], w['line_s'], v['line_s'])
    assert os.path.getsize(os.path.join(d, 'hotspots.jsonl')) < 20000
    # a week on: gone
    hs = HotSpots(d)
    hs.load(2.46, now + 9 * 86400)
    assert not hs.hours

    # only the end of a long log is read after a restart
    p = os.path.join(d, 'long')
    with open(p, 'w') as f:
        f.writelines(row(1000 + i, 1, 1, 2.6) for i in range(20000))
    with open(p, 'rb') as f:
        HotSpots._seek(f, 15000)
        t = json.loads(f.readline())['t']
        assert 14000 < t <= 15001, t
    # by a router or device: a blip isn't counted, a stay is, short pauses and all; no board, no heat
    d2 = tempfile.mkdtemp()
    log = lambda t, k: json.dumps(dict(t=t, links={}, people=[], near=k)) + '\n'
    with open(os.path.join(d2, 'track.jsonl'), 'w') as f:
        for i in range(0, 900, 30):                              # 30 blips of 3 s
            f.writelines(log(now - 7200 + i + j, 'r:1') for j in range(3))
        f.writelines(log(now - 3000 + i, 'r:2' if i % 5 else None) for i in range(101))
    with open(os.path.join(d2, 'hotspots.jsonl'), 'w') as f:     # a file from before this: the log is read once for it
        f.write(json.dumps(dict(h=int(now // 3600) * 3600 - 3600, upto=now - 60, line=5, wide=0, cells=[[0, 0, 90, 1, now - 60]])) + '\n')
    for n in range(3):                                           # and not again after a restart
        hs = HotSpots(d2)
        hs.load(2.46, now)
        v = hs.view(now - 86400, now, BOARDS, ZONES)
        assert [b['key'] for b in v['by']] == ['r:2'] and 95 <= v['by'][0]['secs'] <= 100 and v['secs'] == 90, (n, v['by'], v['secs'])
    for i in range(140):                                         # live, half a second a step
        hs.add(now + 10 + i / 2, [], 2.46, 'r:3')
    hs.add(now + 200, [], 2.46, 'r:4')
    hs.save(now + 201)
    hs = HotSpots(d2)
    hs.load(2.46, now + 202)
    got = {b['key']: b['secs'] for b in hs.view(now - 86400, now + 202, BOARDS, ZONES)['by']}
    assert set(got) == {'r:2', 'r:3'} and abs(got['r:3'] - 69.5) <= 1, got
    print('HOTSPOTS TESTS PASSED')


if __name__ == '__main__':
    main()
