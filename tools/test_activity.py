#!/usr/bin/env python3
"""Activity recognition by example (activity.py): features, clips, matching,
"unknown", moments, storage, corrections, the dashboard's commands, the
starter set (espectre_prior.py), the basic model of boards heard over the air,
and one model per board in the dashboard.

Recognition is checked on the two real ESP32-S3 captures in test/data (a still
room, and a person moving): clips from one part of a capture must recognise
other parts of it."""
import gzip
import json
import os
import tempfile
import time
from collections import Counter

import numpy as np

from activity import MAX_CLIPS, Activities, Features, LiteFeatures, label_info, windows_of
from analyze import parse_line

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, '..', 'test', 'data')


class Clock:
    """Feeds captures one after another on one continuous board clock."""

    def __init__(self):
        self.off = 0.0

    def capture(self, name):
        t0 = last = None
        with gzip.open(os.path.join(DATA, f'{name}.log.gz'), 'rt') as fh:
            for line in fh:
                g = parse_line(line)
                if not g or g[0] != 'csi':
                    continue
                d = dict(g[1])
                t0 = d['ts'] if t0 is None else t0
                last = (d['ts'] - t0) / 1e6
                t = self.off + last
                d['ts'] = int(t * 1e6) + 10 ** 9
                yield d, t, last
        self.off += last + 1.0


def run(a, gen, record=None, lo=0.0, hi=1e9):
    """Feed a capture; record=(label, at, secs) starts a clip at `at` s into it.
    Returns the verdicts made between lo and hi s into the capture."""
    out, started = [], False
    for d, t, rel in gen:
        if record and not started and rel >= record[1]:
            a.start(record[0], t, delay=0, secs=record[2])
            started = True
        r = a.feed(d, t)
        if r is not None and lo <= rel <= hi:
            out.append(r['state'])
    return Counter(out)


def synthetic(a, secs, t0, rng, motion=None, rate=100.0, ch=6, base=None):
    """Feed `secs` of synthetic router ACKs from t0: a fixed channel shape with
    measurement noise; motion(t) -> amplitude of a slow ripple on top."""
    base = base if base is not None else 20 + 8 * np.sin(np.arange(64) / 3.0)
    out = []
    n = int(secs * rate)
    for i in range(n):
        t = t0 + i / rate
        amp = base * (1 + 0.01 * rng.standard_normal(64))
        if motion:
            m = motion(t)
            amp = amp * (1 + m * np.sin(2 * np.pi * 1.5 * t + np.arange(64) / 5.0))
        d = dict(ts=int(t * 1e6), src=0, kind=1, ch=ch, rssi=-55, sig_mode=0, amp=np.abs(amp))
        r = a.feed(d, t)
        if r is not None:
            out.append(r)
    return out


def real_captures():
    """Clips from one part of each capture recognise the rest."""
    a, clk = Activities(None), Clock()
    run(a, clk.capture('still'), record=('still', 3, 12))
    run(a, clk.capture('move'), record=('walking', 46, 10))
    labels = Counter(c['label'] for c in a.clips)
    assert labels == {'still': 1, 'walking': 1}, labels
    a.recent.clear()
    got = run(a, clk.capture('still'), lo=20)
    assert got['still'] >= 0.9 * sum(got.values()), f"still room: {got}"
    a.recent.clear()
    got = run(a, clk.capture('move'), lo=57, hi=66)            # strong movement after the clip
    # one short clip: never wrong, but "unknown" where the movement looks unlike it
    assert got['still'] == 0 and got['walking'] >= 0.6 * sum(got.values()), f"moving, 1 clip: {got}"
    run(a, clk.capture('move'), record=('walking', 3, 12))     # a second clip, another part
    a.recent.clear()
    got = run(a, clk.capture('move'), lo=57, hi=66)
    assert got['walking'] >= 0.9 * sum(got.values()), f"moving, 2 clips: {got}"
    a.recent.clear()
    got = run(a, clk.capture('still'), lo=20)
    assert got['still'] >= 0.9 * sum(got.values()), f"still room, 2 walking clips: {got}"
    a.recent.clear()
    got = run(a, clk.capture('move'), lo=80)                   # the capture's quiet end
    assert got['walking'] == 0 and got['still'] >= 0.8 * sum(got.values()), f"quiet end: {got}"
    print("real captures: still and walking recognised from clips of other parts; a 2nd clip helps")


