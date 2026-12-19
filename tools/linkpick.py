"""Which devices each board pings, learned over time.

A board has MAX_DEVS device slots. Every board -> device link is scored by how
it behaves:
  - over there: the watched house has movement and it isn't on your side.
    A link that reacts then is useful.
  - your side: movement near the boards. A link that reacts then mostly sees
    your own house: worth less.
  - quiet: nothing anywhere. A link that reacts then is noise.
  - dead: no replies (the device went to sleep or left).
  - lone: a short reaction (LONE_MAX_S or less) while no other board saw
    anything: noise, whatever the verdicts said meanwhile (the link's own
    blip can put a dot 'over there', which used to count in its favour).
    Seen 2026-12-05: a device link blipping 'possible' ~20 times an hour
    from 4 to 7 AM with nothing else moving, kept as a good link.
Each board keeps its best links and tries a new candidate in one slot at a
time (EXPLORE_S each), so it keeps finding new paths over there. Scores are
kept on the Pi across restarts (to_json / from_json).
"""
import time

SLOTS = 4                        # device slots of a board that doesn't say (older firmware); choose(slots=) otherwise
EXPLORE_S = 600                  # a trial link: 10 min, then kept or swapped
MIN_RSSI = -82                   # too faint to give a steady link
MIN_EVIDENCE_S = 20              # seconds of 'over there' before a score means much
PRIOR = 0.25                     # an untried link: worth a try
PENDING_S = 120                  # a link asked for: counted as there while it comes up
REST_S = 1800                    # one that never came: left alone 30 min
UNHEARD_S = 600                  # a link missing from the board's survey this long in a row: gone
DROP_REST_S = 1800               # one this learner dropped: not picked straight back (it churned: drop, re-poke, drop)
LONE_MAX_S = 15.0                # a reaction this short that no other board confirmed: a lone blip
LONE_SURE = 6                    # lone blips before the link's record says enough to swap it
LONE_W = 0.6                     # how much a record of lone blips costs (its share of the link's reactions)


class Stat:
    __slots__ = ('n_over', 'hit_over', 'n_mine', 'hit_mine', 'n_quiet', 'hit_quiet', 'alive', 'dead', 'tried',
                 'lone', 'confirmed')

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, float(kw.get(k, 0.0)))

    def score(self):
        over = (self.hit_over + PRIOR * 4) / (self.n_over + 4)
        mine = (self.hit_mine + 0.5) / (self.n_mine + 4)
        noise = (self.hit_quiet + 0.2) / (self.n_quiet + 20)
        alive = (self.alive + 5) / (self.alive + self.dead + 10)
        return alive * max(0.0, over - 0.6 * mine - 1.5 * noise - LONE_W * self.lone_share())

    def lone_share(self):
        """Of its reactions, how many were lone blips (never confirmed by another board)."""
        return self.lone / (self.lone + self.confirmed + 4)

    def sure(self):
        return self.n_over >= MIN_EVIDENCE_S or self.lone >= LONE_SURE

    def view(self):
        return {k: round(getattr(self, k), 1) for k in self.__slots__}


