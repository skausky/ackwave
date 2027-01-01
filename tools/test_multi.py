"""Step A of several boards (docs/multi-board.md): boards.py's clock
and tags, the dashboard routing lines from several ports and a tagged
stream, the primary chosen by saved MAC, and compare.py."""
import json
import os
import tempfile
import time
import types

import analyze
from boards import ClockMap, House, SatLink, board_ts, split_tag
from compare import compare, report
from fake_csi import OTHER_BOARDS, generate_boards
from gui import State
from timeline import Timeline
from web import Dashboard, LagQueue, pump
import web
# these tests predate automatic links between boards (on only while an alert uses a line
# between two boards, test_web): here they are on by hand, as they were
web.SETTINGS['peer_auto'] = False
SATC_WAIT_S, web.SATC_WAIT_S = web.SATC_WAIT_S, 0        # these boards never say their slots: no waiting for it
import queue


def mac(*b):
    return ':'.join(f'{x:02x}' for x in b)


FIRST = mac(0x24, 0x0a, 0xc4, 0x11, 0x22, 0x33)      # fake_csi's first board
TAGGED = mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01)


def clock():
    c = ClockMap()
    assert c.wall(5_000_000) is None
    c.feed(5_000_000, 1000.30)                  # waited 0.3 s in a buffer
    c.feed(6_000_000, 1001.01)                  # 10 ms
    assert abs(c.offset() - 995.01) < 1e-6 and abs(c.wall(7_000_000) - 1002.01) < 1e-6
    # a clock 20 ppm slow: the offset follows within the window, not stuck at the start
    c2 = ClockMap()
    for s in range(0, 3600, 2):
        c2.feed(int(s * (1 - 20e-6) * 1e6), 5000.0 + s + 0.005)
    want = 5000.0 + 3598 + 0.005 - 3598 * (1 - 20e-6)
    assert abs(c2.offset() - want) < 0.015, (c2.offset(), want)   # a plain minimum would be 72 ms off
    c2.feed(1_000_000, 9000.0)                  # restarted
    assert abs(c2.offset() - 8999.0) < 1e-6
    assert split_tag(f'@{TAGGED},STATE,5,still,0') == (TAGGED, 'STATE,5,still,0')
    assert split_tag('STATE,5') == (None, 'STATE,5') and split_tag('@nope,x') == (None, '@nope,x')
    assert board_ts('CSI,123,0,1') == 123 and board_ts('STATE,9,motion') == 9 and board_ts('DEV,x') is None
    assert board_ts('CSI,garbage,1') is None


def tagged_stream():
    """fake_csi --boards 3 through the dashboard's stdin path: the first
    board is the dashboard as always, the others are watched."""
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(600), settings=os.path.join(tmp, 'dashboard.json'), sessions_dir=tmp)
    q = queue.Queue()
    for line, _t in generate_boards(3, seed=1):
        q.put(line + '\n')
    q.put(None)
    pump(d, q)
    macs = {m for m, *_ in OTHER_BOARDS}
    assert set(d.others) == macs, set(d.others)
    assert d.s.me == FIRST, "the first board is still the dashboard's own"
    for m in macs:
        ob = d.others[m]
        assert ob.clock.offset() is not None and ob.s.det.floor > 0, "its own clock and detector"
    rows = {b['mac']: b for b in d.slow(30)['boards']}
    assert macs <= set(rows), rows
    keys = {p[2] for p in d.timeline.read(time.time() - 600, time.time() + 600)} | set(d._open)
    assert {'sat:' + m for m in macs} <= keys, keys
    lanes = [l['key'] for l in d.timeline_range(1)['lanes']]
    assert lanes[:2] == ['house', 'board'] and all(k.startswith('sat:') for k in lanes[2:4]), lanes


class Log:
    def __init__(self):
        self.main, self.raw = [], []

    def feed(self, line):
        self.main.append(line)

    def feed_raw(self, line):
        self.raw.append(line)


def ports():
    """Two USB ports: the saved hub is the primary, whichever port it is on;
    the other board's lines go to its own state and the raw log, tagged."""
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 'dashboard.json')
    hub = OTHER_BOARDS[0][0]
    with open(path, 'w') as f:
        json.dump({'hub': hub}, f)
    sent = {0: [], 1: []}
    log = Log()
    d = Dashboard(State(600), settings=path, sessions_dir=tmp)
    d.set_sources([sent[0].append, sent[1].append], log)
    rows = list(generate_boards(2, seed=2))
    t0 = time.time()
    for line, t in rows:                         # port 0: the plain board; port 1: the hub
        mac, body = split_tag(line)
        d.feed_src(1 if mac else 0, body + '\n', now=t0 + (t or 0))
    assert d.primary == hub and d.s.me == hub, (d.primary, d.s.me)
    assert d.send is not None and set(d.others) == {FIRST}
    assert log.raw and all(r.startswith(f'@{FIRST},') for r in log.raw)
    assert log.main and not any(l.startswith('@') for l in log.main)
    # nothing but its key goes to a watched board
    assert all(c.startswith(('KEY', 'PEERKEY')) for c in sent[0]), sent[0]


def comparing():
    a = [(0, 10), (20, 21), (40, 41.5), (60, 70)]
    b = [(1, 9), (21.5, 22), (80, 90)]
    c = compare(a, b)
    assert (c['both_a'], c['only_a'], c['only_b'], c['both_b']) == (2, 2, 1, 2), c
    assert (c['a_brief'], c['a_brief_confirmed'], c['a_long'], c['a_long_confirmed']) == (2, 1, 2, 1), c
    assert compare([], b)['only_b'] == 3 and compare(a, [])['only_a'] == 4
    spans = [(0, 10, 'board', 'Board'), (1, 9, 'sat:x', 'Kitchen'), (30, 31, 'sat:x', 'Kitchen'),
             (2, 3, 'ap:0', 'Router 1')]
    txt = '\n'.join(report(spans))
    assert 'Board vs Kitchen' in txt and 'only Kitchen      1' in txt, txt
    assert 'nothing to compare' in report([(0, 1, 'board', 'Board')])[0]


def house():
    """Combining the boards' verdicts: one board is always its own verdict;
    'confirm' lets a blip through only with a second board; 'two' needs two."""
    h = House()
    h.update({'board': True}, 0.0)
    for rule in ('any', 'confirm', 'two'):
        assert h.verdict(rule, 0.1, 1) == (True, ['board']), "one board: exactly its verdict"
    h = House()
    h.update({'board': False, 'K': True}, 10.0)
    assert h.verdict('any', 10.5, 2)[0]
    assert not h.verdict('confirm', 10.5, 2)[0], "a lone blip waits"
    assert h.verdict('confirm', 12.1, 2) == (True, ['K']), "lasting 2 s: counts alone"
    assert not h.verdict('two', 12.1, 2)[0]
    h.update({'board': True, 'K': True}, 12.5)
    assert h.verdict('two', 12.6, 2)[0] and h.verdict('confirm', 12.6, 2)[1] == ['K', 'board']
    # a short one confirmed by another board that just stopped (within 1.5 s)
    h2 = House()
    h2.update({'board': True, 'K': False}, 20.0)
    h2.update({'board': False, 'K': False}, 21.0)
    h2.update({'board': False, 'K': True}, 21.5)
    assert h2.verdict('confirm', 21.6, 2)[0] and h2.verdict('two', 21.6, 2)[0]
    h2.update({'board': False, 'K': True}, 24.0)
    assert not h2.verdict('two', 24.0, 2)[0], "too long ago"
    h2.update({'board': False}, 25.0)                # K went quiet: its motion ended
    assert not h2.verdict('any', 25.0, 2)[0]
    # in the dashboard: a satellite's report drives the light, the badge and the timeline
    import tempfile
    from web import Dashboard
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(60), send=lambda c: None, settings=os.path.join(tmp, 'dashboard.json'),
                  sessions_dir=tmp)
    d.light.update = lambda on: setattr(d, '_light_on', on)
    for line, _t in generate_boards(1, seed=4):
        if not line.startswith('SAT,'):              # the demo's own satellite: not here
            d.feed(line + '\n')
    assert d.slow(30)['house']['boards'] == 1
    sat = mac(0xc4, 0x9e, 0x7e, 1, 2, 3)
    for i in range(6):                               # 3 s of motion from the satellite alone
        d.feed(f'SAT,{sat},-40,{i},3,90,70,95,-60,1,{i}\n')
        d.house.since[sat] -= 0.6                    # time passes
        d.tick()
    hs = d.slow(30)['house']
    assert hs['boards'] == 2 and hs['motion'] and hs['by'] == [f'Board {sat[-5:]}'], hs
    assert d._light_on is True, "a satellite's motion switches the light"
    b = d.fast(30)['header']['badge']
    assert b['word'] == 'MOTION' and sat[-5:] in b['head'], b
    if not d._motion_now():                          # the instant replay: the hub's motion is old
        d.house.ended.pop('board', None)
    assert d.command({'cmd': 'house_rule', 'rule': 'two'})[0] and d.cfg['house_rule'] == 'two'
    d.tick()
    assert not d.slow(30)['house']['motion'], "two boards needed now"
    assert not d.command({'cmd': 'house_rule', 'rule': 'nope'})[0]
    # the hub need not count: only the satellite drives the light then
    assert d.command({'cmd': 'house_rule', 'rule': 'any'})[0]
    ok, msg = d.command({'cmd': 'house_use', 'key': 'board', 'use': False})
    assert ok and 'no longer counts' in msg and d.cfg['house_off'] == ['board']
    d.house.since.pop('board', None)
    d.feed(f'SAT,{sat},-40,50,2,10,10,95,-60,1,50\n')      # the satellite: still
    d.tick()
    assert not d.slow(30)['house']['motion'], "the hub's motion no longer counts (the House lane; alerts: rules)"
    src = {x['key']: x['use'] for x in d.slow(30)['house']['sources']}
    assert src == {'board': False, sat: True}, src
    assert not d.command({'cmd': 'house_use', 'key': 'nope', 'use': True})[0]
    assert not d.command({'cmd': 'house_use', 'key': 'board', 'use': 'yes'})[0]
    assert d.command({'cmd': 'house_use', 'key': 'board', 'use': True})[0] and d.cfg['house_off'] == []
    d0 = Dashboard(State(60), settings=os.path.join(tmp, 'alone.json'))
    d0.cfg['house_off'] = ['board']                           # alone, the hub always counts
    d0.s.det.motion, d0.s.det.floor = True, 0.02
    d0._motion_now = lambda: True
    assert d0._house()[0], "one board: exactly its verdict"
    with open(os.path.join(tmp, 'dashboard.json')) as f:
        assert json.load(f)['house_rule'] == 'any'


