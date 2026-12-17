"""The daily brief and the check-ins, from the steadied sensor periods.

Both read sensors-YYYY-MM-DD.jsonl (sensors.py), likely and sure movement only.

Daily brief: last night (quiet from, day start, how often someone was up or
moving, the longest still stretch), today so far (active since, the busiest
sensor and hour, the amount of movement) and what deviates from this house's own
baseline: past days of the same weekday when there are enough, else weekdays or
weekend days, else every day it knows. Nothing is called a deviation with fewer
than MIN_DAYS days to compare with.

Check-ins: "no movement between 5:00 AM and 10:00 AM" and "nothing moved for 4 h
between 8:00 AM and 9:00 PM", for the house or one sensor. Each can be run over
the past days, so a sensible time can be picked before switching it on.

What it can't know: the boards sense movement. Quiet is not asleep, and one
person can't be told from another. A board that wasn't heard is 'no data', never
quiet: a check-in then says it can't tell, and the brief lists the gap. Holes
under BRIDGE_S (the hub busy for a moment) aren't gaps.

Days written before 2026-12-09 judged movement differently (they hold 'empty'
periods, movement was held 20 s): they are read, but never part of a baseline.
"""
import datetime
import json
import os
import re
import threading
import time
from statistics import median

import sensors

KEEP_DAYS = 35            # days of history read (five of each weekday)
BRIDGE_S = 60.0           # a hole in a board's periods shorter than this isn't missing coverage
DAY_H = 4                 # a day runs from 4 AM to 4 AM: a late evening belongs to its own day
BIN_S = 600
GAP_S = 180.0             # movements closer than this are one
STIR_S = 10.0             # less movement than this in one go is a stir (a sleeper turning), not movement
WIDE_GAP_S = 600.0        # up at night: pieces closer than this are one time up
UP_S = 30.0               # ... and it takes this much movement in all; a check-in counts nothing less either
START_S = 180.0           # the day starts with this much movement in one go
REST_MIN_S = 3 * 3600.0   # a night that stayed quiet for less than this never settled
MIN_DAYS = 5              # a baseline needs this many days
MIN_SAME = 4              # ... or this many of the same weekday
COVER = 0.05              # a board unheard for more than this share of a check-in's window: can't tell
COVER_DAY = 0.10          # ... of a day: not part of the baseline
BACK_DAYS = 14            # check-ins are run over this many past days
LATE_S = 3600.0           # a check-in found this late is still sent; later it isn't
SETTLE_S = 600.0          # after the dashboard starts: no check-in is judged
MAX_RULES = 6
KEY_RE = re.compile(r'house|hub|sat:(?:[0-9a-f]{2}:){5}[0-9a-f]{2}')
HM_RE = re.compile(r'([01]\d|2[0-3]):([0-5]\d)')
WDAY = ('Mondays', 'Tuesdays', 'Wednesdays', 'Thursdays', 'Fridays', 'Saturdays', 'Sundays')
# how much 10 minutes with this much movement speak for a resting house (first bound reached
# from above): log odds of 2-5 AM against 5-10 PM over 2026-12-09..16, rounded
REST_W = ((160, -2.0), (80, -1.0), (40, -0.3), (20, 0.3), (10, 0.8), (0, 1.0))


# ---------- times ----------
def date_of(t, from_h=0):
    """The local day of t; from_h=4: the day runs from 4 AM."""
    lt = time.localtime(t)
    d = datetime.date(lt.tm_year, lt.tm_mon, lt.tm_mday)
    return d - datetime.timedelta(days=1) if lt.tm_hour < from_h else d


def at(d, h, m=0):
    """Wall time of h:m on local day d (right across a clock change)."""
    return time.mktime((d.year, d.month, d.day, h, m, 0, 0, 0, -1))


def plus(d, n):
    return d + datetime.timedelta(days=n)


def span(s):
    m = int(round(s / 60))
    return f'{int(round(s))} s' if s < 60 else f'{m} min' if m < 60 else f'{m // 60} h {m % 60:02d} min'


def _join(iv, bridge=0.0):
    """Sorted intervals, those closer than bridge made one."""
    out = []
    for a, b in sorted(iv):
        if out and a - out[-1][1] <= bridge:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _holes(iv, a, b):
    """What [a, b] has outside the sorted intervals, holes over BRIDGE_S only."""
    out, t = [], a
    for x, y in iv:
        if y <= a:
            continue
        if x >= b:
            break
        if x - t > BRIDGE_S:
            out.append((t, x))
        t = max(t, y)
    if b - t > BRIDGE_S:
        out.append((t, b))
    return out


