"""Visits: History in words a person reads on a phone.

The tracker (track.py, on the Pi) places people once a second and logs it
(sessions/track.jsonl, rolled to .old at 40 MB). On 2026-12-08 its dot matched
where the user really was every time it showed, so History is built from it:

  10:03 - 10:47 AM   moving around Bed and Desk                   44 min
  10:45 AM           walked Desk -> Stairs                         56 s
  6:46 - 7:05 AM     motion at Stairs                              19 min

Dots (sure ones: within RMAX) that follow within GAP_S are one piece, cut where
someone walked from one place to another (find_walks: several trips are several
walks, and standing still before or after one isn't part of it). A place is a
zone drawn on the Map page (Bed, Desk...), else by / near a board, else between
two. A board's own sensor (what its buzzer follows) saying moving
while nobody was placed is a piece too, so nothing real is hidden. Pieces less
than EP_GAP_S apart are one story with one line of text; its pieces are kept
for the details. Blips (a few dots, a few seconds of one sensor) are left out
unless asked for.
"""
import bisect
import functools
import json
import math
import os

RMAX = 3.0        # m: a dot this unsure is a haze, not a place
GAP_S = 30.0      # dots this close in time: one visit
MERGE_S = 300.0   # a board's own-sensor moments this close: one
MIN_FIX = 4       # fewer dots than this: a blip (hidden by default)
NEAR_M = 1.5      # this close to a board: 'by' it
FAR_M = 3.0       # this close: 'near' it; further: 'between' two
WALK_M = 2.0      # start and end closer than this: never a walk
# Walks, measured on this house's own log (2026-12-16, 16 h). The tracker sticks to a few spots and
# hops between them; real trips went at up to 2.9 m/s, hops to a line point (off_lines) or another
# spot that explains the same links at 3.7 m/s and more. Moves under 3.8 m were mostly the dot
# flicking between two boards of one room (its error is 2.5 m, median). On the way it is often
# unsure, so a walk is mostly a gap: the dots of one walk may be WALK_GAP_S apart.
LINE_AT = (0.5, 0.625)  # where web.py's line fix puts a dot along its line, from the board
SAME_N = 5        # the same centimetre this often, far from every board: a line point of an old layout
WALK_GAP_S = 60.0  # leaving one place and turning up at another within this: one walk
WALK_FAR_M = 4.0  # a walk is this long; shorter (from WALK_M) only between two zones, or when you named it
STAY_R = 1.5      # m: dots this close to a spot are at it
STAY_DOTS = 3     # fewer dots than this (after smoothing) at a spot: passing through
END_DOTS = 2      # ...but where a run starts or ends, or between two quiet gaps, this many
BREAK_S = 3.0     # s without a dot: a quiet gap (a walk is one; a glitch sits between adjacent dots)
JUMP_V = 3.5      # m/s: the dot moved faster than anyone walks indoors: a ghost, not a walk
JUMP_M = 3.0      # m: ...only judged over moves longer than this (a small flick proves nothing)
PASS_S = 6.0      # a stop shorter than this on the way doesn't split a walk (unless it turns back)
DRIFT_S = 15.0    # a spot crossed within this was walked through, not stayed at
SETTLE_S = 8.0    # a short walk, or one to a spot between boards, needs this long at its ends
EP_GAP_S = 300.0  # pieces this close: one story ('moving around Bed and Desk')
SENSOR_MIN_S = 10.0  # a board's own sensor alone, shorter than this in all: a blip (a sleeper's twitches)
STORY_MAX_S = 1800.0  # a story starts again after this long, however busy
RUN_MIN = 3        # this many own-sensor-only stories in a row ...
RUN_GAP_S = 2700.0  # ... each less than this apart: one 'small movements now and then' line
PATH_MAX = 40     # points kept per visit for its little map
WALK_MAX_S = 600.0  # a walk longer than this is someone moving about, not a moment worth showing
ROUTE_N = 16      # points a path is resampled to when compared with a named walk
ROUTE_END_M = 3.0  # a named walk: its start and end each this close to one of its examples'...
TIDY = 1.3        # a path at most this much longer than start to end: nothing to clean
MESSY = 2.2       # an example still this much longer after cleaning teaches nothing
ROUTE_TOL_M = 2.0  # ...and the whole path this close on average (the tracker's own error is 2.5 m)