def unknown_and_weak():
    rng = np.random.default_rng(1)
    a = Activities(None)
    r = synthetic(a, 5, 0.0, rng)
    assert r[-1]['state'] == 'uncalibrated', "no clips yet"
    synthetic(a, 20, 5.0, rng)                    # settled: the 20 s window holds only this
    a.start('still', 25.0, delay=0, secs=10)
    synthetic(a, 10.5, 25.0, rng)
    synthetic(a, 20, 36.0, rng, motion=lambda t: 0.08)
    a.start('walking', 56.0, delay=0, secs=10)
    synthetic(a, 10.5, 56.0, rng, motion=lambda t: 0.08)
    assert Counter(c['label'] for c in a.clips) == {'still': 1, 'walking': 1}
    r = synthetic(a, 25, 67.0, rng)
    assert r[-1]['state'] == 'still', r[-1]
    r = synthetic(a, 25, 92.0, rng, motion=lambda t: 0.08)
    assert r[-1]['state'] == 'walking', r[-1]
    # something unlike either clip: a far stronger, faster movement
    r = synthetic(a, 25, 117.0, rng, motion=lambda t: 0.9 * np.sin(2 * np.pi * 9 * t))
    assert r[-1]['state'] == 'unknown' and r[-1]['why'] == 'nothing close', r[-1]
    # a weak link (few ACKs) gives no verdict at all
    r = synthetic(a, 6, 142.0, rng, rate=8.0)
    assert r[-1]['state'] == 'no-data' and r[-1]['why'] == 'weak link', r[-1]
    print("unknown when nothing is close; no verdict on a weak link")


def moments():
    """A moment (sitting down) is learned from a clip holding one burst and
    found again in a new burst, once; a still room raises none."""
    rng = np.random.default_rng(2)
    a = Activities(None)
    burst = lambda at: (lambda t: 0.12 * np.exp(-((t - at) / 0.35) ** 2))
    synthetic(a, 20, 0.0, rng)
    a.start('still', 20.0, delay=0, secs=12)
    synthetic(a, 12.5, 20.0, rng)
    a.start('sit_down', 33.0, delay=0, secs=10)
    synthetic(a, 10.5, 33.0, rng, motion=burst(39.0))
    clip = [c for c in a.clips if c['label'] == 'sit_down']
    assert clip and clip[0]['kind'] == 'event' and 1 <= len(clip[0]['wins']) <= 6, clip
    synthetic(a, 25, 44.0, rng)
    a.events.clear()
    synthetic(a, 20, 69.0, rng)
    assert not a.events, f"no moments in a still room: {list(a.events)}"
    synthetic(a, 25, 89.0, rng, motion=burst(95.0))
    assert [e['label'] for e in a.events] == ['sit_down'], list(a.events)
    print("moments: learned from one burst, found once in a new one")


