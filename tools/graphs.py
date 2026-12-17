"""The Live charts' history: the same numbers for every board, whatever way it is heard.

Twice a second the dashboard files one row per board (the hub, a board on USB, a
board heard over the air): its fast and slow motion scores as multiples of its
own thresholds (1 = the point where it says motion), whether it moves, how many
answers a second it gets and how strong its router is, its learned model's three
chances, its breathing reading and the level of each of its links.

Kept in memory only, and bounded: the last 10 minutes as they came, and a day in
steps of 10 s (each step keeps the highest score, so a short movement never
disappears). About 1 MB a board, in plain arrays: adding a row costs the Pi
microseconds."""
import math

import numpy as np

FULL_S = 600.0                 # this long as it came
FULL_STEP = 0.4                # rows closer than this are skipped (the dashboard steps on two clocks)
FULL_N = int(FULL_S / FULL_STEP) + 50
THIN_S = 10.0                  # then one row per step of this
DAY_S = 86400.0
THIN_N = int(DAY_S / THIN_S) + 10
MAX_LINKS = 16                 # links kept per board
LINK_IDLE_S = 120              # a link not seen this long gives its place to a new one
MAX_BOARDS = 20
POINTS, POINTS_ALL = 600, 400  # points per line sent to the page (one board, all boards)

COLS = ('fast', 'slow', 'moving', 'cal', 'gone', 'acks', 'dbm', 'empty', 'still', 'move', 'breath', 'rate')
N = len(COLS)
MEAN = [COLS.index(c) for c in ('acks', 'dbm', 'empty', 'still', 'move', 'breath', 'rate')]    # the rest: the highest
GONE = COLS.index('gone')
BREATH = ('none', 'possible', 'clear')


def collapse(rows, starts=(0,)):
    """Rows into fewer, one per start index: scores, states and links at their highest,
    signal, chances and breathing on average; 'gone' only if it was for all of them."""
    starts = np.asarray(starts)
    out = np.fmax.reduceat(rows, starts, axis=0)
    m = rows[:, MEAN]
    ok = ~np.isnan(m)
    n = np.add.reduceat(ok.astype(np.int32), starts, axis=0)
    total = np.add.reduceat(np.where(ok, m, 0.0), starts, axis=0)
    out[:, MEAN] = np.where(n > 0, total / np.maximum(n, 1), np.nan)
    out[:, GONE] = np.minimum.reduceat(rows[:, GONE], starts)
    return out


class Ring:
    """The last n rows, oldest dropped."""

    def __init__(self, n, cols):
        self.t = np.zeros(n)
        self.v = np.full((n, cols), np.nan, np.float32)
        self.n, self.i, self.used = n, 0, 0

    def add(self, t, row):
        self.t[self.i] = t
        self.v[self.i] = row
        self.i = (self.i + 1) % self.n
        self.used = min(self.n, self.used + 1)

    def since(self, t0):
        """Copies of (times, rows) from t0 on, in order."""
        if self.used < self.n:
            idx = np.arange(self.used)
        else:
            idx = np.arange(self.i, self.i + self.n) % self.n
        t = self.t[idx]
        k = int(np.searchsorted(t, t0))
        return t[k:], self.v[idx[k:]]

    def first(self):
        return None if not self.used else float(self.t[0 if self.used < self.n else self.i])


class Board:
    def __init__(self):
        self.full = Ring(FULL_N, N + MAX_LINKS)
        self.thin = Ring(THIN_N, N + MAX_LINKS)
        self.links = {}                  # its far end -> dict(col, name, kind, at)
        self.name, self.via, self.state = '', None, None
        self.last = None
        self._step, self._rows = None, []

    def _col(self, far, now):
        """The column of a link, or None when all are taken by links still in use."""
        e = self.links.get(far)
        if e:
            return e
        used = {x['col'] for x in self.links.values()}
        free = next((c for c in range(MAX_LINKS) if c not in used), None)
        if free is None:
            k = min(self.links, key=lambda x: self.links[x]['at'])
            if now - self.links[k]['at'] < LINK_IDLE_S:
                return None
            free = self.links.pop(k)['col']
            self.full.v[:, N + free] = self.thin.v[:, N + free] = np.nan    # its old numbers go with it
            for r in self._rows:
                r[N + free] = np.nan
        e = self.links[far] = dict(col=free, name=far, kind='device', at=now)
        return e

    def add(self, now, d):
        if self.last is not None and now < self.last - 120:       # the PC's clock was set back: start again
            self.__init__()
        if self.last is not None and now - self.last < FULL_STEP:  # (a little back: wait until it has caught up)
            return
        self.last = now
        self.name, self.via, self.state = d['name'], d.get('via'), d.get('state')
        row = np.full(N + MAX_LINKS, np.nan, np.float32)
        for i, c in enumerate(COLS):
            v = d.get(c)
            if v is not None:
                row[i] = v
        for far, name, kind, level in d.get('links', ()):
            e = self._col(far, now)
            if e:
                e.update(name=name, kind=kind, at=now)
                if level is not None:
                    row[N + e['col']] = level
        step = math.floor(now / THIN_S)
        if self._step is not None and step != self._step and self._rows:
            self.thin.add((self._step + 0.5) * THIN_S, collapse(np.array(self._rows))[0])
            self._rows = []
        self._step = step
        self._rows.append(row)
        self.full.add(now, row)

    def copy(self, t0, long_):
        """What a chart from t0 needs, copied (under the caller's lock)."""
        if not long_:
            t, v = self.full.since(t0)
        else:
            t, v = self.thin.since(t0)
            if self._rows:                                        # the step under way
                t = np.append(t, self.last)
                v = np.vstack([v, collapse(np.array(self._rows))])
        firsts = [x for x in (self.thin.first(), self.full.first()) if x is not None]
        return dict(name=self.name, via=self.via, state=self.state, t=t, v=v, links={k: dict(e) for k, e in self.links.items()},
                    first=min(firsts) if firsts else None)


