"""Alert rules: what sets off the phone, the light and the boards' buzzer/LED.

One rule says which boards it watches, how many of them must see movement,
and where the movement must be, then what to do:

  boards   [] = any board, or a list ('hub', 'sat:<mac>')
  need     'any' | 'all' | a number (at least that many of them)
  where    'any'   movement anywhere on their wires
           'over'  away from the board: by the routers / devices, or between
           'yours' right by the board (most of its wires react together)
  sure     how sure the movement must be: 'possible' | 'likely' (default) | 'sure'
           (sensors.py's confidence: one link alone, or a blip grazing the
           threshold, is only 'possible' and no longer sets anything off).
           Even 'possible' needs a second board for a board that is only
           possible: a lone 'possible' blip on one board (one device link, at
           4 AM, nobody else moving) never sets anything off (2026-12-05).
  notify / light / buzz: what it does
  lines    instead of boards: the lines you picked, [[end a, end b], ...] (a board's
           line to a router or device, or between two boards: Hub - Stairs). It goes on
           when any of them sees movement (its own confirmed verdict); each start is one
           crossing (times: today's, Home's strip); boards / need / where / sure don't
           apply. (An older 'wire': [a, b] is read as one line.)
  near     with lines: None = anywhere along them, or one end every picked line shares:
           only movement near that end counts. Judged from the lines sharing that end
           (wires.py: most of its lines react), and made reliable three ways:
             - the moving line must say 'near that end' and not 'near both'
             - it must hold NEAR_S before it counts (one flicker never does)
             - near a router or device never counts while someone is right by one of
               your boards (TOL_S): walking up to a board lights its lines one by one,
               and 'near the router' used to fire along with 'near the board'

A board counts while it moves, and for TOL_S after (boards see the same person
a moment apart, so 'all 3' works when they fire 2 s apart). A rule stays on
for HOLD_S after its condition ends, so one walk is one alert, not ten.

Where, per board: 'yours' (most of its own wires react), 'over' (a router or
device it reaches is hot: most wires to that far end react), or unclear (its
own verdict alone, one wire, or a wire lit along its length): unclear counts
only for 'any'. 'By your boards' wins across the house: an 'over' rule waits
SETTLE_S and never fires while any board saw movement right by it (TOL_S),
because walking up to your own boards lights one wire first, a moment before
the rest (seen 11-27: both 'your house' and 'the watched house' fired).

Every rule is judged the same way for every board: there is no 'this only
reaches the hub'. The boards' moving / near-me states come from the dashboard
(board verdict + wires.py), one source for the page and the alerts alike.
"""
import re
import time

import sounds

TOL_S = 3.0
SETTLE_S = 2.0             # an 'over' rule's condition must hold this long (time for 'yours' to show)
HOLD_S = 2.0                # the light (off after) and the phone (quiet time) wait on top of this
MAX_RULES = 24              # alerts and tripwires together
WHERE = ('any', 'over', 'yours')
SURE = {'possible': 0.0, 'likely': 0.55, 'sure': 0.8}   # the confidence each needs (sensors.grade)
KEY_RE = re.compile(r'^(hub|sat:[0-9a-f]{2}(:[0-9a-f]{2}){5})$')
END_RE = re.compile(r'^(hub|(sat:|r:)?[0-9a-f]{2}(:[0-9a-f]{2}){5})$')   # a line's end: board, router or device
MAX_TIMES = 300             # a line alert's crossings kept per day (Home's strip)
MAX_LINES = 16
NEAR_S = 2.0                # 'near an end' must hold this long


def wire_key(a, b):
    """One line, either way round."""
    return '|'.join(sorted((a, b)))


def clean_rule(r, n=0):
    """A rule from the page, checked; raises ValueError."""
    if not isinstance(r, dict):
        raise ValueError('not a rule')
    boards = r.get('boards', [])
    if not isinstance(boards, list) or len(boards) > 17 or not all(isinstance(b, str) and KEY_RE.match(b.lower()) for b in boards):
        raise ValueError('bad boards')
    need = r.get('need', 'any')
    if need not in ('any', 'all') and not (isinstance(need, int) and not isinstance(need, bool) and 1 <= need <= 17):
        raise ValueError('bad need')
    where = r.get('where', 'any')
    if where not in WHERE:
        raise ValueError('bad where')
    name = r.get('name', '')
    if not isinstance(name, str) or len(name) > 40:
        raise ValueError('bad name')
    sure = r.get('sure', 'likely')
    if sure not in SURE:
        raise ValueError('bad sure')
    rid = r.get('id') or f'r{n}{int(time.time() * 1000) % 100000}'
    if not isinstance(rid, str) or not re.fullmatch(r'[a-z0-9]{1,16}', rid):
        raise ValueError('bad id')
    lines = r.get('lines')
    if lines is None and r.get('wire') is not None:      # an older single-line alert
        lines = [r.get('wire')]
    if lines is not None:
        if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
            raise ValueError('bad lines')
        out = set()
        for ln in lines:
            if not (isinstance(ln, list) and len(ln) == 2 and all(isinstance(e, str) and END_RE.match(e.lower()) for e in ln)
                    and ln[0].lower() != ln[1].lower()):
                raise ValueError('bad line')
            out.add(tuple(sorted(e.lower() for e in ln)))
        near = r.get('near')
        if near is not None:
            if not isinstance(near, str) or not all(near.lower() in ln for ln in out):
                raise ValueError('near must be an end of every line')
            near = near.lower()
        return dict(id=rid, name=name.strip() or 'Line alert', lines=sorted(list(x) for x in out), near=near, boards=[],
                    need='any', where='any', sure='likely', notify=bool(r.get('notify')), light=bool(r.get('light')),
                    buzz=bool(r.get('buzz')), on=bool(r.get('on', True)), **sounds.clean_action(r))
    return dict(id=rid, name=name.strip() or 'Alert', boards=sorted({b.lower() for b in boards}), need=need,
                where=where, sure=sure, notify=bool(r.get('notify')), light=bool(r.get('light')), buzz=bool(r.get('buzz')),
                on=bool(r.get('on', True)), **sounds.clean_action(r))