class LinkPicker:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.stats = {}               # (board, device) -> Stat
        self.trial = {}               # board -> (device, since)
        self.asked = {}               # (board, device) -> when we asked for it (pending until it shows up)
        self.rest = {}                # (board, device) -> until when it is left alone (never answered)
        self.unheard = {}             # (board, linked device) -> since when it is missing from what the board hears
        self.ep = {}                  # (board, device) -> the reaction going on now: secs, over, mine, confirmed

    def _st(self, board, dev):
        st = self.stats.get((board, dev))
        if st is None:
            st = self.stats[(board, dev)] = Stat()
        return st

    def observe(self, links, over, mine, dt=1.0, others=None):
        """links: {(board, device): moving (bool) or None when not heard};
        over/mine: the verdicts right now (movement over there / on your side);
        others: {board: True when another board sees movement now} (None: not known,
        no reaction is judged lone)."""
        for (b, d), moving in links.items():
            st = self._st(b, d)
            ep = self.ep.get((b, d))
            if moving:
                if ep is None:
                    ep = self.ep[(b, d)] = dict(secs=0.0, over=0.0, mine=0.0, conf=others is None)
                ep['secs'] += dt
                ep['over'] += dt if over else 0.0
                ep['mine'] += dt if mine and not over else 0.0
                ep['conf'] = ep['conf'] or others is None or bool(others.get(b))
            elif ep is not None:
                self._ep_end(st, self.ep.pop((b, d)))
            if moving is None:
                st.dead += dt
                continue
            st.alive += dt
            if over:
                st.n_over += dt
                st.hit_over += dt * moving
            elif mine:
                st.n_mine += dt
                st.hit_mine += dt * moving
            else:
                st.n_quiet += dt
                st.hit_quiet += dt * moving

    @staticmethod
    def _ep_end(st, ep):
        """A reaction ended: a short one no other board confirmed is a lone blip, and
        its seconds count as noise, not as seeing over there or your side."""
        if ep['conf']:
            st.confirmed += 1
        elif ep['secs'] <= LONE_MAX_S:
            st.lone += 1
            moved = ep['over'] + ep['mine']
            st.n_over -= ep['over']; st.hit_over -= ep['over']
            st.n_mine -= ep['mine']; st.hit_mine -= ep['mine']
            st.n_quiet += moved; st.hit_quiet += moved

    def choose(self, board, heard, linked, pinned=(), slots=SLOTS):
        """What this board should do now: ('poke', dev), ('unpoke', dev) or None.
        heard: {device: rssi} it hears; linked: the devices it pings now."""
        now = self.clock()
        pinned = set(pinned)
        linked = set(linked)
        for (b, d), at in list(self.asked.items()):
            if b != board:
                continue
            if d in linked:
                self.asked.pop((b, d))               # it took
            elif now - at < PENDING_S:
                linked.add(d)                        # on its way: counts as linked
            else:
                self.asked.pop((b, d))               # never answered: rest it
                self.rest[(b, d)] = now + REST_S
        raw, raw_rssi = set(heard), dict(heard)
        for d in linked:                             # how long each link has been missing from what it hears
            if d in raw:
                self.unheard.pop((board, d), None)
            else:
                self.unheard.setdefault((board, d), now)
        heard = {d: r for d, r in heard.items() if self.rest.get((board, d), 0) <= now}
        def worth(d):
            """To rank by. Many poor links score 0 alike: then the one with the most lone blips is worst, then the faintest."""
            return self._st(board, d).score(), -self._st(board, d).lone_share(), raw_rssi.get(d) or -100, d
        for d in sorted(pinned - set(linked)):   # your picks first: on every board that hears them
            if len(linked) < slots:
                self.asked[(board, d)] = now
                return ('poke', d)
            free = [x for x in linked if x not in pinned]
            if free:
                return ('unpoke', min(free, key=worth))
        cands = {d for d, r in heard.items() if r is not None and r > MIN_RSSI}
        score = lambda d: self._st(board, d).score()
        tr = self.trial.get(board)
        if tr and tr[0] not in linked and now - tr[1] > 120:
            self.trial.pop(board, None)          # never took (older firmware, gone): free the slot
            tr = None
        if len(linked) > slots:                  # a slot is wanted back (a board to link to): the worst device goes
            over = [d for d in linked if d not in pinned]
            if over:
                return self._drop(board, min(over, key=worth), now)
        if len(linked) < slots:                  # a free slot: filled now, the best candidate
            fresh = sorted(cands - set(linked), key=worth, reverse=True)
            if fresh:
                if not tr:
                    self.trial[board] = (fresh[0], now)
                self._st(board, fresh[0]).tried += 1
                self.asked[(board, fresh[0])] = now
                return ('poke', fresh[0])
        if tr and tr[0] not in linked:           # the trial isn't a link (yet): nothing to compare, nobody dropped for it
            if now - tr[1] >= EXPLORE_S:
                self.trial.pop(board, None)
            return None
        if tr and now - tr[1] >= EXPLORE_S:      # the trial is over: kept if it beats the worst keeper
            self.trial.pop(board, None)
            keepers = [d for d in linked if d != tr[0] and d not in pinned]
            if len(keepers) >= slots - 1 and cands - set(linked):   # someone else is waiting for the slot
                worst = min(keepers, key=worth)
                if worth(tr[0]) > worth(worst):
                    return self._drop(board, worst, now)   # the new one stays, the worst goes
                return self._drop(board, tr[0], now)
            return None                          # room enough: it simply stays
        if tr:
            return None
        # gone: missing from what the board hears for UNHEARD_S in a row (a quiet device drops out of
        # one 2-minute survey now and then: that alone dropped and re-poked it every few seconds)
        dead = [d for d in linked if d not in pinned and now - self.unheard.get((board, d), now) >= UNHEARD_S
                and self._st(board, d).dead > 300]
        if dead:
            return ('unpoke', min(dead))
        # full: free the worst sure keeper for a trial now and then (one slot explores)
        untried = [d for d in cands - set(linked) if self._st(board, d).tried < 3]
        sure = [d for d in linked if self._st(board, d).sure() and d not in pinned]
        if untried and sure:
            worst = min(sure, key=worth)
            best_new = max(score(d) for d in untried)
            if score(worst) < max(best_new, 0.2):
                return self._drop(board, worst, now)
        return None

    def silent(self, board, d):
        """Poked but never answered: its slot goes to another device, this one rests."""
        self.rest[(board, d)] = self.clock() + REST_S
        self.asked.pop((board, d), None)
        if self.trial.get(board, (None,))[0] == d:
            self.trial.pop(board)

    def _drop(self, board, d, now):
        """Unpoke d, and leave it alone a while: the free slot goes to someone else."""
        self.rest[(board, d)] = now + DROP_REST_S
        return ('unpoke', d)

    def ranking(self, board=None):
        rows = [(b, d, st.score(), st.sure()) for (b, d), st in self.stats.items() if board in (None, b)]
        return sorted(rows, key=lambda r: -r[2])

    def to_json(self):
        return dict(stats=[[b, d, st.view()] for (b, d), st in self.stats.items()])

    def from_json(self, j):
        for row in (j or {}).get('stats', [])[:2000]:
            try:
                b, d, v = row
                self.stats[(str(b), str(d))] = Stat(**{k: v.get(k, 0.0) for k in Stat.__slots__})
            except (TypeError, ValueError, AttributeError):
                continue