def spans(t, on, gap, join):
    """[[from, to], ...] where `on`; runs closer than `join` become one (less than a
    pixel apart); a hole in the data longer than `gap` ends one."""
    out = []
    for i in np.flatnonzero(on):
        a = float(t[i])
        b = float(t[i + 1]) if i + 1 < len(t) and t[i + 1] - t[i] <= gap else a
        if out and a - out[-1][1] <= join:
            out[-1][1] = b
        else:
            out.append([a, b])
    return out


def nums(v, digits):
    """For JSON: rounded, None where there is nothing (JSON has no NaN)."""
    return [None if x != x else x for x in np.round(np.asarray(v, float), digits).tolist()]


def shape(key, c, t0, win, small, points=None):
    """One board's copied rows as the page's JSON. Times are seconds after t0."""
    long_ = win > FULL_S
    t, v = c['t'], c['v']
    step = THIN_S if long_ else 0.5
    gap = 2.5 * THIN_S if long_ else 3.0
    join = win / 600
    out = dict(key=key, name=c['name'], via=c['via'], state=c['state'], first=c['first'])
    for what, name in ((2, 'moving'), (3, 'cal'), (4, 'gone')):
        on = v[:, what] > 0 if len(t) else np.zeros(0, bool)
        out[name] = [[round(a - t0, 1), round(b - t0, 1)] for a, b in spans(t, on, gap, join)]
    size = max(win / min(points or POINTS, POINTS_ALL if small else POINTS), step)
    if len(t) and size > 1.5 * step:                              # fewer points: the highest of each bin
        starts = np.r_[0, np.flatnonzero(np.diff(np.floor(t / size))) + 1]
        v = collapse(v, starts)
        t = np.add.reduceat(t, starts) / np.diff(np.r_[starts, len(t)])
        gap = max(gap, 2.5 * size)
    out.update(gap=round(gap, 1), t=nums(t - t0, 1), fast=nums(v[:, 0], 2), slow=nums(v[:, 1], 2))
    if small:
        return out
    out.update(acks=nums(v[:, 5], 0), dbm=nums(v[:, 6], 0),
               p=[nums(v[:, i], 0) for i in (7, 8, 9)] if len(t) and not np.isnan(v[:, 7]).all() else None,
               breath=[[ti, r, BREATH[int(b)]] for ti, b, r in zip(out['t'], nums(v[:, 10], 0), nums(v[:, 11], 1)) if b is not None])
    order = {'router': 0, 'device': 1, 'board': 2}
    links = []
    for far, e in c['links'].items():
        col = v[:, N + e['col']] if len(t) else np.zeros(0)
        if len(col) and not np.isnan(col).all():
            links.append(dict(id=far, name=e['name'], kind=e['kind'], v=nums(col, 2)))
    out['links'] = sorted(links, key=lambda x: (order.get(x['kind'], 3), x['name'], x['id']))
    return out


class Graphs:
    """Every board's history. step() and copy() run under the dashboard's lock."""

    def __init__(self):
        self.boards = {}                 # 'hub' or 'sat:<mac>' -> Board

    def step(self, rows, now):
        for key, d in rows.items():
            b = self.boards.get(key)
            if b is None:
                if len(self.boards) >= MAX_BOARDS:
                    continue
                b = self.boards[key] = Board()
            b.add(now, d)

    def copy(self, key, win, now):
        """The rows a request needs: key is a board's, or 'all'. None: no such board."""
        if key != 'all' and key not in self.boards:
            return None
        keys = sorted(self.boards, key=lambda k: (k != 'hub', self.boards[k].name, k)) if key == 'all' else [key]
        return {k: self.boards[k].copy(now - win, win > FULL_S) for k in keys}

    @staticmethod
    def view(copies, win, now, small=False, points=None):
        """The copies as JSON (no lock needed), each line in at most `points` points."""
        t0 = now - win
        return dict(now=round(now, 2), t0=round(t0, 2), win=win, full_s=FULL_S,
                    boards=[shape(k, c, t0, win, small, points) for k, c in copies.items()])
