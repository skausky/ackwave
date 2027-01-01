"""Where people are, on the Pi: the Map page's tracker (web/map.js), in numpy.

The browser draws the tracking while a page is open; this runs all the time in
the dashboard, so zones, alerts and the people count work with no page open.
Same model and constants as map.js (keep them in step):

  every link reacts to a person at spot x by its sensitivity there (the
  Fresnel zone, the ends' antenna patterns), scaled by how much they move;
  person 1 is the spot that best explains every link's activity above its own
  idle level; what's left over may be person 2 (and 3), only if it explains
  the rest clearly better than noise would; each person keeps a Bayes filter.

Positions are metres from the hub (the Map's layout). A link end you didn't
place is spread over a few spots around where the map last put it (or over
its rough spot): unknown routers blur, they don't mislead.
"""
import math

import numpy as np

CELL = 0.25
SIG0, SIG1, MODEL_ERR = 0.45, 0.25, 1.2
MAX_PEOPLE, MULTI_GAIN, MULTI_LEFT, MULTI_SEP, KEEP_S = 3, 4.0, 1.5, 2.5, 1.5
# A person who stops walking is still there: held while the links still react the way someone at
# their spot makes them react (a matched filter against the links' noise, averaged over a few
# seconds: one step's test is too noisy), never started from weak evidence, at most HOLD_S
# without walking. KEEP_S after the last evidence they are gone.
WEAK, HOLD_S = 0.1, 300.0         # below WEAK everywhere: nobody there to hold
HOLD_Z, HOLD_A = 1.2, 0.3
CONFIRM, CAND_S = 2, 1.0          # a new person counts once found twice, the second time within CAND_S
                                  # (one link's spike is not a person)
SPEED, SPEED_STILL = 1.6, 0.3     # m/s a person may have moved: walking / while the links barely react
JUMP_P = 0.02                     # the chance a step's evidence is somewhere else entirely
MEAN_R = 1.2                      # the dot: the posterior's mean within this of its peak
BACK = 0.45                       # a board's back: 45 % of the amplitude (-7 dB)
G0, WG = 1.2, 1 / 1.5 ** 2
MAX_CELLS = 12000


class End:
    """A link end: a spot (metres), its height, and where it faces (radians or None)."""
    __slots__ = ('x', 'y', 'z', 'facing')

    def __init__(self, x, y, z=0.0, facing=None):
        self.x, self.y, self.z, self.facing = float(x), float(y), float(z), facing


def gain_at(e, px, py):
    """The end's antenna pattern towards (px, py): 1 ahead, BACK behind."""
    if e.facing is None:
        return np.ones_like(px)
    dx, dy = px - e.x, py - e.y
    c = np.cos(np.arctan2(dy, dx) - e.facing)
    g = BACK + (1 - BACK) * ((1 + c) / 2) ** 1.5
    return np.where(dx * dx + dy * dy < 0.09, 1.0, g)


def sensitivity(px, py, a, n, lam):
    """How much a person at (px, py) changes the a-n link (0..1): map.js sensitivity()."""
    d = math.dist((a.x, a.y, a.z), (n.x, n.y, n.z))
    hx, hy = n.x - a.x, n.y - a.y
    hh = hx * hx + hy * hy
    t = np.clip(((px - a.x) * hx + (py - a.y) * hy) / hh, 0, 1) if hh > 1e-6 else np.full_like(px, 0.5)
    pz = a.z + t * (n.z - a.z)
    d1 = np.sqrt((px - a.x) ** 2 + (py - a.y) ** 2 + (pz - a.z) ** 2)
    d2 = np.sqrt((px - n.x) ** 2 + (py - n.y) ** 2 + (pz - n.z) ** 2)
    zones = (d1 + d2 - d) / (lam / 2)
    along = 1 / (1 + 0.22 * zones)
    ga, gn = gain_at(a, px, py), gain_at(n, px, py)
    ends = 0.55 * np.maximum(np.exp(-d1 / 0.7) * ga, np.exp(-d2 / 0.7) * gn)
    return np.minimum(1.0, along * along * ga * gn + ends)


