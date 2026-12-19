"""Examples the house labels by itself, so teaching the boards starts with more than a few clips.

Nobody presses record: a second of a board's features is kept only when what happened
around it says what it was.

  moving   the board's own verdict (what its buzzer follows) has said movement for
           MOVE_S without a break
  still    movement at a board, then MIN_GAP..MAX_GAP of quiet, then movement at that
           same board again, and no other board saw anything in between: whoever it was
           most likely stayed. The edges of the gap are left out.
  empty    every alert with "away" in its name is on, and nothing has moved anywhere for
           AWAY_S. The last BACK_S before the next movement are dropped (someone at the door).
           Quiet alone is never 'empty': a sleeper is quiet too.

These are likely, not certain. They are never scored on, and mltrain.py uses them only
when they make the model better on the recordings you made yourself.
"""
import json
import math
import os
import random

LABELS = ('empty', 'still', 'moving')
MOVE_S = 5.0
MIN_GAP, MAX_GAP = 60.0, 600.0
EDGE_S = 15.0
OTHER_S = 5.0                # another board's movement this close to the gap's edge is the same walk
AWAY_S, BACK_S = 20 * 60.0, 5 * 60.0
EVERY_S = {'moving': 3.0, 'still': 5.0, 'empty': 30.0}
CAP = 600                    # rows kept per board and label; past that a random one makes room
SAVE_S = 600.0


class SelfLearn:
    def __init__(self, path=None, seed=None):
        self.path = path
        self.rows = {}               # (board, label) -> rows
        self.st = {}                 # board -> dict(on, off, last, buf, seen)
        self.away_at = None          # since when: away, and nothing moving anywhere
        self.away_buf = []
        self.rng = random.Random(seed)
        self.dirty, self.saved_at = False, 0.0
        self._load()

    def _load(self):
        try:
            with open(self.path or '') as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        if r['label'] in LABELS and isinstance(r['board'], str) and all(math.isfinite(x) for x in r['f']):
                            self.rows.setdefault((r['board'], r['label']), []).append(r)
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            pass

    def save(self, now):
        if not self.path or not self.dirty:
            return
        self.saved_at = now
        try:
            with open(self.path + '.tmp', 'w') as f:
                for rs in self.rows.values():
                    f.writelines(json.dumps(r) + '\n' for r in rs)
            os.replace(self.path + '.tmp', self.path)
            self.dirty = False
        except OSError:
            pass

    def _keep(self, board, label, got):
        rs = self.rows.setdefault((board, label), [])
        last = -1e18
        for t, f in got:
            if t - last < EVERY_S[label]:
                continue
            last = t
            row = dict(t=round(t, 1), board=board, label=label, f=[round(x, 4) for x in f], auto=True)
            if len(rs) < CAP:
                rs.append(row)
            else:
                rs[self.rng.randrange(CAP)] = row
            self.dirty = True

    def step(self, now, boards, away):
        """Once or twice a second. boards: key -> dict(ok, moving, f=(t, features) or None);
        ok: heard and calibrated. away: the house is in away mode."""
        moving = {k for k, b in boards.items() if b['ok'] and b['moving']}
        for k, b in boards.items():
            s = self.st.setdefault(k, dict(on=None, off=None, buf=[], seen=0.0, kept=0.0))
            if not b['ok']:
                s.update(on=None, off=None, buf=[])          # a hole: what went on is not known
                continue
            f = b.get('f')
            fresh = f is not None and f[0] > s['seen'] and now - f[0] <= 3
            if fresh:
                s['seen'] = f[0]
            if k in moving:
                if s['on'] is None:
                    s['on'] = now
                    if s['off'] is not None:
                        self._gap(k, s['off'], now, s['buf'])
                    s['off'], s['buf'] = None, []
                if fresh and now - s['on'] >= MOVE_S and now - s['kept'] >= EVERY_S['moving']:
                    self._keep(k, 'moving', [f])
                    s['kept'] = now
            else:
                if s['on'] is not None:
                    s.update(on=None, off=now, buf=[], others=[])
                if s['off'] is not None:
                    if now - s['off'] > MAX_GAP:
                        s.update(off=None, buf=[])           # too long to say they stayed
                    elif fresh:
                        s['buf'].append(f)
        for k in moving:                                     # someone about elsewhere: that gap says nothing
            for o, s in self.st.items():
                if o != k and s['off'] is not None and now - s['off'] > OTHER_S:
                    s.setdefault('others', []).append(now)
        # away, and nothing moving anywhere (every board heard)
        if away and boards and not moving and all(b['ok'] for b in boards.values()):
            if self.away_at is None:
                self.away_at = now
            elif now - self.away_at >= AWAY_S:
                for k, b in boards.items():
                    if b.get('f') is not None and now - b['f'][0] <= 3:
                        self.away_buf.append((k, b['f']))
                old = [(k, f) for k, f in self.away_buf if now - f[0] > BACK_S]
                if len(old) >= 60:
                    self._empty(old)
                    self.away_buf = [(k, f) for k, f in self.away_buf if now - f[0] <= BACK_S]
        else:
            self.away_at, self.away_buf = None, []           # the last minutes go: someone may have been coming in
        if now - self.saved_at >= SAVE_S:
            self.save(now)

    def _empty(self, got):
        for k in {k for k, _f in got}:
            self._keep(k, 'empty', [f for q, f in got if q == k])

    def _gap(self, k, t0, t1, buf):
        s = self.st[k]
        others = [t for t in s.pop('others', []) if t0 + OTHER_S < t < t1 - OTHER_S]
        if MIN_GAP <= t1 - t0 <= MAX_GAP and not others:
            self._keep(k, 'still', [f for f in buf if t0 + EDGE_S <= f[0] <= t1 - EDGE_S])

    def all(self):
        return [r for rs in self.rows.values() for r in rs]

    def counts(self):
        out = {}
        for (b, lab), rs in self.rows.items():
            out.setdefault(b, {k: 0 for k in LABELS})[lab] = len(rs)
        return out

    def clear(self):
        self.rows, self.dirty = {}, True
        self.save(self.saved_at)
