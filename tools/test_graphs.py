#!/usr/bin/env python3
"""The Live charts' history (graphs.py) and /api/graphs: rows per board, the day in
10 s steps, gaps, links that come and go, a clock set back, and the dashboard's own
rows for the hub, a board heard over the air and one on USB."""
import http.client
import json
import os
import tempfile
import threading
import time

import numpy as np

import graphs
from graphs import DAY_S, FULL_S, MAX_LINKS, N, Board, Graphs, Ring, collapse, spans


def mac(n):
    return ':'.join(f'{x:02x}' for x in (0x02, 0x00, 0x00, 0x00, 0x00, n))       # made-up addresses


def row(fast=0.4, slow=0.5, **kw):
    return dict(dict(name='Kitchen', via='air', state='quiet', fast=fast, slow=slow, moving=False, cal=False, gone=False,
                     acks=90, dbm=-60, empty=80, still=15, move=5, breath=0, rate=None, links=[]), **kw)


def view(g, key, win, now):
    got = g.copy(key, win, now)
    return json.loads(json.dumps(g.view(got, win, now, small=key == 'all'), allow_nan=False))   # real JSON: no NaN


def test_ring():
    r = Ring(5, 2)
    assert r.first() is None and len(r.since(0)[0]) == 0
    for i in range(8):
        r.add(float(i), [i, -i])
    t, v = r.since(5.0)
    assert r.first() == 3.0 and t.tolist() == [5, 6, 7] and v[:, 0].tolist() == [5, 6, 7]


def test_collapse():
    a = np.full((4, N + MAX_LINKS), np.nan, np.float32)
    a[:, 0] = [0.2, 3.0, np.nan, 0.1]            # fast: the highest
    a[:, 5] = [100, 50, np.nan, 30]              # answers: the mean of those there are
    a[:, 4] = [0, 1, 1, 1]                       # gone: only when all were
    one, two = collapse(a)[0], collapse(a, [0, 2])
    assert one[0] == 3.0 and one[5] == 60 and one[4] == 0 and np.isnan(one[6])
    assert abs(two[1][0] - 0.1) < 1e-6 and two[1][5] == 30 and two[1][4] == 1


def test_spans():
    t = np.arange(0, 10, 0.5)
    on = (t >= 2) & (t < 4) | (t == 8)
    assert spans(t, on, 3.0, 0.1) == [[2.0, 4.0], [8.0, 8.5]]
    assert spans(t, on, 3.0, 5.0) == [[2.0, 8.5]]                    # closer than a pixel: one
    hole = np.array([0.0, 0.5, 60.0])
    assert spans(hole, np.array([1, 1, 0]), 3.0, 0.1) == [[0.0, 0.5]]   # never drawn across a hole in the data


def test_history():
    g, t0 = Graphs(), 1.7e9
    n = int(3 * 3600 / 0.5)
    for i in range(n):                           # three hours, twice a second
        now = t0 + i * 0.5
        hit = i == n - 4000                      # one single moving row, 2000 s before the end
        g.step({'hub': row(name='Hub', via='usb'),
                'sat:' + mac(1): row(fast=4.0 if hit else 0.4, moving=hit, state='moving' if hit else 'quiet',
                                     links=[('r', 'Router 1', 'router', 0.6), (mac(9), 'TV', 'device', 2.5 if hit else None)])}, now)
    k = 'sat:' + mac(1)
    b = view(g, k, 120, now)['boards'][0]
    assert b['name'] == 'Kitchen' and 235 <= len(b['t']) <= 242 and max(b['t']) <= 120.1, len(b['t'])
    assert b['fast'][0] == 0.4 and b['slow'][0] == 0.5 and b['moving'] == [] and b['acks'][0] == 90 and b['dbm'][0] == -60
    assert b['p'] == [[80] * len(b['t']), [15] * len(b['t']), [5] * len(b['t'])]
    assert [x['name'] for x in b['links']] == ['Router 1'], "a link with nothing to say in this window has no lane"
    assert abs(b['first'] - t0) < 11, b['first'] - t0
    ten = view(g, k, FULL_S, now)['boards'][0]
    assert len(ten['t']) <= graphs.POINTS + 2
    long_ = view(g, k, 3600, now)['boards'][0]
    assert 300 <= len(long_['t']) <= graphs.POINTS + 2
    assert max(long_['fast']) == 4.0 and len(long_['moving']) == 1, "one short movement is still there hours later"
    a, z = long_['moving'][0]
    assert abs((3600 - 2000) - a) < 15 and z - a <= 15, long_['moving']
    tv = next(x for x in long_['links'] if x['name'] == 'TV')
    assert max(x for x in tv['v'] if x is not None) == 2.5 and [x['kind'] for x in long_['links']] == ['router', 'device']
    day = view(g, k, DAY_S, now)['boards'][0]
    assert len(day['t']) <= graphs.POINTS + 2 and max(day['fast']) == 4.0
    few = g.view(g.copy(k, DAY_S, now), DAY_S, now, points=100)['boards'][0]
    assert len(few['t']) <= 102 and max(few['fast']) == 4.0, "fewer points for a narrow screen: the peak stays"
    both = view(g, 'all', 3600, now)['boards']
    assert [x['key'] for x in both] == ['hub', k] and 'links' not in both[0] and len(both[0]['t']) <= graphs.POINTS_ALL + 2
    assert g.copy('sat:' + mac(7), 60, now) is None
    size = sum(r.v.nbytes + r.t.nbytes for r in (g.boards[k].full, g.boards[k].thin))
    assert size < 1.5e6, f"{size} bytes a board"


