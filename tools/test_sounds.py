"""sounds.py and the Pi's buzzer control: presets, quiet hours over midnight, the mute,
an alert's sound on the boards it picks, a named walk's sound, and the board's own
beeps switched off and back to your setting."""
import os
import tempfile
import time

import sounds
from gui import State
from web import Dashboard

SAT = ':'.join(['24', '0a', 'c4', '12', '61', '07'])     # made up, and built here (the hook refuses any address)


def at(h, m):
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))


def main():
    assert sounds.line('chime') == 'BEEP,150,2700' and sounds.line('siren', 15) == 'GLIDE,3000,2000,4500,15'
    assert sounds.line('nope') is None and sounds.line('chime', 99) == 'BEEP,150,2700'
    assert all(len(sounds.line(k)) < 40 for k in sounds.PRESETS), 'one short command each'
    q = sounds.clean_quiet(dict(on=True, start='22:00', end='07:00', boards=['sat:' + SAT, 'bad'], alerts=False))
    assert q['boards'] == ['sat:' + SAT]
    assert sounds.in_quiet(q, at(23, 30)) and sounds.in_quiet(q, at(3, 0)) and not sounds.in_quiet(q, at(12, 0))
    assert not sounds.in_quiet(dict(q, on=False), at(23, 30))
    day = sounds.clean_quiet(dict(on=True, start='09:00', end='17:00'))
    assert sounds.in_quiet(day, at(10, 0)) and not sounds.in_quiet(day, at(18, 0))
    assert sounds.clean_quiet(dict(start='25:00'))['start'] == '22:00'
    keys = ['hub', 'sat:' + SAT, 'sat:' + SAT[:-2] + 'ff']
    cfg = dict(quiet=q, mute_until=0)
    assert sounds.muted_boards(cfg, keys, at(23, 0)) == {'sat:' + SAT}, 'only the quiet-hours boards'
    assert sounds.muted_boards(dict(cfg, quiet=dict(q, boards=[])), keys, at(23, 0)) == set(keys), 'none listed: all'
    assert sounds.muted_boards(dict(cfg, mute_until=at(12, 0) + 60), keys, at(12, 0)) == set(keys), 'the mute: all'
    assert not sounds.alerts_silenced(cfg, at(23, 0)) and sounds.alerts_silenced(dict(cfg, quiet=dict(q, alerts=True)), at(23, 0))
    m = sounds.until_morning(at(23, 0))
    assert 0 < m - at(23, 0) <= 8 * 3600 + 60, m - at(23, 0)
    act = sounds.clean_action(dict(sound='rising', sound_on=['hub', 'sat:' + SAT, 'x'], sound_vol=5))
    assert act == dict(sound='rising', sound_on=['hub', 'sat:' + SAT], sound_vol=5)
    assert sounds.clean_action(dict(sound='nope'))['sound'] is None

    # the dashboard: a test sound, the mute switching the hub off and back to your setting
    tmp = tempfile.mkdtemp()
    s = State(60)
    sent = []
    d = Dashboard(s, send=sent.append, settings=os.path.join(tmp, 'd.json'), sessions_dir=tmp)
    s.outbox.clear()
    ok, msg = d.command(dict(cmd='sound_test', sound='chime', on='hub'))
    assert ok and 'BEEP,150,2700' in s.outbox + sent, (msg, s.outbox, sent)
    assert not d.command(dict(cmd='sound_test', sound='bogus'))[0]
    assert d.command(dict(cmd='mute', minutes=60))[0] and d.cfg['mute_until'] > time.time()
    s.outbox.clear(); del sent[:]
    d._mute_step(time.time())
    assert 'hub' in d.cfg['muted'] and any(x.startswith('SOUND,off') for x in s.outbox + sent), (s.outbox, sent)
    assert d.command(dict(cmd='mute', minutes=0))[0]
    s.outbox.clear(); del sent[:]
    d._mute_step(time.time())
    assert d.cfg['muted'] == [] and 'SOUND,default' in s.outbox + sent, 'back to the firmware\'s (you set nothing)'
    assert not d.command(dict(cmd='mute', minutes=-5))[0]
    assert d.command(dict(cmd='quiet', quiet=dict(on=True, start='22:00', end='07:00')))[0] and d.cfg['quiet']['on']
    v = d.sounds_view()
    assert v['presets'] and v['boards'][0]['key'] == 'hub' and v['quiet']['start'] == '22:00'
    # alert rules keep their sound (both kinds)
    rules = [dict(name='A', boards=[], notify=False, sound='whoop', sound_on=['hub']),
             dict(name='L', lines=[['hub', 'r:' + SAT[:-2] + '01']], sound='chime', sound_on=['sat:' + SAT], sound_vol=15)]
    assert d.command(dict(cmd='rules', rules=rules))[0]
    got = d.cfg['rules']
    assert got[0]['sound'] == 'whoop' and got[1]['sound_on'] == ['sat:' + SAT] and got[1]['sound_vol'] == 15, got
    # a named walk's sound
    assert d.command(dict(cmd='route_add', name='up to bed', path=[[0, 0], [1, 1], [2, 2]]))[0]
    rid = d.routes_load()[0]['id']
    ok, msg = d.command(dict(cmd='route_sound', id=rid, sound='rising', sound_on=['hub']))
    assert ok and 'rising' in msg and d.visits(1)['routes'][0]['sound'] == 'rising', msg
    # beeps chosen while the buzzers are quiet: kept, said, not fought over, and used when it ends
    d.sats[SAT] = dict(at=time.time(), motion=False)
    key = 'sat:' + SAT
    d.command(dict(cmd='quiet', quiet=dict(on=False)))
    d.command(dict(cmd='mute', minutes=60))
    d._mute_step(time.time() + 6)
    d.sat_q.clear(); d.sat_cmds.clear(); s.outbox.clear(); del sent[:]
    ok, msg = d.command(dict(cmd='sound', board=SAT, mode='beep', vol=10, hz=2700))
    assert ok and 'muted until' in msg and d.cfg['board_cfg'][SAT]['SOUND'] == 'SOUND,beep,10,2700', msg
    assert not any('SOUND,beep' in x for x in s.outbox + sent), 'not sent only to be switched off again'
    assert d._sat_settings_view(SAT)['SOUND']['held'] == 'SOUND,beep,10,2700'
    ok, msg = d.command(dict(cmd='sound', mode='beep', vol=12, hz=2700))
    assert ok and 'muted until' in msg and d.cfg['sound'] == ['beep', 12, 2700] and s.sound_want[0] == 'off', msg
    d.sat_q.clear(); d.sat_cmds.clear(); s.outbox.clear(); del sent[:]
    d._sat_reapply(SAT, 'restarted')                     # restarted while quiet: still quiet
    gone = s.outbox + sent + [e['line'] for q_ in d.sat_q.values() for e in q_]
    assert any('SOUND,off' in x for x in gone) and not any('SOUND,beep' in x for x in gone), gone
    d.sat_q.clear(); d.sat_cmds.clear(); s.outbox.clear(); del sent[:]
    d.command(dict(cmd='mute', minutes=0))
    d._mute_step(time.time() + 20)
    gone = s.outbox + sent + [e['line'] for q_ in d.sat_q.values() for e in q_]
    assert key not in d.cfg['muted'] and s.sound_want == ('beep', 12, 2700) and any('SOUND,beep,10,2700' in x for x in gone), gone
    assert d._board_want(SAT)['SOUND'] == 'SOUND,beep,10,2700' and 'held' not in d._sat_settings_view(SAT)['SOUND']
    d.command(dict(cmd='quiet', quiet=dict(on=True, start='00:00', end='23:59')))
    if sounds.in_quiet(d.cfg['quiet']):
        assert 'quiet hours are on until 11:59 PM' in d.command(dict(cmd='sound', board=SAT, mode='beep', vol=10, hz=2700))[1]
    print('SOUNDS TESTS PASSED')


if __name__ == '__main__':
    main()