def migrate(cfg, zones):
    """The first rule, from the old settings (house rule, boards left out,
    zones that notified or switched the light), so nothing changes by surprise.
    Phone and light are ticked: whether they are set up (Settings) decides, as
    before, so setting the light up later needs no second trip here."""
    off = set(cfg.get('house_off') or [])
    boards = [] if not off else sorted(({'hub'} | {'sat:' + m for m in cfg.get('paired') or []})
                                       - {('hub' if k == 'board' else 'sat:' + k) for k in off})
    over = any(z.get('watch') and (z.get('notify') or z.get('light')) for z in zones or [])
    return [clean_rule(dict(id='r1', name='Movement' + (' over there' if over else ''), boards=boards,
                            need=2 if cfg.get('house_rule') == 'two' else 'any', where='over' if over else 'any',
                            notify=True, light=True, buzz=True,
                            sure='possible' if cfg.get('alerts') else 'likely'))]   # ticked device links fired alone


class Triggers:
    def __init__(self, rules=None):
        self.rules = list(rules or [])
        self.seen = {}                 # (board, where) -> last time it counted
        self.where_seen = {}           # board -> where its last movement was ('yours' / 'over' / None), for the log
        self.state = {}                # rule id -> dict(on, since, until, boards, pend)
        self.yours_at = -1e9           # the last time any board saw movement right by it
        self.hist = {}                 # rule id -> dict(day, n, secs, last_start, last_end): Home's places
        self.changed = False           # a rule started or ended since the caller last looked (to save hist)
        self.board_hot_at = -1e9       # the last time one of your boards was 'hot' (most of its lines reacting)

    @staticmethod
    def _date(t):
        return time.strftime('%Y-%m-%d', time.localtime(t))

    def _h(self, rid, now):
        """This rule's history, today's counts reset when the day changed."""
        h = self.hist.setdefault(rid, dict(day=self._date(now), n=0, secs=0.0, last_start=None, last_end=None, times=[]))
        if h['day'] != self._date(now):
            h.update(day=self._date(now), n=0, secs=0.0, times=[])
        return h

    def _ended(self, rid, st, now):
        h = self._h(rid, now)
        if st['since'] is not None:
            day0 = time.mktime(time.strptime(h['day'], '%Y-%m-%d'))   # only today's part counts
            h['secs'] += max(0.0, now - max(st['since'], day0))
        h['last_end'] = now
        self.changed = True

    def history(self):
        """Today's counts for the alerts that still exist (a deleted alert's are dropped,
        so the file doesn't keep every alert ever made: 25 of 27 entries were, 2026-12-09)."""
        ids = {r['id'] for r in self.rules or []}
        return {k: dict(v, times=list(v.get('times') or [])) for k, v in self.hist.items() if not ids or k in ids}

    def load_history(self, d):
        """What history() gave (a file): kept only where it makes sense."""
        if not isinstance(d, dict):
            return
        for rid, h in d.items():
            try:
                self.hist[str(rid)] = dict(day=str(h['day']), n=int(h['n']), secs=float(h['secs']),
                                           last_start=None if h.get('last_start') is None else float(h['last_start']),
                                           last_end=None if h.get('last_end') is None else float(h['last_end']),
                                           times=[round(float(t), 1) for t in (h.get('times') or [])][-MAX_TIMES:])
            except (KeyError, TypeError, ValueError):
                continue

    def update(self, boards, now, wires=None, hot=None):
        """boards: {key: dict(moving, near_me, where, conf)} for every board heard now (conf 0..1,
        how sure its movement is; missing = sure; where 'yours' / 'over' / None = unclear; missing:
        from near_me alone). wires: {wire_key(a, b): dict(on: True moving / False / None not
        answering, near: the end it's near or None)} (or just the bool) for the line alerts;
        hot: the board ends hot now (most of their lines reacting).
        Returns [(rule, started: bool)] for the rules that are on."""
        wires = {k: (v if isinstance(v, dict) else dict(on=v, near=None)) for k, v in (wires or {}).items()}
        if hot:
            self.board_hot_at = now
        for k, b in boards.items():
            if b.get('moving'):
                self.seen[(k, 'moving')] = now
                where = b['where'] if 'where' in b else ('yours' if b.get('near_me') else 'over')
                self.where_seen[k] = where if where in ('yours', 'over') else None
                if where == 'yours':
                    self.yours_at = now
                c = b.get('conf', 1.0)
                for g, need in SURE.items():
                    if c >= need:
                        self.seen[(k, 'any', g)] = now
                        if where in ('yours', 'over'):
                            self.seen[(k, where, g)] = now
        out = []
        for r in self.rules:
            st = self.state.setdefault(r['id'], dict(on=False, since=None, until=0.0, boards=[], pend=None))
            if not r['on']:
                if st['on']:
                    self._ended(r['id'], st, now)
                st.update(on=False, boards=[])
                continue
            if r.get('lines'):                 # a line alert: the lines picked
                moving = [ln for ln in r['lines'] if (wires.get(wire_key(*ln)) or {}).get('on') is True]
                ok = bool(moving)
                if ok and r.get('near'):
                    e = r['near']
                    ok = any((wires.get(wire_key(*ln)) or {}).get('near') == e for ln in moving)
                    if not (e == 'hub' or e.startswith('sat:')) and now - self.board_hot_at <= TOL_S:
                        ok = False             # someone right by one of your boards: not 'near the router'
                    if ok and not st['on']:    # held NEAR_S first
                        st['pend'] = st.get('pend') if st.get('pend') is not None else now
                        ok = now - st['pend'] >= NEAR_S
                    elif not ok:
                        st['pend'] = None
                hit = sorted({e for ln in moving for e in ln if e == 'hub' or e.startswith('sat:')})
                self._step(r, st, ok, hit, now, out)
                continue
            watch = r['boards'] or sorted(boards)
            live = [k for k in watch if k in boards]
            g = r.get('sure', 'likely')
            hit = [k for k in live if now - self.seen.get((k, r['where'], g), -1e9) <= TOL_S]
            if g == 'possible':                # only possible on this board: counts if another board moves too
                hit = [k for k in hit if now - self.seen.get((k, r['where'], 'likely'), -1e9) <= TOL_S
                       or any(o != k and now - self.seen.get((o, 'moving'), -1e9) <= TOL_S for o in boards)]
            need = len(live) if r['need'] == 'all' else 1 if r['need'] == 'any' else r['need']
            ok = bool(live) and len(hit) >= max(1, need)
            if r['need'] == 'all' and r['boards'] and len(live) < len(r['boards']):
                ok = False                     # 'all' of a board that isn't heard: never
            if r['where'] == 'over':
                if now - self.yours_at <= TOL_S:
                    ok = False                 # someone right by your boards: that is your side
                if ok and not st['on']:        # held SETTLE_S first (the rest of the wires may join)
                    st['pend'] = st.get('pend') if st.get('pend') is not None else now
                    ok = now - st['pend'] >= SETTLE_S
                elif not ok:
                    st['pend'] = None
            self._step(r, st, ok, hit, now, out)
        return out

    def _step(self, r, st, ok, hit, now, out):
        started = False
        if ok:
            st['pend'] = None
            if not st['on']:
                st['since'], started = now, True
                h = self._h(r['id'], now)
                h['n'] += 1
                h['last_start'] = now
                h.setdefault('times', []).append(round(now, 1))
                del h['times'][:-MAX_TIMES]
                self.changed = True
            st.update(on=True, until=now + HOLD_S, boards=hit)
        elif st['on'] and now >= st['until']:
            self._ended(r['id'], st, now)
            st.update(on=False, boards=[])
        if st['on']:
            out.append((r, started))

    def view(self, now):
        """Each rule now, and today: how many times it went on, for how long in all
        (the one going on now included), when it last started and ended."""
        out = {}
        for r in self.rules:
            s = self.state.get(r['id'], dict(on=False, since=None, boards=[]))
            h = self._h(r['id'], now)
            secs = h['secs']
            if s['on'] and s['since'] is not None:
                day0 = time.mktime(time.strptime(h['day'], '%Y-%m-%d'))
                secs += max(0.0, now - max(s['since'], day0))
            out[r['id']] = dict(on=s['on'], since=s['since'], boards=s['boards'], n_today=h['n'],
                                secs_today=round(secs, 1), last_start=h['last_start'], last_end=h['last_end'],
                                times=list(h.get('times') or []) if r.get('lines') else None)
        return out