def test_gaps():
    g, t0 = Graphs(), 1.7e9
    for i in range(200):
        gone = 100 <= i < 160
        g.step({'hub': row(fast=None if gone else 0.4, slow=None if gone else 0.5, gone=gone, state='gone' if gone else 'quiet',
                           acks=None if gone else 90, empty=None, still=None, move=None, breath=1 if i > 180 else None,
                           rate=14.04 if i > 180 else None)}, t0 + i * 0.5)
    now = t0 + 99.5
    b = view(g, 'hub', 120, now)['boards'][0]
    assert b['gone'] == [[70.5, 100.5]], b['gone']
    assert b['fast'].count(None) == 60 and b['acks'].count(None) == 60 and b['p'] is None
    assert len(b['breath']) == 19 and b['breath'][0][1:] == [14.0, 'possible']
    # the PC's clock set back an hour: the history starts again and doesn't stop
    g.step({'hub': row()}, now - 3600)
    g.step({'hub': row()}, now - 3599)
    assert len(view(g, 'hub', 60, now - 3599)['boards'][0]['t']) == 2
    g.step({'hub': row()}, now - 3610)                             # a few seconds back: skipped, nothing lost
    assert len(view(g, 'hub', 60, now - 3599)['boards'][0]['t']) == 2


def test_links_bounded():
    b, t0 = Board(), 1.7e9
    for i in range(MAX_LINKS + 3):
        b.add(t0, row(links=[(f'd{j}', f'd{j}', 'device', 1.0) for j in range(i)]))
        t0 += 1
    assert len(b.links) == MAX_LINKS and 'd0' in b.links, "links in use keep their place"
    b.add(t0 + 1000, row(links=[('new', 'new', 'device', 0.7)]))
    assert 'new' in b.links and len(b.links) == MAX_LINKS
    col = b.full.since(0)[1][:, N + b.links['new']['col']]
    assert np.isnan(col[:-1]).all() and abs(col[-1] - 0.7) < 1e-6, "never another link's numbers"


def sat_lines(m, i, moving):
    k = 125 if moving else 20            # 50 = its threshold
    return [f"SAT,{m},-50,{i},{3 if moving else 2},{k},{k // 2},95,-58,2,{i},{mac(0xa0)},6",
            f"SATL,{m},{mac(0xa0)}:3:{k}:{k * 4 // 5},{mac(0xb1)}:4:20:19"]


