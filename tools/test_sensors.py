"""sensors.py: each board's periods (moving / still / empty / quiet / weak / gone), how sure, when they stopped."""
import os
import tempfile

import sensors
from sensors import SensorLog, judge


def b(state, **kw):
    d = dict(key='sat:x', name='bedroom back', state=state, own=False, by=[], wires=[{}, {}, {}], model=False,
             p=None, level=0.5, weak=False, acks=90, router_rssi=-60, breathing=None)
    d.update(kw)
    return d


def main():
    # confidence: honest about what it rests on
    st, c, why = judge(b('moving', own=True, level=2.0, by=['Router 1', 'Sonos'], model=True, p=[0, 10, 90]), 5)
    assert st == 'moving' and c > 0.9 and sensors.grade(c) == 'sure', (c, why)
    st, c, why = judge(b('moving', by=['Router 1']), 5)
    assert st == 'moving' and c <= 0.5 and 'one link alone' in why, (c, why)
    st, c, why = judge(b('moving', by=['Router 1'], agree=['Router 1']), 1)
    assert sensors.grade(c) == 'likely', (c, why)              # every board's link to that router reacts
    st, c, _ = judge(b('moving', own=True, level=1.0, weak=True), 5)
    assert c < 0.55, "a weak link halves the confidence"
    c_graze = judge(b('moving', own=True, level=1.05), 3)[1]
    c_long = judge(b('moving', own=True, level=1.05), 10)[1]
    c_clear = judge(b('moving', own=True, level=1.8), 3)[1]
    assert sensors.grade(c_graze) == 'possible' and sensors.grade(c_long) == 'likely' and c_clear >= 0.8, (c_graze, c_long, c_clear)
    # still: moved here recently, quiet since; the learned model and breathing alone never decide
    assert judge(b('quiet', model=True, p=[85, 10, 5]))[0] == 'quiet'
    assert judge(b('quiet', model=True, p=[5, 90, 5]))[0] == 'quiet'
    assert judge(b('quiet', breathing='clear'))[0] == 'quiet'
    st, c, why = judge(b('quiet'))
    assert st == 'quiet', why
    assert judge(b('quiet', weak=True))[0] == 'weak'
    assert judge(b('gone'))[0] == 'gone'
    st, c, why = judge(b('still', moved_ago=30.0, breathing='possible', breathing_rate=13.6, model=True, p=[80, 15, 5]))
    assert st == 'still' and sensors.grade(c) == 'sure' and 'just now' in why[0] and '~14/min' in why[1], (st, c, why)
    c_late = judge(b('still', moved_ago=840.0))[1]
    assert sensors.grade(c_late) == 'possible' and '14 min ago' in judge(b('still', moved_ago=840.0))[2][0], c_late
    bl = SensorLog(None)
    for i in range(200):                                  # breathing alone, 100 s: still quiet
        bl.update({'k': b('quiet', breathing='possible')}, 5000 + i * 0.5)
    assert bl.cur['k']['state'] == 'quiet'
    for i in range(200, 400):                             # the board's state says still (it moved here): still
        bl.update({'k': b('still', moved_ago=60.0 + i)}, 5000 + i * 0.5)
    assert bl.cur['k']['state'] == 'still', bl.cur['k']

    tmp = tempfile.mkdtemp()
    log = SensorLog(tmp)
    t = 1_000_000.0
    feed = lambda bs, t: log.update({'sat:x': bs}, t)
    assert feed(b('quiet'), t)[0][0] == 'open'
    for i in range(10):                                   # 5 s of movement with a 2 s gap: one period
        t += 0.5
        feed(b('moving' if not 4 <= i <= 7 else 'quiet', own=True, level=1.6), t)
    assert log.cur['sat:x']['state'] == 'moving'
    closed = []
    for i in range(50):                                   # then quiet: it ends after END_S
        t += 0.5
        closed += [e for k, e in feed(b('quiet'), t) if k == 'close']
    assert len(closed) == 1 and closed[0]['state'] == 'moving', closed
    e = closed[0]
    # calibrating: left at once when the board is ready (not after SETTLE_S)
    lc = SensorLog(None)
    lc.update({'k': b('calibrating')}, 3_000_000.0)
    st0 = lc.cur['k']['state']
    lc.update({'k': b('quiet')}, 3_000_001.0)
    assert st0 == 'calibrating' and lc.cur['k']['state'] == 'quiet', (st0, lc.cur['k'])
    # it ends END_S after the last movement, not 20 s later
    log2 = SensorLog(None)
    t2 = 2_000_000.0
    for i in range(6):
        log2.update({'k': b('moving', own=True, level=1.6)}, t2 + i * 0.5)
    for i in range(6, 6 + 8):                             # 4 s quiet: it is over
        log2.update({'k': b('quiet')}, t2 + i * 0.5)
    assert log2.cur['k']['state'] != 'moving', log2.cur['k']
    log3 = SensorLog(None)
    for i in range(6):
        log3.update({'k': b('moving', own=True, level=1.6)}, t2 + i * 0.5)
    for i in range(6, 6 + 4):                             # a 2 s pause between steps: still one period
        log3.update({'k': b('quiet')}, t2 + i * 0.5)
    assert log3.cur['k']['state'] == 'moving'
    assert abs(e['t1'] - e['t0'] - 4.5) < 0.6, e          # from its first to its last moving report
    assert e['grade'] in ('likely', 'sure') and 'own verdict' in e['why'][0], e
    assert ' → ' in SensorLog.text(e) and 'bedroom back: moving' in SensorLog.text(e)
    # quiet -> still only once it held SETTLE_S; a blip of 'still' doesn't count
    for i in range(10):
        t += 1
        feed(b('still', moved_ago=120.0) if i < 3 else b('quiet'), t)
    assert log.cur['sat:x']['state'] == 'quiet', "3 s of 'still' is not a period"
    for i in range(50):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    assert log.cur['sat:x']['state'] == 'still'
    # a lone 'possible' blip on one link (1.5 s) opens no period; when it lasts START_S it does
    for i in range(3):
        t += 0.5
        feed(b('moving', by=['Router 1']), t)
    assert log.cur['sat:x']['state'] == 'still', "one link's blip is not movement"
    for i in range(30):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    for i in range(8):
        t += 0.5
        feed(b('moving', by=['Router 1']), t)
    assert log.cur['sat:x']['state'] == 'moving', "lasting, it is"
    for i in range(30):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    for i in range(50):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    assert log.cur['sat:x']['state'] == 'still'
    # a weak link: a 30 s dip is not a state; a minute is
    for i in range(30):
        t += 1
        feed(b('quiet', weak=True), t)
    assert log.cur['sat:x']['state'] == 'still', "a short weak dip changes nothing"
    for i in range(10):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    for i in range(65):
        t += 1
        feed(b('quiet', weak=True), t)
    assert log.cur['sat:x']['state'] == 'weak'
    for i in range(50):
        t += 1
        feed(b('still', moved_ago=120.0), t)
    assert log.cur['sat:x']['state'] == 'still'
    # gone: said at once
    got = feed(b('gone'), t + 1)
    assert [k for k, _ in got] == ['close', 'open'] and log.cur['sat:x']['state'] == 'gone'
    # the files: what the Log page reads
    files = [f for f in os.listdir(tmp) if f.startswith('sensors-')]
    assert files, files
    h = SensorLog(tmp).history(48, now=t + 2)
    assert [x['state'] for x in h][:3] == ['still', 'weak', 'still'], [x['state'] for x in h]
    assert [x['state'] for x in h][-4:] == ['still', 'quiet', 'moving', 'quiet'], [x['state'] for x in h]
    v = log.view(t + 2)
    assert v['now'][0]['state'] == 'gone' and v['log'][0]['state'] == 'still'
    print('SENSORS TESTS PASSED')


if __name__ == '__main__':
    main()