def storage_and_corrections():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, 'activities.json')
    rng = np.random.default_rng(3)
    a = Activities(path)
    a.start('still', 0.0, delay=0, secs=10)
    synthetic(a, 10.5, 0.0, rng)
    assert os.path.exists(path)
    b = Activities(path)
    assert len(b.clips) == 1 and b.clips[0]['label'] == 'still' and b.clips[0]['ch'] == 6
    # corrections: the last 6 s become a clip of the label you pick
    synthetic(b, 8, 20.0, rng, motion=lambda t: 0.08)
    c = b.correct('walking', 28.0)
    assert c and c['source'] == 'correction' and c['label'] == 'walking'
    assert Activities(path).labels().keys() == {'still', 'walking'}
    # at most MAX_CLIPS per activity: the oldest go
    w = b.clips[0]['wins']
    for i in range(MAX_CLIPS + 3):
        b.add_clip('still', [dict(w[0], ok=True, glitch=False, t=float(i))], 6, t=1000.0 + i)
    still = [x for x in b.clips if x['label'] == 'still']
    assert len(still) == MAX_CLIPS and min(x['t'] for x in still) == 1003.0
    assert b.delete(still[0]['id']) and not b.delete('nope')
    b.clear('still')
    assert {x['label'] for x in b.clips} == {'walking'}
    b.clear()
    assert not Activities(path).clips
    # a damaged file is the same as none
    with open(path, 'w') as f:
        f.write('{"clips": [{"label": 5}]}')
    assert Activities(path).clips == []
    with open(path, 'w') as f:
        f.write('not json')
    assert Activities(path).clips == []
    assert label_info('cooking')['kind'] == 'state' and label_info('sit_down')['kind'] == 'event'
    print("clips saved, capped, deleted; corrections become clips; damaged files ignored")


def features_basics():
    """Movement shows up in the energy and in the low bands; a channel change
    or a board restart starts the features over."""
    rng = np.random.default_rng(4)
    f = Features()
    quiet = moving = None
    for i in range(800):
        t = i / 100
        d = dict(ts=int(t * 1e6), src=0, kind=1, ch=6, rssi=-50,
                 amp=20 + 8 * np.sin(np.arange(64) / 3.0) * (1 + 0.01 * rng.standard_normal(64)))
        quiet = f.feed(d, t) or quiet
    for i in range(800, 1600):
        t = i / 100
        amp = (20 + 8 * np.sin(np.arange(64) / 3.0)) * (1 + 0.08 * np.sin(2 * np.pi * 1.5 * t + np.arange(64) / 5))
        moving = f.feed(dict(ts=int(t * 1e6), src=0, kind=1, ch=6, rssi=-50, amp=amp), t) or moving
    assert quiet['ok'] and moving['ok']
    assert moving['dyn'][0] > quiet['dyn'][0] + 1.0, (quiet['dyn'], moving['dyn'])
    assert moving['dyn'][5] > 0.5, "a 1.5 Hz ripple puts its power in the 1-3 Hz band"
    f.feed(dict(ts=16_100_000, src=0, kind=1, ch=11, rssi=-50, amp=np.ones(64) * 20), 16.1)
    assert f.ch == 11 and len(f.buf) == 1, "a new channel starts over"
    f.feed(dict(ts=5_000, src=0, kind=1, ch=11, rssi=-50, amp=np.ones(64) * 20), 0.005)
    assert len(f.buf) == 1 and f.next_t is not None and f.next_t < 4, "a restarted board starts over"
    print("features: movement raises the energy; channel change and restart reset")