class TrackIndex:
    """The tracking log's dots, (t, x, y, r) for the first sure person each second. Dots the
    log marks 'line' (web.py's line fix: which line moved, not where) are left out.
    (their times are kept in .lines).
    The rolled .old file is read once (until it changes); the live file only from
    where the last read stopped."""

    def __init__(self, sessions_dir):
        self.dir = sessions_dir
        self.old = ((None, None), [])          # ((size, mtime), rows)
        self.live = dict(ino=None, pos=0, rows=[])
        self.lines = []                        # times of sure dots marked 'line' (a recording counts them)

    def _rows(self, f, out):
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue                       # a half-written last line: read again next time
            sure = [p for p in (r.get('people') or []) if len(p) >= 3 and p[2] <= RMAX]
            ps = [p for p in sure if p[3:4] != ['line']]
            if sure and not ps:
                self.lines = [*self.lines[-999:], float(r['t'])]
            if ps:
                out.append((float(r['t']), float(ps[0][0]), float(ps[0][1]), float(ps[0][2])))

    def rows(self, t0=None):
        if not self.dir:
            return []
        p_old = os.path.join(self.dir, 'track.jsonl.old')
        try:
            st = os.stat(p_old)
            key = (st.st_size, st.st_mtime)
        except OSError:
            key = (None, None)
        if key != self.old[0]:
            got = []
            if key[0] is not None:
                with open(p_old) as f:
                    self._rows(f, got)
            self.old = (key, got)
        p = os.path.join(self.dir, 'track.jsonl')
        try:
            st = os.stat(p)
        except OSError:
            self.live = dict(ino=None, pos=0, rows=[])
        else:
            if st.st_ino != self.live['ino'] or st.st_size < self.live['pos']:
                self.live = dict(ino=st.st_ino, pos=0, rows=[])   # rolled over: start again
            with open(p) as f:
                f.seek(self.live['pos'])
                data = f.read()
            cut = data.rfind('\n') + 1                            # whole lines only
            self._rows(data[:cut].splitlines(), self.live['rows'])
            self.live['pos'] += len(data[:cut].encode())
        rows = self.old[1] + self.live['rows']
        return [r for r in rows if t0 is None or r[0] >= t0]


def place(x, y, boards, zones):
    """A spot in words: a zone it is in (the smallest), by / near a board, or between two."""
    inz = [z for z in zones if z.get('w') and z.get('h') and not z.get('near')
           and z['x'] <= x <= z['x'] + z['w'] and z['y'] <= y <= z['y'] + z['h']]
    if inz:
        z = min(inz, key=lambda z: z['w'] * z['h'])
        return dict(kind='zone', name=z['name'], text=z['name'], board=None)
    if not boards:
        return dict(kind='none', name='', text='somewhere', board=None)
    ds = sorted((math.hypot(b['x'] - x, b['y'] - y), b['name']) for b in boards)
    if ds[0][0] < NEAR_M or len(ds) < 2:
        return dict(kind='board', name=ds[0][1], text=f'by {ds[0][1]}', board=ds[0][1])
    if ds[0][0] < FAR_M:
        return dict(kind='near', name=ds[0][1], text=f'near {ds[0][1]}', board=ds[0][1])
    return dict(kind='between', name=ds[0][1], text=f'between {ds[0][1]} and {ds[1][1]}', board=ds[0][1])


def bare(text):
    """'by Stairs' / 'near Stairs' / 'between Stairs and Hub' -> 'Stairs' (for 'walked A → B')."""
    for w in ('by ', 'near ', 'between '):
        if text.startswith(w):
            text = text[len(w):]
            return text.split(' and ')[0] if w == 'between ' else text
    return text


def _thin(pts, n=PATH_MAX):
    if len(pts) <= n:
        return pts
    step = (len(pts) - 1) / (n - 1)
    return [pts[round(i * step)] for i in range(n)]


# ---------------------------------------------------------------- finding walks
def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


@functools.lru_cache(maxsize=8)
def _line_points(ends):
    """Every spot (cm) web.py's line fix can put a dot, for nodes ((key, (x, y)), ...)."""
    bad = set()
    for k, p in ends:
        for o, q in ends if k == 'hub' or k.startswith('sat:') else ():
            for f in LINE_AT if o != k else ():
                cx, cy = (round(100 * (p[i] + (q[i] - p[i]) * f)) for i in (0, 1))
                bad.update((cx + i, cy + j) for i in (-1, 0, 1) for j in (-1, 0, 1))
    return frozenset(bad)


