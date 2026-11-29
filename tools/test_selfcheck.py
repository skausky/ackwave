"""selfcheck.py: the Map's dot measured at the moments the house itself says where someone is."""
from selfcheck import SelfCheck


def main():
    pos = {'hub': (0.0, 0.0), 'sat:a': (5.0, 0.0), 'sat:b': (0.0, 5.0)}
    L = lambda a, b, lv: dict(end_keys=(a, b), level=lv)
    quiet = [L('hub', 'sat:a', 0.1), L('hub', 'sat:b', 0.1), L('sat:a', 'sat:b', 0.1), L('sat:a', 'r', 0.1), L('sat:b', 'r', 0.1), L('hub', 'r', 0.1)]
    by_a = [L('hub', 'sat:a', 0.9), L('hub', 'sat:b', 0.1), L('sat:a', 'sat:b', 0.8), L('sat:a', 'r', 1.2), L('sat:b', 'r', 0.1), L('hub', 'r', 0.1)]
    c = SelfCheck()
    t = 1000.0
    c.step(quiet, [], pos, t)
    assert c.view()['moving_s'] == 0, "nothing reacting: not a moving second"
    for i in range(10):                                       # someone right by board a; the dot 1 m off
        t += 1
        c.step(by_a, [(4.0, 0.0)], pos, t)
    c.step(by_a, [], pos, t + 1)                              # a second with no dot at all
    v = c.view({'sat:a': 'Stairs'})
    assert v['moments'] == 11 and v['with_dot'] == 10 and abs(v['err'] - 1.0) < 1e-6, v
    assert v['shown'] == round(10 / 11, 2) and v['boards'][0]['name'] == 'Stairs', v
    # two places at once (a's lines and b's): no anchor
    both = [dict(x, level=0.9) for x in by_a]
    n = c.view()['moments']
    c.step(both, [(1, 1)], pos, t + 3)
    assert c.view()['moments'] == n, "every line reacting is not 'right by a board'"
    c.step(by_a, [(4.0, 0.0)], pos, t + 3.5)
    assert c.view()['moments'] == n, "once a second"
    # between two boards: their link both ways reacts, plus one router line: not 'right by' either
    pair = [L('sat:a', 'sat:b', 1.2), L('sat:b', 'sat:a', 1.2), L('sat:a', 'r', 0.9), L('hub', 'sat:a', 0.1), L('hub', 'sat:b', 0.1), L('sat:b', 'r', 0.1)]
    c.step(pair, [(2.5, 2.5)], pos, t + 10)
    assert c.view()['moments'] == n, "both ways of one line count once"
    print('SELFCHECK TESTS PASSED')


if __name__ == '__main__':
    main()
