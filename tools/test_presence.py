"""presence.py: movement starts presence; small movements and breathing only keep it, never for ever."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from presence import (StillSpots, BREATH_KEEP_S, HOLD_S, KEEP_MAX_S, SMALL_KEEP_S, Presence,  # noqa: E402
                      describe)


def main():
    # nothing ever moved: breathing and a high level never start it (an empty room read breathing)
    p = Presence()
    for t in range(0, 600):
        r = p.step(t, False, level=0.95, breathing='clear')
    assert not r['here'] and r['why'] == [] and describe(r) == 'nobody here', r

    # movement, then quiet: here for HOLD_S, then gone
    p = Presence()
    r = p.step(0, True)
    assert r['here'] and r['moving'] and r['why'] == ['moving'] and describe(r) == 'moving now'
    r = p.step(HOLD_S - 1, False, level=0.1)
    assert r['here'] and r['why'] == ['moved'] and r['since'] == 0, r
    assert describe(r).startswith('someone still here (moved'), describe(r)
    r = p.step(HOLD_S + 1, False, level=0.1)
    assert not r['here'] and r['since'] is None, r

    # a blip over SMALL_K is not a small movement; one held SMALL_RUN_S is
    p = Presence()
    p.step(0, True)
    p.step(HOLD_S - 30, False, level=0.9)
    r = p.step(HOLD_S - 29, False, level=0.2)
    r = p.step(HOLD_S + 1, False, level=0.2)
    assert not r['here'], 'one blip kept it'
    p = Presence()
    p.step(0, True)
    for i in range(4):
        r = p.step(HOLD_S - 30 + i, False, level=0.9)
    assert r['here'] and 'small' in r['why'], r
    r = p.step(HOLD_S - 27 + SMALL_KEEP_S - 5, False, level=0.1)
    assert r['here'], 'small movements kept it'

    # breathing keeps it, in 5-minute steps, but never past KEEP_MAX_S after real movement
    p = Presence()
    p.step(0, True)
    t, last_here = 1, 0
    while t < KEEP_MAX_S + 2 * BREATH_KEEP_S:
        r = p.step(t, False, level=0.1, breathing='clear')
        if r['here']:
            last_here = t
            assert t < HOLD_S or 'breathing' in r['why'], (t, r)
        t += 10
    assert KEEP_MAX_S - 20 <= last_here < KEEP_MAX_S, last_here
    assert not p.step(KEEP_MAX_S + 1, False, breathing='clear')['here']
    # 'possible' breathing doesn't keep it
    p = Presence()
    p.step(0, True)
    for t in range(1, HOLD_S + 60, 10):
        r = p.step(t, False, breathing='possible')
    assert not r['here'], r

    # moving again starts a new KEEP_MAX_S
    p = Presence()
    p.step(0, True)
    p.step(KEEP_MAX_S - 100, True)
    r = p.step(KEEP_MAX_S + 100, False, breathing='clear')
    assert r['here'] and 'breathing' in r['why'], r
    # a device in use keeps it (never starts it)
    p = Presence()
    assert not p.step(0, False, device=True)['here']
    p.step(10, True)
    r = p.step(10 + HOLD_S - 5, False, device=True)
    assert r['here'] and 'device' in r['why'] and 'a device in use' in describe(r), r
    assert p.step(10 + HOLD_S + 60, False)['here'], 'kept past HOLD_S by the device'
    # where they stopped: kept while the nearest board says someone is here, handed on when they move
    s, b = StillSpots(), dict(a=(0, 0, True), b=(10, 0, True))
    at = lambda i, x, y=0.0: dict(id=i, x=x, y=y, r=1.0)
    assert s.step(0, [at(1, 1)], b) == [] and s.step(2, [], b) == [], 'moving, then a short gap: no still dot yet'
    got = s.step(4, [], b)
    assert [(q['x'], q['board'], q['since']) for q in got] == [(1, 'a', 0)], got
    assert len(s.step(600, [], b)) == 1
    assert s.step(601, [at(2, 1.5)], b) == [], 'up again: the same person, not a second one'
    s.step(602, [at(2, 9)], b)
    assert [q['x'] for q in s.step(606, [], b)] == [9]
    s.step(700, [at(3, 1)], b)
    assert s.step(704, [], b)[0]['x'] == 1 and len(s.spots) == 1, 'one mover, one dot: never two'
    s.step(710, [at(4, 1), at(5, 9)], b)
    assert sorted(q['x'] for q in s.step(714, [], b)) == [1, 9], 'two people, two dots'
    assert [q['x'] for q in s.step(715, [], dict(b, a=(0, 0, False)))] == [9], 'nobody near that board any more'
    assert s.step(716, [], {}) == []
    print('PRESENCE TESTS PASSED')


if __name__ == '__main__':
    main()