def dashboard():
    """The Activity page's commands and payloads, on the demo stream."""
    from fake_csi import generate
    from gui import State
    from web import Dashboard
    tmp = tempfile.mkdtemp()
    s = State(600)
    dash = Dashboard(s, send=lambda _c: None, settings=os.path.join(tmp, 'dashboard.json'))
    ok, msg = dash.command({'cmd': 'act_record', 'label': 'still'})
    assert not ok and 'no data' in msg
    lines = [line for line, *_ in generate(seed=5)]
    for line in lines[:3000]:
        dash.feed(line)
    f = dash.fast(30)['activity']
    assert f['now']['state'] == 'uncalibrated' and f['recording'] is None
    assert not dash.command({'cmd': 'act_record', 'label': 'Bad Name!'})[0]
    assert not dash.command({'cmd': 'act_record', 'label': 'still', 'secs': 999})[0]
    # several boards at once: each that has data starts, the rest are named, not fatal
    ok, msg = dash.command({'cmd': 'act_record', 'label': 'still', 'delay': 0, 'secs': 8, 'abo': ['hub', 'sat:nope']})
    assert ok and 'not started' in msg, msg
    assert not dash.command({'cmd': 'act_record', 'label': 'still', 'abo': ['hub', 'hub']})[0], "each board once"
    assert not dash.command({'cmd': 'act_record', 'label': 'still', 'abo': []})[0]
    assert dash.command({'cmd': 'act_cancel', 'abo': ['hub']})[0]
    ok, msg = dash.command({'cmd': 'act_record', 'label': 'still', 'delay': 0, 'secs': 8})
    assert ok, msg
    assert not dash.command({'cmd': 'act_record', 'label': 'walking'})[0], "one recording at a time"
    assert dash.fast(30)['activity']['recording']['label'] == 'still'
    i = 3000
    while dash.act.rec is not None and i < len(lines):
        dash.feed(lines[i])
        i += 1
    f = dash.fast(30)['activity']
    assert f['recording'] is None and f['saved']['label'] == 'still', f
    sl = dash.slow(30)['act']
    row = next(x for x in sl['labels'] if x['key'] == 'still')
    assert row['clips'] == (1 if f['saved']['ok'] else 0)
    assert any(x['key'] == 'sit_down' and x['kind'] == 'event' for x in sl['labels'])
    json.dumps(dash.fast(30)), json.dumps(dash.slow(30))
    assert os.path.exists(os.path.join(tmp, 'activities.json')) == bool(f['saved']['ok'])
    ok, _ = dash.command({'cmd': 'act_record', 'label': 'cooking', 'delay': 5})
    assert ok and dash.command({'cmd': 'act_cancel'})[0] and dash.act.rec is None
    if sl['clips']:
        assert dash.command({'cmd': 'act_delete', 'id': sl['clips'][0]['id']})[0]
    assert dash.command({'cmd': 'act_clear'})[0] and not dash.act.clips
    assert dash.command({'cmd': 'act_nope'}) == (False, 'unknown command')
    print("dashboard: record, cancel, delete, clear; payloads are JSON")


def posture_and_movement():
    """Two answers at once: movement (how the signal moves) from every clip,
    posture (where a still body is) only from clips recorded at this placement
    and only once the clips show it can be trusted. After 'I moved the board',
    movement keeps working and posture says it doesn't know."""
    rng = np.random.default_rng(7)
    a = Activities(None)
    a.place = 'R|6|0'
    sit = 20 + 8 * np.sin(np.arange(64) / 3.0)                 # two body positions: two channel shapes
    lie = 20 + 8 * np.sin(np.arange(64) / 3.0 + 1.3)
    t = 0.0
    for label, base, motion in (('sitting', sit, None), ('lying', lie, None), ('sitting', sit, None),
                                ('lying', lie, None), ('walking', sit, lambda x: 0.08), ('walking', sit, lambda x: 0.08)):
        synthetic(a, 22, t, rng, base=base, motion=motion)     # the 20 s window settles first
        a.start(label, t + 22, delay=0, secs=12)
        synthetic(a, 12.5, t + 22, rng, base=base, motion=motion)
        t += 40
    assert [c['label'] for c in a.clips] == ['sitting', 'lying', 'sitting', 'lying', 'walking', 'walking']
    assert all(c['place'] == 'R|6|0' for c in a.clips), "clips remember where they were recorded"
    a._scale = None
    a._prep()
    assert a.posture_ok == {'sitting', 'lying'}, a.posture_check

    def verdicts(base, motion=None, secs=25):
        nonlocal t
        out = synthetic(a, secs, t, rng, base=base, motion=motion)
        t += secs + 1
        return out[-10:]
    v = verdicts(lie)
    assert all(r.get('posture') == 'lying' and r.get('movement') == 'still' for r in v[-5:]), v[-5:]
    assert v[-1]['state'] == 'lying' and v[-1]['name'] == 'Lying · still'
    v = verdicts(sit)
    assert v[-1]['posture'] == 'sitting' and v[-1]['name'] == 'Sitting · still', v[-1]
    v = verdicts(sit, motion=lambda x: 0.08)
    assert v[-1]['movement'] == 'walking' and v[-1]['state'] == 'walking', v[-1]
    # the board moved: a new placement; posture has no clips here, movement still works
    a.place = 'R|6|1'
    other = 20 + 8 * np.sin(np.arange(64) / 2.0)
    v = verdicts(other)
    assert v[-1]['movement'] == 'still' and v[-1]['posture'] is None and not v[-1]['posture_here'], v[-1]
    assert v[-1]['name'] == 'Still'
    v = verdicts(other, motion=lambda x: 0.08)
    assert v[-1]['movement'] == 'walking', v[-1]
    print("posture and movement: both learned; after a move, movement still works and posture waits")


