"""triggers.py: alert rules by board, how many, and where."""
from triggers import HOLD_S, MAX_TIMES, TOL_S, Triggers, clean_rule, migrate, wire_key

def mac(n):
    return ':'.join(['aa'] + ['00'] * 4 + [f'{n:02x}'])   # built here: no address written out in the source


S1, S2, S3 = ('sat:' + mac(n) for n in (1, 2, 3))


def mv(*keys, near=()):
    return {k: dict(moving=k in keys, near_me=k in near) for k in (S1, S2, S3, 'hub')}


def main():
    only1 = clean_rule(dict(id='a', name='Board 1', boards=[S1], need='any', notify=True))
    one3 = clean_rule(dict(id='b', boards=[S1, S3], need='all', light=True))
    all3 = clean_rule(dict(id='c', boards=[S1, S2, S3], need='all'))
    two = clean_rule(dict(id='d', boards=[], need=2))
    over = clean_rule(dict(id='e', boards=[S2], where='over'))
    t = Triggers([only1, one3, all3, two, over])
    on = lambda res: sorted(r['id'] for r, _s in res)
    assert on(t.update(mv(), 0)) == []
    assert on(t.update(mv(S2), 1)) == [], "board 2 alone, away: its 'over' rule waits SETTLE_S first"
    res = t.update(mv(S1), 2)
    assert on(res) == ['a', 'd'] and dict((r['id'], s) for r, s in res)['a'], "board 1: its rule starts; 2 within 3 s: 'any two'"
    assert on(t.update(mv(S3), 3)) == ['a', 'b', 'c', 'd', 'e'], "1 and 3 a second apart: both; 2, 1, 3 within 3 s: all 3"
    t4 = Triggers([all3])
    t4.update(mv(S1), 0)
    t4.update(mv(S2), 1)
    assert t4.update(mv(S3), 1 + TOL_S + 0.5) == [], "board 1 too long ago: not all 3"
    assert not any(s for _r, s in t.update(mv(S1), 5)), "already on: no new start"
    later = 5 + TOL_S + HOLD_S + 1
    assert on(t.update(mv(), later)) == [], "all quiet after the hold"
    # where: near board 2 itself does not set off an 'over there' rule
    assert 'e' not in on(t.update(mv(S2, near=(S2,)), later + 1))
    # by your boards wins: a board near it within TOL_S keeps every 'over' rule quiet,
    # and a lone wire or a board's own verdict (where unclear) is never 'over'
    t5 = Triggers([clean_rule(dict(id='o', boards=[S1, S2], where='over')), clean_rule(dict(id='y', boards=[S1, S2], where='yours'))])
    on5 = lambda b, n: sorted(r['id'] for r, _s in t5.update(b, n))
    away = lambda k: dict(moving=True, where='over')
    assert on5({S1: away(S1)}, 0) == [] and on5({S1: away(S1), S2: dict(moving=True, where='yours')}, 1) == ['y']
    assert 'o' not in on5({S1: away(S1)}, 2.5), "S2 was by its board 1.5 s ago"
    assert on5({S1: away(S1)}, 4.5) == [] and on5({S1: away(S1)}, 6.6) == ['o'], "then held 2 s on its own: away"
    t6 = Triggers([clean_rule(dict(id='o', where='over'))])
    for n in range(6):
        assert t6.update({S1: dict(moving=True, where=None)}, n) == [], "unclear: never 'over'"
    # 'all' of a board not heard never fires
    t2 = Triggers([clean_rule(dict(id='x', boards=[S1, S2], need='all'))])
    b = mv(S1)
    del b[S2]
    assert t2.update(b, 0) == []
    # a rule switched off never fires
    t3 = Triggers([clean_rule(dict(id='y', boards=[S1], on=False))])
    assert t3.update(mv(S1), 0) == []
    # bad input
    for bad in (dict(boards='x'), dict(boards=['sat:zz']), dict(need=0), dict(need=True), dict(where='attic'), dict(id='A B')):
        try:
            clean_rule(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    # the old settings become the first rule
    r = migrate(dict(house_off=[mac(2)], paired=[mac(1), mac(2)], house_rule='two'),
                [dict(watch=True, notify=True)])[0]
    assert r['boards'] == ['hub', S1] and r['need'] == 2 and r['where'] == 'over' and r['notify'] and r['light'], r
    assert migrate({}, [])[0]['boards'] == [] and migrate({}, [])[0]['where'] == 'any'
    # how sure: a 'possible' movement (one link alone, a graze of the threshold) sets off only rules that ask for it
    t = Triggers([clean_rule(dict(id='a', name='A', notify=True)),                  # default: likely
                  clean_rule(dict(id='b', name='B', sure='possible', notify=True)),
                  clean_rule(dict(id='c', name='C', sure='sure', notify=True))])
    on = {r['id'] for r, _s in t.update({'hub': dict(moving=True, near_me=False, conf=0.4)}, 1000.0)}
    assert on == set(), 'a lone possible blip on one board (one device link at 4 AM) sets nothing off'
    SX = 'sat:' + mac(9)
    on = {r['id'] for r, _s in t.update({'hub': dict(moving=True, near_me=False, conf=0.4),
                                         SX: dict(moving=True, near_me=False, conf=0.35)}, 1000.5)}
    assert on == {'b'}, on                               # a second board moving too: 'possible' rules go off
    t = Triggers([clean_rule(dict(id='a', name='A', notify=True)),
                  clean_rule(dict(id='b', name='B', sure='possible', notify=True)),
                  clean_rule(dict(id='c', name='C', sure='sure', notify=True))])
    for k in range(30):                                  # one board blipping 'possible' over and over, nobody else
        on = {r['id'] for r, _s in t.update({'hub': dict(moving=k % 3 == 0, near_me=False, conf=0.35),
                                             SX: dict(moving=False, near_me=False)}, 900.0 + k)}
        assert not on, (k, on)
    on = {r['id'] for r, _s in t.update({'hub': dict(moving=True, near_me=False, conf=0.7)}, 1001.0)}
    assert on == {'a', 'b'}, on
    on = {r['id'] for r, _s in t.update({'hub': dict(moving=True, near_me=False, conf=0.9)}, 1002.0)}
    assert on == {'a', 'b', 'c'}, on
    # today's history (Home's places): times on, time on in all, last start / end; survives a restart
    import time as _t
    day = _t.mktime((2026, 11, 28, 12, 0, 0, 0, 0, -1))
    t = Triggers([clean_rule(dict(id='a', name='A'))])
    for k in range(5):                                   # on for 5 s (and HOLD_S after)
        t.update({'hub': dict(moving=True, near_me=False)}, day + k)
    v = t.view(day + 4)['a']
    assert v['on'] and v['n_today'] == 1 and abs(v['secs_today'] - 4) < 0.01 and v['last_start'] == day, v
    t.update({'hub': dict(moving=False, near_me=False)}, day + 20)
    v = t.view(day + 20)['a']
    assert not v['on'] and v['last_end'] == day + 20 and v['secs_today'] == 20 and t.changed, v
    t.update({'hub': dict(moving=True, near_me=False)}, day + 100)
    t2 = Triggers([clean_rule(dict(id='a', name='A'))])
    t2.load_history(t.history())
    v = t2.view(day + 101)['a']
    assert v['n_today'] == 2 and v['last_start'] == day + 100 and not v['on'], v
    assert t2.view(day + 86400)['a']['n_today'] == 0, 'a new day starts from 0'
    t2.load_history({'a': 'junk', 'b': dict(day=1)})      # a damaged file is skipped
    assert clean_rule(dict(name='x'))['sure'] == 'likely'
    try:
        clean_rule(dict(name='x', sure='maybe'))
        raise AssertionError('bad sure taken')
    except ValueError:
        pass
    tripwires()
    print('TRIGGERS TESTS PASSED')


def tripwires():
    """Several tripwires at once: each is one line, each start is one crossing, a
    line that isn't answering never fires, and a board's movement elsewhere doesn't count."""
    R = 'r:' + mac(9)
    hall = clean_rule(dict(id='h', name='Hallway', wire=[S2, S1], buzz=True))
    door = clean_rule(dict(id='g', name='Door', wire=[S3, R]))
    assert hall['wire'] == sorted([S1, S2]) and hall['boards'] == [] and hall['buzz'] and not hall['notify']
    for bad in ([S1], [S1, S1], [S1, 'nope'], 'x', [S1, 'sat:zz']):
        try:
            clean_rule(dict(name='x', wire=bad))
            raise AssertionError(f'bad line taken: {bad}')
        except ValueError:
            pass
    assert clean_rule(dict(name='', wire=[S1, mac(7)]))['name'] == 'Tripwire', 'a device end is fine'
    board = clean_rule(dict(id='b', boards=[S1]))
    t = Triggers([hall, door, board])
    on = lambda res: sorted(r['id'] for r, _s in res)
    HW, DW = wire_key(S1, S2), wire_key(S3, R)
    assert HW == wire_key(S2, S1)
    quiet = {HW: False, DW: False}
    assert on(t.update(mv(S1), 0, quiet)) == ['b'], "board 1 moving elsewhere: not a crossing"
    res = t.update(mv(), 10, dict(quiet, **{HW: True}))
    assert on(res) == ['h'] and res[0][1] and t.state['h']['boards'] == sorted([S1, S2]), res
    t.update(mv(), 10.5, dict(quiet, **{HW: True}))
    t.update(mv(), 11, quiet)
    assert on(t.update(mv(), 11 + HOLD_S - 0.5, dict(quiet, **{HW: True}))) == ['h'], 'back within HOLD_S: one crossing'
    t.update(mv(), 20, quiet)
    assert on(t.update(mv(), 30, {HW: True, DW: True})) == ['g', 'h'], 'two tripwires at once'
    t.update(mv(), 40, quiet)
    assert on(t.update(mv(), 50, {HW: None, DW: None})) == [], "a line that isn't answering never fires"
    assert on(t.update(mv(), 60, {})) == [], 'a line not reported at all: nothing'
    v = t.view(61)
    assert v['h']['n_today'] == 2 and v['h']['times'] == [10, 30] and v['g']['n_today'] == 1, v
    assert v['b']['times'] is None, 'boards alerts carry no crossing list'
    t2 = Triggers([hall])
    t2.load_history(t.history())
    assert t2.view(61)['h']['times'] == [10, 30], 'the crossings survive a restart'
    t3 = Triggers([hall])
    for i in range(MAX_TIMES + 20):
        t3.update(mv(), i * 10, {HW: True})
        t3.update(mv(), i * 10 + 5, {HW: False})
    assert t3.view(0)['h']['n_today'] == MAX_TIMES + 20 and len(t3.view(0)['h']['times']) == MAX_TIMES


if __name__ == '__main__':
    main()
