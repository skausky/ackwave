"""Visits: History in words a person reads on a phone.

The tracker (track.py, on the Pi) places people once a second and logs it
(sessions/track.jsonl, rolled to .old at 40 MB). On 2026-12-08 its dot matched
where the user really was every time it showed, so History is built from it:

  10:03 - 10:47 AM   moving around Bed and Desk                   44 min
  10:45 AM           walked Desk -> Stairs                         56 s
  6:46 - 7:05 AM     motion at Stairs                              19 min

Dots (sure ones: within RMAX) that follow within GAP_S are one piece: at one
place, or a walk if it starts and ends at different places WALK_M apart. A
place is a zone drawn on the Map page (Bed, Desk...), else by / near a board,
else between two. A board's own sensor (what its buzzer follows) saying moving
while nobody was placed is a piece too, so nothing real is hidden. Pieces less
than EP_GAP_S apart are one story with one line of text; its pieces are kept
for the details. Blips (a few dots, a few seconds of one sensor) are left out
unless asked for.
"""
import json
import math
import os

RMAX = 3.0        # m: a dot this unsure is a haze, not a place
GAP_S = 30.0      # dots this close in time: one visit
MERGE_S = 300.0   # a board's own-sensor moments this close: one
MIN_FIX = 4       # fewer dots than this: a blip (hidden by default)
NEAR_M = 1.5      # this close to a board: 'by' it
FAR_M = 3.0       # this close: 'near' it; further: 'between' two
WALK_M = 2.0      # start and end this far apart (at different places): a walk
EP_GAP_S = 300.0  # pieces this close: one story ('moving around Bed and Desk')
SENSOR_MIN_S = 10.0  # a board's own sensor alone, shorter than this in all: a blip (a sleeper's twitches)
STORY_MAX_S = 1800.0  # a story starts again after this long, however busy
RUN_MIN = 3        # this many own-sensor-only stories in a row ...
RUN_GAP_S = 2700.0  # ... each less than this apart: one 'small movements now and then' line
PATH_MAX = 40     # points kept per visit for its little map
WALK_MAX_S = 600.0  # a walk longer than this is someone moving about, not a moment worth showing
ROUTE_N = 16      # points a path is resampled to when compared with a named walk
ROUTE_END_M = 2.0  # a named walk: its start and end each this close to one of its examples'...
ROUTE_TOL_M = 1.5  # ...and the whole path this close on average


class TrackIndex:
    """The tracking log's dots, (t, x, y, r) for the first sure person each second.
    The rolled .old file is read once (until it changes); the live file only from
    where the last read stopped."""

    def __init__(self, sessions_dir):
        self.dir = sessions_dir
        self.old = ((None, None), [])          # ((size, mtime), rows)
        self.live = dict(ino=None, pos=0, rows=[])

    @staticmethod
    def _rows(f, out):
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue                       # a half-written last line: read again next time
            ps = [p for p in (r.get('people') or []) if len(p) >= 3 and p[2] <= RMAX]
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


def parts(rows, boards, zones, t0, t1, motion=None):
    """The pieces, oldest first: a run of dots (one place, or a walk between two), or a board's
    own sensor saying moving while nobody was placed (one per board, joined within MERGE_S)."""
    rows = sorted(r for r in rows if t0 <= r[0] <= t1)
    segs, cur = [], None
    for r in rows:
        if cur and r[0] - cur[-1][0] <= GAP_S:
            cur.append(r)
        else:
            cur = [r]
            segs.append(cur)
    out = []
    for s in segs:
        pl = [place(r[1], r[2], boards, zones) for r in s]
        counts = {}
        for p in pl:
            counts[p['text']] = counts.get(p['text'], 0) + 1
        main = max(counts, key=counts.get)
        walk = bare(pl[0]['text']) != bare(pl[-1]['text']) and math.hypot(s[-1][1] - s[0][1], s[-1][2] - s[0][2]) >= WALK_M
        out.append(dict(t0=s[0][0], t1=s[-1][0], kind='walk' if walk else 'stay', at=main, start=pl[0]['text'],
                        end=pl[-1]['text'], fixes=len(s), boards=sorted({p['board'] for p in pl if p['board']}),
                        path=[[round(r[1], 2), round(r[2], 2)] for r in s], blip=len(s) < MIN_FIX))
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


def path_dist(a, b):
    """How far apart two walks are (m, mean over the path; same direction only), or None when
    their starts or ends are more than ROUTE_END_M apart."""
    ra, rb = resample(a), resample(b)
    if not ra or not rb:
        return None
    if math.hypot(ra[0][0] - rb[0][0], ra[0][1] - rb[0][1]) > ROUTE_END_M or \
            math.hypot(ra[-1][0] - rb[-1][0], ra[-1][1] - rb[-1][1]) > ROUTE_END_M:
        return None
    return sum(math.hypot(p[0] - q[0], p[1] - q[1]) for p, q in zip(ra, rb)) / len(ra)


def match_route(path, routes):
    """The named walk this path is (dict(id, name, dist)), or None. A route's examples teach it;
    its 'not' examples (walks you said weren't it) veto a match that lies closer to them."""
    best = None
    for r in routes or []:
        ds = [d for d in (path_dist(path, e) for e in r.get('examples') or []) if d is not None]
        if not ds or min(ds) > ROUTE_TOL_M:
            continue
        nots = [d for d in (path_dist(path, e) for e in r.get('nots') or []) if d is not None]
        if nots and min(nots) < min(ds):
            continue
        if best is None or min(ds) < best['dist']:
            best = dict(id=r['id'], name=r['name'], dist=round(min(ds), 2))
    return best


def moments(rows, boards, zones, t0, t1, routes=()):
    """The walks from one place to another, newest first: the big moments, lifted out of the
    stories. A walk you named (a route) carries its name."""
    ps = [p for p in parts(rows, boards, zones, t0, t1) if p['kind'] != 'sensor']
    out = []
    for i, p in enumerate(ps):
        a, b = bare(p['start']), bare(p['end'])
        if p['kind'] != 'walk' or p['blip'] or a == b or p['t1'] - p['t0'] > WALK_MAX_S:
            continue
        quiet = p['t0'] - ps[i - 1]['t1'] if i else None
        m = match_route(p['path'], routes)
        out.append(dict(t0=p['t0'], t1=p['t1'], start=a, end=b, text=f"walked {a} → {b}",
                        route=m['name'] if m else None, route_id=m['id'] if m else None,
                        quiet_s=None if quiet is None else round(quiet), boards=p['boards'],
                        path=_thin(p['path'], PATH_MAX)))
    out.sort(key=lambda v: -v['t0'])
    return out
