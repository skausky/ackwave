"""visits.py: the tracker's dots as visits a person reads (History)."""
import json
import os
import tempfile

import visits

BOARDS = [dict(name='Stairs', x=4.8, y=-4.4), dict(name='Hall', x=-3.4, y=-0.3), dict(name='My bedroom', x=-5.5, y=-3.2)]
ZONES = [dict(id='b', name='Bed', x=-5.9, y=-2.2, w=1.3, h=2.1), dict(id='d', name='Desk', x=-5.6, y=-3.9, w=2.0, h=1.65),
         dict(id='z', name='Zone 1', x=-6.7, y=7.2, w=12.3, h=9.3, watch=True)]


def dots(t, *legs):
    """Made-up dots, one a second: each leg (x, y, seconds) is a stay with a little jitter, or a number: a gap."""
    out = []
    for g in legs:
        if isinstance(g, tuple):
            x, y, n = g
            out += [(t + i, round(x + 0.13 * (i % 3), 2), round(y - 0.11 * (i % 4), 2), 2.8) for i in range(n)]
            t += n
        else:
            t += g
    return out


STAIRS, HALL, BEDRM = (4.4, -3.6), (-3.4, 0.0), (-5.4, -2.6)


def walk_finding():
    """Runs of dots cut into stays and walks; ghosts and line points left out."""
    T = 3_000_000.0
    find = lambda rows: [(w['start'].split(' ', 1)[1], w['end'].split(' ', 1)[1]) for w in visits.find_walks(rows, BOARDS, [])]
    # several trips in one run: each is a walk, also a visit of only 3 dots
    run = dots(T, (*HALL, 60), 4, (*STAIRS, 3), 5, (*HALL, 40), 6, (*STAIRS, 20))
    assert find(run) == [('Hall', 'Stairs'), ('Stairs', 'Hall'), ('Hall', 'Stairs')], find(run)
    # ...and the pieces: the stays around them, nothing twice
    ps = visits.parts(run, BOARDS, [], T - 1, T + 500)
    assert [p['kind'] for p in ps] == ['stay', 'walk'] * 3 + ['stay'], [p['kind'] for p in ps]
    assert all(a['t1'] <= b['t0'] + 1 for a, b in zip(ps, ps[1:])), 'in order, not overlapping'
    # a long stay, then a walk: timed and drawn without the stay
    w = visits.find_walks(dots(T, (*HALL, 300), 5, (*STAIRS, 15)), BOARDS, [])
    assert len(w) == 1 and w[0]['t0'] == T + 299 and w[0]['t1'] == T + 305, w
    assert len(w[0]['path']) == 2 and 8 < w[0]['far'] < 9.5, w
    # one or two dots somewhere else, then back: a glitch
    for n in (1, 2):
        assert not find(dots(T, (*HALL, 30), (*STAIRS, n), (*HALL, 30))), n
    # ...but two dots with a quiet gap before and after are a short visit
    assert find(dots(T, (*HALL, 30), 5, (*STAIRS, 2), 9, (*HALL, 30))) == [('Hall', 'Stairs'), ('Stairs', 'Hall')]
    # 8.5 m in 1 s, both ways: faster than anyone walks, however many dots are there
    assert not find(dots(T, (*HALL, 30), (*STAIRS, 8), (*HALL, 30)))
    # the dot flicking between two boards of one room, and a quiet gap too long to be one walk
    assert not find(dots(T, (*HALL, 30), 1, (*BEDRM, 30), 1, (*HALL, 30)))
    assert not find(dots(T, (*HALL, 30), 90, (*STAIRS, 30)))
    # a short stop on the way doesn't split a walk, a long one does
    via = dots(T, (*STAIRS, 20), 3, (0.5, -2.0, 4), 3, (*HALL, 20))
    assert find(via) == [('Stairs', 'Hall')], find(via)
    # two drawn zones 2 m apart: a short walk counts there
    z = [dict(id='a', name='Bed', x=-6, y=-3.5, w=1.5, h=2), dict(id='b', name='Desk', x=-4.2, y=-1, w=2, h=2)]
    w = visits.find_walks(dots(T, (*BEDRM, 20), 4, (*HALL, 20)), BOARDS, z)
    assert [(v['start'], v['end']) for v in w] == [('Bed', 'Desk')], w

    # line points: the middle of the line between two nodes is not a position
    nodes = [dict(key=f'sat:{i}', x=b['x'], y=b['y']) for i, b in enumerate(BOARDS)] + [dict(key='r:1', x=2.0, y=12.0)]
    mid = (round((4.8 - 3.4) / 2, 2), round((-4.4 - 0.3) / 2, 2))
    rows = dots(T, (*HALL, 10)) + [(T + 10 + i, *mid, 2.9) for i in range(8)]
    assert len(visits.off_lines(rows, nodes)) == 10
    assert len(visits.off_lines(rows, [])) == 18, 'no map: nothing to go by'
    old = dots(T, (*HALL, 10)) + [(T + 10 + i, -1.0, 9.0, 2.9) for i in range(5)]   # a router that moved since
    assert len(visits.off_lines(old, nodes)) == 10
    d = tempfile.mkdtemp()
    with open(os.path.join(d, 'track.jsonl'), 'w') as f:
        f.write(json.dumps(dict(t=1.0, people=[[1, 1, 2.0, 'line']])) + '\n' + json.dumps(dict(t=2.0, people=[[1, 1, 2.0]])) + '\n')
    ix = visits.TrackIndex(d)
    assert [r[0] for r in ix.rows()] == [2.0] and ix.lines == [1.0], 'marked in the log'