# ---------- the files ----------
class _Day:
    """One sensors file: movement and heard time per board, read as it grows."""
    def __init__(self):
        self.off = self.n = 0
        self.mv, self.heard, self.names = {}, {}, {}
        self.old = False                              # judged the older way ('empty' periods)

    def feed(self, raw):
        mv, heard = {}, {}
        for i, line in enumerate(raw.splitlines()):
            if i % 500 == 499:
                time.sleep(0.001)                     # the Pi's first read is megabytes: others get their turn
            try:
                e = json.loads(line)
                k, st, a, b = e['key'], e['state'], float(e['t0']), float(e['t1'])
            except (ValueError, KeyError, TypeError):
                continue
            if b < a or not isinstance(k, str):
                continue
            self.n += 1
            self.names[k] = (b, str(e.get('name') or k))
            if st == 'empty':
                self.old = True
            if st == 'moving' and e.get('grade') in ('sure', 'likely'):
                mv.setdefault(k, []).append((a, b, int(e.get('conf') or 0)))
            if st not in ('gone', 'weak', 'calibrating'):     # these can't say quiet
                heard.setdefault(k, []).append((a, b))
        for k, v in mv.items():                       # new lists: a view in use keeps its own
            self.mv[k] = sorted(self.mv.get(k, []) + v)
        for k, v in heard.items():
            self.heard[k] = _join(self.heard.get(k, []) + v, BRIDGE_S)


class Past:
    """The last KEEP_DAYS sensors files. A file is read once; later only what was added
    (a period that ends today is added to the file of the day it began)."""
    def __init__(self, folder):
        self.dir = folder
        self.days = {}                                # date -> _Day
        self.lock = threading.Lock()

    def view(self, now, live=()):
        """The periods up to now; live: SensorLog.view()['now'], the open ones."""
        with self.lock:
            if self.dir:
                first = plus(date_of(now), -KEEP_DAYS)
                for d in [d for d in self.days if d < first]:
                    del self.days[d]
                for i in range(KEEP_DAYS + 1):
                    self._read(plus(first, i))
            return View({d: (x.mv.copy(), x.heard.copy(), x.old, x.n, dict(x.names))
                         for d, x in self.days.items() if x.n}, now, live)

    def _read(self, d):
        p = os.path.join(self.dir, f'sensors-{d.isoformat()}.jsonl')
        try:
            size = os.path.getsize(p)
        except OSError:
            self.days.pop(d, None)
            return
        x = self.days.get(d)
        if x is None or size < x.off:                 # new, or replaced by a shorter one
            x = self.days[d] = _Day()
        if size == x.off:
            return
        try:
            with open(p, 'rb') as f:
                f.seek(x.off)
                raw = f.read()
        except OSError:
            return
        end = raw.rfind(b'\n') + 1                    # a line being written waits for its end
        x.feed(raw[:end].decode('utf-8', 'replace'))
        x.off += end