def off_lines(rows, nodes):
    """The dots without the line points. web.py's line fix puts a dot it can't place on the middle
    of the line that moved (or 5/8 along it): that says which line, not where someone is. Newer log
    rows mark them; older ones are known by geometry (nodes = the Map's), or, for a router that has
    moved on the map since, by the very same centimetre again and again far from every board."""
    ends = {n['key']: (n['x'], n['y']) for n in nodes or [] if n.get('key') and
            isinstance(n.get('x'), (int, float)) and isinstance(n.get('y'), (int, float))}
    if not ends:
        return list(rows)
    ends['hub'] = (0.0, 0.0)
    own = [k for k in ends if k == 'hub' or k.startswith('sat:')]
    bad, seen = set(_line_points(tuple(ends.items()))), {}
    for r in rows:
        seen[(r[1], r[2])] = seen.get((r[1], r[2]), 0) + 1
    for q, n in seen.items():
        if n >= SAME_N and min(_d(q, ends[k]) for k in own) > FAR_M:
            bad.add((round(q[0] * 100), round(q[1] * 100)))
    return [r for r in rows if (round(r[1] * 100), round(r[2] * 100)) not in bad]


def _medoid(pts, ts=None):
    """Each point replaced by the one of its neighbours (two each side, fewer at the ends) nearest
    the rest: a lone teleport goes, a visit of three dots stays. Real spots only, never a mix.
    With times, a quiet gap (BREAK_S) is an end too: dots across it say nothing about each other."""
    out, cuts = [], [0]
    for i in range(1, len(pts)) if ts else ():
        if ts[i] - ts[i - 1] > BREAK_S:
            cuts.append(i)
    cuts.append(len(pts))
    c = 0
    for i in range(len(pts)):
        while i >= cuts[c + 1]:
            c += 1
        k = min(2, i - cuts[c], cuts[c + 1] - 1 - i)
        w = pts[i - k:i + k + 1]
        out.append(min(w, key=lambda p: sum(_d(p, q) for q in w)))
    return out


def _centre(pts):
    n = len(pts) // 2
    return (sorted(p[0] for p in pts)[n], sorted(p[1] for p in pts)[n])


