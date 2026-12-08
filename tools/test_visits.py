"""visits.py: the tracker's dots as visits a person reads (History)."""
import json
import os
import tempfile

import visits

BOARDS = [dict(name='Stairs', x=4.8, y=-4.4), dict(name='Nancy', x=-3.4, y=-0.3), dict(name='My bedroom', x=-5.5, y=-3.2)]
ZONES = [dict(id='b', name='Bed', x=-5.9, y=-2.2, w=1.3, h=2.1), dict(id='d', name='Desk', x=-5.6, y=-3.9, w=2.0, h=1.65),
         dict(id='z', name='Zone 1', x=-6.7, y=7.2, w=12.3, h=9.3, watch=True)]


def main():
    assert visits.place(-5.2, -1.0, BOARDS, ZONES)['text'] == 'Bed'
    assert visits.place(4.5, -4.2, BOARDS, ZONES)['text'] == 'by Stairs'
    assert visits.place(1.0, -2.0, BOARDS, ZONES)['text'].startswith('between ')

    T = 1_000_000.0
    rows = []
    for i in range(40):                       # 40 s in bed, a 2 min pause, 30 s more in bed: one story
        rows.append((T + i, -5.2, -1.0, 1.5))
    for i in range(30):
        rows.append((T + 160 + i, -5.3, -1.2, 1.5))
    for i in range(20):                       # 10 min later, a walk from the desk to the stairs
        f = i / 19
        rows.append((T + 800 + i, -4.5 + 9.0 * f, -3.0 - 1.3 * f, 1.5))
    rows.append((T + 1500, 0.0, 0.0, 1.5))    # one lone dot: a blip
    got = visits.build(rows, BOARDS, ZONES, T - 10, T + 1600)
    assert [v['text'] for v in got] == ['walked Desk → Stairs', 'moving at Bed'], [v['text'] for v in got]
    assert got[1]['t1'] - got[1]['t0'] == 189 and len(got[1]['parts']) == 2, got[1]
    assert len(got[0]['path']) <= visits.PATH_MAX and 'Stairs' in got[0]['boards'], got[0]['boards']
    assert len(visits.build(rows, BOARDS, ZONES, T - 10, T + 1600, show_all=True)) == 3, 'the blip, when asked'
    # in bed, then over to the desk within 5 min: one story, around both
    more = rows[:70] + [(T + 300 + i, -4.6, -3.0, 1.5) for i in range(30)]
    got = visits.build(more, BOARDS, ZONES, T - 10, T + 400)
    assert len(got) == 1 and got[0]['text'].startswith('moving around Bed and Desk'), got[0]['text']
    # a board's own sensor alone (no dot): one line for many moments; one a dot already covers: not repeated
    mot = [(T + 2000 + 40 * i, T + 2010 + 40 * i, 'Stairs') for i in range(8)] + [(T + 5, T + 20, 'My bedroom'),
                                                                                  (T + 3000, T + 3001, 'Nancy')]
    got = visits.build(rows, BOARDS, ZONES, T - 10, T + 4000, motion=mot)
    assert got[0]['text'] == 'motion at Stairs' and got[0]['kind'] == 'sensor', got[0]
    assert got[0]['t1'] - got[0]['t0'] == 290 and len(got) == 3, [v['text'] for v in got]

    # a sleeper's night: own-sensor moments every ~20 min, nobody placed: one line, each kept inside
    night = [(T + 5000 + 1200 * i + j * 40, T + 5000 + 1200 * i + j * 40 + 12, 'Hub') for i in range(6) for j in range(2)]
    got = visits.build([], BOARDS, ZONES, T, T + 20000, motion=night)
    assert len(got) == 1 and got[0]['text'] == 'small movements now and then (6 times)' and len(got[0]['parts']) == 6, got

    # the index: the .old file once, the live file only from where it stopped; unsure dots left out
    d = tempfile.mkdtemp()
    with open(os.path.join(d, 'track.jsonl.old'), 'w') as f:
        f.write(json.dumps(dict(t=1.0, people=[[0, 0, 1.0]])) + '\n' + json.dumps(dict(t=2.0, people=[[0, 0, 9.0]])) + '\n')
    with open(os.path.join(d, 'track.jsonl'), 'w') as f:
        f.write(json.dumps(dict(t=3.0, people=[[1, 1, 1.0]])) + '\n' + '{"t": 4.0, "peo')   # a half-written line
    ix = visits.TrackIndex(d)
    assert [r[0] for r in ix.rows()] == [1.0, 3.0]
    with open(os.path.join(d, 'track.jsonl'), 'a') as f:
        f.write('ple": [[2, 2, 1.0]]}\n')
    assert [r[0] for r in ix.rows()] == [1.0, 3.0, 4.0], 'the finished line, read once'
    assert [r[0] for r in ix.rows(t0=3.5)] == [4.0]
    # walks lifted out as moments; a named walk matches the next one like it (same direction only)
    T2 = 2_000_000.0
    walk = [(T2 + i, 4.5 - 9.5 * i / 19, -4.3 + 1.3 * i / 19, 1.5) for i in range(20)]      # Stairs -> Desk
    back = [(T2 + 900 + i, -5.0 + 9.5 * i / 19, -3.0 - 1.3 * i / 19, 1.5) for i in range(20)]  # Desk -> Stairs
    ms = visits.moments(walk + back, BOARDS, ZONES, T2 - 10, T2 + 1000)
    assert [m['text'] for m in ms] == ['walked Desk → Stairs', 'walked Stairs → Desk'], [m['text'] for m in ms]
    assert ms[0]['quiet_s'] == 881 and ms[1]['route'] is None
    route = dict(id='r1', name='came home to desk', examples=[[[r[1] + 0.3, r[2] - 0.2] for r in walk]])
    ms = visits.moments(walk + back, BOARDS, ZONES, T2 - 10, T2 + 1000, [route])
    assert ms[1]['route'] == 'came home to desk' and ms[0]['route'] is None, ms
    route['nots'] = [[[r[1], r[2]] for r in walk]]                   # "not this": a closer counter-example wins
    assert visits.moments(walk, BOARDS, ZONES, T2 - 10, T2 + 100, [route])[0]['route'] is None
    # a 'walk' between two spots both called by one board is no walk ('walked Nancy -> Nancy')
    jig = [(T2 + i, -3.4 + 0.5, -0.3 - 2.4 * i / 9, 1.5) for i in range(10)]
    assert not visits.moments(jig, BOARDS, ZONES, T2 - 10, T2 + 100)
    # a story mentions its walks
    st = visits.build(walk + [(T2 + 60 + i, -4.6, -3.0, 1.5) for i in range(30)], BOARDS, ZONES, T2 - 10, T2 + 200)
    assert st[0]['walks'] and st[0]['walks'][0]['text'] == 'Stairs → Desk', st[0]
    print('VISITS TESTS PASSED')


if __name__ == '__main__':
    main()