class View:
    """The periods as they stand at one moment."""
    def __init__(self, days, now, live=()):
        self.days, self.now = days, now
        self.live_mv, names, live_heard = {}, {}, {}
        for d in sorted(days):
            for k, tn in days[d][4].items():
                if k not in names or tn[0] >= names[k][0]:
                    names[k] = tn
        for e in live or ():
            k, a = e['key'], float(e['since'])
            names[k] = (now, e.get('name') or k)
            if a >= now:
                continue
            if e['state'] == 'moving' and e.get('grade') in ('sure', 'likely'):
                self.live_mv[k] = [(a, now, int(e.get('conf') or 0))]
            if e['state'] not in ('gone', 'weak', 'calibrating'):
                live_heard[k] = [(a, now)]
        self.names = {k: n for k, (_t, n) in names.items()}
        hd = {}
        for d in days:
            for k, v in days[d][1].items():
                hd.setdefault(k, []).extend(v)
        for k, v in live_heard.items():
            hd.setdefault(k, []).extend(v)
        self.heard = {k: _join(v, BRIDGE_S) for k, v in hd.items()}

    def sig(self, a, b):
        """Changes when the files behind [a, b] do."""
        d, last, out = plus(date_of(a), -1), date_of(b), []
        while d <= last:
            out.append(self.days[d][3] if d in self.days else 0)
            d = plus(d, 1)
        return tuple(out)

    def old(self, a, b):
        d, last = date_of(a), date_of(b)
        while d <= last:
            if d in self.days and self.days[d][2]:
                return True
            d = plus(d, 1)
        return False

    def moves(self, where, a, b):
        """[(t0, t1, conf, key)] of likely and sure movement inside [a, b], by start."""
        out, d, last = [], plus(date_of(a), -1), date_of(b)
        src = [self.live_mv]
        while d <= last:
            if d in self.days:
                src.append(self.days[d][0])
            d = plus(d, 1)
        for mv in src:
            for k in (mv if where == 'house' else (where,)):
                out += [(max(x, a), min(y, b), c, k) for x, y, c in mv.get(k, ()) if y > a and x < b]
        out.sort()
        return out

    def boards(self, where, a, b):
        """The boards that should have been heard in [a, b]: heard then, or in the two days before."""
        if where != 'house':
            return [where]
        return sorted(k for k, iv in self.heard.items() if any(y > a - 2 * 86400 and x < b for x, y in iv))

    def holes(self, key, a, b):
        return _holes(self.heard.get(key, ()), a, b)

    def dark(self, a, b):
        """When no board at all was heard."""
        return _holes(_join([i for iv in self.heard.values() for i in iv if i[1] > a and i[0] < b], BRIDGE_S), a, b)

    def unheard(self, where, a, b, share):
        """The boards without enough data in [a, b]: [(key, seconds, holes)]. No board at all: [(None, …)]."""
        ks = self.boards(where, a, b)
        if not ks:
            return [(None, b - a, [(a, b)])]
        out = []
        for k in ks:
            h = self.holes(k, a, b)
            s = sum(y - x for x, y in h)
            if s > share * (b - a):
                out.append((k, s, h))
        return out

    def name(self, k):
        return self.names.get(k, 'The sensors' if k is None else k)


def stretches(pieces, gap, least):
    """Pieces closer than gap made one; those with less movement than `least` seconds left out."""
    out = []
    for a, b, c, k in pieces:
        x = out[-1] if out else None
        if x and a - x['t1'] <= gap:
            x['secs'] += max(0.0, b - max(a, x['t1']))
            x['t1'] = max(x['t1'], b)
        else:
            x = dict(t0=a, t1=b, secs=b - a, by={}, conf=0)
            out.append(x)
        x['by'][k] = x['by'].get(k, 0.0) + b - a
        x['conf'] = max(x['conf'], c)
    return [x for x in out if x['secs'] >= least]


def chain(bouts, gap, least):
    """Stretches closer than gap made one. Built from bouts, so a few stirs don't join two."""
    out = []
    for x in bouts:
        if out and x['t0'] - out[-1]['t1'] <= gap:
            o = out[-1]
            o.update(t1=max(o['t1'], x['t1']), secs=o['secs'] + x['secs'], conf=max(o['conf'], x['conf']), parts=o['parts'] + [x])
            for k, s in x['by'].items():
                o['by'][k] = o['by'].get(k, 0.0) + s
        else:
            out.append(dict(x, by=dict(x['by']), parts=[x]))
    return [x for x in out if x['secs'] >= least]


