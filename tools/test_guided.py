"""Guided teaching, the room model, the examples the house labels by itself, and
recordings that contradict their label being set aside (guided.py, selflearn.py, web.py)."""
import os
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guided  # noqa: E402
from selflearn import SelfLearn  # noqa: E402

SAT = ':'.join(['02', '00', '00', '00', '00', '07'])      # made up, and built here


def selflearn_rules(tmp):
    path = os.path.join(tmp, 'auto.jsonl')
    s = SelfLearn(path, seed=1)
    t = [1000.0]

    def run(secs, hub=False, sat=False, away=False, ok=True):
        for _ in range(int(secs)):
            t[0] += 1
            s.step(t[0], {'hub': dict(ok=True, moving=hub, f=(t[0], [1.0] * 8)),
                          'sat:x': dict(ok=ok, moving=sat, f=(t[0], [2.0] * 8))}, away)
    n = lambda b, lab: s.counts().get(b, {}).get(lab, 0)
    run(30, hub=True)
    assert 5 <= n('hub', 'moving') <= 10 and not n('sat:x', 'moving'), s.counts()
    run(120)                                        # quiet, then the same board again: they stayed
    assert not n('hub', 'still'), "not known until it moves again"
    run(3, hub=True)
    k = n('hub', 'still')
    assert 15 <= k <= 20 and not n('sat:x', 'still'), s.counts()
    run(60); run(5, sat=True); run(60); run(3, hub=True)
    assert n('hub', 'still') == k, "someone moved elsewhere in between: it says nothing"
    run(900); run(3, hub=True)
    assert n('hub', 'still') == k, "a long quiet says nothing (asleep, or gone)"
    run(3600)
    assert not n('hub', 'empty'), "quiet alone is never empty"
    run(3600, away=True)
    e = n('hub', 'empty')
    assert 40 <= e <= 80 and n('sat:x', 'empty') == e, s.counts()
    run(1, hub=True, away=True)
    run(600, away=True)
    assert n('hub', 'empty') == e, "after a movement it waits again, and the last minutes before it are dropped"
    run(3000, away=True, ok=False)
    assert n('hub', 'empty') == e, "a board not heard: nothing is known"
    s.save(t[0])
    assert SelfLearn(path).counts() == s.counts(), "kept over a restart"


def guide_run():
    g = guided.Guide(['empty', 'still', 'walking'], ['hub'], 2, True, 0.0)
    assert g.total == 6 and 200 < g.left(0) < 300, g.left(0)
    seen, t, spoiled = [], 0.0, False
    while not g.done and t < 2000:
        c = g.cur
        lab = c['label'] if c else None
        mv = 1.0 if lab == 'walking' else 0.0
        if lab == 'still' and not (spoiled and g.n != 1):
            mv, spoiled = (1.0, True) if not g.redone else (0.0, True)
        seen += [(w, x and x['label'], x and x.get('ok')) for w, x in g.step(t, mv)]
        assert g.view(t)['total'] == 6
        t += 0.5
    ends = [x for x in seen if x[0] == 'end']
    assert len(ends) == 7 and sum(not x[2] for x in ends) == 1, ends
    i = ends.index(('end', 'still', False))
    assert ends[i + 1] == ('end', 'still', True), "the spoiled step is done again right away"
    assert seen[-1][0] == 'done' and g.n == 6
    assert guided.contradicts('empty', 0.3) and guided.contradicts('sitting', 0.8) and guided.contradicts('walking', 0.1)
    assert not guided.contradicts('my_hobby', 0.9), "one of your own can be either"


def room(tmp):
    r = np.random.default_rng(0)
    path = os.path.join(tmp, 'room.jsonl')
    names = [f'{b}:{i}' for b in ('hub', 'sat:x') for i in range(8)]
    mid = {lab: r.normal(0, 1, 16) for lab in ('empty', 'sitting', 'walking')}

    def look(lab, off=0.0):
        return {k: float(v) for k, v in zip(names, mid[lab] + r.normal(0, 0.3, 16) + off)}
    m = guided.RoomModel(path)
    rows = lambda rnd, f=look: [dict(t=i, label=lab, g=f'1-{rnd}', place=0, v=f(lab)) for lab in mid for i in range(20)]
    m.add(rows(0))
    assert m.fit(0)['ok'] is False and 'second round' in m.score['why'], "one round can't be checked"
    assert m.live(look('sitting'), 1.0) is None, "silent until it can be trusted"
    m.add(rows(1))
    assert m.fit(0)['ok'] and m.score['right'] > 0.9, m.score
    for t in range(5):
        got = m.live(look('sitting'), 10.0 + t)
    assert got['label'] == 'sitting' and got['p'] > 0.6, got
    for t in range(6):
        got = m.live(look('sitting', off=40.0), 30.0 + t)
    assert got['label'] is None and got['name'] == 'Unsure', "like nothing it was taught"
    assert m.live({k: v for k, v in look('sitting').items() if k.startswith('hub')}, 50.0) is None, "a board is missing"
    assert guided.RoomModel(path).fit(0)['ok'] and m.fit(1) is None, "another placement: those examples no longer count"
    bad = guided.RoomModel()                             # every label alike: never trusted
    bad.add([dict(x, v={k: float(r.normal()) for k in names}) for k2 in (0, 1, 2) for x in rows(k2)])
    assert not bad.fit(0)['ok'], bad.score