def _capture_windows(name, lo=0.0, hi=1e9):
    with gzip.open(os.path.join(DATA, f'{name}.log.gz'), 'rt') as fh:
        return [w for w in windows_of(fh) if w['ok'] and not w['glitch'] and lo <= w['t'] <= hi]


def starter_set():
    """With no clips of your own, the starter set answers; each of your own
    activities replaces the starter's one it covers; it is never saved with
    your clips, and switching it off leaves only yours."""
    # a starter set from the real captures (as espectre_prior makes from ESPectre's)
    prior = [dict(label='still', wins=[dict(dyn=w['dyn'], t=w['t']) for w in _capture_windows('still', 0, 60)]),
             dict(label='moving', wins=[dict(dyn=w['dyn'], t=w['t']) for w in _capture_windows('move', 45, 66)])]
    tmp = tempfile.mkdtemp()
    a = Activities(os.path.join(tmp, 'a.json'))
    a.set_prior(prior)
    assert a.prior_used() == {'still': True, 'moving': True}
    clk = Clock()
    got = run(a, clk.capture('still'), lo=70)
    assert got['still'] >= 0.8 * sum(got.values()), f"starter only, still room: {got}"
    a.recent.clear()
    got = run(a, clk.capture('move'), lo=57, hi=66)
    assert got['moving'] >= 0.6 * sum(got.values()), f"starter only, moving: {got}"
    # your own "still" replaces the starter's (so would sitting, lying, standing)
    run(a, clk.capture('still'), record=('still', 3, 12))
    assert a.prior_used() == {'still': False, 'moving': True}
    assert [c['source'] for c in a._used()] == ['recorded', 'espectre']
    a.recent.clear()
    got = run(a, clk.capture('still'), lo=20)
    assert got['still'] >= 0.9 * sum(got.values()), got
    with open(os.path.join(tmp, 'a.json')) as f:
        assert {c['label'] for c in json.load(f)['clips']} == {'still'}, "the starter set is never saved"
    b = Activities(None)
    b.clips = [dict(label='sitting', wins=[])]
    b.set_prior(prior)
    assert b.prior_used() == {'still': False, 'moving': True}, "sitting covers still too"
    a.set_prior([])
    assert a.prior_used() == {} and len(a._used()) == 1
    # bad starter clips (wrong length) are ignored
    a.set_prior([dict(label='still', wins=[dict(dyn=[0.0] * 3)]), dict(label='cooking', wins=prior[0]['wins'])])
    assert a.prior == []
    print("starter set: answers alone; your clips replace it activity by activity; never saved")


def empty_stays_empty():
    """An empty room read "Still" whenever the posture was unsure: the
    movement axis ("still") renamed it. Empty is kept now; other verdicts
    still take the movement's name."""
    a = Activities(None)
    a._axes = lambda _w: (None, ('still', True))       # movement: still; posture: not sure
    for _ in range(3):
        r = a._with_axes(dict(state='empty', name='Empty'), {})
    assert r['state'] == 'empty' and r['name'] == 'Empty' and r['movement'] == 'still', r
    r = a._with_axes(dict(state='unknown'), {})
    assert r['state'] == 'still' and r['label_only'] == 'unknown', r
    print("empty stays empty (not renamed still by the movement axis)")