def test_dashboard():
    import web
    from gui import State
    tmp = tempfile.mkdtemp()
    dash = web.Dashboard(State(600), send=None, settings=os.path.join(tmp, 'dashboard.json'), sessions_dir=tmp)
    m = mac(1)
    real = time.time
    clock = [real() - 300]
    web.time.time = lambda: clock[0]
    try:
        for i in range(120):
            clock[0] += 0.5
            for line in sat_lines(m, i, 60 <= i < 80):
                dash.feed(line + '\n')
            dash.tick()
        got = json.loads(json.dumps(dash.graphs_view(m, 60), allow_nan=False))
        b = got['boards'][0]
        assert b['key'] == 'sat:' + m and b['usb'] is False and b['doppler'] is None and b['via'] == 'air'
        assert max(b['fast']) == 2.5 and min(b['fast']) == 0.4 and b['acks'][-1] == 95 and b['dbm'][-1] == -58, b['fast']
        assert len(b['moving']) == 1 and 8 <= b['moving'][0][1] - b['moving'][0][0] <= 25, b['moving']
        assert {x['kind'] for x in b['links']} == {'router', 'device'}, b['links']
        # the reports stop: a gap, then 'not heard'; never a flat line of old numbers
        for _ in range(40):
            clock[0] += 0.5
            dash.tick()
        b = dash.graphs_view(m.upper(), 60)['boards'][0]
        assert b['fast'][-1] is None and b['gone'] and b['state'] == 'gone', b['fast'][-5:]
        assert b['acks'][-1] is None and b['links'][0]['v'][-1] is None
        assert [x['key'] for x in dash.graphs_view('all', 60)['boards']][-1] == 'sat:' + m
        assert dash.graphs_view(mac(8), 60) is None and dash.graphs_view('../x', 60) is None
    finally:
        web.time.time = real

    srv = web.ThreadingHTTPServer(('127.0.0.1', 0), web.make_handler(dash, {'127.0.0.1', 'localhost'}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def get(path, **headers):
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        c.request('GET', path, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    ok = {'X-Ackwave': '1'}
    assert get(f'/api/graphs?key={m}')[0] == 403, "the same rule as the other data endpoints"
    assert get('/graphs.js')[0] == 200
    for q in (f'key={m}&win=600', 'key=all&win=86400', f'key={m}&win=nan', f'key={m}&win=x', f'key={m}&win=-5', f'key={m}&win=1e99',
              f'key={m}&n=80', f'key={m}&n=-1', f'key={m}&n=9999999999', f'key={m}&n=%C2%B2'):
        st, body = get('/api/graphs?' + q, **ok)
        assert st == 200 and json.loads(body)['boards'], (q, st)
    assert json.loads(get(f'/api/graphs?key={m}&win=1e99', **ok)[1])['win'] == DAY_S
    for q in ('key=nope', f'key={mac(8)}', 'key=<b>'):
        assert get('/api/graphs?' + q, **ok)[0] == 404, q
    srv.shutdown()


def test_usb_board():
    """Another board on USB (the demo's): its own scores and its own Doppler."""
    import fake_csi
    import web
    from gui import State
    tmp = tempfile.mkdtemp()
    dash = web.Dashboard(State(600), send=None, settings=os.path.join(tmp, 'dashboard.json'), sessions_dir=tmp)
    real, base = time.time, time.time() - 100
    clock = [base]
    web.time.time = lambda: clock[0]
    ticks = 0
    try:
        for line, t in fake_csi.generate_boards(2):
            m, body = web.split_tag(line)
            if t is None or not m:                       # the hub's own lines: not needed here, and slow to work through
                continue
            if t > 25:
                break
            clock[0] = max(clock[0], base + t)
            dash.feed_other(m, body + '\n', now=clock[0])
            if t * 2 > ticks:
                ticks += 1
                dash.tick()
        b = json.loads(json.dumps(dash.graphs_view(fake_csi.OTHER_BOARDS[0][0], 60), allow_nan=False))['boards'][0]
    finally:
        web.time.time = real
    fast = [x for x in b['fast'] if x is not None]
    assert len(fast) > 15 and 0 < min(fast) < 1 < max(fast), fast
    since = b['fast'][next(i for i, x in enumerate(b['fast']) if x is not None):]
    assert since.count(None) <= 1, "its own signal, not its status lines every few seconds: a line without holes"
    assert b['usb'] and b['via'] == 'usb' and b['moving'] and b['cal'], b['moving']
    assert b['doppler'] and b['doppler']['t'] and b['doppler']['db'], "on USB: its own Doppler"


if __name__ == '__main__':
    for name, f in list(globals().items()):
        if name.startswith('test_'):
            f()
            print(f'ok {name}')
    print('GRAPHS TESTS PASSED')