def dashboard(tmp):
    from web import Dashboard, State
    sent = []
    d = Dashboard(State(60), send=sent.append, sessions_dir=tmp, settings=os.path.join(tmp, 'dashboard.json'))
    me = ':'.join(['02', '00', '00', '00', '00', '01'])
    d.feed(f'ME,{me}\n')
    d.feed(f'SAT,{SAT},-40,1,2,20,15,96,-57,2,60,{":".join(["aa"] * 6)},6\n')
    feat = lambda who: d.feed(f"FEAT,{who},{','.join(['-2.5'] * 8)}\n")
    feat(me), feat(SAT)
    key = 'sat:' + SAT
    # a recording whose signal says otherwise is set aside, and comes back if you say so
    ok, msg = d.command(dict(cmd='teach', which=['hub', key], label='still', secs=30, delay=0))
    assert ok, msg
    for _ in range(10):
        feat(me), feat(SAT)
    d.teach['ev'] = {'hub': [40, 2], key: [40, 35]}
    d._teach_check(d.teach)
    v = d._teach_view()
    assert v['counts']['hub']['still'] == 10 and key not in v['counts'], v['counts']
    assert len(v['checks']) == 1 and v['checks'][0]['key'] == key and '88 %' in v['checks'][0]['why'] and 'lines' not in v['checks'][0], v['checks']
    assert d.command(dict(cmd='teach_keep', id=v['checks'][0]['id']))[0]
    v = d._teach_view()
    assert v['counts'][key]['still'] == 10 and not v['checks']
    assert not d.command(dict(cmd='teach_keep', id='nope'))[0]
    d.teach = None
    # away: every alert called so is on
    assert not d._away_on()
    rules = [dict(id='a1', name='Away: anything', on=True), dict(id='b1', name='Hall', on=False)]
    assert d.command(dict(cmd='rules', rules=rules))[0] and d._away_on()
    rules[0]['on'] = False
    assert d.command(dict(cmd='rules', rules=rules))[0] and not d._away_on()
    # a guided run: refused without a ready board, started, seen on the page, stopped
    assert not d.command(dict(cmd='guide_start', labels=['empty', 'still']))[0]
    st = dict(state='quiet', own=False)
    d.bstates = {'hub': dict(st), key: dict(st)}
    for bad in (dict(labels=['empty']), dict(labels=['empty', 'sit_down']), dict(labels=['empty', 'A b']), dict(labels=['still', 'still']),
                dict(labels=['empty', 'still'], rounds=9), dict(labels=['empty', 'still'], boards=['sat:nope'])):
        assert not d.command(dict(cmd='guide_start', **bad))[0], bad
    d.s.wall_off = 0.0                               # both boards have sent data
    for tr in d.acts.values():
        tr.act.feat.last = 1.0
    assert set(d.acts) == {'hub', SAT}, d.acts
    ok, msg = d.command(dict(cmd='guide_start', labels=['empty', 'still', 'walking'], rounds=2, beep=False))
    assert ok and '6 steps' in msg, msg
    many, said = d._train_many, []
    d._train_many = lambda *a: said.append(many(*a))
    d._learn_step(time.time())
    assert said and len(said[0][0]) == 2, said
    g = d._teach_view()['guide']
    assert g['cur']['label'] == 'empty' and g['cur']['phase'] == 'ready' and g['total'] == 6, g
    assert set(d.teach['boards']) == {'hub', key} and d.teach['label'] == 'empty', d.teach
    assert not d.command(dict(cmd='guide_start', labels=['empty', 'still']))[0], "one at a time"
    assert d.command(dict(cmd='guide_stop'))[0] and d._teach_view()['guide'] is None and d.teach is None
    assert all(tr.act.rec is None for tr in d.acts.values()), "nothing goes on recording"
    assert d.command(dict(cmd='settings', self_learn=False))[0] and not d._teach_view()['auto']['on']


def main():
    with tempfile.TemporaryDirectory() as tmp:
        selflearn_rules(tmp)
        guide_run()
        room(tmp)
        dashboard(tmp)
    print('GUIDED TEACHING TESTS PASSED')


if __name__ == '__main__':
    main()
