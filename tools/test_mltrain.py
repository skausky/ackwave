"""mltrain.py and the dashboard's 'Teach the boards': labelled seconds of any
board's features, a trained model, and its weights sent one step at a time."""
import os
import sys
import time
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mltrain  # noqa: E402
from mlfeat import Model  # noqa: E402


def feat(label, r, shift=0.0):
    base = {'empty': [-3.0, -3.0, 1.05, 0.05, 0.04, 0.55, 0.03, 0.3],
            'still': [-2.7, -2.7, 1.10, 0.25, 0.06, 0.45, 0.05, 0.5],
            'moving': [-1.6, -1.7, 1.35, 0.70, 0.20, 0.20, 0.14, 1.6]}[label]
    f = np.array(base) + r.normal(0, 0.05, 8)
    f[:2] += shift                                  # another board: another quiet level
    return [float(x) for x in f]


def main():
    r = np.random.default_rng(0)
    rows = []
    for b, shift in (('hub', 0.0), ('sat:x', 0.6)):
        for lab in mltrain.LABELS:
            for k in range(40):
                rows.append(dict(t=1000.0 + 60 * mltrain.LABELS.index(lab) + k + (300 if b != 'hub' else 0),
                                 board=b, label=lab, f=feat(lab, r, shift)))
    m = mltrain.train(rows)
    assert m['no'] == 3 and m['nh'] == 0 and len(m['params']) == 18 + 8 * 3 + 3, m.get('error')
    assert all(v >= 0.9 for v in m['score'].values()), m['score']
    model = Model(m['params'], 0, 3)
    for lab in mltrain.LABELS:                       # the board's own shift makes both boards agree
        p = model.forward(feat(lab, r, 0.6), quiet=np.array([-3.0 + 0.6, -3.0 + 0.6]))
        assert int(np.argmax(p)) == mltrain.LABELS.index(lab), (lab, p)
    two = mltrain.train([x for x in rows if x['label'] != 'still'][:60] + [x for x in rows if x['label'] == 'moving'])
    assert two['no'] == 1 and 'moving' in two['score'], two
    assert 'error' in mltrain.train(rows[:10])
    # the ESPectre base: learned from, never scored; alone it is enough to start
    base = [dict(label=lab, device=f'esp{d}', rows=[feat(lab, r, 0.3 * d) for _ in range(30)])
            for d in range(2) for lab in mltrain.LABELS]
    only = mltrain.train([], base=base)
    assert only.get('base_only') and only['no'] == 3 and only['n'] == 0 and only['n_base'] == 180, only.get('error')
    assert all(v >= 0.8 for v in only['score'].values()), only['score']
    few = [x for x in rows if x['board'] == 'hub' and x['label'] != 'moving'][:50]     # yours: no moving at all
    assert 'error' in mltrain.train(few), "alone, no moving: nothing to learn"
    m2 = mltrain.train(few, base=base)
    # scored on yours only; a single recording of 'empty' (the base's isn't used beside yours) can't be
    # checked against another, so it gets no score and the model is not for the boards
    assert m2['no'] == 3 and set(m2['score']) == {'still'}, m2['score']
    assert not m2['passed'] and 'moving' in m2['why'], m2['why']
    assert m['passed'] and not only['passed'], "nothing of your own rooms: never sent"
    # one recording across a clock minute is one recording: no half of it scores the other
    one = [dict(x, t=1000.0 + i) for i, x in enumerate([x for x in rows if x['board'] == 'hub' and x['label'] == 'still'])]
    assert len(set(mltrain._group(one))) == 1
    # labels that say nothing about the signal: not passed, whatever the fit says
    noise = [dict(x, label=mltrain.LABELS[(i // 12) % 3], t=1000.0 + 40 * (i // 12) + i % 12) for i, x in enumerate(rows)]
    assert not mltrain.train(noise)['passed'], "a model no better than guessing is never sent"
    # the house's own examples: used when they help, left out when they are wrong
    wrong = [dict(x, label={'empty': 'moving', 'still': 'empty', 'moving': 'still'}[x['label']]) for x in rows]
    assert mltrain.train(rows, auto=wrong)['n_auto'] == 0
    assert set(m2['by_board']) == {'hub'} and m2['boards'] == ['hub'], m2['by_board']
    mv = Model(m2['params'], 0, 3).forward(feat('moving', r, 0.0), quiet=np.array([-3.0, -3.0]))
    assert int(np.argmax(mv)) == 2, ("the base taught it moving", mv)
    cmds = mltrain.mlw_commands(m)
    assert cmds[0] == 'MLW,begin,0,3' and cmds[-1] == f"MLW,commit,{len(m['params'])}"
    assert all(len(c) <= 120 for c in cmds), "each fits an order from the air"

    # the dashboard: record, train, send (hub by its replies, a board through the hub)
    from web import Dashboard, State
    tmp = tempfile.mkdtemp()
    sent = []
    d = Dashboard(State(60), send=sent.append, sessions_dir=tmp, settings=os.path.join(tmp, 'dashboard.json'))
    HUB = ':'.join(['24', '58', '7c', '00', '00', '01'])
    SAT = ':'.join(['c4', '9e', '7e', '00', '00', '02'])
    d.feed(f'ME,{HUB}\n')
    d.feed(f'SAT,{SAT},-40,1,2,20,15,96,-57,2,60,{":".join(["aa"] * 6)},6\n')
    for lab in mltrain.LABELS:
        for who, shift in ((HUB, 0.0), (SAT, 0.6)):
            key = 'hub' if who == HUB else 'sat:' + SAT
            d.feed(f"FEAT,{who},{','.join(f'{x:.3f}' for x in feat('empty', r, shift))}\n")
            ok, msg = d.command(dict(cmd='teach', which=key, label=lab, secs=30, delay=0))
            assert ok, msg
            for _ in range(25):
                d.feed(f"FEAT,{who},{','.join(f'{x:.3f}' for x in feat(lab, r, shift))}\n")
    d.feed(f'ML,{HUB},1,5,10,85\n')
    v = d._teach_view()
    assert v['counts']['hub']['moving'] == 25 and v['counts']['sat:' + SAT]['empty'] == 25, v['counts']
    assert v['boards'][0]['key'] == 'hub' and v['boards'][0]['ml']['p'] == [5, 10, 85]
    sent.clear()
    ok, msg = d.command(dict(cmd='teach_train'))
    assert ok and 'Training started' in msg and d._teach_view()['job']['busy'], msg
    t = time.time()                                 # in its own process: the hub goes on meanwhile
    while d._train_job.get('busy') and time.time() - t < 120:
        time.sleep(0.1)
    assert d._train_job['ok'] and 'sending to' in d._train_job['msg'], d._train_job
    assert sent[0] == 'MLW,begin,0,3' and f'SATCMD,{SAT},MLW,begin,0,3' in sent, sent
    n_hub = len(mltrain.mlw_commands(d.teach_model))
    for i in range(n_hub - 1):                      # the hub answers each step; the next goes
        d.feed('MLW,got,8\n' if i < n_hub - 2 else 'MLW,got,45\n')
    assert sent[-1].startswith('MLW,commit,') and 'hub' not in d.mlw_q, sent[-3:]
    assert d.model_state['hub']['state'] == 'sending', "sent, not yet taken"
    d.feed('MLW,loaded,45\n')
    assert d.model_state['hub']['state'] == 'on', d.model_state
    for i in range(n_hub - 1):                      # the board confirms each order through the hub
        d.feed(f'SATCMD,{SAT},done,{i + 1}\n')
    assert any(c.startswith(f'SATCMD,{SAT},MLW,commit,') for c in sent) and not d.mlw_q, d.mlw_q
    assert d.model_state['sat:' + SAT]['state'] == 'sending', "the commit is not answered yet"
    d.feed(f'SATCMD,{SAT},done,{n_hub}\n')
    v = d._teach_view()
    assert {b['key']: b['model']['state'] for b in v['boards']} == {'hub': 'on', 'sat:' + SAT: 'on'}, v['boards']
    assert set(v['model']['by_board']) == {'hub', 'sat:' + SAT} and v['goal'] == 60, v['model']
    # a countdown: nothing is kept until it starts
    ok, msg = d.command(dict(cmd='teach', which='hub', label='empty', secs=10))
    assert ok and 'starts in 15 s' in msg, msg
    assert d._teach_view()['rec']['phase'] == 'countdown'
    before = d._teach_view()['counts']['hub']['empty']
    d.feed(f"FEAT,{HUB},{','.join(f'{x:.3f}' for x in feat('empty', r, 0.0))}\n")
    assert d._teach_view()['counts']['hub']['empty'] == before, "the countdown records nothing"
    d.command(dict(cmd='teach', which='hub', label='stop'))
    # several boards at once: the same label on each, counted per board
    before = {k: d._teach_view()['counts'][k]['empty'] for k in ('hub', 'sat:' + SAT)}
    ok, msg = d.command(dict(cmd='teach', which=['hub', 'sat:' + SAT], label='empty', secs=10, delay=0))
    assert ok and 'and' in msg, msg
    assert d._teach_view()['rec']['boards'] == ['hub', 'sat:' + SAT]
    for _ in range(4):
        d.feed(f"FEAT,{HUB},{','.join(f'{x:.3f}' for x in feat('empty', r, 0.0))}\n")
        d.feed(f"FEAT,{SAT},{','.join(f'{x:.3f}' for x in feat('empty', r, 0.6))}\n")
    v = d._teach_view()
    assert v['rec']['nb'] == {'hub': 4, 'sat:' + SAT: 4}, v['rec']
    assert all(v['counts'][k]['empty'] == before[k] + 4 for k in before), v['counts']
    d.command(dict(cmd='teach', which='hub', label='stop'))
    assert not d.command(dict(cmd='teach', which=['hub', 'sat:nope'], label='empty'))[0], "every board must send features"
    assert not d.command(dict(cmd='teach', which=[], label='empty'))[0]
    # the several-board recordings are sessions of their own: take them out again for the counts below
    for x in [x for x in d._teach_view()['sessions'] if x['label'] == 'empty' and x['n'] == 4]:
        assert d.command(dict(cmd='teach_delete', which=x['board'], label='empty', t0=x['t0'], t1=x['t1']))[0]
    # recordings as made, one deleted (a file kept to undo by hand)
    ss = d._teach_view()['sessions']
    hub_mv = next(x for x in ss if x['board'] == 'hub' and x['label'] == 'moving')
    assert hub_mv['n'] == 25 and len(ss) == 6, ss
    ok, msg = d.command(dict(cmd='teach_delete', which='hub', label='moving', t0=hub_mv['t0'], t1=hub_mv['t1']))
    assert ok and 'Deleted 25 s' in msg, msg
    assert d._teach_view()['counts']['hub']['moving'] == 0 and os.path.exists(os.path.join(tmp, 'ml_labels.jsonl.bak'))
    assert not d.command(dict(cmd='teach_delete', which='hub', label='moving', t0=hub_mv['t0'], t1=hub_mv['t1']))[0]
    assert not d.command(dict(cmd='teach_delete', which='hub', label='nope', t0=0, t1=1))[0]
    sent.clear()
    ok, msg = d.command(dict(cmd='teach_send'))       # the saved model again, without recording
    assert ok and sent[0] == 'MLW,begin,0,3' and 'sat:' + SAT in d.mlw_q, (msg, sent)
    assert d._teach_view()['sent']['done'] is False
    assert not d.command(dict(cmd='teach', which='sat:nope', label='moving'))[0]
    # a model that doesn't pass stays here: the boards keep theirs, and so does the saved file
    d._teach_fit([dict(x, board='hub') for x in noise], None)
    assert d._train_job['ok'] is False and 'Not sent' in d._train_job['msg'], d._train_job
    sent.clear()
    assert d.command(dict(cmd='teach_send'))[0] and d.teach_model['passed'], "the saved one is still the good one"
    print('MLTRAIN TESTS PASSED')


if __name__ == '__main__':
    main()