def sat_links():
    """Other boards' links (SATL) judged per link against each link's own quiet
    level; the survey (SURV) kept; the map gets each link's far end."""
    from analyze import parse_line
    import tempfile
    from web import Dashboard
    R, D, S = mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1), mac(0x50, 0x02, 0x91, 1, 2, 3), mac(0xc4, 0x9e, 0x7e, 9, 9, 9)
    ev = parse_line(f'SATL,{S},{R}:3:44:30,{D}:4:60:20')
    assert ev == ('satl', dict(mac=S, links=[dict(mac=R, flags=3, ks=2.2, kl=1.5),
                                              dict(mac=D, flags=4, ks=3.0, kl=1.0)])), ev
    assert parse_line(f'SURV,{S},{R}:0:-60,{D}:2:-71')[1]['seen'][1] == dict(mac=D, kind='device', rssi=-71)
    assert parse_line(f'SATL,{S},{R}:3:44') is None and parse_line('SATL,nope') is None
    ln = SatLink(4)                                   # a noisy device link: quiet at 2.5x the floor
    t = 0.0
    for _ in range(600):
        t += 0.5
        assert not ln.feed(2.5, 2.4, t), "its own noise is not motion"
    assert ln.feed(9.0, 3.0, t + 0.5), "well above its own quiet level: motion"
    assert ln.feed(6.0, 2.6, t + 1.0), "still over the off level"
    assert not ln.feed(2.4, 2.4, t + 1.5)
    # 2026-11-24 21:20: after a router switch two links came up above their threshold
    # and stayed 'moving' for 12 h (the quiet level only learned while quiet)
    ln, t = SatLink(3), 0.0
    ln.feed(1.0, 1.0, t)
    stuck = 0
    for _ in range(4 * 600):                          # 10 min at 4 reports/s, steady at 1.6x
        t += 0.25
        stuck += ln.feed(1.6, 1.6, t)
    assert not ln.moving and stuck < 4 * 60, f"a steady link is not movement for ever ({stuck} reports moving)"
    # a sleeper-like rhythm (15 s of movement a minute) keeps its quiet level low: each burst still counts
    ln, t, hits = SatLink(3), 0.0, 0
    for i in range(4 * 1800):
        t += 0.25
        burst = (i // 4) % 60 < 15
        m = ln.feed(4.0 if burst else 1.0, 2.0 if burst else 1.0, t)
        hits += m and burst and i > 4 * 600
    assert hits > 0.8 * 4 * 15 * 20, f"the bursts are still seen once it has learned ({hits})"
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(60), settings=os.path.join(tmp, 'dashboard.json'))
    d.feed(f'ME,{FIRST}\n')
    d.feed(f'LEARNED,1,{R}\n')
    d.feed(f'SATL,{S},{R}:3:22:21\n')               # before its sealed report: not taken
    assert S not in d.sat_links
    d.feed(f'SAT,{S},-40,1,2,20,15,96,-57,2,60,{R},6\n')
    for i in range(10):
        d.feed(f'SATL,{S},{R}:3:22:21,{FIRST}:4:25:24,{D}:4:30:28\n')
    d.feed(f'SURV,{S},{R}:0:-60,{FIRST}:1:-58\n')
    sl = d.slow(30)
    mb = sl['map_boards'][0]
    hr = sl['hearings']                             # who hears whom: the Map places from these
    RK = 'r:' + R.lower()                           # a router is keyed by its address
    assert ['sat:' + S, -60] in hr[RK] and ['sat:' + S, -58] in hr['hub'], hr
    assert ['hub', -40] in hr['sat:' + S], hr
    keys = {l['key']: l for l in mb['links']}
    assert set(keys) == {RK, 'hub', D} and keys[RK]['router'] and not keys[D]['router'], keys
    assert keys[RK]['name'] == 'Router 2', "a router the hub watches keeps the hub's name for it"
    assert mb['router'] == RK, "a router the hub watches shares its dot"
    assert d.surveys[S][FIRST]['rssi'] == -58