def _blur(img, r):
    """Box blur of r cells, twice (about a Gaussian)."""
    if r < 1:
        return img
    n = 2 * r + 1
    for _ in range(2):
        for ax in (1, 0):                            # running sums: the same numbers as a convolution, ~20x sooner
            pad = [(0, 0), (0, 0)]
            pad[ax] = (r + 1, r)
            c = np.cumsum(np.pad(img, pad, mode='edge'), axis=ax)
            hi, lo = (c[:, n:], c[:, :-n]) if ax else (c[n:], c[:-n])
            img = np.maximum(0.0, (hi - lo) / n)
    return img


class Person:
    def __init__(self, pid, t):
        self.id, self.post, self.est, self.trail, self.seen = pid, None, None, [], t
        self.speed, self.heading = 0.0, None
        self.walked = t
        self.hits = 0
        self.hold = 4.0
        self.place, self._next, self._next_at = None, None, 0.0      # settle(): the board they are around

    AREA_M, PLACE_S = 4.0, 2.0

    def settle(self, boards, t):
        """place: the board this person is around (within AREA_M of it), or None when that isn't known. All the
        data backs: against a radar beside one board (2026-12-31) its area was lit 61 % of the time the radar
        saw movement and 8 % when it saw nobody, but how far the dot was from it said nothing. Another
        place counts once it lasted PLACE_S: half the flicker. boards: {key: (x, y)}."""
        e, k = self.est, None
        if e and not e.get('line') and (e.get('r') or 0) <= 6 and boards:
            d, b = min((math.dist((e['x'], e['y']), xy), b) for b, xy in boards.items())
            k = b if d <= self.AREA_M else None
        if k != self._next:
            self._next, self._next_at = k, t
        if k != self.place and (self.place is None or t - self._next_at >= self.PLACE_S):
            self.place = k

    def view(self):
        e = self.est or {}
        return dict(id=self.id, x=round(e.get('x', 0.0), 2), y=round(e.get('y', 0.0), 2), r=round(e.get('r', 0.0), 2),
                    speed=round(self.speed, 2), heading=None if self.heading is None else round(self.heading, 2),
                    place=None if e.get('line') else self.place,
                    **(dict(line=e['line']) if e.get('line') else {}))   # only which line is known: its two ends


SOLO_S = 3.0                      # s: boards that see movement this close together see the same one
SOLO_R = 5.3                      # m (17 ft): how far from the loudest board people were, two thirds of the time, when
                                  # two or more boards placed them (19 h of one house, 2026-12-18)
CLOUD_CS = 0.5                    # the likelihood as the page gets it: half-metre squares


