"""The daily brief and the check-ins (insights.py), on made-up days."""
import datetime
import json
import os
import sys
import tempfile
import time

os.environ['TZ'] = 'America/Chicago'
time.tzset()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import insights as I  # noqa: E402
import sensors  # noqa: E402

A, B = 'hub', 'sat:' + ':'.join(['02'] * 6)      # a made-up board
NAME = {A: 'Hall', B: 'Kitchen'}
fails = 0


def check(name, ok, got=''):
    global fails
    print(('ok   ' if ok else 'FAIL ') + name + ('' if ok else f'   {got}'))
    fails += not ok


D = datetime.date
WED = D(2026, 3, 25)                   # a Wednesday, no clock change near it


def t(d, hm):
    return I.at(d, int(hm[:2]), int(hm[3:]))


class House:
    """Writes sensors files the way SensorLog does: periods end to end, each in the file of the day it began."""
    def __init__(self):
        self.dir = tempfile.mkdtemp()
        self.rows = []

    def period(self, k, state, a, b, conf=95):
        self.rows.append(dict(key=k, name=NAME[k], state=state, t0=a, t1=b, conf=conf, why=[], by=[], grade=sensors.grade(conf / 100)))

    def board(self, k, a, b, moves, gone=()):
        """Board k from a to b: movement at `moves` [(start, seconds[, conf])], not heard in `gone` [(a, b)], else quiet."""
        cut = sorted([(x, x + s, 'moving', c[0] if c else 95) for x, s, *c in moves
                      if not any(g0 <= x < g1 for g0, g1 in gone)] + [(x, y, None, 0) for x, y in gone])
        p = a
        for x, y, st, c in cut:
            if x > p:
                self.period(k, 'quiet', p, x)
            if st:
                self.period(k, st, x, y, c)
            p = y
        if b > p:
            self.period(k, 'quiet', p, b)

    def write(self):
        for r in self.rows:
            p = time.strftime('sensors-%Y-%m-%d.jsonl', time.localtime(r['t0']))
            with open(os.path.join(self.dir, p), 'a') as f:
                f.write(json.dumps(r) + '\n')
        self.rows = []
        return self