def examples():
    """Stored examples cleaned for matching, the unusable ones said, opposite ones warned about."""
    xy = lambda *legs: [[r[1], r[2]] for r in dots(0.0, *legs)]
    tidy = visits.clean_example(xy((*HALL, 20), (*STAIRS, 12)))             # stood still at both ends
    assert tidy['ok'] and len(tidy['path']) == 2 and 8 < tidy['m'] < 9.5, tidy
    laps = visits.clean_example(xy((*HALL, 8), (*STAIRS, 8), (*HALL, 8), (*STAIRS, 8)))
    assert laps['ok'] and laps['path'][0][0] < 0 < laps['path'][1][0], laps   # it starts and ends like one trip
    for legs, why in (([(*HALL, 8), (*STAIRS, 8), (*HALL, 8)], 'there and back'), ([(*HALL, 30)], 'one place'),
                      ([(*HALL, 5), (*STAIRS, 5)] * 3, 'trips')):
        e = visits.clean_example(xy(*legs))
        assert not e['ok'] and why in e['why'], e
    up, down = xy((*HALL, 10), (*STAIRS, 10)), xy((*STAIRS, 10), (*HALL, 10))
    r = visits.route_report(dict(id='r', name='up', examples=[up, down, xy((*HALL, 30))]))
    assert [e['ok'] for e in r['ex']] == [True, True, False] and len(r['use']) == 2
    assert len(r['warn']) == 1 and r['warn'][0].startswith('Opposite directions: 1 against 2'), r['warn']
    assert not visits.route_report(dict(id='r', name='up', examples=[up, up]))['warn']
    # a messy example still teaches; direction matters
    route = [dict(id='r', name='up', examples=[up])]
    ms = visits.moments(dots(0.0, (*HALL, 60), 4, (*STAIRS, 10), 6, (*HALL, 60)), BOARDS, [], 0, 999, route)
    assert [m['route'] for m in ms] == [None, 'up'] and ms[1]['fit'] < 0.5 and 8 < ms[1]['m'] < 9.5, ms


