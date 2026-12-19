"""Guided teaching: the Pi says what to do, step by step, and every board learns at once.

No camera and no second person. Short steps ("Sit", "Walk about", "Leave the room"), each
with time to get ready, in two or three rounds; the boards can beep at the start and the end of
each step, so nobody has to look at a screen. A step whose signal contradicts it (movement
while "sitting still", nothing at all while "walking") is done once more instead of being
learned: one wrong clip does more harm to a small model than ten good ones repair.

The room model on top: one look at all the boards and their lines together, once a second
(the per-board models see one board each). The nearest examples vote. It is scored by leaving
out a whole round at a time, and stays silent until that says it can be trusted. It belongs to
this room as it is: after a board moves, earlier examples no longer count.

Guided rounds, all links in one picture and the whole-round score are ideas we met in
wifi-sensing-kit (there with a webcam as the teacher) and RuView; the code is our own.
"""
import json
import math
import os

import numpy as np

from activity import AXES_MOVE, label_info

LEAD_S = {'empty': 20.0}            # time to get out of the room
BACK_S = 15.0                       # ... and back in, whatever comes next
READY_S, REC_S = 7.0, 25.0
MAX_STEPS, MAX_ROUNDS = 10, 3
K = 7
SETTLE_S = 3.0                      # a step's first seconds are still the step before


def expected(label):
    """'empty', 'still', 'moving' or None (one of your own: it can be either)."""
    if label == 'empty':
        return 'empty'
    m = AXES_MOVE(label)
    return 'moving' if m in ('moving', 'walking') else m


def contradicts(label, frac):
    """Why a recording can't be what it says, or ''. frac: the share of it in which
    the board's own verdict said movement."""
    want, p = expected(label), f'{round(100 * frac)} %'
    if want == 'empty' and frac > 0.1:
        return f'something moved {p} of the time, so it was not empty'
    if want == 'still' and frac > 0.4:
        return f'it moved {p} of the time, so it was not still'
    if want == 'moving' and frac < 0.3:
        return f'it saw movement only {p} of the time'
    return ''


class Guide:
    """One guided run. step() once or twice a second."""

    def __init__(self, labels, boards, rounds, beep, now):
        self.boards, self.beep, self.rounds, self.id = list(boards), bool(beep), rounds, int(now)
        self.todo = []
        rest = [l for l in labels if l != 'empty']
        for r in range(rounds):                          # another order each round: nothing is learned from what came before it
            order = rest[r % max(1, len(rest)):] + rest[:r % max(1, len(rest))]
            self.todo += [dict(label=l, round=r) for l in (['empty'] if 'empty' in labels else []) + order]
        self.total, self.n = len(self.todo), 0
        self.cur, self.last, self.out = None, None, False
        self.redone = set()
        self.done = False
        self.results = []

    def _next(self, now):
        if not self.todo:
            self.cur, self.done = None, True
            return
        s = self.todo.pop(0)
        lead = LEAD_S.get(s['label'], BACK_S if self.out else READY_S)
        self.out = s['label'] == 'empty'
        self.cur = dict(s, t0=now + lead, t1=now + lead + REC_S, lead=lead, rec=False, n=0, mv=0)

    def step(self, now, moving):
        """moving: this moment's share of the boards that see movement (None: none heard).
        Returns what just happened: ('ready' | 'start' | 'end' | 'done', step)."""
        out = []
        if self.done:
            return out
        if self.cur is None:
            self._next(now)
            return [('ready', self.cur)] if self.cur else [('done', None)]
        c = self.cur
        if not c['rec'] and now >= c['t0']:
            c['rec'] = True
            out.append(('start', c))
        if c['rec'] and moving is not None and c['t0'] + SETTLE_S <= now < c['t1']:
            c['n'] += 1
            c['mv'] += moving
        if now >= c['t1']:
            why = contradicts(c['label'], c['mv'] / c['n']) if c['n'] else 'no board was heard'
            c.update(ok=not why, why=why)
            self.last = dict(label=c['label'], round=c['round'], ok=not why, why=why, again=False)
            key = (c['label'], c['round'])
            if why and key not in self.redone:           # once more, right away
                self.redone.add(key)
                self.todo.insert(0, dict(label=c['label'], round=c['round']))
                self.last['again'] = True
            else:
                self.n += 1
            self.results.append(dict(self.last))
            out.append(('end', c))
            self._next(now)
            out.append(('ready', self.cur) if self.cur else ('done', None))
        return out

    def left(self, now):
        s = max(0.0, self.cur['t1'] - now) if self.cur else 0.0
        out = self.out
        for x in self.todo:
            s += LEAD_S.get(x['label'], BACK_S if out else READY_S) + REC_S
            out = x['label'] == 'empty'
        return s

    def view(self, now):
        c = self.cur
        info = label_info(c['label']) if c else {}
        return dict(total=self.total, n=self.n, rounds=self.rounds, left=round(self.left(now)), beep=self.beep,
                    last=self.last and dict(self.last, name=label_info(self.last['label'])['name']),
                    cur=c and dict(label=c['label'], name=info['name'], hint=info.get('hint') or '', round=c['round'] + 1,
                                   phase='rec' if c['rec'] else 'ready', secs=REC_S,
                                   left=round(max(0.0, (c['t1'] if c['rec'] else c['t0']) - now), 1)),
                    next=label_info(self.todo[0]['label'])['name'] if self.todo else None)


def length_s(labels, rounds):
    g = Guide(labels, [], rounds, False, 0)
    return g.left(0)