def cloud(p, grid, model_err):
    """Where this person may be, for the radar: the posterior widened by the model's own
    measured error (so it never looks surer than the circle), as rows of digits
    0-9 (9 = the likeliest square) over the box that holds it. None without one, or
    when the dot was put on a line instead (web.py _line_fix)."""
    if p.post is None or grid is None or not p.est or p.est.get('by') == 'line':
        return None
    x0, y0, gw, gh, cs = grid
    if p.post.shape != (gh, gw):
        return None
    k = max(1, round(CLOUD_CS / cs))
    q = np.pad(p.post, ((0, -gh % k), (0, -gw % k)))
    q = q.reshape(q.shape[0] // k, k, q.shape[1] // k, k).sum((1, 3))
    c = k * cs
    pad = math.ceil(2 * model_err / c)
    q = np.pad(q, pad)
    ax = np.arange(-pad, pad + 1) * c
    g = np.exp(-(ax / max(0.3, model_err / 1.5)) ** 2 / 2)   # (68 % of a round blob lies within 1.5 sigma)
    q = np.apply_along_axis(np.convolve, 0, q, g, 'same')
    q = np.apply_along_axis(np.convolve, 1, q, g, 'same')
    d = np.rint(9 * q / q.max()).astype(int)
    ys, xs = np.nonzero(d)
    a, b, l, r = ys.min(), ys.max(), xs.min(), xs.max()
    return dict(x=round(x0 + (l - pad) * c, 2), y=round(y0 + (a - pad) * c, 2), cs=round(c, 3),
                rows=[''.join(map(str, row)) for row in d[a:b + 1, l:r + 1]])


class Tracker:
    """step(links, t) twice a second; links: [dict(key, ends=[(End, End), ...], level)]
    where level is the link's strength (0 quiet, 1 = its threshold) or None (no verdict)."""

    def __init__(self, lam=0.125):
        self.lam = lam
        self.base = {}                    # key -> idle level (the low envelope)
        self.base_at = None
        self.base_end = {}                # key -> its two ends: 'ap:0' is another router after a network switch
        self.people = []
        self.cands = []                   # new people not yet confirmed (CONFIRM)
        self.next_id = 0
        self.at = None
        self.grid = None
        self.saw, self.solo = {}, None    # _who()
        self.lines = {}                   # (board end, other end) -> when that line last reacted (_who)
        self.near = None                  # dict(key, t): the end the motion is at
        self.model_err = MODEL_ERR        # the circle's floor: the walk check's measured error once there is one
        self.cal = None                   # poscal.PosCal: the links' shapes corrected by the walk check's taps

    def excess(self, key, st, t):
        b = self.base.get(key)
        if b is None or st < b:
            b = st
        else:
            b += (st - b) * min(1.0, (t - (self.base_at or t)) / 60.0)
        self.base[key] = b
        return max(0.0, st - b) / max(0.3, 1 - b)

    OUTSIDE_WIN = 0.75               # outside the watched area must explain the links this much better

    def _your_side(self, obs, area, win=None):
        """Is this movement better explained outside the watched area (your own
        house, near the boards) than anywhere inside it? Then it isn't over there:
        the inside-only fit would squeeze it onto the near edge. A coarse grid over
        everything (1.5 m), one person, the same misfit as the fit below."""
        xs = [e.x for o in obs for pair in o['ends'] for e in pair]
        ys = [e.y for o in obs for pair in o['ends'] for e in pair]
        if not xs:
            return False
        cs = 1.5
        x0, y0 = math.floor(min(xs + [area['x']]) - 3), math.floor(min(ys + [area['y']]) - 3)
        x1, y1 = math.ceil(max(xs + [area['x'] + area['w']]) + 3), math.ceil(max(ys + [area['y'] + area['h']]) + 3)
        while ((x1 - x0) / cs) * ((y1 - y0) / cs) > MAX_CELLS:
            cs *= 1.5
        px = np.arange(x0 + cs / 2, x1, cs)
        py = np.arange(y0 + cs / 2, y1, cs)
        PX, PY = np.meshgrid(px, py)
        g = (x0, y0, len(px), len(py), cs)
        if getattr(self, '_w_grid', None) != g:
            self._w_grid, self._w_cache = g, {}
        rows = []
        for o in obs:
            sig = tuple((a.x, a.y, a.z, a.facing, n.x, n.y, n.z, n.facing) for a, n in o['ends'])
            hit = self._w_cache.get(o['key'])
            if hit is None or hit[0] != sig:
                hit = (sig, np.mean([sensitivity(PX, PY, a, n, self.lam) for a, n in o['ends']], axis=0).ravel())
                self._w_cache[o['key']] = hit
            rows.append(hit[1])
        S = np.stack(rows)
        act = np.array([o['a'] for o in obs])
        w = 1 / (SIG0 + SIG1 * act) ** 2
        num = G0 * WG + (w * act) @ S
        den = WG + (w[:, None] * S * S).sum(0)
        gg = np.maximum(0, num / den)
        R = (gg - G0) ** 2 * WG + (w[:, None] * (act[:, None] - gg[None, :] * S) ** 2).sum(0)
        inside = ((PX >= area['x']) & (PX <= area['x'] + area['w']) & (PY >= area['y']) & (PY <= area['y'] + area['h'])).ravel()
        if not inside.any() or inside.all():
            return False
        r_in, r_out = float(R[inside].min()), float(R[~inside].min())
        self.side_fit = dict(inside=round(r_in, 3), outside=round(r_out, 3))
        return r_out < (self.OUTSIDE_WIN if win is None else win) * r_in

    def step(self, links, t, area=None, tripwire=False):
        """area: the watched area (a zone {x, y, w, h}) or None: people are placed
        only inside it, and the router end is kept (map.js watchZone())."""
        if self.at is not None and t - self.at < 0.5:
            return False
        dt = min(5.0, t - self.at) if self.at is not None else 0.5
        self.at = t
        obs = []
        for ln in links:
            if ln.get('level') is None:
                continue
            ek = ln.get('end_keys')
            if self.base_end.setdefault(ln['key'], ek) != ek:    # another router: its idle level starts anew
                self.base.pop(ln['key'], None)
                self.base_end[ln['key']] = ek
            obs.append(dict(a=self.excess(ln['key'], ln['level'], t), ends=ln['ends'], key=ln['key'],
                            end_keys=ln.get('end_keys', ())))
        self.base_at = t
        self._who(obs, t)
        self._near(obs, t)
        if area is None:
            self._router_shared(obs)
        top = max((o['a'] for o in obs), default=0.0)
        active = len(obs) >= 2 and top >= 0.6
        self.people = [p for p in self.people if t - p.seen < KEEP_S and t - p.walked < HOLD_S]
        weak = len(obs) >= 2 and top >= WEAK and bool(self.people)
        if not active and not weak:
            return True
        if area is not None and active:
            boards = {o['key'].split('>')[0] for o in obs if o['a'] >= 0.6}
            side = self._your_side(obs, area, 1.1 if tripwire else self.OUTSIDE_WIN)
            if side and (tripwire or len(boards) >= 2):   # your side: a tripwire, or several boards agree
                self.outside_at = t
                self.people = [p for p in self.people if t - p.seen < KEEP_S / 2]
                return True
            if len(boards) < 2:                            # one board alone: somewhere along its wires, can't tell which end
                self.unclear_at = t
                self.unclear = sorted(o['key'] for o in obs if o['a'] >= 0.6)
                self.people = [p for p in self.people if t - p.seen < KEEP_S / 2]
                return True
        xs = [e.x for o in obs for pair in o['ends'] for e in pair] + [0.0]
        ys = [e.y for o in obs for pair in o['ends'] for e in pair] + [0.0]
        x0, y0 = math.floor(min(xs) - 2), math.floor(min(ys) - 2)
        x1, y1 = math.ceil(max(xs) + 2), math.ceil(max(ys) + 2)
        if area is not None:                              # people only in there
            x0, y0 = math.floor(area['x']), math.floor(area['y'])
            x1, y1 = math.ceil(area['x'] + area['w']), math.ceil(area['y'] + area['h'])
        cs = CELL
        gw, gh = math.ceil((x1 - x0) / cs), math.ceil((y1 - y0) / cs)
        while gw * gh > MAX_CELLS:
            cs *= 1.5
            gw, gh = math.ceil((x1 - x0) / cs), math.ceil((y1 - y0) / cs)
        g = (x0, y0, gw, gh, cs)
        if self.grid != g:
            self.grid = g
            for p in self.people + self.cands:
                p.post = None
        px = x0 + (np.arange(gw) + 0.5) * cs
        py = y0 + (np.arange(gh) + 0.5) * cs
        PX, PY = np.meshgrid(px, py)                       # (gh, gw)
        # each link's sensitivity grid, kept while its ends and the grid stay the same (map.js does the same)
        if getattr(self, '_s_grid', None) != g:
            self._s_grid, self._s_cache = g, {}

        def sens_of(o):
            sig = tuple((a.x, a.y, a.z, a.facing, n.x, n.y, n.z, n.facing) for a, n in o['ends']) + (self.cal.version if self.cal else 0,)
            hit = self._s_cache.get(o['key'])
            if hit is not None and hit[0] == sig:
                return hit[1]
            arr = np.mean([sensitivity(PX, PY, a, n, self.lam) for a, n in o['ends']], axis=0)
            if self.cal:
                arr = self.cal.correct(o['key'], PX, PY, arr)
            self._s_cache[o['key']] = (sig, arr)
            return arr
        S = np.stack([sens_of(o) for o in obs])
        S = S.reshape(len(obs), -1)                         # (K, N)
        w = np.array([1 / (SIG0 + SIG1 * o['a']) ** 2 for o in obs])
        act = np.array([o['a'] for o in obs])

        def fit_one(act):
            num = G0 * WG + (w * act) @ S
            den = WG + (w[:, None] * S * S).sum(0)
            gg = np.maximum(0, num / den)
            R = (gg - G0) ** 2 * WG + (w[:, None] * (act[:, None] - gg[None, :] * S) ** 2).sum(0)
            return R, gg

        def hold(p, act):
            """A still person stays while the links still react like someone at their spot."""
            if not p.est:
                return
            c = int(min(gw - 1, max(0, (p.est['x'] - x0) // cs)) + min(gh - 1, max(0, (p.est['y'] - y0) // cs)) * gw)
            sc = S[:, c]
            med = float(np.median(act))
            noise = max(0.03, 1.4826 * float(np.median(np.abs(act - med))))
            ac = act - med                                  # the links' shared noise floor out: a pattern, not a level
            z = float(ac @ sc) / (noise * max(1e-6, float(np.sqrt(sc @ sc))))
            p.hold = (1 - HOLD_A) * p.hold + HOLD_A * min(z, 6.0)
            if p.hold < HOLD_Z:
                return
            R, _ = fit_one(act)
            self._update(p, dict(R=R, Rmin=float(R.min())), t, dt, gw, gh, cs, x0, y0, still=True)

        self.cands = [c for c in self.cands if t - c.seen <= CAND_S]
        if not active:                                     # weak: each held person follows it a little
            for p in self.people:
                hold(p, act)
            self.people = [p for p in self.people if t - p.seen < KEEP_S]
            return True
        found = []
        for p in range(MAX_PEOPLE):
            if not (act >= 0.6).any():
                break
            R, Gc = fit_one(act)
            best = int(np.argmin(R))
            if p > 0 and (act.max() < MULTI_LEFT or (w * act * act).sum() - R[best] < MULTI_GAIN):
                break
            bx, by = x0 + (best % gw + 0.5) * cs, y0 + (best // gw + 0.5) * cs
            if any(math.hypot(f['x'] - bx, f['y'] - by) < MULTI_SEP for f in found):
                break
            found.append(dict(R=R, Rmin=float(R[best]), x=bx, y=by))
            act = np.maximum(0, act - Gc[best] * S[:, best])
        rest = act                                          # what nobody found explains: held people's
        used = set()
        for f in found:
            pk = int(np.argmin(f['R']))
            fx, fy = x0 + (pk % gw + 0.5) * cs, y0 + (pk // gw + 0.5) * cs
            bi, bd = -1, 1e9
            for i, tp in enumerate(self.people):
                if i in used or not tp.est:
                    continue
                dd = math.hypot(tp.est['x'] - fx, tp.est['y'] - fy)
                if dd < bd:
                    bi, bd = i, dd
            if bi < 0 or (bd > 3 and len(found) > len(self.people)):
                if len(self.people) >= MAX_PEOPLE:
                    continue
                c = min((c for c in self.cands if c.seen < t and c.est and math.hypot(c.est['x'] - fx, c.est['y'] - fy) < 3),
                        key=lambda c: math.hypot(c.est['x'] - fx, c.est['y'] - fy), default=None)
                if c is None:
                    c = Person(0, t)
                    self.cands.append(c)
                self._update(c, f, t, dt, gw, gh, cs, x0, y0)
                c.hits += 1
                if c.hits >= CONFIRM:                       # seen again: a person
                    self.cands.remove(c)
                    self.next_id += 1
                    c.id = self.next_id
                    self.people.append(c)
                    used.add(len(self.people) - 1)
                continue
            used.add(bi)
            self._update(self.people[bi], f, t, dt, gw, gh, cs, x0, y0)
        for i, p in enumerate(self.people):
            if i not in used:
                hold(p, rest)
        self.people = [p for i, p in enumerate(self.people) if i in used or t - p.seen < KEEP_S]
        self.people.sort(key=lambda p: p.id)
        return True

    def _update(self, p, f, t, dt, gw, gh, cs, x0, y0, still=False):
        like = np.exp(-(f['R'] - f['Rmin']) / 2).reshape(gh, gw)
        if p.post is not None and p.post.shape == like.shape:
            prior = _blur(p.post, max(1, round((SPEED_STILL if still else SPEED) * dt / cs)))
            prior = prior / prior.sum()
            post = like * ((1 - JUMP_P) * prior + JUMP_P / like.size)
        else:
            post = like
        post = post / post.sum()
        if not still:
            p.walked = t
            p.hold = 4.0                                    # just found: plenty of evidence
        sm = _blur(post, max(1, round(0.5 / cs)))
        bj, bi = np.unravel_index(int(np.argmax(sm)), sm.shape)
        mx, my = x0 + (bi + 0.5) * cs, y0 + (bj + 0.5) * cs
        PX, PY = np.meshgrid(x0 + (np.arange(gw) + 0.5) * cs, y0 + (np.arange(gh) + 0.5) * cs)
        near = np.hypot(PX - mx, PY - my) <= MEAN_R          # the peak's own hill: its mean, not one cell
        wsum = float(post[near].sum())
        sx, sy = (float((post * PX)[near].sum() / wsum), float((post * PY)[near].sum() / wsum)) if wsum > 0 else (mx, my)
        dist = np.hypot(PX - sx, PY - sy).ravel()
        pp = post.ravel()
        order = np.argsort(dist)
        cum = np.cumsum(pp[order])
        r68 = float(dist[order][min(len(cum) - 1, int(np.searchsorted(cum, 0.68)))])
        p.post = post
        p.est = dict(x=sx, y=sy, r=math.hypot(max(cs, r68), self.model_err))
        p.seen = t
        p.trail.append((sx, sy, t))
        p.trail = [q for q in p.trail if t - q[2] <= 12]
        back = next((q for q in p.trail if t - q[2] <= 2.2), None)
        if back and t - back[2] >= 0.9:
            dx, dy = sx - back[0], sy - back[1]
            sp = math.hypot(dx, dy) / (t - back[2])
            p.speed = 0.6 * p.speed + 0.4 * min(sp, 4.0)
            if math.hypot(dx, dy) > 0.4:
                p.heading = math.atan2(dy, dx)

    def _who(self, obs, t):
        """solo: the board that alone has seen the movement of the last SOLO_S seconds, else None.
        All its lines end at it, so they can't tell where around it someone is. Nothing new seen
        (a person held still): as it was."""
        for o in obs:
            if o['a'] >= 0.6:
                if len(o.get('end_keys') or ()) == 2:
                    self.lines[tuple(o['end_keys'])] = t
                self.saw[o['key'].split('>')[0] if '>' in o['key'] else 'hub'] = t
        self.saw = {b: at for b, at in self.saw.items() if t - at <= SOLO_S}
        self.lines = {k: at for k, at in self.lines.items() if t - at <= SOLO_S}
        if self.saw:
            self.solo = next(iter(self.saw)) if len(self.saw) == 1 else None

    def over_there(self, ends):
        """Movement on the far side: ends = the routers and devices in the watched zone. Returns
        (the far end it is by or None, the boards that see it, their far ends), or None.
        By an end: two or more boards react on their lines to it and nothing of your side does, or it
        is the one hot end (_near). Otherwise, when only lines into the zone react: somewhere along
        them, in the zone or on the way, for next to a board its other lines would react too."""
        far = {k: at for k, at in self.lines.items() if k[1] in ends and k[0] not in ends}
        if not far:
            return None
        by = {}
        for b, e in far:
            by.setdefault(e, set()).add(b)
        near = self.near['key'] if self.near else None
        if near in by:
            return near, sorted(by[near]), [near]
        if len(far) < len(self.lines):
            return None
        e = max(sorted(by), key=lambda k: len(by[k]))
        boards = sorted({b for b, _e in far})
        return (e, sorted(by[e]), [e]) if len(by[e]) >= 2 else (None, boards, sorted(by))

    @staticmethod
    def _router_shared(obs):
        """map.js routerShared(): what every link to one router shares at once is that
        router's end (someone there, or the router itself): taken out before people
        are placed. Needs links from two or more boards to that router."""
        by = {}
        for o in obs:
            ek = o.get('end_keys') or ()
            if len(ek) == 2 and str(ek[1]).startswith('r:'):
                by.setdefault(ek[1], []).append(o)
        for g in by.values():
            if len({o['end_keys'][0] for o in g}) < 2:
                continue
            shared = min(o['a'] for o in g)
            if shared > 0:
                for o in g:
                    o['a'] = max(0.0, o['a'] - shared)

    def _near(self, obs, t):
        """map.js nearEnd(): the end whose links react much more than the rest."""
        ends = {}
        for o in obs:
            for k in o['end_keys']:
                e = ends.setdefault(k, [0.0, 0, 0])
                e[0] += o['a']
                e[1] += 1
                e[2] += o['a'] >= 0.6
        total = sum(o['a'] for o in obs)
        best = None
        for k, (sm, n, hot) in ends.items():
            if n < 2:
                continue
            inside = sm / n
            rest = (total - sm) / (len(obs) - n) if len(obs) > n else 0.0
            if inside < 0.8 or hot / n < 0.67 or rest > 0.5 * inside:
                continue
            if best is None or inside - rest > best[1]:
                best = (k, inside - rest)
        if best:
            self.near = dict(key=best[0], t=t)
        elif self.near and t - self.near['t'] > 2.5:
            self.near = None


def in_zone(z, x, y):
    """A zone: a rectangle {x, y, w, h} (metres, the Map's layout)."""
    return z['x'] <= x <= z['x'] + z['w'] and z['y'] <= y <= z['y'] + z['h']


def locate_once(links, lam=0.125, cs=0.5):
    """One person's most likely spot from the links' levels at one moment (no
    filter, no idle levels): links = [(ends, level)], ends = [(End, End), ...].
    Returns (x, y) or None. Used to replay the walk check's taps."""
    links = [(e, a) for e, a in links if a is not None and e]
    if len(links) < 2 or max(a for _, a in links) < 0.3:
        return None
    xs = [p.x for e, _ in links for pair in e for p in pair] + [0.0]
    ys = [p.y for e, _ in links for pair in e for p in pair] + [0.0]
    x0, y0 = math.floor(min(xs) - 2), math.floor(min(ys) - 2)
    gw, gh = math.ceil((max(xs) + 2 - x0) / cs), math.ceil((max(ys) + 2 - y0) / cs)
    while gw * gh > MAX_CELLS:
        cs *= 1.5
        gw, gh = math.ceil((max(xs) + 2 - x0) / cs), math.ceil((max(ys) + 2 - y0) / cs)
    PX, PY = np.meshgrid(x0 + (np.arange(gw) + 0.5) * cs, y0 + (np.arange(gh) + 0.5) * cs)
    S = np.stack([np.mean([sensitivity(PX, PY, a, n, lam) for a, n in e], axis=0).ravel() for e, _ in links])
    act = np.array([a for _, a in links])
    w = 1 / (SIG0 + SIG1 * act) ** 2
    num = G0 * WG + (w * act) @ S
    den = WG + (w[:, None] * S * S).sum(0)
    gg = np.maximum(0, num / den)
    R = (gg - G0) ** 2 * WG + (w[:, None] * (act[:, None] - gg[None, :] * S) ** 2).sum(0)
    c = int(np.argmin(R))
    return x0 + (c % gw + 0.5) * cs, y0 + (c // gw + 0.5) * cs