def recording():
    """A walk recorded without a name: what was found, picked and named; reasons; auto stop."""
    import web
    from gui import State
    d = web.Dashboard(State(60), sessions_dir=tempfile.mkdtemp())
    keys = ['sat:02:00:00:00:00:0' + str(i + 1) for i in range(3)]
    d.map_load = lambda: dict(nodes=[dict(b, key=k) for b, k in zip(BOARDS, keys)], zones=[])
    T, log = 4_000_000.0, os.path.join(d.sessions_dir, 'track.jsonl')
    rec = lambda now, **kw: d.route_command('route_rec', kw, now=now)

    def put(rows, mark=()):
        with open(log, 'a') as f:
            for r in rows:
                f.write(json.dumps(dict(t=r[0], people=[[*r[1:], *mark]])) + '\n')
    assert not rec(T, act='stop')[0], 'not recording'
    # there and back: two walks, each named on its own
    assert rec(T, act='start')[0]
    put(dots(T + 1, (*HALL, 8), 4, (*STAIRS, 8), 5, (*HALL, 8)))
    v = d._route_rec_view(T + 35)
    assert v['dots'] == 24 and v['last_s'] == 2 and v['at'] == 'by Hall', v
    ok, msg = rec(T + 35, act='stop')
    assert ok and msg.startswith('2 walks found'), msg
    f = d._route_found_view(T + 36)
    assert [(w['start'], w['end']) for w in f['walks']] == [('Hall', 'Stairs'), ('Stairs', 'Hall')] and d._route_rec is None
    assert d.route_command('route_add', dict(name='to the stairs', path=f['walks'][0]['path'], pick=0))[0]
    assert f['walks'][0]['saved'] == 'to the stairs' and 'saved' not in f['walks'][1]
    rid = d.routes_load()[0]['id']
    # why there was nothing: no fix, only line points, one place
    for at, rows, mark, why in ((1000, [], (), 'No position fix'), (2000, dots(T + 2001, (0.7, -2.4, 6)), ['line'], 'which line moved'),
                                (3000, dots(T + 3001, (*HALL, 20)), (), 'near Hall')):
        rec(T + at, act='start')
        put(rows, mark)
        ok, msg = rec(T + at + 25, act='stop')
        assert not ok and why in msg, msg
    # the dots come a few seconds late: read once more
    rec(T + 4000, act='start')
    put(dots(T + 4001, (*HALL, 9)))
    assert not rec(T + 4012, act='stop')[0] and not d._route_found_view(T + 4013)['final']
    put(dots(T + 4013, (*STAIRS, 4)))
    f = d._route_found_view(T + 4018)
    assert f['final'] and len(f['walks']) == 1, f
    # it stops by itself 15 s after you arrived, not before; an example for a named walk
    assert rec(T + 5000, act='start', id=rid)[0] and d._route_rec['name'] == 'to the stairs'
    put(dots(T + 5001, (*HALL, 8), 4, (*STAIRS, 20)))
    d._route_rec_tick(T + 5020)
    assert d._route_rec, 'just arrived'
    d._route_rec_tick(T + 5030)
    f = d._route_found
    assert d._route_rec is None and f['auto'] and f['id'] == rid and f['walks'][0]['route'] == 'to the stairs', f
    assert d.route_command('route_add', dict(id=rid, path=f['walks'][0]['path'], pick=0))[0]
    # one example deleted: only while the list is the one shown
    bad = [dict(id=rid, i=0, n=3), dict(id=rid, i=2, n=2), dict(id=rid, i=True, n=2), dict(id='x', i=0, n=2)]
    assert not any(d.route_command('route_ex_del', c)[0] for c in bad) and len(d.routes_load()[0]['examples']) == 2
    assert d.route_command('route_ex_del', dict(id=rid, i=0, n=2))[0] and len(d.routes_load()[0]['examples']) == 1
    assert rec(T + 6000, act='cancel')[0] and d._route_found is None
    # a named walk inside a longer run plays its sound once, though the dots go on
    assert d.route_command('route_sound', dict(id=rid, sound='rising', sound_on=['hub']))[0]
    played = []
    d.sound_play = lambda *a: played.append(a)
    put(dots(T + 7000, (*HALL, 30), 4, (*STAIRS, 60)))
    for t in (7036, 7042, 7055, 7060, 7090):
        d._walk_watch(T + t)
    assert len(played) == 1, played


def main():
    walk_finding()
    examples()
    recording()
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
                                                                                  (T + 3000, T + 3001, 'Hall')]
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
    # a 'walk' between two spots both called by one board is no walk ('walked Hall -> Hall')
    jig = [(T2 + i, -3.4 + 0.5, -0.3 - 2.4 * i / 9, 1.5) for i in range(10)]
    assert not visits.moments(jig, BOARDS, ZONES, T2 - 10, T2 + 100)
    # a story mentions its walks
    st = visits.build(walk + [(T2 + 60 + i, -4.6, -3.0, 1.5) for i in range(30)], BOARDS, ZONES, T2 - 10, T2 + 200)
    assert st[0]['walks'] and st[0]['walks'][0]['text'] == 'Stairs → Desk', st[0]
    print('VISITS TESTS PASSED')


if __name__ == '__main__':
    main()
