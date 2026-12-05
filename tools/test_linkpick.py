"""linkpick.py: every slot used; links that see 'over there' kept, your-side and
noisy ones swapped out; your picks pinned on every board."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import linkpick as L  # noqa: E402


def lone_blips():
    """A link that reacts in short lone blips (no other board ever confirms them)
    is noise and gets swapped out, even when its blips put a dot 'over there'
    (seen 2026-12-05: Stairs' two device links, 4-7 AM, nothing else moving);
    one whose reactions other boards confirm is kept."""
    t = [0.0]
    pk = L.LinkPicker(clock=lambda: t[0])
    heard = {f'k{i}': -60 - i for i in range(6)}
    linked = set()

    def run():
        a = pk.choose('st', heard, linked)
        if a:
            (linked.add if a[0] == 'poke' else linked.discard)(a[1])
        t[0] += 5
    for _ in range(10):
        run()
    assert len(linked) == L.SLOTS
    noisy, good = sorted(linked)[0], sorted(linked)[1]
    for s in range(3 * 3600):                            # 3 hours
        blip = s % 180 < 8                               # an 8 s blip every 3 minutes on the noisy one, alone
        walk = 60 <= s % 600 < 90                        # someone walks now and then: seen by good and another board
        links = {('st', d): (blip if d == noisy else walk if d == good else False) for d in linked}
        # the noisy link's own blip puts a dot over there: it used to count as seeing over there
        pk.observe(links, over=blip or walk, mine=False, others={'st': walk})
        if s % 5 == 0:
            run()
    st = pk.stats[('st', noisy)]
    assert st.lone >= L.LONE_SURE and st.lone > 5 * st.confirmed and st.hit_over <= 8 * st.confirmed, L.Stat.view(st)
    assert pk.stats[('st', good)].confirmed >= 10 and pk.stats[('st', good)].lone == 0
    assert noisy not in linked, (noisy, linked, [(d, round(sc, 2)) for _, d, sc, _ in pk.ranking('st')])
    assert pk.stats[('st', good)].score() > st.score()
    # with nothing saying what other boards do, no reaction is judged lone (as before)
    pk2 = L.LinkPicker(clock=lambda: t[0])
    for s in range(100):
        pk2.observe({('x', 'd'): s % 20 < 5}, over=False, mine=False)
    assert pk2.stats[('x', 'd')].lone == 0
    # an old file without the new fields still loads
    pk2.from_json({'stats': [['x', 'e', {'n_over': 3}]]})
    assert pk2.stats[('x', 'e')].lone == 0


def main():
    t = [0.0]
    pk = L.LinkPicker(clock=lambda: t[0])
    heard = {f'd{i}': -60 - i for i in range(7)}
    linked = set()

    def run(n=1):
        for _ in range(n):
            a = pk.choose('b', heard, linked)
            if a:
                (linked.add if a[0] == 'poke' else linked.discard)(a[1])
            t[0] += 5
    run(10)
    assert len(linked) == L.SLOTS, linked                     # every slot used
    good = {'d5', 'd6'}
    # an hour: movement over there seen by d5/d6 only; your side seen by everything else
    for s in range(3600):
        over, mine = s % 10 < 3, 3 <= s % 10 < 5
        pk.observe({('b', d): (d in good if over else mine) for d in heard}, over, mine)
        if s % 5 == 0:
            run()
    assert good <= linked, (linked, [(d, round(sc, 2)) for _, d, sc, _ in pk.ranking('b')])
    print('kept:', sorted(linked))
    # your pick: always on
    pin = next(d for d in sorted(heard) if d not in linked)
    pk.trial.clear()
    a = pk.choose('b', heard, linked, pinned={pin})
    assert a and a[0] == 'unpoke' and a[1] not in good, a      # room made for it, never a good one
    linked.discard(a[1])
    assert pk.choose('b', heard, linked, pinned={pin}) == ('poke', pin)
    lone_blips()
    j = pk.to_json()
    pk2 = L.LinkPicker()
    pk2.from_json(j)
    assert abs(pk2.stats[('b', 'd5')].score() - pk.stats[('b', 'd5')].score()) < 1e-6
    # asked once, not again while it comes up; never came: rested
    pk3 = L.LinkPicker(clock=lambda: t[0])
    a1 = pk3.choose('x', {'z': -60}, set())
    assert a1 == ('poke', 'z') and pk3.choose('x', {'z': -60}, set()) is None
    t[0] += L.PENDING_S + 1
    assert pk3.choose('x', {'z': -60}, set()) is None and pk3.rest[('x', 'z')] > t[0]
    # no churn (2026-11-25 on the Pi): a link with old silence on its record, missing from one
    # survey, was dropped, then asked for again at the next survey, every few seconds
    t[0] = 10_000.0
    pk4 = L.LinkPicker(clock=lambda: t[0])
    lk = {'e0', 'e1', 'e2'}
    for d in lk:
        pk4._st('y', d).dead = 1000                           # silent for a while some time ago
    acts = []
    for i in range(60):                                       # e0 drops out of every other survey
        hd = {f'e{k}': -60 for k in range(3) if not (k == 0 and i % 2)}
        a = pk4.choose('y', hd, lk)
        if a and a[0] == 'unpoke':
            acts.append(a)
            lk.discard(a[1])
        t[0] += 10
    assert not acts, ("a link missing now and then is kept", acts)
    for _ in range(70):                                       # gone for good: dropped after UNHEARD_S
        a = pk4.choose('y', {'e1': -60, 'e2': -60}, lk)
        if a and a[0] == 'unpoke':
            acts.append(a)
            lk.discard(a[1])
        t[0] += 10
    assert acts == [('unpoke', 'e0')], acts
    print('LINKPICK TESTS PASSED')


if __name__ == '__main__':
    main()
