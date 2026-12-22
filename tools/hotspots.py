"""Hot spots: where people were placed, over hours and days, as a heat map and a short list.

Fed by the tracker (track.py) as it runs, kept as seconds per 0.5 m cell per hour
(sessions/hotspots.jsonl, 8 days), because the tracking log itself rolls over after
about 16 hours. On the first start the log that is there is read in.

What counts, measured on the house's own log and walk-check taps (2026-12-16):

  time       seconds in a place, not how many times it was seen
  blur       each position is spread over its own radius r (sigma = r / 1.515, the
             radius that holds 68 %). Against the 34 taps a blur of 1.5 - 2 m explains
             the true spots best; the 0.5 m dots of the old 'Today' heat far worse
  left out   positions set on the middle of a line because only that line moved
             ('by line', 36 % of a day's): a fixed point, not a place someone was.
             Without it the three hottest spots were such points. Also positions the
             tracker itself is unsure of (SPREAD_MAX)

Tried and not kept: shifting positions by the taps' average error (it helped one day's
taps and hurt another's), dropping short sightings, the tracker's full probability
map in place of the blur (no better on the taps).

By a router or device (view()['by']): movement the tracker ties to one far end, because two or
more boards' lines to it react and the rest don't (track.py _near). There is no position in it,
only 'around this one', so it is a list of its own and never part of the heat. On this house's
log (2026-12-22) most such moments were one 3 s blip, and they came at every hour of the night:
only those that last BY_MIN_S count. A router changing its own signal can still look the same.

How exact: the error is the same for every position near one place, so many of them do
not average it away (the middle of all positions was 1.8 - 3.7 m off the middle of the
taps). A spot's +/- is therefore never below the walk check's median error, and two
spots closer than 1.5 times that are one. Positions are also drawn to the boards (41 % within
1 m of one, against 9 % of the taps), so a spot at a board is 'near' it, not 'by' it.
"""
import json
import math
import os
import threading
import time

import numpy as np

import visits

CS = 0.5              # m: a cell
R68 = 1.515           # a 2-D Gaussian's 68 % radius, in sigmas
SPREAD_MAX = 2.75     # m: the tracker's own spread (r without the model's error) above which it's unsure
ERR_GUESS = 2.5       # m: assumed when there are too few walk-check taps
ERR_TAPS = 8          # taps needed to call the error measured
ERR_DAYS = 60         # taps older than this no longer count
KEEP_H = 8 * 24       # hours kept
SAVE_S = 600.0        # how often the last minutes go to disk
TOP = 5
MIN_S, MIN_SHARE = 60.0, 0.03   # a spot: at least this long, and this share of the time
BUSY_SHARE, BUSY_MAX_H = 0.6, 8  # the shortest stretch of the day holding 60 % of it; longer: spread out
BY_MIN_S, BY_GAP_S = 5.0, 3.0   # by a router or device: at least this long, with pauses up to this
REPEATS = 20          # the old log: the same position to the cm this often is a line's midpoint


def spread(r, floor):
    """The tracker's own uncertainty: its radius without the model's error in it."""
    return math.sqrt(max(0.0, r * r - floor * floor))


def busy(by_hour):
    """(first hour, end hour) of the shortest stretch of the day with BUSY_SHARE of the
    seconds, or None when it's spread over the day. by_hour: 24 sums."""
    tot = sum(by_hour)
    if tot <= 0:
        return None
    for n in range(1, BUSY_MAX_H + 1):
        s, h = max((sum(by_hour[(h + i) % 24] for i in range(n)), -h) for h in range(24))
        if s >= BUSY_SHARE * tot:
            return -h, (-h + n) % 24
    return None


def _hour():
    return dict(cells={}, line=0.0, wide=0.0, by={})


class ByEnd:
    """The seconds movement stayed by one router or device: nothing until it lasted BY_MIN_S, then all of it."""
    def __init__(self):
        self.key, self.t0, self.t1, self.told = None, 0.0, 0.0, 0.0

    def step(self, t, key):
        """(key, seconds to add now) or None."""
        if not key:
            return None                          # a pause: the next step says whether it was short
        if key != self.key or not 0 <= t - self.t1 <= BY_GAP_S:
            self.key, self.t0, self.told = key, t, t
        self.t1 = t
        if t - self.t0 < BY_MIN_S:
            return None
        secs, self.told = t - self.told, t
        return key, secs