def quick_end_and_auto_links():
    """A satellite stops 'moving' FAST_END_TAIL_S after its fast window drops (movement only
    the slow window saw is kept); links between boards on automatic follow the map too."""
    import tempfile
    from web import Dashboard
    d = Dashboard(State(60), settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    k, T = 'sat:' + mac(0xc4, 0x9e, 0x7e, 1, 1, 1), web.FAST_END_TAIL_S
    assert d._fast_end(k, True, 1.3, 100.0)                     # the fast window over its threshold
    assert d._fast_end(k, True, 0.4, 101.0), "just dropped: the tail isn't cut at once"
    assert not d._fast_end(k, True, 0.4, 101.0 + T), "ended FAST_END_TAIL_S after the fast window dropped"
    assert not d._fast_end(k, True, 0.3, 105.0), "the slow window alone doesn't bring it back"
    assert d._fast_end(k, True, 0.9, 106.0), "the fast window rising again does"
    assert not d._fast_end(k, False, 0.2, 107.0)
    k2 = 'sat:' + mac(0xc4, 0x9e, 0x7e, 2, 2, 2)                          # gentle: the fast window never rose
    assert all(d._fast_end(k2, True, 0.3, 200.0 + i) for i in range(10)), "slow-window movement as before"
    # automatic: off with no line alert and nothing on the map; on once two boards place people
    d.cfg['peer_auto'] = True
    assert not d.board_lines_wanted() and not d.map_tracks() and not d._peer_on()
    assert d.map_save(dict(nodes=[dict(key=k, name='A', x=1.0, y=2.0, placed=True)]))[0]
    d._layout_at = -9.0
    assert d.map_tracks() and d._peer_on(), "one board on the map and the hub: the map places people"
    d.map_save(dict(nodes=[dict(key=k, name='A', x=1.0, y=2.0, placed=True)], track_off=['hub'], edits=['track_off']))
    d._layout_at = -9.0
    assert not d.map_tracks() and not d._peer_on(), "one board alone can't place anyone"
    d.cfg['peer_auto'] = False
    d.cfg['peer_links'] = False
    d._layout_at = -9.0
    assert not d._peer_on(), "by hand: off stays off"


def updates():
    """A board fetching the hub's firmware, and the hub's own trial: said once each, junk ignored."""
    from web import Dashboard
    S1 = mac(0xc4, 0x9e, 0x7e, 1, 1, 1)
    d = Dashboard(State(60), send=lambda c: None)
    d.feed(f'ME,{FIRST}\n')
    n = len(d.events)
    for ln in (f'OTASRV,{S1},-1,800000', f'OTASRV,{S1},-1,800000', f'OTASRV,{S1},0,800000', f'OTASRV,{S1},65536,800000',
               f'OTASRV,{S1},798720,800000', 'SLOT,ota_0,kept', 'SLOT,ota_0,trial', 'SLOT,kept', 'SLOT,undo', 'SLOT,ota_1,kept,undone',
               'OTA,refused,not-signed', 'OTASRV,x,0,1', f'OTASRV,{S1},zz,1', 'OTASRV', 'SLOT', 'OTA', 'OTA,closed'):
        d.feed(ln + '\n')
    got = [e['text'] for e in list(d.events)[n:] if 'firmware' in e['text'] or 'update' in e['text']]
    assert len(got) == 6 and 'looking for an update' in got[0] and 'fetching' in got[1] and 'on trial' in got[2], got
    assert 'old one returns' in got[3] and 'old one is back' in got[4] and got[5] == 'Hub: an update was refused (not-signed)', got
    assert not any(S1 in t for t in got), got


def time_of_flight():
    """Settings, Measure distances: every board gets TOF,<min>; their totals are worked out and kept, names not MACs."""
    import tempfile
    import tof
    from web import Dashboard
    S1, T = mac(0xc4, 0x9e, 0x7e, 1, 1, 1), mac(0x10, 0, 0, 0, 0, 9)
    sent, where = [], tempfile.mkdtemp()
    d = Dashboard(State(60), send=sent.append, settings=os.path.join(where, 'dashboard.json'))
    line = f'TOFT,{S1},{FIRST},{T},6000,18000000,54000000000,-50,-60\n'
    d.feed(f'ME,{FIRST}\n')
    d.feed(f'SAT,{S1},-40,1,2,20,15,96,-57,2,60,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
    d.feed(line)
    assert d.tof is None and d._tof_view() is None, 'not asked for: not kept'
    for bad in (None, -1, 721, True, '30'):
        assert not d.command(dict(cmd='tof', minutes=bad))[0]
    assert d.command(dict(cmd='tof', minutes=30))[0]
    d.tick()
    assert 'TOF,30' in sent and f'SATCMD,{S1},TOF,30' in sent, sent
    assert d.tof['lines'][0].startswith('started:'), 'just asked: no word about firmware'
    d.tof['at'], d.tof['since'] = 0.0, time.time() - 200
    d.tick()
    assert 'firmware' in d.tof['lines'][0], d.tof['lines']
    d.tof['at'] = 0.0
    d.feed(line)
    d.tof['at'] = 0.0
    d.tick()
    d.feed(line)                                 # worked out as the lines come in, the lock held
    v = d._tof_view()
    assert v['lines'][0] == '1 listening, 1 poking, 1 poked, 6000 answers timed', v
    assert not any(FIRST in ln or S1 in ln for ln in v['lines'])
    assert open(os.path.join(where, 'tof.log')).read().startswith(f'TOFT,{S1},{FIRST},{T},6000,')
    kept = os.listdir(os.path.join(where, 'tof-runs'))       # and each run in a file of its own
    head, got, _raw = tof.read_run(os.path.join(where, 'tof-runs', kept[0]))
    assert len(kept) == 1 and head['hub'] == FIRST and not head['moved'] and FIRST in head['spots'], head
    assert {k[2] for k in got} == {T}, got
    tot = d.tof['tot']
    assert d.command(dict(cmd='tof', minutes=60))[0] and d.tof['tot'] is tot, 'longer: it goes on'
    assert d.command(dict(cmd='tof', minutes=0))[0] and d.tof['until'] <= time.time()
    # its spots go into the automatic placement: surer than signal strength, never over yours, none after a board moved
    lay = dict(nodes=[dict(key='sat:' + S1, x=1, y=1, floor=2, placed=True), dict(key=T, x=0, y=0)])
    d.tof_spots = dict(boards=d._tof_boards(lay), spots={T: dict(x=-5.6, y=0.1, err_m=0.8, floor=2, at=1)})
    d._tof_save()
    assert d._tof_load() == d.tof_spots
    place = lambda lay, was=None: (lambda o: (d._tof_place(o, lay, 0), o.get(T))[1])({T: was} if was else {})
    rough = dict(x=-4.6, y=0.8, err_m=8.1)
    assert place(lay, rough)['x'] == -5.6 and place(lay)['floor'] == 2
    assert place(lay, dict(rough, err_m=0.5))['x'] == -4.6
    node = lambda **k: dict(lay, nodes=[lay['nodes'][0], dict(lay['nodes'][1], **k)])
    assert place(node(placed=True)) is None and place(node(floor=1)) is None and place(node(hint=[3, 3, 2])) is None
    assert place(node(hint=[-5, 0, 2]))['tof'] is True
    assert place(dict(lay, nodes=[dict(lay['nodes'][0], x=2), lay['nodes'][1]])) is None


def presence_leds():
    """Presence on a board's LED: LEDPRES is saved per board and sent through the hub;
    PRES,<secs> goes when someone is here and each minute while it lasts, PRES,0 when
    they leave; a refusal (older firmware) stops it until it is set again; the hub
    shows presence once it reports LEDPRES itself."""
    import tempfile
    from web import Dashboard
    S1 = mac(0xc4, 0x9e, 0x7e, 1, 1, 1)
    sent = []
    d = Dashboard(State(60), send=sent.append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    d.feed(f'ME,{FIRST}\n')
    d.feed(f'SAT,{S1},-40,1,2,20,15,96,-57,2,60,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
    d.tick()
    assert 'presence' in d.bstates['sat:' + S1] and 'text' in d.bstates['sat:' + S1]['presence']
    assert not d.command(dict(cmd='ledpres', board=S1, pattern='wobble', color='#00a0ff'))[0]
    assert not d.command(dict(cmd='ledpres', board=S1, pattern='glow', color='blue'))[0]
    sent.clear()
    ok, msg = d.command(dict(cmd='ledpres', board=S1, pattern='breathe', color='#00A0FF'))
    assert ok and 'on' in msg, msg
    assert f'SATCMD,{S1},LEDPRES,breathe,00a0ff' in sent, sent
    assert d.cfg['board_cfg'][S1]['LEDPRES'] == 'LEDPRES,breathe,00a0ff'
    d.feed(f'SATCMD,{S1},done,2\n')
    assert d._pres_leds() == {'sat:' + S1: True}, "the hub reports no LEDPRES: only the board"

    def step(t, here):
        sent.clear()
        d.bstates = {'sat:' + S1: dict(presence=dict(here=here))}
        d._pres_led_step(t)
        d._flush()
        return [c for c in sent if ',PRES,' in c or c.startswith('PRES,')]
    assert step(1000.0, True) == [f'SATCMD,{S1},PRES,{web.PRES_HOLD_S}']
    d.feed(f'SATCMD,{S1},done,3\n')
    assert step(1010.0, True) == [], "held on the board: not sent each second"
    assert step(1000.0 + web.PRES_EVERY_S, True) == [f'SATCMD,{S1},PRES,{web.PRES_HOLD_S}'], "again each minute"
    d.feed(f'SATCMD,{S1},done,4\n')
    assert step(1100.0, False) == [f'SATCMD,{S1},PRES,0'], "they left: off at once"
    d.feed(f'SATCMD,{S1},done,5\n')
    assert step(1110.0, False) == []
    assert not any(e['text'].endswith('(pres)') for e in d.events), "no event each minute"
    # a PRES that never arrived (the board out of reach): sent again at the next step, not a minute later
    assert step(1120.0, True) == [f'SATCMD,{S1},PRES,{web.PRES_HOLD_S}']
    d.feed(f'SATCMD,{S1},failed,6\n')
    assert step(1121.0, True) == [f'SATCMD,{S1},PRES,{web.PRES_HOLD_S}'], "resent at once"
    d.feed(f'SATCMD,{S1},done,7\n')
    assert step(1122.0, True) == []
    step(1123.0, False)
    d.feed(f'SATCMD,{S1},done,8\n')
    # an older hub or board refuses it: not sent again until set again
    step(1200.0, True)
    d.feed(f'SATCMD,{S1},error,not-allowed\n')
    assert step(1300.0, True) == [] and d._pres_leds() == {}
    assert d._sat_settings_view(S1)['LEDPRES']['refused']
    d.command(dict(cmd='ledpres', board=S1, pattern='glow', color='#00ff00'))
    assert d._pres_leds() == {'sat:' + S1: True}
    # off: no PRES any more
    d.command(dict(cmd='ledpres', board=S1, pattern='off'))
    assert d.cfg['board_cfg'][S1]['LEDPRES'] == 'LEDPRES,off' and d._pres_leds() == {}
    # the hub: once it reports LEDPRES (new firmware), straight over USB
    d.feed('LEDPRES,glow,00ff00\n')
    assert d.s.ledpres == dict(on=True, pattern='glow', color='#00ff00')
    sent.clear()
    d.bstates = {'hub': dict(presence=dict(here=True))}
    d._pres_led_step(2000.0)
    d._flush()
    assert f'PRES,{web.PRES_HOLD_S}' in sent, sent
    d.feed('LEDPRES,live,00a0ff\n')
    assert d.s.ledpres == dict(on=True, pattern='live', color='#00a0ff')
    d.feed('LEDPRES,off\n')
    assert d.s.ledpres == dict(on=False) and 'hub' not in d._pres_leds()
    sent.clear()
    assert d.command(dict(cmd='ledpres', pattern='breathe', color='#123456'))[0] and 'LEDPRES,breathe,123456' in sent


def find_now():
    """Find my devices: `find` works the spots out on the next step, not in half a minute, touches no
    spot placed by hand, and every spot carries a name."""
    import tempfile
    from web import Dashboard
    d = Dashboard(State(60), send=lambda _: None, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    was = json.dumps(d.cfg, sort_keys=True, default=str)
    d._locate_at = d._heard_at = 1e12
    assert d.command(dict(cmd='find')) == (True, 'Looking')
    assert d._locate_at == d._heard_at == 0.0 and json.dumps(d.cfg, sort_keys=True, default=str) == was


def homes_stay():
    """Two houses, one network each. Listening to the other one must not move the first one's devices over
    there (2026-12-31: a plug jumped 19 m), and one out of earshot keeps its last spot, also after a restart."""
    import math
    import tempfile
    import time
    from web import Dashboard
    S = ['sat:' + mac(0xc4, 0x9e, 0x7e, i, i, i) for i in (1, 2, 3)]
    PLUG, TV = mac(0x5c, 0xaa, 0xfd, 1, 1, 1), mac(0x5c, 0xaa, 0xfd, 2, 2, 2)
    spots = {'hub': (0.0, 0.0), S[0]: (7.0, 0.5), S[1]: (0.5, 6.0), S[2]: (6.5, 6.5)}
    home = dict(id='a', name='A', x=-1.0, y=-1.0, w=9.0, h=9.0, net='NetA')
    far = dict(id='b', name='B', x=-1.0, y=-25.0, w=9.0, h=9.0, net='NetB')
    lvl = lambda a, b, P: round(P - 28 * math.log10(max(0.5, math.dist(a, b))), 1)
    base = {t: [[o, lvl(spots[o], spots[t], -42.0)] for o in spots if o != t] for t in spots}
    heard = dict(base)
    path = os.path.join(tempfile.mkdtemp(), 'dashboard.json')

    def start():
        d = Dashboard(State(60), send=[].append, settings=path)
        d._hearings = lambda: heard
        return d

    def listen(d, net):
        d.s.network = ('chosen', net)
        nodes = [dict(key=k, name='b', x=x, y=y, placed=True) for k, (x, y) in spots.items() if k != 'hub'] \
            + [dict(key=k, name='d', x=0.0, y=0.0, placed=False) for k in (PLUG, TV)]
        zones = [dict(z, watch=True) if z['net'] == net else dict(z) for z in (home, far)]
        assert d._map_write(dict(nodes=nodes, zones=zones))[0]

    def look(d, n=1):
        for _ in range(n):
            d._layout_at, d._locate_at, d._heard_at = -9.0, 0.0, 0.0
            d._locate_step()
    d = start()
    listen(d, 'NetA')
    heard[PLUG] = [[o, lvl(spots[o], (1.0, 1.0), -48.0)] for o in spots]
    look(d, 5)
    at = d.located[PLUG]
    assert math.dist((at['x'], at['y']), (1.0, 1.0)) < 1.5 and not at['elsewhere'], at
    # the other network: the boards' last surveys still name the plug
    listen(d, 'NetB')
    look(d)
    g = d.located[PLUG]
    assert (g['x'], g['y']) == (at['x'], at['y']) and g['past'] and g['elsewhere'], g
    # later still heard now and then (the same channel): still in its own house
    d._loc_since = time.time() - 200
    look(d, 2)
    g = d.located[PLUG]
    assert math.dist((g['x'], g['y']), (1.0, 1.0)) < 1.5 and g['elsewhere'], g
    # a device of the other network goes in the other house
    heard[TV] = [[o, lvl(spots[o], (3.0, -20.0), -42.0)] for o in spots]
    del heard[PLUG]
    look(d)
    assert -25 <= d.located[TV]['y'] <= -16 and not d.located[TV]['elsewhere'], d.located[TV]
    d._homes_at = 0.0
    d._homes_save(time.time())
    # restarted, the plug silent: where it was, and the map shifted takes it along
    d = start()
    home['x'] += 2.0
    listen(d, 'NetB')
    d._heard_avg.clear()
    look(d)
    g = d.located[PLUG]
    assert g['past'] and abs(g['x'] - at['x'] - 2.0) < 0.02, (g, at)
    # moved for good (sold, taken along): after long enough on the other network it belongs there
    heard[PLUG] = heard[TV]
    d._heard_avg.clear()
    look(d, d.HOME_MAX + 2)
    assert not d.located[PLUG]['elsewhere'] and d.located[PLUG]['y'] < -16, d.located[PLUG]
    # a torn file is no reason to stop
    with open(d._homes_path(), 'w') as f:
        f.write('{"x": {"net": 3}, "y"')
    assert start()._homes_load() == {}


def pi_places_radios():
    """The Pi places what you haven't, from how loudly the placed boards hear it, inside the
    area you drew (a page needn't be open); the check locates each placed board from the others."""
    import math
    import tempfile
    from web import Dashboard
    A_, B_, C_ = ('sat:' + mac(0xc4, 0x9e, 0x7e, i, i, i) for i in (1, 2, 3))
    R, DEV, FAR = 'r:' + mac(0xaa, 0xbb, 0xcc, 1, 2, 3), mac(0x5c, 0xaa, 0xfd, 9, 9, 9), mac(0x5c, 0xaa, 0xfd, 7, 7, 7)
    spots = {'hub': (0.0, 0.0), A_: (7.0, 0.5), B_: (0.5, 6.0), C_: (6.5, 6.5)}
    d = Dashboard(State(60), send=[].append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    nodes = [dict(key=k, name=k[-5:], x=x, y=y, placed=True) for k, (x, y) in spots.items() if k != 'hub']
    nodes += [dict(key=R, name='router', x=20.0, y=20.0, placed=False), dict(key=DEV, name='phone', x=0.0, y=0.0, placed=False),
              dict(key='old:ap', name='old', x=1.0, y=1.0, placed=False)]
    assert d.map_save(dict(nodes=nodes, zones=[dict(id='house', name='House', x=-1.0, y=-1.0, w=9.0, h=9.0, watch=True)]))[0]
    d._layout_at = -9.0
    lvl = lambda a, b, P: round(P - 28 * math.log10(max(0.5, math.dist(a, b))), 1)
    truth = {R: ((3.0, 2.0), -36.0), DEV: ((5.0, 5.0), -45.0)}
    heard = {t: [[o, lvl(spots[o], spots[t], -42.0)] for o in spots if o != t] for t in spots}
    for k, (p_, P) in truth.items():
        heard[k] = [[o, lvl(spots[o], p_, P)] for o in spots]
    d._hearings = lambda: heard
    d.wv = dict(ends={DEV: {}})                                # the hub links to the phone
    d._locate_step()
    assert set(d.located) == {R, DEV}, d.located
    for k, (p_, _P) in truth.items():
        g = d.located[k]
        assert math.dist((g['x'], g['y']), p_) < 1.0 and g['in_area'] and g['err_m'] < 3, (k, g)
    c = d.loc_check
    assert {r['key'] for r in c['rows']} == {'hub', A_, B_, C_} and c['mean_err'] < 1.0, c
    assert c['env'] and abs(c['env']['n'] - 2.8) < 0.3
    # a device nobody links to is kept in the area too (signal strength can't say it isn't)...
    heard[FAR] = [[o, lvl(spots[o], (14.0, 3.0), -45.0)] for o in spots]
    nodes.append(dict(key=FAR, name='far', x=0.0, y=0.0, placed=False))
    d.map_save(dict(nodes=nodes, zones=[dict(id='house', name='House', x=-1.0, y=-1.0, w=9.0, h=9.0, watch=True)]))
    d._layout_at = -9.0
    d._locate_at = d._heard_at = 0.0
    d._locate_step()
    g = d.located[FAR]
    assert g['in_area'] and not g['outside'] and -1 <= g['x'] <= 8 and -1 <= g['y'] <= 8, g
    # ...but one beside your boards, far too loud for a watched house 20 m away, is placed by the boards
    d.map_save(dict(nodes=nodes, zones=[dict(id='house', name='Other', x=25.0, y=-1.0, w=9.0, h=9.0, watch=True)], edits=['zones']))
    heard[DEV] = [[o, lvl(spots[o], (1.0, 1.0), -42.0)] for o in spots]
    d._heard_avg.clear()
    d._layout_at = -9.0
    d._locate_at = d._heard_at = 0.0
    d._locate_step()
    g = d.located[DEV]
    assert g['outside'] and math.dist((g['x'], g['y']), (1.0, 1.0)) < 1.5, g
    # a house with no board in it (a guest house): shown around its middle, as wide as it, and why; not on a made-up spot
    G1, G2 = mac(0x5c, 0xaa, 0xfd, 6, 6, 1), mac(0x5c, 0xaa, 0xfd, 6, 6, 2)
    for k, at in ((G1, (32.0, 6.0)), (G2, (26.0, 1.0))):
        heard[k] = [[o, lvl(spots[o], at, -52.0)] for o in spots]
    more = nodes + [dict(key=k, name=k, x=0.0, y=0.0, placed=False) for k in (G1, G2)]
    other = dict(id='house', name='Other', x=25.0, y=-1.0, w=9.0, h=9.0, watch=True)

    def again(ns):
        d.map_save(dict(nodes=ns, zones=[other], edits=['zones'] + ['node:' + n['key'] for n in ns]))
        d._layout_at, d._locate_at, d._heard_at = -9.0, 0.0, 0.0
        d._heard_avg.clear()
        d._locate_step()
    again(more)
    g, g2 = d.located[G1], d.located[G2]
    assert g['vague'] and math.dist((g['x'], g['y']), (29.5, 3.5)) < 1.5 and 6 < g['err_m'] < 6.5 and '2 boards inside' in g['warn'][0], g
    assert (g['x'], g['y']) != (g2['x'], g2['y']), 'not on one dot'
    assert not d.located[DEV].get('vague') and d.located[DEV]['outside'], 'one by your boards is still placed there'
    # three boards moved in: placed for real
    keep = dict(spots), {k: heard[k] for k in heard}
    spots.update({A_: (26.0, 0.0), B_: (26.0, 7.0), C_: (33.0, 3.5)})
    for t in spots:
        heard[t] = [[o, lvl(spots[o], spots[t], -42.0)] for o in spots if o != t]
    heard[G1] = [[o, lvl(spots[o], (28.0, 3.0), -52.0)] for o in spots]
    again([dict(n, x=spots[n['key']][0], y=spots[n['key']][1]) if n['key'] in spots else n for n in more])
    g = d.located[G1]
    assert not g.get("vague") and math.dist((g["x"], g["y"]), (28.0, 3.0)) < 1.5, g
    spots.clear(); spots.update(keep[0]); heard.clear(); heard.update(keep[1])
    del heard[G1], heard[G2]
    d.map_save(dict(nodes=nodes, zones=[dict(id='house', name='House', x=-1.0, y=-1.0, w=9.0, h=9.0, watch=True)],
                    edits=['zones'] + ['node:' + n['key'] for n in nodes]))
    d._heard_avg.clear()
    # placed by you: left alone; the router you placed joins the check
    nodes = [dict(n, placed=True, x=3.0, y=2.0) if n['key'] == R else n for n in nodes]
    assert d.map_save(dict(nodes=nodes, edits=['node:' + R]))[0]
    d._layout_at = -9.0
    d._locate_at = d._heard_at = 0.0
    d._locate_step()
    assert R not in d.located and any(r['key'] == R and r['err_m'] < 1.0 for r in d.loc_check['rows']), d.loc_check
    # the area you drew covers only part of the house, the router is beyond it (as live: 'South Zone'):
    # a router stays inside the area you drew (2026-12-18: they kept leaving it), pressed on its edge,
    # and that is said so you can draw the area bigger
    R2 = 'r:' + mac(0xaa, 0xbb, 0xcc, 4, 5, 6)
    heard[R2] = [[o, lvl(spots[o], (12.0, 3.0), -36.0)] for o in spots]
    nodes.append(dict(key=R2, name='target', x=0.0, y=0.0, placed=False))
    d.map_save(dict(nodes=nodes, zones=[dict(id='house', name='Part', x=-1.0, y=-1.0, w=4.0, h=9.0, watch=True)],
                    edits=['zones', 'node:' + R2]))
    d._layout_at = -9.0
    d._locate_at = d._heard_at = 0.0
    d._locate_step()
    g = d.located[R2]
    assert not g['outside'] and g['in_area'] and g['warn'][0].startswith('at the edge of the area'), g
    assert 2.0 <= g['x'] <= 3.0, g                            # inside, at the area's right edge
    # just after a restart the hub's router link has no address yet ('ap:0'): never a second router
    from web import Dashboard as _D
    d2 = _D(State(60), settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    d2._radio = lambda: [dict(key='ap:0', node=None, rssi=-49), dict(key='ap:0', node='r:' + mac(0xaa, 0xbb, 0xcc, 1, 2, 3), rssi=-49)]
    h2 = d2._hearings()
    assert 'ap:0' not in h2 and h2['r:' + mac(0xaa, 0xbb, 0xcc, 1, 2, 3)] == [['hub', -49]], h2
    v = d.slow_view() if hasattr(d, 'slow_view') else None
    if v is not None:
        assert 'located' in v and 'loc_check' in v


def devices_in_use():
    """A device someone handles: its links react while the boards that link to it see
    nothing themselves; held a little after; a board moving itself doesn't count; it
    keeps that board's presence."""
    import tempfile
    from web import Dashboard
    d = Dashboard(State(60), settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    PH, LT = mac(0x5c, 0xaa, 0xfd, 9, 9, 9), mac(0x5c, 0xaa, 0xfd, 8, 8, 8)
    S1 = 'sat:' + mac(0xc4, 0x9e, 0x7e, 1, 1, 1)
    ends = {PH: dict(kind='device', name='phone'), LT: dict(kind='device', name='laptop'), 'hub': dict(kind='board'), S1: dict(kind='board')}
    wv = lambda st_ph, st_lt: dict(ends=ends, wires=[dict(a='hub', b=PH, state=st_ph), dict(a=S1, b=PH, state=st_ph),
                                                       dict(a=S1, b=LT, state=st_lt)])
    got = d._devices_in_use(wv('moving', 'quiet'), {'hub': False, S1: False}, 100.0)
    assert set(got) == {PH} and got[PH]['name'] == 'phone' and got[PH]['since'] == 100.0
    assert set(d._devices_in_use(wv('quiet', 'quiet'), {}, 110.0)) == {PH}, "held a little"
    assert d._devices_in_use(wv('quiet', 'quiet'), {}, 100.0 + d.DEV_USE_HOLD_S + 1) == {}
    assert d._devices_in_use(wv('moving', 'moving'), {S1: True}, 200.0) == {}, "the board itself moving: not the device"
    assert set(d._devices_in_use(wv('quiet', 'moving'), {'hub': True}, 300.0)) == {LT}, "the laptop only links to S1"
    assert d._devices_in_use(wv('off', 'quiet'), {}, 400.0 + d.DEV_USE_HOLD_S) == {}


def follow_network():
    """A new network for the hub: the other boards are told first through the
    hub (SATCMD), the hub switches once they confirmed or after the wait; a
    board's own command goes through the hub when it isn't on USB here."""
    import tempfile
    import web
    from web import Dashboard
    S1, S2 = mac(0xc4, 0x9e, 0x7e, 1, 1, 1), mac(0x68, 0x9d, 0xd2, 2, 2, 2)
    sent = []
    d = Dashboard(State(60), send=sent.append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    d.feed(f'ME,{FIRST}\n')
    for S in (S1, S2):
        d.feed(f'SAT,{S},-40,1,2,20,15,96,-57,2,60,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
    sent.clear()
    ok, msg = d.command(dict(cmd='use', name='Other net'))
    assert ok and 'telling' in msg, msg
    assert sorted(sent) == sorted([f'SATCMD,{S1},USE,Other net', f'SATCMD,{S2},USE,Other net']), sent
    d.tick()
    assert 'USE,Other net' not in sent, "the hub waits for the boards"
    d.feed(f'SATCMD,{S1},queued,5\n')
    d.feed(f'SATCMD,{S1},done,5\n')
    d.tick()
    assert 'USE,Other net' not in sent, "one board still to confirm"
    d.feed(f'SATCMD,{S2},done,6\n')
    d.tick()
    assert sent[-1] == 'USE,Other net' and d.follow is None, sent
    ev = [e['text'] for e in d.events if e['type'] == 'network']
    assert ev and 'switched too' in ev[-1] and 'not confirmed' not in ev[-1], ev
    # a board with older firmware never confirms: the hub goes after the wait
    sent.clear()
    d.command(dict(cmd='use_default'))
    d.feed(f'SATCMD,{S1},done,7\n')
    d.follow['at'] -= web.FOLLOW_WAIT_S + 1
    d.tick()
    assert sent[-1] == 'USE_DEFAULT', sent
    ev = [e['text'] for e in d.events if e['type'] == 'network']
    assert 'not confirmed' in ev[-1], ev
    # one board's own command, from the air
    d.feed(f'SATCMD,{S2},failed,8\n')                # the hub gave up on it: the board's queue moves on
    sent.clear()
    ok, msg = d.command(dict(cmd='cal', board=S2))
    assert ok and 'through the hub' in msg and sent == [f'SATCMD,{S2},CAL'], (msg, sent)
    d.feed(f'SATCMD,{S2},done,9\n')                  # one at a time: the next goes once it confirmed
    ok, _ = d.command(dict(cmd='sens', board=S2, x100=150))
    assert ok and sent[-1] == f'SATCMD,{S2},SENS,150'
    assert d._sat_settings_view(S2)['SENS'] == dict(line='SENS,150', state='pending', yours=True, recommended='SENS,default')
    ok, _ = d.command(dict(cmd='out', board=S2, mode='motion', secs=120))
    assert ok and sent[-1] == f'SATCMD,{S2},SENS,150', "waits for the SENS to be confirmed (one order per board at the hub)"
    d.feed(f'SATCMD,{S2},done,10\n')
    assert sent[-1] == f'SATCMD,{S2},OUT,motion,120', sent[-1]
    assert d._sat_settings_view(S2)['SENS']['state'] == 'done'
    # a restart: every setting you gave it goes again
    d.feed(f'SATCMD,{S2},done,11\n')
    d.sats[S2]['up_s'] = 5000
    sent.clear()
    d.feed(f'SAT,{S2},-40,99,2,20,15,96,-57,0,12,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
    assert sent and sent[0] in (f'SATCMD,{S2},OUT,motion,120', f'SATCMD,{S2},SENS,150'), sent
    assert any('restarted' in e['text'] for e in d.events), "said"
    d.sat_q.clear()
    ok, _ = d.command(dict(cmd='out', mode='on', secs=0))
    assert ok and sent[-1] == 'OUT,on,0', "the hub's own pin"
    assert not d.command(dict(cmd='out', mode='disco', secs=1))[0] and not d.command(dict(cmd='out', mode='on', secs=-1))[0]
    # links between the boards: a satellite pokes the boards it hears well, one command at a time
    d.sat_cmds.clear()
    for S in (S1, S2):
        d.feed(f'SAT,{S},-40,1,2,20,15,96,-57,2,60,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
    d.feed(f'SURV,{S1},{S2}:1:-60,{FIRST}:1:-55\n')
    sent.clear(); d._peer_at = 0; d.tick()
    assert f'SATCMD,{S1},POKE,{S2}' in sent, sent          # the other satellite before the hub
    sent.clear(); d._peer_at = 0; d.tick()
    assert not any(c.startswith(f'SATCMD,{S1},') for c in sent), "one at a time"
    d.feed(f'SATCMD,{S1},done,30\n')
    d.feed(f'SATL,{S1},{S2}:4:22:21\n')                    # its report now has that link
    sent.clear(); d._peer_at = 0; d.tick()
    assert f'SATCMD,{S1},POKE,{FIRST}' in sent, sent        # then the hub
    d.feed(f'SATCMD,{S1},done,31\n')
    d.peer_tries[(S1, FIRST)] = (3, time.time())            # older firmware: never linked, given up after 3
    sent.clear(); d._peer_at = 0; d.tick()
    assert not any('POKE' in c for c in sent), sent
    # ...for PEER_RESET_S only: then 3 fresh tries (links that dropped once stayed off until a restart)
    d.peer_tries[(S1, FIRST)] = (3, time.time() - web.PEER_RESET_S - 1)
    sent.clear(); d._peer_at = 0; d.tick()
    assert f'SATCMD,{S1},POKE,{FIRST}' in sent, sent
    d.feed(f'SATCMD,{S1},done,32\n')
    d.peer_tries[(S1, FIRST)] = (3, time.time())
    d.feed('NETWORK,chosen,HomeNet\n')                # the other boards onto the hub's network; the hub stays
    sent.clear()
    ok, _ = d.command(dict(cmd='net_sync'))
    assert ok and sorted(sent) == sorted([f'SATCMD,{S1},USE,HomeNet', f'SATCMD,{S2},USE,HomeNet']), sent
    d.feed(f'BREATH,{S2},clear,14.5,180,75\n')        # someone still near board S2 (presence)
    d.feed(f'BREATH,{FIRST},none,0.0,0,0\n')
    br = d._people()['breathing']
    assert set(br) == {'sat:' + S2} and br['sat:' + S2]['rate'] == 14.5 and br['sat:' + S2]['level'] == 'clear', br
    d.feed(f'BREATH,{S2},maybe,1,1,1\n')              # garbage: ignored
    assert d.breath['sat:' + S2]['level'] == 'clear'
    d.feed('OUT,motion,60,off\n')
    assert d.out == dict(mode='motion', secs=60, state='off'), d.out
    d.feed(f'SATCMD,{S2},failed,9\n')
    assert any('older firmware' in e['text'] for e in d.events if e['type'] == 'health')
    assert not d.command(dict(cmd='cal', board=mac(1, 2, 3, 4, 5, 6)))[0], "a board nobody hears"
    # alone (no other boards): the hub switches at once
    sent2 = []
    d2 = Dashboard(State(60), send=sent2.append)
    d2.feed(f'ME,{FIRST}\n')
    sent2.clear()
    d2.command(dict(cmd='use', name='Net'))
    assert sent2 == ['USE,Net'], sent2


def many_links():
    """A board with 12 slots keeps its links to the other boards and gives every other slot to
    a device that answers; one that never answers is dropped; phones stay out in Auto; a
    board that doesn't say (older firmware) is asked for no more than it has."""
    SAT, SAT2, HUB = (mac(0xc4, 0x9e, 0x7e, 1, 1, i) for i in (1, 2, 3))
    DEVS = [mac(0x50, 0x02, 0x91, 0, 0, i) for i in range(11)]
    PHONE, MUTE = mac(0x02, 0, 0, 0, 0, 9), DEVS[4]
    cfg = lambda slots, tail: f"SATC,{SAT},1,1,0,200,off,10,2700,status,40,strength,ff0000,off,0,{'|'.join(slots)},buzzer{tail}"
    assert analyze.parse_line(cfg([], ''))[1]['cap'] == 4 and analyze.parse_line(cfg(DEVS, ',slots12'))[1]['cap'] == 12
    real = time.time
    for tail, cap in ((',slots12', 12), ('', 4)):
        for mode in ('auto', 'off'):
            now = [real()]
            web.time.time = lambda: now[0]
            try:
                d = Dashboard(State(60), send=[].append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
                d.cfg['hub'] = HUB
                d.s.devices.mode = mode
                d._peer_on = lambda: True
                d.picker.clock = lambda: now[0]
                slots, most, late = [PHONE], 0, 100     # (a phone left in its memory); the second board joins late
                def order(sat, line, why='', front=False):
                    verb, _, o = line.partition(',')
                    if sat != SAT or verb not in ('POKE', 'UNPOKE'):
                        return
                    if verb == 'UNPOKE':
                        slots[:] = [] if o == 'all' else [x for x in slots if x != o]
                    elif o not in slots:
                        assert len(slots) < min(cap, 10), f'asked for more than its {cap} slots'
                        slots.append(o)
                d._sat_send = order
                d._sat_busy = lambda m: False
                for step in range(260):
                    now[0] += 6
                    for m in (SAT, SAT2):
                        d.sats[m] = dict(d.sats.get(m, {}), at=now[0], links=len(slots) if m == SAT else 0, via='air')
                    d._sat_cfg_line(cfg(slots, tail))
                    d.surveys[SAT] = {m: dict(rssi=-55 - i, kind=k, at=now[0]) for i, (m, k) in enumerate(
                        ([(SAT2, 'board')] if step > late else []) + [(HUB, 'board')] + [(x, 'device') for x in DEVS + [PHONE]])}
                    d.sat_links[SAT] = {m: types.SimpleNamespace(flags=1, at=now[0], settled=True, confirmed=False, moving=False,
                                                                 level=lambda: 0.2) for m in slots if m != MUTE}
                    if step < 3:                         # the devices spoke once, at the start: quiet ones are remembered
                        d.heard_dev[SAT] = {x: (-57 - i, now[0]) for i, x in enumerate(DEVS + [PHONE])}
                    d._peer_step()
                    most = max(most, len(slots))
                boards = {SAT2, HUB}
                t = d._link_table()                      # the Links page says what happened to each
                e = {x['key']: x for x in t['ends']}
                assert t['boards'][1]['slots'] == min(cap, 10) and t['boards'][1]['old'] == (cap == 4), t['boards']
                assert all(bool(e[x]['links']) == (x in slots) and (e[x]['links'] or e[x]['why']) for x in DEVS), e
                assert 'phone' in e[PHONE]['why'] or mode == 'off', e[PHONE]
                assert boards <= set(slots) and PHONE not in slots, (cap, mode, slots)
                if mode == 'off':
                    assert set(slots) == boards, slots
                elif cap == 12:
                    assert len(slots) == 10 and MUTE not in slots, (len(slots), slots)   # 200 pokes/s: 20 each
                else:
                    assert len(slots) == 4 and MUTE not in slots, slots
            finally:
                web.time.time = real
    print('every slot used: ok')


def house_by_itself():
    """The zone you draw is the house of the network listened to: switching networks switches the
    watched zone; unwatching sticks; another network's house never takes this one's routers;
    every change can be undone; hand-placed routers can all go back to automatic."""
    d = Dashboard(State(60), send=[].append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    R, S = 'r:' + mac(0xaa, 0xbb, 0xcc, 1, 2, 3), 'sat:' + mac(0xc4, 0x9e, 0x7e, 1, 1, 1)
    zone = lambda i, x, **k: dict(id=i, name=i, x=x, y=0.0, w=8.0, h=8.0, **k)
    zs = lambda: {z['id']: (bool(z.get('watch')), z.get('net')) for z in d.map_load().get('zones', [])}
    def net(name):
        d.s.network = ('chosen', name)
        d._net_was, d._net_since = name, -1e9
        d._layout_at = -9.0
        d._zone_follow()
    net('Home')
    nodes = [dict(key=S, x=5.0, y=0.0, placed=True), dict(key=R, x=1.0, y=1.0)]
    assert d.map_save(dict(nodes=nodes, zones=[zone('a', 0.0, watch=True)], edits=['zones', 'node:' + S, 'node:' + R]))[0]
    assert zs() == {'a': (True, 'Home')}, zs()               # bound to the network by the Pi, not by the page
    net('Guest')                                             # no house drawn for it: the old one isn't its routers' box
    assert zs() == {'a': (True, 'Home')} and d._watch_area(d._layout()) is None and d._map_state()['house'] is None
    assert d.map_save(dict(zones=[zone('a', 0.0, watch=True), zone('b', 40.0, watch=True)], edits=['zones']))[0]
    assert zs() == {'a': (False, 'Home'), 'b': (True, 'Guest')}, zs()   # (an old page without 'net' loses nothing)
    net('Home')
    assert zs() == {'a': (True, 'Home'), 'b': (False, 'Guest')}, zs()
    d.s.network = ('switching', 'Guest')                     # on its way: nothing moves yet
    d._zone_follow()
    assert zs()['a'][0]
    net('Home')
    assert d.map_save(dict(zones=[zone('a', 0.0), zone('b', 40.0)], edits=['zones']))[0]
    net('Home')
    assert not any(w for w, _n in zs().values()), zs()       # you unticked it: it stays so
    # a router dragged away by accident: one step back, then all automatic, then back again
    n = {x['key']: x for x in d.map_load()['nodes']}
    time.sleep(0.01)
    assert d.map_save(dict(nodes=[dict(n[R], x=99.0, placed=True)], edits=['node:' + R]))[0]
    at = lambda: next(x for x in d.map_load()['nodes'] if x['key'] == R)
    assert at()['placed'] and d._map_state()['by_hand'] == 1
    assert d.map_command('map_undo') == (True, 'Undone') and not at().get('placed') and at()['x'] == 1.0
    assert d.map_save(dict(nodes=[dict(n[R], x=99.0, placed=True)], edits=['node:' + R]))[0]
    assert d.map_command('map_auto')[0] and not at().get('placed') and d._map_state()['by_hand'] == 0
    assert next(x for x in d.map_load()['nodes'] if x['key'] == S)['placed']       # boards stay
    assert d.map_command('map_undo')[0] and at()['placed']
    k = d._map_state()['undo']                               # looking around or a guess moving is no step
    assert d.map_save(dict(view=dict(x=1.0, y=1.0, s=20.0), edits=['view']))[0] and d._map_state()['undo'] == k
    while d.map_command('map_undo')[0]:
        pass
    assert not d.map_load().get('zones')                     # all the way: the first change is undone too
    assert d.map_command('map_undo') == (False, 'Nothing to undo')
    print('the house follows the network, undo: ok')


def slots_unknown_after_restart():
    """Just started: a board that hasn't said how many slots it has gets no link orders yet. It used
    to be taken for a 4-slot board, which cost it its link to the hub (seen on the Pi, 2026-12-18)."""
    S1, S2 = mac(0xc4, 0x9e, 0x7e, 1, 1, 1), mac(0x68, 0x9d, 0xd2, 2, 2, 2)
    web.SATC_WAIT_S = SATC_WAIT_S
    try:
        sent = []
        d = Dashboard(State(60), send=sent.append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
        d.feed(f'ME,{FIRST}\n')

        def step():
            for x in (S1, S2):
                d.feed(f'SAT,{x},-40,1,2,20,15,96,-57,2,60,{mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)},6\n')
            d.feed(f'SURV,{S1},{S2}:1:-60,{FIRST}:1:-55\n')
            sent.clear(); d.sat_cmds.clear(); d.sat_q.clear(); d._peer_at = 0; d.tick()
            return [x for x in sent if 'POKE,' in x]
        assert step() == [], sent
        d._sat_first = {k: t - SATC_WAIT_S - 1 for k, t in d._sat_first.items()}   # older firmware: never says
        assert f'SATCMD,{S1},POKE,{S2}' in step(), sent
    finally:
        web.SATC_WAIT_S = 0
    print('slots unknown after a restart, nothing swapped: ok')


def links_after_restart():
    """Just started, one board not heard yet: the others' links to it are board links, not
    devices to drop because Devices is Off (seen on the Pi, 2026-12-18)."""
    d = Dashboard(State(60), send=[].append, settings=os.path.join(tempfile.mkdtemp(), 'dashboard.json'))
    A, B, DEV = mac(0xc4, 0x9e, 0x7e, 1, 1, 1), mac(0xc4, 0x9e, 0x7e, 1, 1, 2), mac(0x50, 0x02, 0x91, 0, 0, 1)
    d.cfg['paired'] = [A, B]
    d.sats[A] = dict(at=time.time(), links=1, via='air')
    pol = dict(devices=False, boards=True, manual=None)
    assert d._sat_unwanted(A, pol, {A}, 1, {B}, time.time()) is None
    assert d._sat_unwanted(A, pol, {A}, 2, {B, DEV}, time.time())[0] == 'UNPOKE,' + DEV
    print('links kept after a restart: ok')


def poke_policy():
    """The settings reach every board, judged on what each one reports, not
    on what was asked: Devices Off stops all pokes on the satellites too (the
    pokes they restore from their own memory after a restart as well); links
    between boards off stops only board links; Manual keeps only your picks.
    The switch is saved, and a board on USB follows it too."""
    import tempfile
    S1, S2 = mac(0xc4, 0x9e, 0x7e, 1, 1, 1), mac(0x68, 0x9d, 0xd2, 2, 2, 2)
    DEV, PICK = mac(0x5c, 0xaa, 0xfd, 9, 9, 9), mac(0x5c, 0xaa, 0xfd, 8, 8, 8)
    BSSID = mac(0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xf1)
    seq = [10]

    def sat(d, S, links):
        seq[0] += 1
        d.feed(f'SAT,{S},-40,{seq[0]},2,20,15,96,-57,{links},60,{BSSID},6\n')

    def tick(d, sent):
        sent.clear()
        d._peer_at = 0
        d.tick()
        return [c for c in sent if c.startswith('SATCMD,')]

    def done(d, S):
        d.feed(f'SATCMD,{S},done,{seq[0]}\n')

    tmp = tempfile.mkdtemp()
    sent = []
    d = Dashboard(State(60), send=sent.append, settings=os.path.join(tmp, 'dashboard.json'))
    d.feed(f'ME,{FIRST}\n')
    for S in (S1, S2):
        sat(d, S, 2)
    d.feed(f'SATL,{S1},{S2}:4:22:21,{DEV}:4:5:5\n')            # S1 links to S2 and to a device
    d.feed(f'SURV,{S1},{S2}:1:-60,{FIRST}:1:-55,{DEV}:2:-60\n')
    # Devices Off: the device goes, the link between the boards stays (its own switch)
    assert d.command(dict(cmd='mode', mode='off'))[0]
    got = tick(d, sent)
    assert f'SATCMD,{S1},UNPOKE,{DEV}' in got and not any(',UNPOKE,all' in c for c in got), got
    assert not any(f'UNPOKE,{S2}' in c for c in got), "the board link is kept"
    assert d._sat_policy()['boards'] is True
    for S in (S1, S2):
        done(d, S)
    d._sat_policy_at.clear()
    # and with links between boards off too: every board stops, and nothing is asked for
    assert d.command(dict(cmd='settings', peer_links=False))[0]
    d.feed(f'SATL,{S1},{S2}:4:22:21,{DEV}:4:5:5\n')
    got = tick(d, sent)
    assert f'SATCMD,{S1},UNPOKE,all' in got and f'SATCMD,{S2},UNPOKE,all' in got, got
    assert not any(',POKE,' in c for c in got), got
    assert d._boards()[-2]['policy'] == 'Devices: Off, links between boards off', d._boards()
    for S in (S1, S2):
        done(d, S)
    assert not tick(d, sent), "not re-sent at once"
    for S in (S1, S2):
        sat(d, S, 0)                                            # both report no slots in use
    assert not tick(d, sent), "nothing left to stop, and nothing asked for"
    # S1 restarts and pokes what it saved on the board (silent: no link scores yet)
    sat(d, S1, 2)
    assert tick(d, sent) == [], "not more often than every 30 s"
    d._sat_policy_at.clear()
    assert tick(d, sent) == [f'SATCMD,{S1},UNPOKE,all'], "found again from what the board reports"
    done(d, S1)
    sat(d, S1, 0)
    assert not tick(d, sent)
    assert d._boards()[-2]['pokes'] == [] and d._boards()[-2]['policy'] is None
    assert d.command(dict(cmd='settings', peer_links=True))[0]
    for S in (S1, S2):
        done(d, S)
    # Auto, but links between boards off: only the board link goes, no board link asked for
    assert d.command(dict(cmd='mode', mode='auto'))[0]
    ok, msg = d.command(dict(cmd='settings', peer_links=False))
    assert ok and 'Links between boards off' in msg, msg
    sat(d, S1, 2)
    d.feed(f'SATL,{S1},{S2}:4:22:21,{DEV}:4:5:5\n')
    got = tick(d, sent)
    assert f'SATCMD,{S1},UNPOKE,{S2}' in got and not any(',POKE,' in c for c in got), got
    done(d, S1)
    sat(d, S1, 1)
    d.feed(f'SATL,{S1},{DEV}:4:5:5\n')
    sat(d, S2, 0)
    got = tick(d, sent)
    assert not any(f',POKE,{S1}' in c or f',POKE,{S2}' in c or f',POKE,{FIRST}' in c for c in got), got
    # the reported bug: a slot busy with a board that never answers shows no link scores,
    # only one more slot in use; with board links off it is unpoked by every board address
    for S in (S1, S2):
        done(d, S)
    d._sat_policy_at.clear()
    sat(d, S1, 2)                                               # 2 slots, but only the device reports
    d.feed(f'SATL,{S1},{DEV}:4:5:5\n')
    asked = set()
    for _ in range(4):
        got = tick(d, sent)
        asked |= {c.split(',', 3)[3] for c in got if f'SATCMD,{S1},UNPOKE,' in c}
        done(d, S1)
        sat(d, S1, 2)
        d.feed(f'SATL,{S1},{DEV}:4:5:5\n')
    assert {S2, FIRST.lower()} <= {a.lower() for a in asked}, asked
    # newer firmware says what it is set to and what each slot pokes (SATC): the policy is kept
    # on the board too, and a silent slot is known by its address at once
    done(d, S1)
    d._sat_policy_at.clear()
    d._rec_sent |= {S1, S2}                     # their recommended settings already went (test_settings_sync)
    satc = lambda S, dv, bd, slots: d.feed(f'SATC,{S},{dv},{bd},0,200,beep,2,2700,status,40,strength,ff3300,motion,60,{"|".join(slots)}\n')
    sat(d, S1, 2)
    satc(S1, 1, 1, [DEV, S2])
    got = tick(d, sent)
    assert f'SATCMD,{S1},POLICY,1,0' in got, got                  # the board's own policy first
    sent.clear()
    done(d, S1)                                                  # confirmed: the next in its queue goes
    assert f'SATCMD,{S1},UNPOKE,{S2}' in sent, ("the silent board slot, by the address the board gave", sent)
    done(d, S1)
    satc(S1, 1, 0, [DEV])
    sat(d, S1, 1)
    d._sat_policy_at.clear()
    assert not [c for c in tick(d, sent) if 'POLICY' in c or 'UNPOKE' in c], "in line now: nothing more"
    assert d._sat_settings_view(S1)['POLICY']['state'] == 'verified'
    # a setting the board confirmed but doesn't show (reset by its button): sent again
    d.cfg['board_cfg'][S1] = {'SENS': 'SENS,150'}
    d.sat_applied[S1] = {'SENS': 'done'}
    satc(S1, 1, 0, [DEV])
    assert d.sat_applied[S1]['SENS'] == 'pending' and any('SENS,150' in c for c in sent[-3:]), sent[-3:]
    done(d, S1)
    d.feed(f'SATC,{S1},1,0,150,200,beep,2,2700,status,40,strength,ff3300,motion,60,{DEV}\n')
    assert d.sat_applied[S1]['SENS'] == 'verified'
    d.cfg['board_cfg'].pop(S1)
    sat(d, S1, 1)
    assert json.load(open(os.path.join(tmp, 'dashboard.json')))['peer_links'] is False, "saved"
    d2 = Dashboard(State(60), settings=os.path.join(tmp, 'dashboard.json'))
    assert d2.cfg['peer_links'] is False, "and read back after a restart"
    assert d2.s.devices.allow_boards is False, "the hub's own Auto mode leaves boards out too"
    # back on: board links are asked for again at once (earlier tries forgotten)
    assert d.command(dict(cmd='settings', peer_links=True))[0]
    for S in (S1, S2):
        done(d, S)
    got = tick(d, sent)
    assert f'SATCMD,{S1},POLICY,1,1' in got, got                  # the board's own policy first
    d.feed(f'SATC,{S1},1,1,0,200,beep,2,2700,status,40,strength,ff3300,motion,60,{DEV}\n')
    done(d, S1)
    got = tick(d, sent)
    assert f'SATCMD,{S1},POKE,{S2}' in got, got
    # Manual: a device that isn't one of your picks goes; your pick is asked for
    done(d, S1)
    d.s.devices.mode, d.s.devices.manual = 'manual', {PICK}
    d.feed(f'SURV,{S1},{S2}:1:-60,{FIRST}:1:-55,{DEV}:2:-60,{PICK}:2:-62\n')
    sat(d, S1, 1)
    d.feed(f'SATL,{S1},{DEV}:4:5:5\n')
    got = tick(d, sent)
    assert f'SATCMD,{S1},UNPOKE,{DEV}' in got, got
    done(d, S1)
    sat(d, S1, 0)
    got = tick(d, sent)
    assert f'SATCMD,{S1},POKE,{PICK}' in got, got
    # a board on USB here follows the policy too, from the POKING lines it prints
    usb = []
    d.command(dict(cmd='mode', mode='off'))
    d.feed_other(S2, 'POKING,8,' + DEV + '\n', send=usb.append)
    d.feed_other(S2, 'STATS,1000000,1,0,0,0,0,0,0,0\n', send=usb.append)
    d.others[S2].s.devices.poking = {DEV: 8}
    tick(d, sent)
    assert usb == [f'UNPOKE,{DEV}'], usb               # Devices Off: the device goes (board links have their own switch)
    assert any('Devices: Off' in row[3] for row in d.policy_log), list(d.policy_log)


def wires_and_rules():
    """Three satellites, two routers, no map at all: someone near the front
    router makes every board's wire to it react, so it is 'near the front
    router', each board says 'moving' with that wire named (never 'still'
    while one of its wires moves), and the alerts fire by board: 1 and 3, all
    3, but not a rule watching only by the boards. The page renders it."""
    import subprocess
    import tempfile
    S = [mac(0xc4, 0x9e, 0x7e, 1, 1, i) for i in (1, 2, 3)]
    R1, R2 = mac(0x90, 0x0e, 0x84, 1, 1, 1), mac(0x90, 0x0e, 0x84, 2, 2, 2)
    tmp = tempfile.mkdtemp()
    sent = []
    d = Dashboard(State(60), send=sent.append, settings=os.path.join(tmp, 'dashboard.json'))
    d.feed(f'ME,{FIRST}\n')
    seq = [100]

    def report(front, back=10):
        for s_ in S:
            seq[0] += 1
            d.feed(f'SAT,{s_},-40,{seq[0]},2,20,15,96,-57,0,60,{R1},6\n')
            d.feed(f'SATL,{s_},{R1}:6:{front}:{front},{R2}:6:{back}:{back}\n')

    report(10)                                         # quiet: learns each wire's quiet level
    d._judge_step()
    assert d.wv['headline'] == 'All wires quiet' and all(b['state'] == 'quiet' for k, b in d.bstates.items() if k != 'hub'), (d.wv['headline'], d.wv['wires']) or \
        [(k, b['state']) for k, b in d.bstates.items()]
    rules = [dict(id='a', name='1 and 3', boards=['sat:' + S[0], 'sat:' + S[2]], need='all', notify=True),
             dict(id='b', name='All three', boards=['sat:' + m for m in S], need='all', light=True),
             dict(id='c', name='By the boards', boards=[], where='yours', buzz=True)]
    assert d.command(dict(cmd='rules', rules=rules))[0]
    report(90)                                         # the front router's wire of every board reacts
    d._judge_step()
    assert d.wv['ends']['r:' + R1]['hot'] and not d.wv['ends']['r:' + R2]['hot'], d.wv['ends']
    assert d.wv['side'] == 'over' and 'Near' in d.wv['words'][0]['text'], d.wv['words']
    for m in S:
        b = d.bstates['sat:' + m]
        assert b['state'] == 'moving' and len(b['by']) == 1 and not b['near_me'], b
    on = {r['id'] for r, _s in d.trig_active}
    assert on == {'a', 'b'}, on
    assert 'EXT,1' not in sent, "the buzzer rule wants movement right by the boards"
    assert any("Alert '1 and 3'" in e['text'] for e in d.events)
    sl = d.slow(30)
    assert sl['rules']['state']['a']['on'] and len(sl['bstates']) == 4
    # the page renders this payload without an error
    p = os.path.join(tmp, 'slow.json')
    with open(p, 'w') as f:
        json.dump(sl, f)
    r = subprocess.run(['node', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'test_pages_load.js'), p],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # one board, right by it: both of its wires react, nothing else
    report(10)
    seq[0] += 1
    d.feed(f'SATL,{S[1]},{R1}:6:90:90,{R2}:6:90:90\n')
    d.wires.moved_at.clear()
    d._judge_step()
    assert d.wv['ends']['sat:' + S[1]]['hot'] and d.bstates['sat:' + S[1]]['near_me'], d.wv['ends']
    assert d.wv['side'] == 'yours'


def live_stream_and_demo():
    """The demo house: three boards (one joining late), a person walking, a
    device joining, the simulated light; and the live stream it produces."""
    import tempfile
    from fake_csi import HOUSE_SATS, HOUSE_NEW_DEV, house_layout, house_lines, house_person
    from web import Dashboard
    lines = list(house_lines(duration=60.0, seed=5))
    sat_lines = [l for l, _t in lines if l.startswith('SAT,')]
    macs = {l.split(',')[1] for l in sat_lines}
    assert macs == {m for m, *_ in HOUSE_SATS}, macs
    office = HOUSE_SATS[2][0]
    first = next(t for l, t in lines if l.startswith(f'SAT,{office},'))
    assert first >= HOUSE_SATS[2][4], "the Office board joins late"
    assert any(l.startswith(f'DEV,{HOUSE_NEW_DEV[0]}') for l, _t in lines)
    assert any(house_person(t)[1] for t in range(60)) and not house_person(0)[1], "walks, after a pause"
    assert len(house_layout()['nodes']) == 2 + 3 + 3 + 1
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(600), settings=os.path.join(tmp, 'dashboard.json'), sessions_dir=tmp, demo=True)
    for l, _t in lines:
        d.feed(l + '\n')
        d.tick() if l.startswith('STATS,') else None
    evs = d.slow(30)['events']
    kinds = {e['type'] for e in evs}
    assert {'motion', 'health', 'device'} <= kinds, kinds
    assert any(e['type'] == 'health' and 'joined' in e['text'] for e in evs)
    mo = [e for e in evs if e['type'] == 'motion' and not e.get('open')]
    assert mo and all(e['dur'] >= 0 for e in mo), "a finished motion has its length"
    assert d.light.cfg['enabled'] and 'demo.invalid' in d.light.cfg['on_url'], "demo: a light that only pretends"
    ids = [e['id'] for e in evs]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


def reconnects():
    # the hub's port goes away and comes back: DISCONNECTED, then data again
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(60), settings=os.path.join(tmp, 'dashboard.json'))
    q = queue.Queue()
    q.put('#ERR device reports readiness to read but returned no data')
    q.put(None)
    pump(d, q)
    assert d.s.lost and d.lost_since is not None, "the port is gone"
    assert d.s.source_status()[0] == 'DISCONNECTED'
    q.put('#OK reconnected')
    q.put(None)
    pump(d, q)
    assert d.s.lost is None and d.lost_since is None, "back"
    assert d.s.source_status() is None or d.s.source_status()[0] != 'DISCONNECTED'


def lag_queue():
    # behind: CSI lines (own or tagged) are dropped past the limit, nothing else
    q = LagQueue()
    q.LIMIT = 3
    tag = '@' + ':'.join(['aa'] * 6) + ','
    for i in range(6):
        q.put('CSI,1,0,1,6,-50,0,0,4,AAAA')
    q.put(tag + 'CSI,1,0,1,6,-50,0,0,4,AAAA')
    q.put((1, 'CSI,1'))
    q.put('STATE,1,motion,1,1')
    q.put((0, tag + 'SAT,x'))
    assert q.dropped == 4 and q.qsize() == 6, (q.dropped, q.qsize())


def travel():
    from boards import Travel
    tr = Travel()
    assert tr.start('sat:a', 100.0) is None                  # one board: no path yet
    assert tr.start('sat:b', 100.3) is None                  # at once: one spot both see
    p = tr.start('sat:b', 103.0)
    assert [k for _t, k in p] == ['sat:a', 'sat:b'] and tr.n == 1
    assert tr.start('sat:b', 104.0) is None                  # still there
    p = tr.start('hub', 109.0)
    assert [k for _t, k in p] == ['sat:a', 'sat:b', 'hub'] and tr.n == 1, "the same path grows"
    assert tr.start('sat:a', 130.0) is None and tr.n == 2    # long after: a new path
    assert tr.start('sat:b', 140.0) is None                  # over STEP_MAX_S: not a step
    # the dashboard: one live-stream entry that grows with the path
    tmp = tempfile.mkdtemp()
    d = Dashboard(State(60), settings=os.path.join(tmp, 'dashboard.json'))
    d.sats = {'aa': {}, 'bb': {}}
    d.cfg['board_names'] = {'aa': 'Kitchen', 'bb': 'Office'}
    d._period('sat:aa', True, 200.0)
    d._period('sat:bb', True, 203.0)
    d._period('board', True, 206.0)
    ev = [e for e in d.events if e['type'] == 'travel']
    assert len(ev) == 1 and ev[0]['text'] == 'Kitchen → Office → Hub', ev
    assert ev[0]['keys'] == ['sat:aa', 'sat:bb', 'hub'] and ev[0]['dur'] == 6.0


if __name__ == '__main__':
    clock()
    comparing()
    house()
    sat_links()
    quick_end_and_auto_links()
    presence_leds()
    updates()
    time_of_flight()
    find_now()
    homes_stay()
    pi_places_radios()
    devices_in_use()
    follow_network()
    many_links()
    house_by_itself()
    links_after_restart()
    slots_unknown_after_restart()
    poke_policy()
    wires_and_rules()
    live_stream_and_demo()
    tagged_stream()
    ports()
    reconnects()
    lag_queue()
    travel()
    print("MULTI TESTS PASSED")