def basic_model():
    """A board heard only over the air: learned from its two scores."""
    rng = np.random.default_rng(2)
    a = Activities(None, mode='lite')
    t = [0.0]

    def feed(n, ks, kl, noise, motion=None):
        out = []
        for _ in range(n):
            t[0] += 0.5
            out.append(a.feed_scores(max(0, ks + noise * rng.standard_normal()),
                                     max(0, kl + 0.5 * noise * rng.standard_normal()), t[0], motion))
        return out

    assert feed(10, 0.3, 0.4, 0.05)[-1]['state'] == 'uncalibrated'
    assert not LiteFeatures().feed(0.3, 0.4, 0.0)['ok'], "needs 12 s first"
    a.start('still', t[0], delay=0, secs=15)
    feed(40, 0.3, 0.4, 0.05)
    a.start('moving', t[0], delay=0, secs=15)
    feed(40, 2.0, 1.6, 0.6)
    assert Counter(c['label'] for c in a.clips) == {'still': 1, 'moving': 1}
    assert all(len(w['shape']) == 0 and len(w['dyn']) == 7 for c in a.clips for w in c['wins'])
    a.recent.clear()
    assert Counter(r['state'] for r in feed(40, 0.3, 0.4, 0.05)[-20:])['still'] >= 18
    assert Counter(r['state'] for r in feed(40, 2.0, 1.6, 0.6)[-20:])['moving'] >= 16
    # it follows the board's own verdict where they disagree
    r = feed(30, 0.3, 0.4, 0.05, motion=True)[-1]
    assert r['state'] == 'moving' and r['by_board'] and r['label_only'] == 'still', r
    r = feed(30, 2.0, 1.6, 0.6, motion=False)[-1]
    assert r['state'] == 'still' and r['by_board'], r
    # a gap in the reports starts over
    assert not a.feat.feed(0.3, 0.4, t[0] + 60)['ok']
    print("basic model: still and moving from reports; follows the board's verdict; gaps start over")


