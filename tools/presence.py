"""Someone here, from every signal that has earned it, per board.

Movement starts it: the board's own verdict, or its lines to routers and
devices (that includes a device of yours being handled: its line moves). Once
someone is here, quieter signs keep them here:
  - small movements under the motion threshold (typing, fidgeting), held a few seconds;
  - breathing on the board's router line ('clear' only);
  - a device it links to in use (its link reacts while the board itself sees
    nothing: someone holding or typing on it, Polite WiFi's handled-device sign).
None of those starts presence on its own: an empty room once read breathing,
and a quiet room's long window sits close to its threshold. They keep it at
most KEEP_MAX_S after the last real movement, so a false breathing reading
can't hold it for ever. Without them it ends HOLD_S after the last movement
(people don't vanish: the old 'still' rule).

The learned model stays out: in the 12-08 test it said 75-90 % empty with
someone at the desk.
"""

import math

HOLD_S = 15 * 60        # after real movement: still here this long
SMALL_K = 0.85          # a small movement: the board's level at 85 % of its threshold or more
SMALL_RUN_S = 3.0       # ... for this long without a break (a blip is shorter)
SMALL_KEEP_S = 10 * 60  # a small movement keeps it this long
BREATH_KEEP_S = 5 * 60  # a breathing reading keeps it this long
KEEP_MAX_S = 60 * 60    # the quiet signs keep it at most this long after real movement


class Presence:
    """One per board. step() once a reading; returns the board's presence:
    dict(here, moving, why, since, until) with why naming what keeps it."""

    def __init__(self):
        self.last_move = None       # when it last moved for real
        self.until = 0.0            # here until then
        self.since = None           # here since (None: not here)
        self.run_at = None          # since when the level stays over SMALL_K
        self.kept = {}              # what kept it: 'small' / 'breathing' -> when last

    def step(self, now, moving, level=None, breathing=None, device=False):
        if moving:
            self.last_move = now
            self.until = max(self.until, now + HOLD_S)
            self.run_at = None
        here = now < self.until
        if not moving:
            if level is not None and level >= SMALL_K:
                self.run_at = now if self.run_at is None else self.run_at
            else:
                self.run_at = None
        cap = (self.last_move + KEEP_MAX_S) if self.last_move is not None else 0
        if here and not moving and now < cap:
            if self.run_at is not None and now - self.run_at >= SMALL_RUN_S:
                self.until = max(self.until, min(cap, now + SMALL_KEEP_S))
                self.kept['small'] = now
            if breathing == 'clear':
                self.until = max(self.until, min(cap, now + BREATH_KEEP_S))
                self.kept['breathing'] = now
            if device:
                self.until = max(self.until, min(cap, now + SMALL_KEEP_S))
                self.kept['device'] = now
        here = now < self.until
        if here and self.since is None:
            self.since = now
        elif not here:
            self.since = None
            self.kept.clear()
        why = []
        if moving:
            why.append('moving')
        elif here:
            if self.last_move is not None:
                why.append('moved')
            why += [k for k in ('small', 'breathing', 'device') if now - self.kept.get(k, -1e18) < 60]
        return dict(here=here, moving=bool(moving), why=why, since=self.since,
                    until=self.until if here else None,
                    moved_ago=None if self.last_move is None else now - self.last_move)


class StillSpots:
    """Where people stopped: each dot that ends, kept as long as the board nearest to it says someone
    is here. Nothing measures a still person's place, so it is where they were last placed, no more.
    Someone who starts to move again takes the nearest spot with them, so one person is never two dots."""

    GONE_S = 3.0                    # a dot not seen this long has stopped (a short gap isn't that)
    MAX = 4

    def __init__(self):
        self.live, self.spots = {}, []

    def step(self, now, people, boards):
        """people: [dict(id, x, y, r)] moving now; boards: {key: (x, y, here)}. The spots now."""
        for p in people:
            if p.get('line'):               # somewhere along a line: no spot to have stopped at
                if p['id'] in self.live:    # still the same person: a dot again later takes no one else's spot
                    self.live[p['id']] = dict(line=True, at=now)
                continue
            if p['id'] not in self.live and self.spots:
                self.spots.remove(min(self.spots, key=lambda s: math.hypot(s['x'] - p['x'], s['y'] - p['y'])))
            self.live[p['id']] = dict(x=p['x'], y=p['y'], r=p['r'], at=now)
        for i in [i for i, v in self.live.items() if now - v['at'] > self.GONE_S]:
            v = self.live.pop(i)
            if v.get('line'):
                continue
            near = [(math.hypot(b[0] - v['x'], b[1] - v['y']), k) for k, b in boards.items()]
            if near:
                self.spots = (self.spots + [dict(x=v['x'], y=v['y'], r=v['r'], since=v['at'], board=min(near)[1])])[-self.MAX:]
        self.spots = [s for s in self.spots if s['board'] in boards and boards[s['board']][2]]
        return self.spots


def describe(p, fmt_age=lambda s: f'{round(s / 60)} min'):
    """A short sentence for the page: why someone is here, or not."""
    if not p or not p['here']:
        return 'nobody here'
    if p['moving']:
        return 'moving now'
    parts = []
    if p.get('moved_ago') is not None:
        parts.append(f"moved {fmt_age(p['moved_ago'])} ago")
    if 'small' in p['why']:
        parts.append('small movements')
    if 'breathing' in p['why']:
        parts.append('breathing')
    if 'device' in p['why']:
        parts.append('a device in use')
    return 'someone still here' + (f" ({', '.join(parts)})" if parts else '')