class RoomModel:
    """Which of your activities it is, from every board at once."""

    def __init__(self, path=None):
        self.path, self.rows = path, []
        self.m, self.score, self.recent, self.now = None, None, [], None
        try:
            with open(path or '') as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        if isinstance(r['v'], dict) and isinstance(r['label'], str):
                            self.rows.append(r)
                    except (ValueError, KeyError, TypeError):
                        continue
        except OSError:
            pass

    def add(self, rows):
        self.rows += rows
        if self.path and rows:
            try:
                with open(self.path, 'a') as f:
                    f.writelines(json.dumps(r) + '\n' for r in rows)
            except OSError:
                pass

    def clear(self):
        self.rows, self.m, self.score, self.recent, self.now = [], None, None, [], None
        if self.path:
            try:
                os.replace(self.path, self.path + '.old')
            except OSError:
                pass

    @staticmethod
    def _matrix(rows, names):
        X = np.array([[r['v'].get(k, math.nan) for k in names] for r in rows], float)
        return X

    @staticmethod
    def _vote(Z, y, n, z, skip=None):
        d = np.sqrt(np.mean((Z - z) ** 2, 1))
        if skip is not None:
            d[skip] = np.inf
        near = np.argsort(d)[:K]
        near = near[np.isfinite(d[near])]
        w = 1.0 / (d[near] + 0.05)
        p = np.bincount(y[near], weights=w, minlength=n)
        return p / max(p.sum(), 1e-9), float(d[near[0]]) if len(near) else math.inf

    def fit(self, place):
        """Learn from this placement's examples, and score it one whole round at a time."""
        rows = [r for r in self.rows if r.get('place') == place]
        labs = sorted({r['label'] for r in rows})
        if len(labs) < 2:
            self.m = self.score = None
            return None
        seen = {}
        for r in rows:
            for k in r['v']:
                seen[k] = seen.get(k, 0) + 1
        names = sorted(k for k, n in seen.items() if n >= 0.8 * len(rows))
        if not names:
            self.m = self.score = None
            return None
        X = self._matrix(rows, names)
        mean = np.nanmean(X, 0)
        X = np.where(np.isfinite(X), X, mean)
        sd = X.std(0) + 1e-3
        Z = (X - mean) / sd
        y = np.array([labs.index(r['label']) for r in rows])
        g = np.array([r['g'] for r in rows])
        hits, far, mixed = {k: [0, 0] for k in labs}, [], {}
        for rnd in sorted(set(g)):
            te = g == rnd
            for c in set(y[te]):                         # this label is known from another round?
                if not ((y == c) & ~te).any():
                    te = te & (y != c)
            for lab_i in set(y[te]):                     # the mean of 4 s, as it is said live
                idx = np.flatnonzero(te & (y == lab_i))
                ps = []
                for i in idx:
                    p, d = self._vote(Z, y, len(labs), Z[i], skip=g == rnd)
                    ps.append(p)
                    far.append(d)
                    q = np.mean(ps[-4:], 0)
                    h, got = hits[labs[lab_i]], int(np.argmax(q))
                    h[1] += 1
                    h[0] += got == lab_i
                    if got != lab_i:
                        mixed.setdefault(labs[lab_i], {})[labs[got]] = mixed.get(labs[lab_i], {}).get(labs[got], 0) + 1
        per = {k: round(a / b, 2) for k, (a, b) in hits.items() if b}
        chance = 1.0 / len(labs)
        bal = float(np.mean(list(per.values()))) if per else 0.0
        need = chance + 0.5 * (1 - chance)
        ok = len(per) == len(labs) and bal >= need
        self.m = dict(names=names, mean=mean, sd=sd, Z=Z, y=y, labs=labs,
                      far=1.5 * float(np.percentile(far, 99)) if far else math.inf)
        self.score = dict(per={k: dict(name=label_info(k)['name'], right=v,
                                       mixed=[[label_info(q)['name'], n] for q, n in sorted(mixed.get(k, {}).items(), key=lambda kv: -kv[1])[:2]])
                               for k, v in per.items()},
                          right=round(bal, 2), chance=round(chance, 2), need=round(need, 2), ok=ok, rounds=len(set(g)), n=len(rows),
                          why='' if ok else 'needs a second round to be checked' if len(per) < len(labs)
                          else 'not right often enough on a round it had not seen')
        return self.score

    def live(self, v, now):
        """This second's look at every board: what it is, once it can be trusted."""
        if not self.m or not self.score or not self.score['ok']:
            self.now = None
            return None
        m = self.m
        x = np.array([v.get(k, math.nan) for k in m['names']], float)
        if np.isfinite(x).mean() < 0.7:                  # a board is missing: not the room it learned
            self.recent, self.now = [], None
            return None
        z = (np.where(np.isfinite(x), x, m['mean']) - m['mean']) / m['sd']
        p, d = self._vote(m['Z'], m['y'], len(m['labs']), z)
        self.recent = [(t, q, e) for t, q, e in self.recent if now - t <= 4] + [(now, p, d)]
        q = np.mean([r[1] for r in self.recent], 0)
        i = int(np.argmax(q))
        known = np.median([r[2] for r in self.recent]) <= m['far'] and q[i] >= 0.55
        self.now = dict(label=m['labs'][i] if known else None, name=label_info(m['labs'][i])['name'] if known else 'Unsure',
                        p=round(float(q[i]), 2), at=now,
                        chances=[dict(name=label_info(m['labs'][j])['name'], p=round(float(q[j]), 2)) for j in np.argsort(-q)[:4]])
        return self.now

    def view(self, now, place):
        return dict(n=sum(r.get('place') == place for r in self.rows), score=self.score,
                    now=self.now if self.now and now - self.now['at'] <= 5 else None)