def boards_dashboard():
    """One model per board: the hub's full one, a basic one for each board
    heard over the air, each with its own clips file and timeline lane."""
    from gui import State
    from web import Dashboard
    tmp = tempfile.mkdtemp()
    dash = Dashboard(State(600), send=lambda _c: None, settings=os.path.join(tmp, 'dashboard.json'),
                     sessions_dir=tmp)
    mac = ':'.join(f'{x:02x}' for x in (0x68, 0x9d, 0xd2, 0x10, 0x20, 0x32))   # a made-up board
    now = __import__('time').time() - 200            # all in the past: the timeline shows it
    assert dash._act_key(mac) is None, "no model before it is heard"
    ok, msg = dash.command({'cmd': 'act_record', 'label': 'still', 'abo': mac})
    assert not ok and 'no activity model' in msg
    rng = np.random.default_rng(3)
    for i in range(80):                                   # 40 s of a quiet board's reports
        d = dict(mac=mac, motion=False, calibrated=True, k_short=0.3 + 0.03 * rng.standard_normal(),
                 k_long=0.4, seq=i, rssi=-70, weak=False, acks=95, router_rssi=-55, links=2, up_s=100)
        dash._sat_act(d, now + i * 0.5)
        if i == 40:
            ok, msg = dash.command({'cmd': 'act_record', 'label': 'still', 'abo': mac, 'delay': 0, 'secs': 12})
            assert ok and 'still' in msg.lower(), msg
            assert not dash.command({'cmd': 'act_record', 'label': 'sit_down', 'abo': mac})[0], "no moments"
    tr = dash.acts[mac]
    assert tr.mode == 'lite' and len(tr.act.clips) == 1
    assert os.path.exists(os.path.join(tmp, 'activities-689dd2102032-basic.json'))
    assert not os.path.exists(os.path.join(tmp, 'activities.json')), "the hub's clips are separate"
    sl = dash.slow(30, abo=mac)['act']
    assert sl['board'] == mac and sl['mode'] == 'lite' and {b['key'] for b in sl['boards']} == {'hub', mac}
    assert [l['key'] for l in sl['labels']][:4] == ['empty', 'still', 'moving', 'walking']
    assert not any(l['kind'] == 'event' for l in sl['labels']), "the basic model offers no moments"
    tr.act.clips.append(dict(tr.act.clips[0], label='sitting', id='own1'))   # a built-in name the basic model doesn't offer
    sl = dash.slow(30, abo=mac)['act']
    assert any(l['key'] == 'sitting' and l['clips'] == 1 for l in sl['labels']), "its clips are shown, not hidden"
    tr.act.clips.pop()
    f = dash.fast(30, abo=mac)['activity']
    assert f['board'] == mac and f['mode'] == 'lite' and f['now']['state'] == 'still', f['now']
    assert dash.fast(30)['activity']['board'] == 'hub', "the hub by default"
    assert dash.slow(30, abo=':'.join(['aa'] * 6))['act']['board'] == 'hub', "an unknown board: the hub"
    # rename it: every page names it so
    assert dash.command({'cmd': 'board_name', 'mac': mac, 'name': 'Bedroom'})[0]
    assert dash.slow(30, abo=mac)['act']['name'] == 'Bedroom'
    # its periods get their own lane
    for i in range(80, 140):
        dash._sat_act(dict(mac=mac, motion=True, calibrated=True, k_short=2.5, k_long=1.8, seq=i, rssi=-70),
                      now + i * 0.5)
    r = dash.timeline_range(1)
    lane = next(l for l in r['lanes'] if l['key'] == 'act:' + mac)
    assert lane['name'] == 'Activity · Bedroom', lane
    json.dumps(dash.fast(30, abo=mac)), json.dumps(dash.slow(30, abo=mac))
    # the starter set switch is kept in the settings
    assert dash.command({'cmd': 'act_prior', 'on': False})[0] and dash.cfg['act_prior'] is False
    assert not dash.command({'cmd': 'act_prior', 'on': 'yes'})[0]
    with open(os.path.join(tmp, 'dashboard.json')) as fh:
        assert json.load(fh)['act_prior'] is False
    print("boards: a model per board, own clips file, own lane, renamed everywhere, starter switch kept")


def own_activities():
    """One of your own activities is said under its own name (the movement used to rename every
    one of them to still or moving), gets a chance beside the rest, a measured grade, and is
    never 'still' while the board says motion; alike ones are graded 'maybe', not sure."""
    r = np.random.default_rng(5)
    a = Activities(None, mode='lite')
    a.save = lambda: None

    def wins(level, n=12, spread=0.04):
        return [dict(dyn=list(level + r.normal(0, spread, a.n_dyn)), shape=[], t=i * 0.5, ok=True, glitch=False) for i in range(n)]
    for _ in range(5):
        a.add_clip('still', wins(0.0), None)
        a.add_clip('moving', wins(2.0), None)
        a.add_clip('sleeping', wins(-1.0), None)         # its own place in the numbers
        a.add_clip('reading', wins(0.0), None)           # the same as still: can't be told apart
    a.check()
    assert a.grade('sleeping') == 'sure' and a.quality['sleeping']['found'] == 5, a.quality['sleeping']
    assert a.grade('reading') == 'maybe', a.quality['reading']
    assert a.own_kind['sleeping'] in ('still', None)
    for motion, level, want in ((False, -1.0, 'sleeping'), (True, 2.0, 'moving')):
        a.recent_p.clear()
        a.motion = motion
        for i, w in enumerate(wins(level, 12)):
            got = a.feed_window(dict(w, t=100 + i, ch=None, src=0, rate=2))
        assert got['state'] == want, (want, got['state'], got.get('chances'))
        assert abs(sum(got['chances'].values()) - 1) < 0.02
        assert motion is False or got['chances'].get('sleeping', 0) == 0, "nothing still while the board says motion"
    assert got.get('label_only') is None
    n = a.rename('reading', 'still')
    assert n == 5 and 'reading' not in a.labels() and a.labels()['still']['clips'] == 10
    # the board's 8 signal features: kept with each window, used only when the check says they help
    b = Activities(None, mode='lite')
    b.save = lambda: None
    for _ in range(4):
        for lab, x in (('still', 0.0), ('reading', 3.0)):
            b.add_clip(lab, [dict(w, x=list(x + r.normal(0, 0.2, 8))) for w in wins(0.0)], None)
    b.check()
    assert b.use_x and b.grade('reading') == 'sure', (b.use_x, b.quality)
    b.extra = lambda: [3.0] * 8
    b.motion = False
    for i, w in enumerate(wins(0.0)):
        got = b.feed_window(dict(w, t=200 + i, ch=None, src=0, rate=2))
    assert got['state'] == 'reading' and got['own'], got
    print("own activities: said by name, with a chance and a measured grade; alike ones only 'maybe'; signal features help when they do")