def usual_day(d, up='06:30', bed='23:00', busy=60):
    """Movement every 10 min from up to bed: `busy` seconds in the hall, 20 s in the kitchen at once."""
    a, b = t(d, up), t(d, bed)
    n = int((b - a) // 600)
    return [(a + i * 600, busy) for i in range(n)] + [(b - 120, 120)], [(a + i * 600 + 10, 20) for i in range(n)]


def house(last, days=8, gone=(), **kw):
    """`days` usual days before `last`, then `last` up to 3 PM."""
    h = House()
    a = t(I.plus(last, -days), '00:00')
    ma, mb = [], []
    for i in range(days):
        x, y = usual_day(I.plus(last, -days + i))
        ma += x
        mb += y
    x, y = usual_day(last, **dict(dict(bed='15:00'), **kw))
    h.board(A, a, t(last, '15:00'), ma + x, gone)
    h.board(B, a, t(last, '15:00'), mb + y, gone)
    return h


def until(h, b):
    """Only what happened before b."""
    h.rows = [dict(x, t1=min(x['t1'], b)) for x in h.rows if x['t0'] < b]


def rep(h, now):
    return I.Insights(h.dir).report(now)


def test_night_and_day():
    h = house(WED)
    night = [(t(WED, '02:00'), 40), (t(WED, '02:06'), 30), (t(WED, '03:30'), 6), (t(WED, '04:20'), 50, 90)]
    h.board(A, 0, 0, night)                         # extra movement in the night; the quiet around it stays
    r = rep(h.write(), t(WED, '15:00'))
    n, d = r['night'], r['today']
    check('quiet from the end of the last movement', n['quiet'] == t(I.plus(WED, -1), '23:00'), n['quiet'])
    check('day start: the first real movement', n['start'] == t(WED, '06:30'), n['start'])
    check('two pieces 6 min apart are one time up, a 6 s stir none', [round(u['secs']) for u in n['ups']] == [70, 50], n['ups'])
    check('each time up says where and how sure', n['ups'][1]['who'] == ['Hall'] and n['ups'][1]['conf'] == 90)
    check('the longest still stretch goes over the stir', (n['longest']['t0'], n['longest']['t1']) == (t(I.plus(WED, -1), '23:00'), t(WED, '02:00')), n['longest'])
    check('today: busiest sensor', d['place']['name'] == 'Hall' and d['place']['conf'] == 95, d['place'])
    check('movement of two boards at once counts once', d['hours'][4] == 360, d['hours'])
    check('baseline of weekdays', d['usual']['kind'] == 'weekdays' and d['usual']['n'] == 6, d['usual'])   # Tue-Fri, Mon, Tue
    check('a usual day deviates in nothing but the night', len(r['deviations']) <= 1, r['deviations'])
    check('no gaps', r['gaps'] == [], r['gaps'])


def test_deviations():
    r = rep(house(WED, up='10:00').write(), t(WED, '15:00'))
    check('a late start is a deviation, with its baseline', any(x.startswith('Day start 10:00 AM: later than on all') and 'median 6:30 AM' in x
                                                                for x in r['deviations']), r['deviations'])
    r = rep(house(WED, busy=240).write(), t(WED, '15:00'))
    check('much more movement than ever by this hour', any('above the baseline' in x for x in r['deviations']), r['deviations'])
    r = rep(house(WED, days=3, up='10:00').write(), t(WED, '15:00'))
    check('3 days known: no baseline, nothing called a deviation', r['days'] == 3 and r['deviations'] == [] and r['today']['usual'] is None, r['deviations'])
    h = house(WED)
    until(h, t(WED, '10:00'))
    for k in (A, B):
        h.board(k, t(WED, '10:00'), t(WED, '15:00'), [])
    r = rep(h.write(), t(WED, '15:00'))
    check('still for hours in a busy part of the day', any(x.startswith('No movement since 9:5') for x in r['deviations']), r['deviations'])


def test_old_days():
    h = house(WED)
    for i in range(1, 9):
        a = t(I.plus(WED, -i), '12:00')
        h.period(A, 'empty', a, a + 1)
    r = rep(h.write(), t(WED, '15:00'))
    check('days judged the older way are no baseline', r['days'] == 0 and r['today']['usual'] is None and 'differently' in r['week'][0]['why'], r['week'][0])


def test_no_data():
    g = [(t(WED, '00:30'), t(WED, '05:00'))]
    r = rep(house(WED, gone=g).write(), t(WED, '15:00'))
    check('nobody heard: a gap, said with its times', len(r['gaps']) == 2 and 'not heard 12:30 AM to 5:00 AM (4 h 30 min)' in r['gaps'][0], r['gaps'])
    n = r['night']
    check('the longest still stretch never crosses it', n['longest'] and (n['longest']['t1'] <= g[0][0] or n['longest']['t0'] >= g[0][1]), n)
    r = rep(house(WED, gone=[(t(I.plus(WED, -1), '20:00'), t(WED, '05:00'))]).write(), t(WED, '15:00'))
    check('a night mostly unheard is no data, not quiet', r['night']['state'] == 'nodata' and r['night']['quiet'] is None, r['night'])
    r = rep(house(WED, gone=[(t(WED, '01:00'), t(WED, '01:00') + 25)]).write(), t(WED, '15:00'))
    check('a 25 s hole is no gap', r['gaps'] == [] and r['night']['longest']['t1'] == t(WED, '06:30'), (r['gaps'], r['night']['longest']))
    r = I.Insights(tempfile.mkdtemp()).report(t(WED, '15:00'))
    check('no files at all: said, no crash', r['night']['state'] == 'nodata' and r['days'] == 0 and r['gaps'], r)
    r = I.Insights(None).report(t(WED, '15:00'))
    check('no folder at all', r['night']['state'] == 'nodata')


def test_restless_and_reading():
    h = House()
    a, b = t(I.plus(WED, -1), '12:00'), t(WED, '13:00')
    h.board(A, a, b, [(a + i * 300, 60) for i in range(int((b - a) // 300))])
    ins = I.Insights(h.write().dir)
    r = ins.report(t(WED, '12:30'))
    check('a night without rest never settled', r['night']['state'] == 'unsettled', r['night'])
    now = t(WED, '13:30')
    live = [dict(key=A, name='Hall', state='moving', since=now - 50, grade='sure', conf=90)]
    r2 = ins.report(now, live)
    check('an open movement counts at once', r2['today']['last'] == now, r2['today'])
    h.board(A, b, now, [(b, 100)])
    h.write()
    v = ins.past.view(now)
    check('only what was added is read, and counts', sum(x[1] - x[0] for x in v.moves('house', b, now)) == 100 and ins.past.days[WED].n == len(
        open(os.path.join(h.dir, f'sensors-{WED}.jsonl')).readlines()))
    with open(os.path.join(h.dir, f'sensors-{WED}.jsonl'), 'a') as f:
        f.write('{"key":"hub","sta')                 # a line being written
    n0 = ins.past.days[WED].n
    ins.past.view(now)
    check('a half-written line waits', ins.past.days[WED].n == n0)


def rule(**kw):
    return I.clean_rule(dict({'id': 'a1', 'on': True, 'kind': 'by', 'where': 'house', 'from': '05:00', 'to': '10:00'}, **kw))


def bad(**kw):
    try:
        rule(**kw)
        return False
    except ValueError:
        return True


def test_rules():
    check('bad rules are refused', bad(kind='x') and bad(**{'from': '5:00'}) and bad(to='05:00') and bad(where='sat:zz') and bad(kind='gap', hours=0)
          and bad(kind='gap', hours=True) and bad(kind='gap', hours=6) and not bad(kind='gap', hours=5))
    check('a damaged settings file leaves the good ones', len(I.clean_rules([rule(), 5, {'kind': 'by'}, rule(), rule(id='b2')])) == 2 and I.clean_rules('x') == [])
    check('off unless switched on', I.clean_rule({'kind': 'by', 'from': '05:00', 'to': '10:00'})['on'] is False)


def due(h, r, now, sent=None, started=0.0, live=()):
    return I.Insights(h.dir).due([r], sent or {}, now, live, started)


def test_checkins():
    h = house(WED)
    until(h, t(WED, '00:00'))
    for k in (A, B):
        h.board(k, t(WED, '00:00'), t(WED, '15:00'), [(t(WED, '06:00'), 8), (t(WED, '12:00'), 60)])   # one stir at 6, up at noon
    h.write()
    r = rule()
    check('before the time: nothing', due(h, r, t(WED, '09:59')) == [])
    got = due(h, r, t(WED, '10:01'))
    check('no movement by 10: told, a stir is not movement', len(got) == 1 and got[0][1] == '2026-03-25' and 'no movement at the house, 5:00 AM to 10:00 AM' in got[0][2], got)
    check('once a day', due(h, r, t(WED, '10:01'), {'a1': '2026-03-25'}) == [])
    check('yesterday told says nothing about today', len(due(h, r, t(WED, '10:01'), {'a1': '2026-03-24'})) == 1)
    check('off: nothing', due(h, rule(on=False), t(WED, '10:01')) == [])
    check('just started: nothing', due(h, r, t(WED, '10:01'), started=t(WED, '10:01') - 300) == [])
    check('found hours later: nothing', due(h, r, t(WED, '11:30')) == [])
    live = [dict(key=A, name='Hall', state='moving', since=t(WED, '10:00') + 20, grade='sure', conf=90)]
    check('someone moves just after the time: nothing', due(h, r, t(WED, '10:01'), live=live) == [])
    g = rule(id='g1', kind='gap', hours=3, **{'from': '08:00', 'to': '22:00'})
    check('3 h still inside the window, counted from its start', [x[2][:45] for x in due(h, g, t(WED, '11:05'))] == ['Check-in: no movement at the house for 3 h (s'])
    check('not before', due(h, g, t(WED, '10:55')) == [])
    check('moving again: nothing', due(h, g, t(WED, '12:02')) == [])
    v = I.Insights(h.dir)
    c = v.checkins([r, g, rule(id='c3', on=False)], {'a1': '2026-03-25'}, t(WED, '11:00') + 5, (), 0.0)
    check('the page: sent, due, off', [x['state'] for x in c] == ['sent', 'due', 'off'], [(x['state'], x['text']) for x in c])
    check('run over past days: only today (its window is over), with the latest first movement', c[0]['back']['dates'] == ['2026-03-25'] and c[0]['back']['known'] == 9
          and c[0]['back']['hint'].endswith('6:30 AM at the latest'), c[0]['back'])
    b = v.trial(rule(to='06:15'), t(WED, '15:00'), ())
    check('a time set too early would have told on every day', b['told'] == 9 and b['known'] == 9, b)      # today's is over too
    b = v.trial(rule(kind='gap', hours=2, **{'from': '22:00', 'to': '08:00'}), t(WED, '15:00'), ())
    check('a window over midnight', b['known'] == 8 and b['told'] == 8, b)


def test_checkin_cant_tell():
    for who, gone in (('one board', {B: [(t(WED, '06:00'), t(WED, '07:00'))]}), ('every board', {k: [(t(WED, '06:00'), t(WED, '07:00'))] for k in (A, B)})):
        h = house(WED)
        until(h, t(WED, '00:00'))
        for k in (A, B):
            h.board(k, t(WED, '00:00'), t(WED, '15:00'), [], gone.get(k, ()))
        h.write()
        check(f"{who} not heard for an hour: nothing sent", due(h, rule(), t(WED, '10:01')) == [])
        c = I.Insights(h.dir).checkins([rule()], {}, t(WED, '10:01'), (), 0.0)[0]
        check(f"{who}: it says it can't tell, and who", c['state'] == 'unknown' and "Can't tell" in c['text'] and 'Kitchen 1 h 00 min' in c['text'], c['text'])
        check(f"{who}: a check-in for a board that was heard still works", len(due(h, rule(where=A), t(WED, '10:01'))) == (who == 'one board'))
    h = House().write()
    check('no data at all: nothing sent', due(h, rule(), t(WED, '10:01')) == [])
    c = I.Insights(h.dir).checkins([rule()], {}, t(WED, '10:01'), (), t(WED, '10:00'))[0]
    check('just started: said', 'started' in c['text'], c['text'])


def test_clock_change():
    d = D(2026, 3, 8)                                    # clocks go forward at 2 AM: 23 hours
    h = House()
    a, b = t(I.plus(d, -1), '12:00'), t(d, '15:00')
    x, y = usual_day(I.plus(d, -1), up='12:00'), usual_day(d, bed='15:00')
    h.board(A, a, b, x[0] + y[0])
    r = rep(h.write(), b)
    check('the night of the clock change', time.strftime('%H:%M', time.localtime(r['night']['start'])) == '06:30' and r['today']['hour'], r['night'])


def test_dashboard():
    """The glue: saving, telling through the phone settings once, and /api/insights."""
    from web import Dashboard, State
    now = time.time()
    h = House()
    for k in (A, B):
        h.board(k, now - 3 * 86400, now - 1, [(now - 4 * 3600, 60)])
    h.write()
    sent, path = [], os.path.join(h.dir, 'dashboard.json')
    with open(path, 'w') as f:
        json.dump(dict(act_prior=False, notify=dict(enabled=True, token='a' * 30, user='b' * 30)), f)
    make = lambda: Dashboard(State(60), send=[].append, settings=path, sessions_dir=h.dir, light_run=lambda f: f(),
                             notify_call=lambda _t, _u, _ti, m, _p: (sent.append(m), (True, 'ok', 9000))[1])
    dash = make()
    hm = lambda x: time.strftime('%H:%M', time.localtime(x))
    r = {'kind': 'by', 'on': True, 'where': 'house', 'from': hm(now - 2 * 3600), 'to': hm(now - 120), 'hours': 4}
    check('a bad check-in is refused in words', dash.command(dict(cmd='checkin_save', rule=dict(r, to='25:00'))) == (False, 'Check-in: set both times')
          and not dash.command(dict(cmd='checkin_save'))[0])
    check('saved', dash.command(dict(cmd='checkin_save', rule=r))[0] and dash.cfg['checkins'][0]['id'] == 'c1')

    def step():
        dash._checkin_at = 0
        dash._checkin_step(time.time())
        for _ in range(200):
            if not dash._checkin_busy:
                break
            time.sleep(0.02)
    step()
    check('the dashboard just started: nothing sent', sent == [])
    dash.started_wall = now - 3600
    step()
    step()
    check('told once', len(sent) == 1 and sent[0].startswith('Check-in: no movement at the house'), sent)
    dash = make()
    dash.started_wall = now - 3600
    step()
    check('and not again after a restart', len(sent) == 1 and dash.cfg['checkins'][0]['on'], sent)
    v = dash.insights_view()
    check('the page gets the brief and the check-in as sent', v['checkins'][0]['state'] == 'sent' and v['phone']['on'] and 'night' in v, v['checkins'])
    check('no key in the answer', 'a' * 30 not in json.dumps(v) and 'b' * 30 not in json.dumps(v))
    check('a rule tried out', dash.insights_view(json.dumps(r))['trial']['known'] >= 1 and 'error' in dash.insights_view('{') and 'error' in dash.insights_view('[]'))
    dash.notify.cfg['enabled'] = False
    dash.command(dict(cmd='checkin_save', rule=dict(dash.cfg['checkins'][0], hours=5)))
    step()
    check('phone off: held back, said, not counted as told', len(sent) == 1 and dash.insights_view()['checkins'][0]['state'] == 'blocked'
          and sum('Not sent' in e['text'] for e in dash.events) == 1, [e['text'] for e in dash.events])
    check('deleted', dash.command(dict(cmd='checkin_del', id='c1'))[0] and dash.cfg['checkins'] == [] and not dash.command(dict(cmd='checkin_del', id='c1'))[0])


for f in [f for n, f in list(globals().items()) if n.startswith('test_')]:
    f()
print('INSIGHTS TESTS PASSED' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
