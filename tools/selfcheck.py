"""How good the Map's dot is, measured by the house itself: no walking, no taps.

There is no camera to say where someone really is, but some moments say it
anyway: when (nearly) every line that starts at one board reacts at once and
the rest of the house is quiet, someone is right by that board, whose spot you
placed on the Map. At those moments the dot should be there too. The check
keeps, over the last day:

  moments    how many such seconds there were, by board
  err        how far the dot was from that board (median, 80 %), in metres
  shown      of the seconds something moved, the share with a dot at all

It is a self-check, not ground truth: the anchor comes from the same lines the
dot does (a dot pulled somewhere else by a wrong placement or a missing line
shows up; a dot that is wrong the same way the anchor is does not).
"""
import math
import time
from collections import deque

REACT = 0.5          # a line's level (1 = its threshold) that counts as reacting
SHARE = 0.75         # this share of a board's lines reacting: someone right by it
MIN_LINES = 3        # a board needs lines to this many different far ends to say so
OTHERS_MAX = 1       # at most this many other lines reacting (else: several places at once)
KEEP_S = 24 * 3600


def _pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(q * len(v)))] if v else None


class SelfCheck:
    def __init__(self):
        self.anchors = deque()        # (t, board key, distance m or None when no dot)
        self.moving = deque()         # (t, had a dot) for every second something reacted
        self.since = time.time()
        self._last = 0.0

    def step(self, links, people, pos, now):
        """links: [dict(end_keys, level)] as the tracker got them; people: [(x, y)]
        dots; pos: board key -> (x, y) of the boards you placed (the hub at 0, 0)."""
        if now - self._last < 0.9:                  # once a second
            return
        self._last = now
        react = [l for l in links if l.get('level') is not None and l['level'] >= REACT]
        if react:
            self.moving.append((now, bool(people)))
        for b, (bx, by) in pos.items():
            # its lines by far end: a board's link both ways to the same board is one line
            # (someone between the two boards makes both react: that is not 'right by' either)
            far = {}
            for l in links:
                if b in l['end_keys'] and l.get('level') is not None:
                    o = l['end_keys'][1] if l['end_keys'][0] == b else l['end_keys'][0]
                    far[o] = max(far.get(o, 0.0), l['level'])
            if len(far) < MIN_LINES:
                continue
            hot = sum(1 for v in far.values() if v >= REACT)
            others = len({tuple(sorted(l['end_keys'])) for l in react if b not in l['end_keys']})
            if hot >= SHARE * len(far) and others <= OTHERS_MAX:
                d = min((math.hypot(x - bx, y - by) for x, y in people), default=None)
                self.anchors.append((now, b, d))
        for q in (self.anchors, self.moving):
            while q and q[0][0] < now - KEEP_S:
                q.popleft()

    def view(self, names=None):
        names = names or {}
        d = [a[2] for a in self.anchors if a[2] is not None]
        by = {}
        for _t, b, dist in self.anchors:
            e = by.setdefault(b, dict(name=names.get(b, b), moments=0, dists=[]))
            e['moments'] += 1
            if dist is not None:
                e['dists'].append(dist)
        boards = [dict(key=b, name=e['name'], moments=e['moments'], with_dot=len(e['dists']),
                       err=round(_pct(e['dists'], 0.5), 2) if e['dists'] else None) for b, e in sorted(by.items())]
        mv = len(self.moving)
        return dict(since=round(self.since, 1), moments=len(self.anchors), with_dot=len(d),
                    err=round(_pct(d, 0.5), 2) if d else None, err80=round(_pct(d, 0.8), 2) if d else None,
                    moving_s=mv, shown=round(sum(1 for _t, s in self.moving if s) / mv, 2) if mv else None,
                    boards=boards)