class HotSpots:
    def __init__(self, sessions_dir=None):
        self.dir = sessions_dir
        self.path = os.path.join(sessions_dir, 'hotspots.jsonl') if sessions_dir else None
        self.hours = {}            # hour start -> dict(cells={(ix, iy): [s, s*spread^2, last]}, line=s, wide=s)
        self.unsaved = {}          # the same, since the last save
        self.lock = threading.Lock()
        self.load_lock = threading.Lock()
        self.loaded = not sessions_dir
        self.born = None           # the first live position: the log is read up to here
        self.at = self.saved_at = None
        self.cache = {}
        self.by_end = ByEnd()

    # ---------- in ----------
    def _put(self, book, t, x, y, sp, secs, kind):
        h = book.setdefault(int(t // 3600) * 3600, _hour())
        if kind:
            h[kind] += secs
            return
        c = h['cells'].setdefault((math.floor(x / CS), math.floor(y / CS)), [0.0, 0.0, 0.0])
        c[0] += secs
        c[1] += secs * sp * sp
        c[2] = max(c[2], t)

    @staticmethod
    def _put_by(book, t, key, secs):
        c = book.setdefault(int(t // 3600) * 3600, _hour())['by'].setdefault(key, [0.0, 0.0])
        c[0], c[1] = c[0] + secs, max(c[1], t)

    @staticmethod
    def _kind(sp, line):
        return 'line' if line else 'wide' if sp > SPREAD_MAX else None

    def add(self, now, people, floor, near=None):
        """The tracker's people at this step: [(x, y, r, by_line)]; floor: the model's error in r;
        near: the router or device the movement is by (its map key), or None."""
        secs = min(1.0, now - self.at) if self.at is not None and now > self.at else 0.5
        with self.lock:
            self.at = now
            if self.born is None:
                self.born = self.saved_at = now
            for x, y, r, line in people:
                sp = spread(r, floor)
                for book in (self.hours, self.unsaved):
                    self._put(book, now, x, y, sp, secs, self._kind(sp, line))
            got = self.by_end.step(now, near)
            if got:
                for book in (self.hours, self.unsaved):
                    self._put_by(book, now, *got)
            due = now - self.saved_at >= SAVE_S
            if due:
                self.saved_at = now
        if due:                    # (off the caller's thread: the first save reads the old log)
            threading.Thread(target=self.save, args=(now, floor), daemon=True).start()

    # ---------- disk ----------
    def save(self, now, floor=ERR_GUESS):
        """Appends what's new since the last save. What was there before is read first:
        the file's end says how far the old log has been counted."""
        self.load(floor, now)
        with self.lock:
            got, self.unsaved = self.unsaved, {}
            upto = self.at or now
            for h in [h for h in self.hours if h < now - KEEP_H * 3600]:
                del self.hours[h]
        if self.path and got:
            try:
                with open(self.path, 'a') as f:
                    f.write(''.join(self._line(h, b, upto) for h, b in sorted(got.items())))
            except OSError:
                pass

    @staticmethod
    def _line(h, b, upto):
        return json.dumps(dict(h=h, upto=round(upto, 1), line=round(b['line'], 1), wide=round(b['wide'], 1),
                               cells=[[x, y, round(s, 1), round(q, 1), round(l)] for (x, y), (s, q, l) in b['cells'].items()],
                               by={k: [round(s, 1), round(l)] for k, (s, l) in b['by'].items()}),
                          separators=(',', ':')) + '\n'

    def load(self, floor, now=None):
        """Once, before the first view: the saved hours, then what the tracking log has after them."""
        with self.load_lock:
            if self.loaded:
                return
            now = now or time.time()
            book, upto, n, by_upto = {}, 0.0, 0, 0.0
            try:
                with open(self.path) as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                            h = int(r['h'])
                            cells = [(int(x), int(y), float(s), float(q), float(l)) for x, y, s, q, l in r['cells']]
                            by = {str(k): (float(s), float(l)) for k, (s, l) in (r.get('by') or {}).items()}
                        except (ValueError, KeyError, TypeError, AttributeError):
                            continue                          # a half-written line
                        n += 1
                        upto = max(upto, float(r.get('upto') or 0))
                        if 'by' in r:                         # (older files have none: read from the log once)
                            by_upto = upto
                        if h < now - KEEP_H * 3600:
                            continue
                        b = book.setdefault(h, _hour())
                        b['line'] += float(r.get('line') or 0)
                        b['wide'] += float(r.get('wide') or 0)
                        for x, y, s, q, l in cells:
                            c = b['cells'].setdefault((x, y), [0.0, 0.0, 0.0])
                            c[0], c[1], c[2] = c[0] + s, c[1] + q, max(c[2], l)
                        for k, (s, l) in by.items():
                            c = b['by'].setdefault(k, [0.0, 0.0])
                            c[0], c[1] = c[0] + s, max(c[1], l)
            except OSError:
                pass
            with self.lock:
                end = self.born if self.born is not None else now
            filled, run, old = {}, ByEnd(), now - KEEP_H * 3600
            rows, nears = self._from_log(max(upto, old), end, max(by_upto, old))
            for t, key in nears:
                got = run.step(t, key)
                if got:
                    self._put_by(filled, t, *got)
            for t, x, y, r, line in rows:
                sp = spread(r, floor)
                self._put(filled, t, x, y, sp, 1.0, self._kind(sp, line))
            for h, b in filled.items():
                self._merge(book, h, b)
            if filled or n > 4 * len(book) + 50:               # written anew: one line an hour
                try:
                    with open(self.path + '.tmp', 'w') as f:
                        f.write(''.join(self._line(h, b, end) for h, b in sorted(book.items())))
                    os.replace(self.path + '.tmp', self.path)   # (nothing saves before this is done)
                except OSError:
                    pass
            with self.lock:
                for h, b in book.items():
                    self._merge(self.hours, h, b)
                self.loaded = True
                self.cache = {}

    @staticmethod
    def _merge(book, h, b):
        a = book.setdefault(h, _hour())
        a['line'] += b['line']
        a['wide'] += b['wide']
        for k, (s, q, l) in b['cells'].items():
            c = a['cells'].setdefault(k, [0.0, 0.0, 0.0])
            c[0], c[1], c[2] = c[0] + s, c[1] + q, max(c[2], l)
        for k, (s, l) in b['by'].items():
            c = a['by'].setdefault(k, [0.0, 0.0])
            c[0], c[1] = c[0] + s, max(c[1], l)

    def _from_log(self, t0, t1, by0):
        """[(t, x, y, r, by_line)] from the tracking log, t0 < t < t1, and [(t, the router or device
        it was by)], by0 < t < t1. A row may mark a position set
        on a line ([x, y, r, 'line']); older rows don't: there the same position to the cm,
        over and over, is one (a tracked person's moves by centimetres)."""
        out, seen, nears = [], {}, []
        for name in ('track.jsonl.old', 'track.jsonl'):
            try:
                f = open(os.path.join(self.dir, name), 'rb')
            except OSError:
                continue
            with f:
                self._seek(f, min(t0, by0))
                for line in f:
                    try:
                        r = json.loads(line)
                        t = float(r['t'])
                        if by0 < t < t1 and r.get('near'):
                            nears.append((t, str(r['near'])))
                        if not t0 < t < t1:
                            continue
                        for p in r.get('people') or []:
                            out.append((t, float(p[0]), float(p[1]), float(p[2]), len(p) > 3 and p[3] == 'line'))
                            seen[(p[0], p[1])] = seen.get((p[0], p[1]), 0) + 1
                    except (ValueError, KeyError, TypeError, IndexError):
                        continue
        return [(t, x, y, r, line or seen[(x, y)] >= REPEATS) for t, x, y, r, line in out], nears

    @staticmethod
    def _seek(f, t0):
        """To about the first row after t0: the rows are in time order, so a restart reads
        the last minutes of the log, not all 40 MB."""
        lo, hi = 0, f.seek(0, 2)
        while hi - lo > 65536:
            mid = (lo + hi) // 2
            f.seek(mid)
            f.readline()
            try:
                t = float(json.loads(f.readline())['t'])
            except (ValueError, KeyError, TypeError):
                break
            lo, hi = (mid, hi) if t <= t0 else (lo, mid)
        f.seek(lo)
        if lo:
            f.readline()

    # ---------- out ----------
    def view(self, t0, now, boards, zones, err=None, taps=0, taps_at=None):
        """The heat and the top spots since t0 (to the hour). err: the walk check's median error
        in metres over `taps` taps, or None."""
        pm = max(err, CS) if err else ERR_GUESS
        key = (int(t0 // 3600), round(pm, 2), repr(boards), repr(zones))
        with self.lock:
            hit = self.cache.get(key)
            if hit and now - hit['now'] < 60:
                return hit
            rows, line, wide, first, by = [], 0.0, 0.0, None, {}
            for h, b in sorted(self.hours.items()):
                if h < int(t0 // 3600) * 3600:
                    continue
                first = h if first is None else first
                line, wide = line + b['line'], wide + b['wide']
                rows += [(h, x, y, s, q, l) for (x, y), (s, q, l) in b['cells'].items()]
                for k, (s, l) in b['by'].items():
                    c = by.setdefault(k, dict(key=k, secs=0.0, last=0.0, hrs=[0.0] * 24))
                    c['secs'], c['last'] = c['secs'] + s, max(c['last'], l)
                    c['hrs'][time.localtime(h).tm_hour] += s
        out = dict(now=now, t0=t0, since=first, secs=round(sum(r[3] for r in rows)), line_s=round(line), wide_s=round(wide),
                   err=dict(m=round(pm, 2), measured=bool(err), taps=taps, at=taps_at), spots=[], grid=None,
                   by=[dict(key=c['key'], secs=round(c['secs']), last=c['last'], busy=busy(c['hrs']))
                       for c in sorted(by.values(), key=lambda c: -c['secs']) if c['secs'] >= MIN_S])
        if rows:
            out['grid'], out['spots'] = self._spots(np.array(rows, float), pm, boards, zones)
        with self.lock:
            self.cache = {k: v for k, v in self.cache.items() if now - v['now'] < 60}
            self.cache[key] = out
        return out

    @staticmethod
    def _spots(R, pm, boards, zones):
        cells = {}
        for _h, x, y, s, q, _l in R:
            c = cells.setdefault((x, y), [0.0, 0.0])
            c[0] += s
            c[1] += q
        P = np.array([((x + 0.5) * CS, (y + 0.5) * CS, s, math.sqrt(q / s + pm * pm) / R68) for (x, y), (s, q) in cells.items()])
        x0, y0 = math.floor(P[:, 0].min() - 4), math.floor(P[:, 1].min() - 4)
        w, h = int((P[:, 0].max() + 4 - x0) / CS) + 1, int((P[:, 1].max() + 4 - y0) / CS) + 1
        gx, gy = x0 + (np.arange(w) + 0.5) * CS, y0 + (np.arange(h) + 0.5) * CS
        KY = np.exp(-(gy[None] - P[:, 1, None]) ** 2 / (2 * P[:, 3, None] ** 2))     # a Gaussian is one in y times one in x
        KX = np.exp(-(gx[None] - P[:, 0, None]) ** 2 / (2 * P[:, 3, None] ** 2))
        W = P[:, 2] / P[:, 3] ** 2
        H = (KY * W[:, None]).T @ KX
        # the hottest point and what's within reach of it is a spot; then the same with what is left
        # (a lesser place beside a busy one has no peak of its own in the whole heat)
        reach, left, own, peaks = 1.5 * pm, np.ones(len(P), bool), np.zeros(len(P), int), []
        for _ in range(40):
            if P[left, 2].sum() < max(MIN_S, MIN_SHARE * P[:, 2].sum()):
                break
            G = (KY[left] * W[left, None]).T @ KX[left]
            j, i = np.unravel_index(int(G.argmax()), G.shape)
            x, y = float(gx[i]), float(gy[j])
            mine = left & (np.hypot(P[:, 0] - x, P[:, 1] - y) <= reach)
            if not mine.any():                                   # a peak between places, nobody at it
                mine = left & (np.arange(len(P)) == np.where(left, W, 0).argmax())
            d = [math.hypot(x - a, y - b) for a, b in peaks]
            k = int(np.argmin(d)) if d and min(d) < reach else len(peaks)   # too close to tell apart: that spot's
            if k == len(peaks):
                peaks.append((x, y))
            own[mine], left = k + 1, left & ~mine
        tot, spots = P[:, 2].sum(), []
        idx = {c: n for n, c in enumerate(cells)}
        row = own[[idx[(x, y)] for x, y in R[:, 1:3]]]
        for k, (x, y) in enumerate(peaks):
            M = R[row == k + 1]
            secs = float(M[:, 3].sum())
            if secs < MIN_S or secs < MIN_SHARE * tot:
                continue
            d = np.hypot((M[:, 1] + 0.5) * CS - x, (M[:, 2] + 0.5) * CS - y)
            o = np.argsort(d)
            r68 = float(d[o][np.searchsorted(np.cumsum(M[o, 3]), 0.68 * secs)])
            hrs = [0.0] * 24
            for t, sec in zip(M[:, 0], M[:, 3]):
                hrs[time.localtime(t).tm_hour] += sec
            pl = visits.place(x, y, boards, zones)
            text = 'near ' + pl['name'] if pl['kind'] == 'board' else pl['text']
            spots.append(dict(x=round(x, 2), y=round(y, 2), name=text[:1].upper() + text[1:], kind=pl['kind'], secs=round(secs),
                              share=round(float(secs / tot), 3), pm=round(math.hypot(r68, pm), 2), busy=busy(hrs),
                              days=len({time.strftime('%j', time.localtime(t)) for t in M[:, 0]}), last=float(M[:, 5].max())))
        spots.sort(key=lambda s: -s['secs'])
        mx = float(H.max())
        grid = dict(x0=x0, y0=y0, cs=CS, w=w, h=h, v=[int(v) for v in np.round(99 * H / mx).ravel()])
        return grid, spots[:TOP]