def bins(pieces, a, n, size=BIN_S):
    """Seconds with movement (any board) in each of n bins from a."""
    s = [0.0] * n
    for x, y in _join([(p[0], p[1]) for p in pieces]):
        while x < y:
            i = int((x - a) // size)
            if i >= n:
                break
            e = min(y, a + (i + 1) * size)
            if i >= 0:
                s[i] += e - x
            x = e
    return s


# ---------- one night, one day ----------
def night(v, d, now):
    """The night before day d: 8 PM to noon. state: ok / unsettled / nodata."""
    a, b = at(plus(d, -1), 20), min(at(d, 12), now)
    out = dict(date=d.isoformat(), state='nodata', t0=a, t1=b, quiet=None, before=False, start=None, ups=[], longest=None, gaps=[])
    if b - a < 3600:
        return out
    dark = v.dark(a, b)
    out['gaps'] = [dict(name=v.name(k), secs=s, t0=h[0][0], t1=h[-1][1], n=len(h))
                   for k, s, h in v.unheard('house', a, b, 0.0) if s >= 600]
    if not v.boards('house', a, b) or sum(y - x for x, y in dark) > (b - a) / 2:
        return out
    ps = v.moves('house', a, b)
    n = int((b - a) // BIN_S)
    s = bins(ps, a, n)
    best, cur, st = (0.0, 0, 0), 0.0, 0               # the run of bins that speaks most for rest
    for i, x in enumerate(s):
        t = a + i * BIN_S
        blind = sum(max(0.0, min(y, t + BIN_S) - max(z, t)) for z, y in dark) > BIN_S / 2
        cur += 0.0 if blind else next(w for lo, w in REST_W if x >= lo)
        if cur <= 0:
            cur, st = 0.0, i + 1
        elif cur > best[0]:
            best = (cur, st, i + 1)
    r0, r1 = a + best[1] * BIN_S, a + best[2] * BIN_S
    bouts = stretches(ps, GAP_S, STIR_S)
    if r1 - r0 < REST_MIN_S:
        out['state'] = 'unsettled'
        out['longest'] = _longest(bouts, dark, a, b)
        return out
    # quiet from: the end of the last movement before an hour with hardly any
    ends = [x['t1'] for x in bouts if x['t1'] <= r0 + BIN_S][-1:] + [x['t1'] for x in bouts if r0 + BIN_S < x['t1'] <= r0 + REST_MIN_S]
    hour = lambda t: sum(y - x for x, y in _join([(max(p[0], t), min(p[1], t + 3600)) for p in ps if p[1] > t and p[0] < t + 3600]))
    quiet = next((t for t in ends if hour(t) < 60), ends[0] if ends else a)
    out.update(state='ok', quiet=quiet, before=not ends)
    # day start: the first real movement from 4 AM on, after a night's least rest; a slow
    # morning: the first movement after the rest ended
    m = max(quiet + REST_MIN_S, at(d, DAY_H))
    big = chain([x for x in bouts if x['t0'] >= m], WIDE_GAP_S, START_S)
    start = next((x['t0'] for x in big[0]['parts'] if x['secs'] >= UP_S), big[0]['t0']) if big else None
    if start is None and r1 < b - BIN_S:
        start = next((x['t0'] for x in bouts if x['t0'] >= max(m, r1 - BIN_S)), None)
    out['start'] = start
    end = start or b
    rest = [x for x in bouts if x['t0'] >= quiet and x['t1'] <= end]
    out['ups'] = chain(rest, WIDE_GAP_S, UP_S)
    out['longest'] = _longest(rest, dark, quiet, end)
    return out


def _longest(bouts, dark, a, b):
    """The longest stretch of [a, b] without movement, never across a time nobody was heard."""
    t, best = a, None
    for x, y in _join([(x['t0'], x['t1']) for x in bouts] + list(dark)) + [(b, b)]:
        if x - t > (best[1] - best[0] if best else 0):
            best = (t, x)
        t = max(t, y)
    return dict(t0=best[0], t1=best[1]) if best else None


def day(v, d, now):
    """Day d from 4 AM: movement per 10 minutes, the stretches, and whether it can be compared with."""
    a, end = at(d, DAY_H), at(plus(d, 1), DAY_H)
    b = min(end, now)
    ps = v.moves('house', a, b)
    n = max(1, round((end - a) / BIN_S))
    out = dict(date=d.isoformat(), wd=d.weekday(), t0=a, bins=bins(ps, a, n), bouts=[(x['t0'], x['t1']) for x in stretches(ps, GAP_S, STIR_S)],
               boards={}, why=None)
    for x, y, _c, k in ps:
        out['boards'][k] = out['boards'].get(k, 0.0) + y - x
    if v.old(a, b):
        out['why'] = 'movement was judged differently then'
    elif v.unheard('house', a, b, COVER_DAY):
        out['why'] = 'coverage gaps'
    return out


def like(rows, wd):
    """The past days to compare with, and what they are."""
    same = [r for r in rows if r['wd'] == wd]
    if len(same) >= MIN_SAME:
        return same, WDAY[wd]
    grp = [r for r in rows if (r['wd'] >= 5) == (wd >= 5)]
    if len(grp) >= MIN_DAYS:
        return grp, 'weekend days' if wd >= 5 else 'weekdays'
    return (rows, 'days') if len(rows) >= MIN_DAYS else ([], '')


def _odd(x, past, floor):
    """x is outside everything in past, and clearly: -1 / 0 / +1."""
    if len(past) < MIN_SAME:
        return 0
    m = median(past)
    far = max(floor, 3 * median([abs(p - m) for p in past]))
    return 1 if x > max(past) and x - m > far else -1 if x < min(past) and m - x > far else 0


# ---------- check-ins ----------
def clean_rule(r, i=0):
    """One check-in, every field checked. ValueError says what is wrong."""
    if not isinstance(r, dict) or r.get('kind') not in ('by', 'gap'):
        raise ValueError('bad check-in')
    a, b = r.get('from'), r.get('to')
    if not all(isinstance(x, str) and HM_RE.fullmatch(x) for x in (a, b)):
        raise ValueError('set both times')
    if a == b:
        raise ValueError('the two times are the same')
    w = str(r.get('where') or 'house').lower()
    if not KEY_RE.fullmatch(w):
        raise ValueError('unknown sensor')
    h = r.get('hours', 4)
    if isinstance(h, bool) or not isinstance(h, (int, float)) or h != int(h) or not 1 <= h <= 23:
        raise ValueError('hours: 1 to 23')
    out = {'id': r['id'] if isinstance(r.get('id'), str) and re.fullmatch(r'[a-z0-9]{1,12}', r['id']) else f'c{i}',
           'kind': r['kind'], 'on': r.get('on') is True, 'where': w, 'from': a, 'to': b, 'hours': int(h)}
    if r['kind'] == 'gap' and _minutes(b, a) < 60 * out['hours']:
        raise ValueError(f"the window is shorter than {out['hours']} h")
    return out


def clean_rules(rs):
    out, ids = [], set()
    for i, r in enumerate(rs[:MAX_RULES] if isinstance(rs, list) else []):
        try:
            c = clean_rule(r, i)
        except ValueError:
            continue
        if c['id'] not in ids:
            ids.add(c['id'])
            out.append(c)
    return out


def _minutes(hm, since='00:00'):
    f = lambda x: int(x[:2]) * 60 + int(x[3:])
    return (f(hm) - f(since)) % 1440 if since != '00:00' or hm != '00:00' else 0


def window(r, d):
    """The rule's window that begins on day d (it may end the next day)."""
    a = at(d, int(r['from'][:2]), int(r['from'][3:]))
    e = d if r['to'] > r['from'] else plus(d, 1)
    return a, at(e, int(r['to'][:2]), int(r['to'][3:]))


def judge(v, r, a, b, now):
    """The rule over its window [a, b] as known at now. Movement: UP_S or more in one go (a check-in
    that takes a sleeper's turning for someone up would stay silent when it matters).
      ok       movement was seen in time
      watching the window is open and nothing is due
      due      it tells (t: when)
      unknown  no movement seen, but a board wasn't heard: can't tell (who)
    first: the first movement; still: the longest still stretch so far; last: the last movement."""
    e = min(b, now)
    bouts = stretches(v.moves(r['where'], a, e), GAP_S, UP_S)
    out = dict(t0=a, t1=b, first=bouts[0]['t0'] if bouts else None, last=bouts[-1]['t1'] if bouts else None, t=None, still=0.0, who=[])
    who = lambda x, y: [dict(name=v.name(k), secs=round(s)) for k, s, _h in v.unheard(r['where'], x, y, COVER)]
    if r['kind'] == 'by':
        if bouts:
            return dict(out, state='ok')
        if now < b:
            return dict(out, state='watching', who=who(a, e) if e - a > 1800 else [])
        out['who'] = who(a, b)
        return dict(out, state='unknown' if out['who'] else 'due', t=b)
    need, t, blind = r['hours'] * 3600, a, []
    for x, y in [(x['t0'], x['t1']) for x in bouts] + [(e, e)]:
        if x - t >= need:
            miss = who(t, t + need)
            if not miss:
                return dict(out, state='due', t=t + need, still=x - t, last=t if t > a else None)
            blind = blind or miss
        out['still'] = max(out['still'], x - t)
        t = max(t, y)
    return dict(out, state='unknown' if blind else 'watching' if now < b else 'ok', who=blind)


def told_text(v, r, j):
    """What the phone gets: what was seen, nothing more."""
    where = 'the house' if r['where'] == 'house' else v.name(r['where'])
    f = sensors.fmt_clock
    if r['kind'] == 'by':
        return f"Check-in: no movement at {where}, {f(j['t0'])} to {f(j['t1'])}. Every sensor was heard."
    since = j['last'] or j['t0']
    return f"Check-in: no movement at {where} for {r['hours']} h (since {f(since)}). Every sensor was heard."


# ---------- together ----------
class Insights:
    def __init__(self, folder):
        self.past = Past(folder)
        self.lock = threading.Lock()
        self.memo = {}                                # finished nights, days and windows, until their files change

    def _done(self, v, what, a, b, f):
        """f() for a finished [a, b], worked out once."""
        sig = v.sig(a, b)
        got = self.memo.get(what)
        if got and got[0] == sig:
            return got[1]
        x = f()
        if b <= v.now:
            if len(self.memo) > 2000:
                self.memo.clear()
            self.memo[what] = (sig, x)
        return x

    def day(self, v, d):
        return self._done(v, ('day', d), at(d, DAY_H), at(plus(d, 1), DAY_H), lambda: day(v, d, v.now))

    def night(self, v, d):
        return self._done(v, ('night', d), at(plus(d, -1), 20), at(d, 12), lambda: night(v, d, v.now))

    def report(self, now, live=()):
        """The daily brief (GET /api/insights)."""
        with self.lock:
            v = self.past.view(now, live)
            d = date_of(now, DAY_H)
            n, t = self.night(v, d), self.day(v, d)
            first = min(v.days) if v.days else d
            rows = [self.day(v, plus(first, i)) for i in range((d - first).days)]
            good = [r for r in rows if not r['why']]
            base, kind = like(good, d.weekday())
            nights = {r['date']: self.night(v, datetime.date.fromisoformat(r['date'])) for r in rows + [t]}
            # a night counts when the evening before it was judged the same way too
            okn = [r for r in good if nights[r['date']]['state'] == 'ok'
                   and not v.old(nights[r['date']]['t0'], nights[r['date']]['t1'])]
            nbase, nkind = like(okn, d.weekday())
            out = dict(now=now, days=len(good), need=MIN_DAYS, weekday=WDAY[d.weekday()][:-1], date=d.isoformat(),
                       night=self._night_view(v, n), today=self._today(v, t, n, base, kind, now),
                       week=[self._week_row(r, nights[r['date']]) for r in rows[-7:]][::-1])
            out['deviations'] = self._deviations(v, n, nights, nbase, nkind, t, out['today'], base, kind, now)
            out['gaps'] = self._gaps(v, n, t, now)
            return out

    @staticmethod
    def _who(v, by):
        tot = sum(by.values()) or 1
        return [v.name(k) for k, s in sorted(by.items(), key=lambda x: -x[1]) if s / tot >= 0.2][:3]

    def _night_view(self, v, n):
        return dict(n, ups=[dict(t0=u['t0'], t1=u['t1'], secs=round(u['secs']), conf=u['conf'], who=self._who(v, u['by'])) for u in n['ups']])

    @staticmethod
    def _week_row(r, n):
        return dict(date=r['date'], secs=round(sum(r['bins'])), why=r['why'], night=n['state'], quiet=n['quiet'], start=n['start'], ups=len(n['ups']))

    def _today(self, v, t, n, base, kind, now):
        a, done = t['t0'], int((now - t['t0']) // BIN_S)
        hours = [round(sum(t['bins'][i:i + 6])) for i in range(0, len(t['bins']), 6)]
        dark = v.dark(a, now)
        out = dict(t0=a, start=n['start'], secs=round(sum(t['bins'])), hours=hours, last=t['bouts'][-1][1] if t['bouts'] else None,
                   # an hour mostly without any sensor heard says nothing
                   blind=[i for i in range(len(hours)) if sum(max(0.0, min(y, a + (i + 1) * 3600) - max(x, a + i * 3600)) for x, y in dark) > 1800],
                   hour=None, place=None, usual=None)
        if max(hours) > 0:
            i = hours.index(max(hours))
            out['hour'] = dict(t0=a + i * 3600, secs=hours[i])
        # the busiest sensor, since the day started (a sleeper's turning doesn't choose it)
        by = {}
        for x, y, c, k in v.moves('house', n['start'] or a, now):
            g = by.setdefault(k, [0.0, 0])
            g[0] += y - x
            g[1] = max(g[1], c)
        if by:
            k = max(by, key=lambda q: by[q][0])
            out['place'] = dict(name=v.name(k), secs=round(by[k][0]), conf=by[k][1], share=round(100 * by[k][0] / sum(g[0] for g in by.values())))
        if base and done:
            past = [sum(r['bins'][:done]) for r in base]
            out['usual'] = dict(n=len(base), kind=kind, lo=round(min(past)), med=round(median(past)), hi=round(max(past)),
                                so_far=round(sum(t['bins'][:done])),
                                hours=[round(median([sum(r['bins'][i:i + 6]) for r in base])) for i in range(0, len(t['bins']), 6)])
        return out

    def _deviations(self, v, n, nights, nbase, nkind, t, today, base, kind, now):
        """At most three lines, the clearest first; each against enough days of the house's own."""
        f, out = sensors.fmt_clock, []
        past = [nights[r['date']] for r in nbase]
        tail = f'{len(nbase)} {nkind}'
        mid = lambda x: at(datetime.date.fromisoformat(x['date']), 0)      # times of a night, from its midnight
        clock = lambda s: f(mid(n) + s)
        if n['state'] == 'ok' and nbase:
            for key, word in (('quiet', 'Quiet'), ('start', 'Day start')):
                was = [p[key] - mid(p) for p in past if p[key]]
                if n[key] and (o := _odd(n[key] - mid(n), was, 2700)):
                    out.append((abs(n[key] - mid(n) - median(was)) / 3600, f"{word} {f(n[key])}: {'later' if o > 0 else 'earlier'} than on all {len(was)} {nkind} known "
                                f"(median {clock(median(was))}, range {clock(min(was))} to {clock(max(was))})"))
            was = [len(p['ups']) for p in past]
            if n['start'] and _odd(len(n['ups']), was, 2) > 0:
                out.append((len(n['ups']) - median(was), f"Up or moving {len(n['ups'])} times last night: median {median(was):g}, at most {max(was)} ({tail})"))
        elif n['state'] == 'unsettled' and len(nbase) >= MIN_DAYS:
            out.append((3.0, f"The house never settled last night: no {span(REST_MIN_S)} of rest; it did on {len(nbase)} {nkind} known"))
        u = today['usual']
        if u and u['med'] >= 600 and not self._blind(v, t['t0'], now):
            x = u['so_far']
            if (x > u['hi'] and x > 1.5 * u['med']) or (x < u['lo'] and x < 0.6 * u['med']):
                out.append((abs(x - u['med']) / u['med'] * 2, f"Movement by {f(now)}: {span(x)}, {'above' if x > u['med'] else 'below'} the baseline "
                            f"(median {span(u['med'])}, range {span(u['lo'])} to {span(u['hi'])}, {u['n']} {kind})"))
        if base and today['start'] and today['last'] and now - today['last'] >= 3600 and not self._blind(v, today['last'], now):
            still = now - today['last']
            was = [w for r in base if (w := self._still_by(r, nights[r['date']], now - t['t0'])) is not None]
            if len(was) >= MIN_SAME and still > 1.25 * max(was):
                out.append((still / max(max(was), 1800) * 2, f"No movement since {f(today['last'])} ({span(still)}): the longest by this hour was {span(max(was))} ({len(was)} {kind})"))
        out.sort(key=lambda x: -x[0])
        return [x for _s, x in out[:3]]

    @staticmethod
    def _blind(v, a, b):
        return bool(v.unheard('house', a, b, COVER_DAY))

    @staticmethod
    def _still_by(r, n, upto):
        """A past day's longest still stretch between its start and this time of day."""
        a, b = n['start'] or r['t0'], r['t0'] + upto
        if a >= b:
            return None
        t, best = a, 0.0
        for x, y in r['bouts']:
            if y <= a or x >= b:
                continue
            best, t = max(best, x - t), max(t, y)
        return max(best, b - t)

    @staticmethod
    def _gaps(v, n, t, now):
        """When a board wasn't heard (10 min or more), since 8 PM last evening: no data, not quiet."""
        f, a, out = sensors.fmt_clock, n['t0'], []
        for k in v.boards('house', a, now):
            h = [x for x in v.holes(k, a, now) if x[1] - x[0] >= 600]
            if h:
                x, y = max(h, key=lambda i: i[1] - i[0])
                out.append((sum(q - p for p, q in h), f"{v.name(k)}: not heard {f(x)} to {'now' if y >= now - 1 else f(y)} ({span(y - x)})"
                            + (f" and {len(h) - 1} more time{'s' if len(h) > 2 else ''}" if len(h) > 1 else '')))
        if not v.boards('house', a, now):
            return ['No sensor has been heard since yesterday evening']
        return [x for _s, x in sorted(out, key=lambda q: -q[0])]

    # ---------- check-ins ----------
    def _window_now(self, r, now):
        """The window to show and judge at now: the latest that has begun. Once it is over and its
        hour to tell has passed, it stays on show until the next begins."""
        d = date_of(now)
        a, b = window(r, d)
        return (d, a, b) if a <= now else (plus(d, -1), *window(r, plus(d, -1)))

    def due(self, rules, sent, now, live, started):
        """The check-ins to tell now: [(rule, day, text)]. Each once per window (sent: id -> day)."""
        if now - started < SETTLE_S:
            return []
        on = [r for r in rules if r['on']]
        if not on:
            return []
        out = []
        with self.lock:
            v = self.past.view(now, live)
            for r in on:
                d, a, b = self._window_now(r, now)
                if sent.get(r['id']) == d.isoformat() or now > b + LATE_S:
                    continue
                j = judge(v, r, a, b, now)
                # only while it still holds: nothing has moved since
                if j['state'] == 'due' and now - j['t'] <= LATE_S \
                        and not stretches(v.moves(r['where'], j['t'], now), GAP_S, UP_S):
                    out.append((r, d.isoformat(), told_text(v, r, j)))
        return out

    def back(self, v, r, d):
        """The rule over the BACK_DAYS windows before day d."""
        rows = []
        for i in range(1, BACK_DAYS + 1):
            x = plus(d, -i)
            a, b = window(r, x)
            if b > v.now:
                continue
            j = self._done(v, ('rule', r['kind'], r['where'], r['from'], r['to'], r['hours'], x), a, b,
                           lambda a=a, b=b: dict(judge(v, r, a, b, b), old=v.old(a, b)))
            st = 'old' if j['old'] else 'told' if j['state'] == 'due' else 'moved' if j['state'] == 'ok' else 'unknown'
            rows.append(dict(date=x.isoformat(), state=st, t=j['t'], first=j['first'], still=j['still']))
        known = [x for x in rows if x['state'] in ('told', 'moved')]
        told = [x for x in known if x['state'] == 'told']
        moved = [x for x in known if x['state'] == 'moved']
        out = dict(told=len(told), known=len(known), of=BACK_DAYS, dates=[x['date'] for x in told], rows=rows, hint='')
        if moved and r['kind'] == 'by':
            # the latest first movement, by the clock
            late = max(moved, key=lambda x: x['first'] - window(r, datetime.date.fromisoformat(x['date']))[0])
            out['hint'] = f"first movement after {self._hm(r['from'])} came by {sensors.fmt_clock(late['first'])} at the latest"
        elif moved:
            out['hint'] = f"longest still stretch in this window: {span(max(x['still'] for x in moved))}"
        return out

    @staticmethod
    def _hm(hm):
        return sensors.fmt_clock(at(datetime.date(2026, 1, 1), int(hm[:2]), int(hm[3:])))

    def checkins(self, rules, sent, now, live, started, blocked=None):
        """For the page: each rule, its state now in words, and what it would have done."""
        f, out = sensors.fmt_clock, []
        with self.lock:
            v = self.past.view(now, live)
            for r in rules:
                d, a, b = self._window_now(r, now)
                j = judge(v, r, a, b, now)
                st, day0 = j['state'], d.isoformat()
                who = ', '.join(f"{w['name']} {span(w['secs'])}" for w in j['who'])
                if not r['on']:
                    st, text = 'off', 'Off'
                elif sent.get(r['id']) == day0:
                    st, text = 'sent', f"Told your phone: no movement {'by ' + f(b) if r['kind'] == 'by' else f'for {r_h(r)}'}"
                elif now - started < SETTLE_S:
                    st, text = 'unknown', f"Can't tell yet: the dashboard started {span(now - started)} ago"
                elif st == 'unknown':
                    text = f"Can't tell: not heard in the window: {who}"
                elif st == 'ok':
                    text = f"Movement at {f(j['first'])}: nothing to tell" if r['kind'] == 'by' else f"Nothing to tell: longest still stretch {span(j['still'])}"
                elif st == 'due':
                    st = 'blocked' if (blocked or {}).get(r['id']) == day0 else 'due'
                    text = 'Due, but your phone settings hold it back' if st == 'blocked' else \
                        f"No movement {'by ' + f(b) if r['kind'] == 'by' else f'for {r_h(r)}'}: not sent" + ('' if now - j['t'] <= LATE_S else ' (found too late)')
                elif r['kind'] == 'by':
                    text = f"No movement yet since {f(a)}: tells your phone at {f(b)}" + (f" (not heard: {who})" if who else '')
                else:
                    t = j['last'] or a
                    text = f"Still since {f(t)}: tells your phone at {f(t + r['hours'] * 3600)}" if t + r['hours'] * 3600 <= b \
                        else f"Nothing to tell before {f(b)}"
                out.append(dict(r, state=st, text=text, date=day0, back=self.back(v, r, d if now < b else plus(d, 1))))
        return out

    def trial(self, r, now, live):
        """What a rule being edited would have done."""
        with self.lock:
            v = self.past.view(now, live)
            d, _a, b = self._window_now(r, now)
            return self.back(v, r, d if now < b else plus(d, 1))


def r_h(r):
    return f"{r['hours']} h"