def activity_log():
    """actlog: repeats joined, activities put in the stories, their own story when nothing moved."""
    import actlog
    row = lambda t0, t1, lab='sleeping', board='b', grade='likely', **k: dict(dict(
        t0=t0, t1=t1, board=board, name=board, label=lab, text=lab, own=True, moment=False, grade=grade, live=False, logged=True), **k)
    m = actlog.merge([row(0, 100), row(150, 300), row(1000, 1100), row(160, 170, 'reading')])
    assert [(x['label'], x['t0'], x['t1'], x['n']) for x in m] == [('sleeping', 1000, 1100, 1), ('reading', 160, 170, 1), ('sleeping', 0, 300, 2)], m
    assert m[2]['s'] == 250
    story = dict(t0=5000, t1=5100, kind='walk', text='x', boards=['b'])
    got = actlog.attach([story], actlog.merge([row(5010, 5040, 'cooking'), row(7000, 9000), row(20000, 20005, 'blip', grade='maybe')]))
    assert [v['kind'] for v in got] == ['act', 'walk'] and got[1]['acts'][0]['label'] == 'cooking' and got[0]['text'] == 'sleeping', got
    assert len(actlog.attach([], actlog.merge([row(20000, 20005, 'blip', grade='maybe')]), show_all=True)) == 1
    # the dashboard: an own activity reaches the timeline, the log and History; switched off, only the Activity page
    with tempfile.TemporaryDirectory() as tmp:
        from gui import State
        from web import Dashboard
        d = Dashboard(State(600), send=lambda _c: None, settings=os.path.join(tmp, 'dashboard.json'), sessions_dir=tmp)
        now = time.time()
        mac = ':'.join(f'{x:02x}' for x in (2, 0, 0, 0, 0x34, 0x56))   # a made-up board
        d.timeline.add(now - 900, now - 600, 'act:' + mac, 'sleeping')
        d.timeline.add(now - 500, now - 400, 'act:' + mac, 'still')
        h = d.act_history(1)
        assert [(x['label'], x['board'], x['grade']) for x in h['log']] == [('sleeping', mac, 'maybe')], h
        assert len(d.act_history(1, everything=True)['log']) == 2
        assert [v['kind'] for v in d.visits(1)['visits']] == ['act']
        d.cfg['act_log_off'] = {mac: ['sleeping']}
        assert not d.act_history(1, main=True)['log'] and not d.visits(1)['visits'] and d.act_history(1)['log']
    print('activity log: joined, in History, per-activity switch')


def main():
    own_activities()
    activity_log()
    features_basics()
    starter_set()
    empty_stays_empty()
    basic_model()
    boards_dashboard()
    posture_and_movement()
    real_captures()
    unknown_and_weak()
    moments()
    storage_and_corrections()
    dashboard()
    print("ACTIVITY TESTS PASSED")


if __name__ == '__main__':
    main()