def _spots(ts, pts):
    """The places the dots stayed at, in order: dict(t0, t1, at, n, i0, i1, first, last, drift);
    drift = crossed at walking pace rather than stayed at. A spot reached or left faster than
    anyone walks is a ghost: the one with fewer dots goes, until none is left."""
    raw, xs, ys = [], [], []
    for p in _medoid(pts, ts):
        if raw and _d(p, (xs[len(xs) // 2], ys[len(ys) // 2])) <= STAY_R:
            raw[-1].append(p)
        else:
            raw.append([p])
            xs, ys = [], []
        bisect.insort(xs, p[0])
        bisect.insort(ys, p[1])
    out, i = [], 0
    for k, c in enumerate(raw):
        j = i + len(c) - 1
        alone = (i == 0 or ts[i] - ts[i - 1] > BREAK_S) and (j == len(ts) - 1 or ts[j + 1] - ts[j] > BREAK_S)
        if len(c) >= (END_DOTS if alone or k in (0, len(raw) - 1) else STAY_DOTS):
            out.append(dict(t0=ts[i], t1=ts[j], at=_centre(c), n=len(c), i0=i, i1=j, first=c[0], last=c[-1],
                            drift=_d(c[0], c[-1]) > WALK_M and ts[j] - ts[i] < DRIFT_S))
        i = j + 1

    def join(ss):
        got = []
        for s in ss:
            g = got[-1] if got else None
            if g and _d(g['at'], s['at']) < WALK_M and not (g['drift'] or s['drift']):
                got[-1] = dict(g, t1=s['t1'], i1=s['i1'], n=g['n'] + s['n'], last=s['last'],
                               at=g['at'] if g['n'] >= s['n'] else s['at'])
            else:
                got.append(s)
        return got
    out = join(out)
    while True:
        bad = None
        for k in range(len(out) - 1):
            p, q = out[k], out[k + 1]
            far = _d(p['last'], q['first'])
            if far > JUMP_M and far / max(q['t0'] - p['t1'], 1.0) > JUMP_V:
                j = k if p['n'] < q['n'] else k + 1
                if bad is None or out[j]['n'] < out[bad]['n']:
                    bad = j
        if bad is None:
            return out
        out = join(out[:bad] + out[bad + 1:])


def _turns(a, b, c):
    """Going a -> b -> c doubles back at b."""
    u, v = (b[0] - a[0], b[1] - a[1]), (c[0] - b[0], c[1] - b[1])
    n = math.hypot(*u) * math.hypot(*v)
    return n > 0 and (u[0] * v[0] + u[1] * v[1]) / n < -0.3


def _legs(spots):
    """The moves between stops: [(from, to)]. A short stop on the way, or a spot only crossed,
    joins the moves before and after it, unless it turned back there."""
    legs = [(a, b) for a, b in zip(spots, spots[1:])]
    k = 0
    while k + 1 < len(legs):
        (a, b), (_b, c) = legs[k], legs[k + 1]
        brief = b['t1'] - b['t0'] < PASS_S and c['t0'] - a['t1'] < DRIFT_S
        if (b['drift'] or brief) and not _turns(a['at'], b['at'], c['at']):
            legs[k:k + 2] = [(a, c)]
        else:
            k += 1
    return legs


_leg_cache = {}                # (first t, last t, dots) of a run -> its legs: the past doesn't change


def _run_legs(run):
    """The moves in one run: dict(t0, t1, a, b, far, path); t0 = leaving a, t1 = reaching b."""
    key = (run[0][0], run[-1][0], len(run))
    got = _leg_cache.get(key)
    if got is None:
        ts, pts = [r[0] for r in run], [(r[1], r[2]) for r in run]
        got = []
        for a, b in _legs(_spots(ts, pts)):
            p0, i0 = (a['first'], a['i0']) if a['drift'] else (a['at'], a['i1'])
            p1, i1 = (b['last'], b['i1']) if b['drift'] else (b['at'], b['i0'])
            while i0 + 1 < i1 and not a['drift'] and any(_d(pts[i], p0) <= STAY_R for i in range(i0 + 1, i1)):
                i0 += 1                                        # a last dot still at the start: not left yet
            if not b['drift']:                                 # the first dot at the end: there
                i1 = next(i for i in range(i0 + 1, i1 + 1) if i == i1 or _d(pts[i], p1) <= STAY_R)
            mid = _medoid(pts[i0 + 1:i1])
            got.append(dict(t0=ts[i0], t1=ts[i1], a=dict(a, at=p0), b=dict(b, at=p1), far=_d(p0, p1),
                            path=clean_line([p0, *mid, p1])))
        if len(_leg_cache) > 4000:
            _leg_cache.clear()
        _leg_cache[key] = got
    return got


def clean_line(path):
    """A path without the dots that only lead away from where it goes: each point kept must be
    nearer the end than the last one kept was (give or take the dot's jitter)."""
    if len(path) < 3:
        return [list(p) for p in path]
    end, out, near = path[-1], [path[0]], _d(path[0], path[-1])
    for p in path[1:-1]:
        if _d(p, end) < near + 0.5 and _d(p, path[0]) < _d(path[0], end) + 0.5:
            out.append(p)
            near = min(near, _d(p, end))
    return [list(p) for p in out + [end]]


def _runs(rows, gap=WALK_GAP_S):
    out = []
    for r in rows:
        if out and r[0] - out[-1][-1][0] <= gap:
            out[-1].append(r)
        else:
            out.append([r])
    return out


def find_walks(rows, boards, zones, routes=(), lax=False):
    """Every walk in the dots, oldest first: dict(t0, t1, start, end, path, far, n), t0 = leaving
    the first place, t1 = reaching the second. lax (a recording: you said you walked): any move
    of WALK_M between two spots."""
    out = []
    for run in _runs(rows):
        for g in _run_legs(run):
            if g['far'] < WALK_M or g['t1'] - g['t0'] > WALK_MAX_S:
                continue
            a, b = place(*g['a']['at'], boards, zones), place(*g['b']['at'], boards, zones)
            if not lax:
                if bare(a['text']) == bare(b['text']):
                    continue
                stay = lambda s: s['t1'] - s['t0'] >= SETTLE_S
                if g['far'] < WALK_FAR_M:
                    named = a['kind'] == b['kind'] == 'zone' or match_route(g['path'], routes)
                    if not (named and stay(g['a']) and stay(g['b'])):
                        continue
                if any(p['kind'] == 'between' and not stay(s) for p, s in ((a, g['a']), (b, g['b']))):
                    continue
            path = [[round(x, 2), round(y, 2)] for x, y in g['path']]
            out.append(dict(t0=g['t0'], t1=g['t1'], start=a['text'], end=b['text'], path=path, far=round(g['far'], 1),
                            n=len(path), boards=sorted({p['board'] for p in (a, b) if p['board']})))
    return out


def parts(rows, boards, zones, t0, t1, motion=None, routes=()):
    """The pieces, oldest first: a walk between two places (find_walks), a run of sure dots at
    about one place, or a board's own sensor saying moving while nobody was placed (one per
    board, joined within MERGE_S)."""
    rows = sorted(r for r in rows if t0 <= r[0] <= t1)
    out, cuts = [], []
    for w in find_walks(rows, boards, zones, routes):
        cuts.append((w['t0'], w['t1']))
        out.append(dict(t0=w['t0'], t1=w['t1'], kind='walk', at=w['end'], start=w['start'], end=w['end'],
                        fixes=max(w['n'], MIN_FIX), boards=w['boards'], path=w['path'], blip=False))
    segs, cur, k = [], None, 0
    for r in rows:
        if r[3] > RMAX:
            continue
        while k < len(cuts) and cuts[k][1] <= r[0]:            # past a walk: a new piece
            k, cur = k + 1, None
        if k < len(cuts) and cuts[k][0] < r[0] < cuts[k][1]:
            continue                                           # on the way
        if cur and r[0] - cur[-1][0] <= GAP_S:
            cur.append(r)
        else:
            cur = [r]
            segs.append(cur)
    for s in segs:
        pl = [place(r[1], r[2], boards, zones) for r in s]
        counts = {}
        for p in pl:
            counts[p['text']] = counts.get(p['text'], 0) + 1
        main = max(counts, key=counts.get)
        out.append(dict(t0=s[0][0], t1=s[-1][0], kind='stay', at=main, start=pl[0]['text'],
                        end=pl[-1]['text'], fixes=len(s), boards=sorted({p['board'] for p in pl if p['board']}),
                        path=[[round(r[1], 2), round(r[2], 2)] for r in s], blip=len(s) < MIN_FIX))
    out.sort(key=lambda v: v['t0'])
    dots = [(v['t0'], v['t1']) for v in out]
    by = {}
    for m0, m1, name in sorted(motion or []):
        if m1 < t0 or m0 > t1 or any(a - GAP_S <= m1 and m0 <= b + GAP_S for a, b in dots):
            continue                                           # a placed visit already tells it
        cur = by.get(name)
        if cur and m0 - cur['t1'] <= MERGE_S:
            cur['t1'] = max(cur['t1'], m1)
            cur['secs'] += m1 - m0
            continue
        cur = by[name] = dict(t0=m0, t1=m1, kind='sensor', at=name, start=name, end=name, fixes=0, boards=[name],
                              path=[], secs=m1 - m0)
        out.append(cur)
    for v in out:
        if v['kind'] == 'sensor':
            v['busy'] = v.pop('secs')
            v['blip'] = v['busy'] < SENSOR_MIN_S
    out.sort(key=lambda v: v['t0'])
    return out


def _part_text(v, zone_names):
    if v['kind'] == 'walk':
        return f"walked {bare(v['start'])} → {bare(v['end'])}"
    if v['kind'] == 'sensor':
        return f"motion at {v['at']}"
    return f"moving {'at ' if v['at'] in zone_names else ''}{v['at']}"


def _and(xs):
    return xs[0] if len(xs) == 1 else ', '.join(xs[:-1]) + ' and ' + xs[-1]


def build(rows, boards, zones, t0, t1, motion=None, show_all=False):
    """Stories, newest first: pieces less than EP_GAP_S apart become one, told in one line
    ('moving in Bed', 'walked Desk → Stairs', 'moving around Bed and Desk'), its pieces kept."""
    zone_names = {z.get('name') for z in zones}
    ps = [p for p in parts(rows, boards, zones, t0, t1, motion) if show_all or not p['blip']]
    groups = []
    for p in ps:
        if groups and p['t0'] - max(q['t1'] for q in groups[-1]) <= EP_GAP_S and p['t0'] - groups[-1][0]['t0'] < STORY_MAX_S:
            groups[-1].append(p)
        else:
            groups.append([p])
    out = []
    for g in groups:
        placed = [p for p in g if p['kind'] != 'sensor']
        secs = {}                                              # where the time went: short names, merged
        for p in placed:
            secs[bare(p['at'])] = secs.get(bare(p['at']), 0) + p['fixes']
        names = sorted(secs, key=lambda k: -secs[k])
        walks = [p for p in placed if p['kind'] == 'walk']
        if not placed:
            sens = []
            for p in g:
                if p['at'] not in sens:
                    sens.append(p['at'])
            text, kind = (f"motion at {_and(sens)}" if len(sens) <= 2
                          else f"motion at {sens[0]}, {sens[1]} and {len(sens) - 2} more"), 'sensor'
        elif walks and bare(walks[0]['start']) != bare(walks[-1]['end']) and len(walks) == len(placed):
            text, kind = f"walked {bare(walks[0]['start'])} → {bare(walks[-1]['end'])}", 'walk'
        elif len(names) == 1:
            text, kind = f"moving {'at' if names[0] in zone_names else 'by'} {names[0]}", 'stay'
        else:
            top = names[:2]
            text, kind = f"moving around {_and(top)}", 'around'
            if walks:
                last = walks[-1]
                text += f", then to {bare(last['end'])}" if placed[-1] is last and bare(last['end']) not in top else ''
        path = []
        for p in placed:
            path += p['path']
        out.append(dict(t0=g[0]['t0'], t1=max(p['t1'] for p in g), text=text, kind=kind,
                        walks=[dict(t0=w['t0'], text=f"{bare(w['start'])} → {bare(w['end'])}") for w in walks],
                        active_s=round(sum(p.get('busy', p['t1'] - p['t0'] + 1) for p in g)),
                        boards=sorted({b for p in g for b in p['boards']}), path=_thin(path),
                        parts=[dict(t0=p['t0'], t1=p['t1'], kind=p['kind'], text=_part_text(p, zone_names), blip=p['blip'])
                               for p in g]))
    out.sort(key=lambda v: v['t0'])
    # a night of twitches (a sleeper): runs of RUN_MIN+ own-sensor-only stories, nobody placed between
    # them, are one 'small movements now and then' line; each piece is still in its parts
    merged, run = [], []

    def flush():
        if len(run) >= RUN_MIN:
            names = []
            for v in run:
                for b in v['boards']:
                    if b not in names:
                        names.append(b)
            merged.append(dict(t0=run[0]['t0'], t1=run[-1]['t1'], kind='sensor', quiet=True,
                               text=f"small movements now and then ({len(run)} times)",
                               active_s=sum(v['active_s'] for v in run), boards=sorted(names), path=[],
                               parts=[dict(t0=v['t0'], t1=v['t1'], kind='sensor', text=v['text'], blip=False) for v in run]))
        else:
            merged.extend(run)
        run.clear()
    for v in out:
        if v['kind'] == 'sensor' and (not run or v['t0'] - run[-1]['t1'] <= RUN_GAP_S):
            run.append(v)
            continue
        flush()
        if v['kind'] == 'sensor':
            run.append(v)
        else:
            merged.append(v)
    flush()
    merged.sort(key=lambda v: -v['t0'])
    return merged


# ---------------------------------------------------------------- moments + named walks
def resample(path, n=ROUTE_N):
    """A path as n points evenly spaced along it (so two walks at different speeds compare)."""
    pts = [(float(p[0]), float(p[1])) for p in path]
    if len(pts) < 2:
        return pts * n if pts else []
    d = [0.0]
    for a, b in zip(pts, pts[1:]):
        d.append(d[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    if d[-1] <= 0:
        return [pts[0]] * n
    out, j = [], 0
    for i in range(n):
        s = d[-1] * i / (n - 1)
        while j < len(d) - 2 and d[j + 1] < s:
            j += 1
        f = 0.0 if d[j + 1] == d[j] else (s - d[j]) / (d[j + 1] - d[j])
        out.append((pts[j][0] + f * (pts[j + 1][0] - pts[j][0]), pts[j][1] + f * (pts[j + 1][1] - pts[j][1])))
    return out


def _length(path):
    return sum(_d(p, q) for p, q in zip(path, path[1:]))


def path_dist(a, b):
    """How far apart two walks are (m, mean over the path; same direction only), or None when
    their starts or ends are more than ROUTE_END_M apart (half the walk's length, for a short one)
    or they head different ways."""
    ra, rb = resample(a), resample(b)
    if not ra or not rb:
        return None
    u, v = (ra[-1][0] - ra[0][0], ra[-1][1] - ra[0][1]), (rb[-1][0] - rb[0][0], rb[-1][1] - rb[0][1])
    lu, lv = math.hypot(*u), math.hypot(*v)
    tol = min(ROUTE_END_M, max(lu, lv) / 2)
    if _d(ra[0], rb[0]) > tol or _d(ra[-1], rb[-1]) > tol or u[0] * v[0] + u[1] * v[1] < 0.5 * lu * lv:
        return None
    return sum(_d(p, q) for p, q in zip(ra, rb)) / len(ra)


def clean_example(path):
    """A stored example as the one walk in it: dict(ok, why, path, m). Old examples are whole
    recordings (standing still, several laps); the store keeps them, only the matching uses this."""
    pts = [(float(p[0]), float(p[1])) for p in path or []]
    no = lambda why: dict(ok=False, why=why, path=[list(p) for p in pts], m=0.0)
    if len(pts) < 2:
        return no('fewer than 2 position fixes')
    far, use = _d(pts[0], pts[-1]), None
    if far >= WALK_M and _length(pts) <= TIDY * far:
        use = clean_line(pts)
    else:
        stops = _spots([10.0 * i for i in range(len(pts))], pts)    # no times kept: order only
        legs = [g for g in _legs(stops) if _d(g[0]['at'], g[1]['at']) >= WALK_M]
        if not legs:
            return no('all fixes at one place' if far < WALK_M or len(stops) < 2 else 'fixes jump between two places')
        if len(legs) > 3:
            return no(f'{len(legs)} trips in one recording')
        s0, s1 = stops[0]['at'], stops[-1]['at']
        longest = max(_d(a['at'], b['at']) for a, b in legs)
        if len(legs) > 1 and _d(s0, s1) < max(WALK_M, longest / 2):
            return no('goes there and back')
        a, b = min(legs, key=lambda g: _d(g[0]['at'], s0) + _d(g[1]['at'], s1))
        use = clean_line([a['at'], *_medoid(pts[a['i1'] + 1:b['i0']]), b['at']])
    far = _d(use[0], use[-1])
    if far < WALK_M or _length(use) > MESSY * far:
        return no('path wanders')
    return dict(ok=True, why='', path=[[round(x, 2), round(y, 2)] for x, y in use], m=round(far, 1))


def route_report(r, nodes=()):
    """One named walk, ready to match: dict(id, name, ex, use, nots, warn). ex = every stored
    example with whether it is used and why not; use = the cleaned paths that are; warn = examples
    that go opposite ways, or to other places than the rest."""
    def clean(path):
        pts = [tuple(p) for p in path or []]
        return clean_example([p[1:] for p in off_lines([(0.0, *p) for p in pts], nodes)] if nodes else pts)
    ex = [clean(e) for e in r.get('examples') or []]
    ok = [i for i, e in enumerate(ex) if e['ok']]
    warn = []
    if ok:
        first = ex[ok[0]]['path']
        tol = lambda e: min(ROUTE_END_M, e['m'] / 2)
        back = [i for i in ok if _d(ex[i]['path'][0], first[-1]) <= tol(ex[i]) and _d(ex[i]['path'][-1], first[0]) <= tol(ex[i])]
        nums = lambda ii: ', '.join(str(i + 1) for i in ii)
        if back:
            same = [i for i in ok if i not in back]
            warn.append(f'Opposite directions: {nums(same)} against {nums(back)}. Direction counts: delete one set.')
        like = lambda p, q: path_dist(p, q) is not None or path_dist(p[::-1], q) is not None
        odd = [i for i in ok if len(ok) > 1 and not any(like(ex[i]['path'], ex[j]['path']) for j in ok if j != i)]
        if odd and len(odd) == len(ok):
            warn.append(f'No two examples follow the same route: {nums(odd)}.')
        elif odd:
            warn.append(f'Different route from the other examples: {nums(odd)}.')
    nots = [e['path'] for e in map(clean, r.get('nots') or []) if len(e['path']) > 1]
    return dict(id=r['id'], name=r['name'], ex=ex, use=[ex[i]['path'] for i in ok], nots=nots, warn=warn)


def match_route(path, routes):
    """The named walk this path is (dict(id, name, dist)), or None. routes: as stored, or ready
    (route_report). A route's usable examples teach it; its 'not' examples (walks you said
    weren't it) veto a match that lies closer to them."""
    best = None
    for r in routes or []:
        if 'use' not in r:
            r = route_report(r)
        ds = [d for d in (path_dist(path, e) for e in r['use']) if d is not None]
        if not ds or min(ds) > ROUTE_TOL_M:
            continue
        nots = [d for d in (path_dist(path, e) for e in r['nots']) if d is not None]
        if nots and min(nots) < min(ds):
            continue
        if best is None or min(ds) < best['dist']:
            best = dict(id=r['id'], name=r['name'], dist=round(min(ds), 2))
    return best


def moments(rows, boards, zones, t0, t1, routes=()):
    """The walks from one place to another, newest first: the big moments, lifted out of the
    stories. A walk you named (a route) carries its name. m = start to end in metres; fit = mean
    distance to the named walk's nearest example."""
    routes = [r if 'use' in r else route_report(r) for r in routes or []]
    ps = [p for p in parts(rows, boards, zones, t0, t1, routes=routes) if p['kind'] != 'sensor']
    out = []
    for i, p in enumerate(ps):
        a, b = bare(p['start']), bare(p['end'])
        if p['kind'] != 'walk' or p['blip'] or p['t1'] - p['t0'] > WALK_MAX_S:
            continue
        quiet = p['t0'] - ps[i - 1]['t1'] if i else None
        m = match_route(p['path'], routes)
        out.append(dict(t0=p['t0'], t1=p['t1'], start=a, end=b, text=f"walked {a} → {b}",
                        route=m['name'] if m else None, route_id=m['id'] if m else None, fit=m['dist'] if m else None,
                        m=round(_d(p['path'][0], p['path'][-1]), 1),
                        quiet_s=None if quiet is None else max(0, round(quiet)), boards=p['boards'],
                        path=_thin(p['path'], PATH_MAX)))
    out.sort(key=lambda v: -v['t0'])
    return out


def recorded(rows, boards, zones, t0, t1, routes=(), lines=0):
    """What a recording holds: dict(walks, dots, why). walks, oldest first, as moments (any move of
    WALK_M counts: you said you walked); why = the reason when there is none. lines = how many dots
    of the recording were line points."""
    rows = sorted(r for r in rows if t0 <= r[0] <= t1)
    routes = [r if 'use' in r else route_report(r) for r in routes or []]
    walks = find_walks(rows, boards, zones, routes, lax=True)
    if not walks and len(rows) >= 3 and _d(rows[0][1:3], rows[-1][1:3]) >= WALK_M and \
            _length([r[1:3] for r in rows]) <= MESSY * _d(rows[0][1:3], rows[-1][1:3]):
        a, b = rows[0], rows[-1]                               # too short to show two stays: the whole of it
        pa, pb = place(a[1], a[2], boards, zones), place(b[1], b[2], boards, zones)
        walks = [dict(t0=a[0], t1=b[0], start=pa['text'], end=pb['text'], far=_d(a[1:3], b[1:3]),
                      path=[[round(x, 2), round(y, 2)] for x, y in clean_line([r[1:3] for r in rows])])]
    out = []
    for w in walks:
        m = match_route(w['path'], routes)
        out.append(dict(t0=w['t0'], t1=w['t1'], start=bare(w['start']), end=bare(w['end']), m=round(w['far'], 1),
                        path=_thin(w['path'], PATH_MAX), boards=[], route=m['name'] if m else None,
                        route_id=m['id'] if m else None, fit=m['dist'] if m else None))
    why, secs = '', max(1, round(t1 - t0))
    if not out:
        if not boards:
            why = 'No boards are placed on the Map page, so no position can be computed.'
        elif not rows and lines:
            why = f'{lines} readings in {secs} s showed which line moved, but none gave a position. More boards near the route are needed.'
        elif not rows:
            why = f'No position fix in {secs} s. The links between boards may be off or weak: see Position data above.'
        elif len(rows) < 4:
            why = f"Only {len(rows)} position fix{'es' if len(rows) != 1 else ''} in {secs} s; a walk needs at least 4. Walk at a normal pace and pause 5 s at each end."
        else:
            wide = max(_d(p[1:3], rows[0][1:3]) for p in rows)
            at = [bare(place(p[1], p[2], boards, zones)['text']) for p in rows]
            main = max(set(at), key=at.count)
            why = (f'All {len(rows)} fixes were within {max(wide, 0.1):.1f} m, near {main}. Start and end must be at least {WALK_M:.0f} m apart.'
                   if wide < WALK_M else
                   f'{len(rows)} fixes, mostly near {main}: the others were single jumps, not a walk. Pause 5 s at each end.')
    return dict(walks=out, dots=len(rows), why=why)
