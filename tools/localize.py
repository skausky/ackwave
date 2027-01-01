"""Where a radio is, from how loudly the placed boards hear it (signal strength,
dBm), and how far off that is where the real spot is known.

Display and experiment only: nothing here changes a motion verdict.

The model (log-distance fading, the Map page's):
    dBm = P - 10 n log10(d) - lf * floors between + the board's facing gain
P: the target's level at 1 m (unknown, solved per spot with a soft prior);
n: how fast signal fades in this house and lf what a floor costs, both fitted
from the placed boards hearing each other (fit_env), never assumed.

solve() scores a grid of spots by the least-squares misfit of every board's
level, takes the best, and gives an error radius from how flat the misfit is
around it. check() locates every target whose real spot is known (each placed
board from the others, a router you placed at its real spot) and reports the
error in metres and each board's residual.
"""
import math

import numpy as np

FADE_N0, FLOOR_DB0 = 3.0, 10.0   # until fitted: indoor fading, a floor's loss
# What houses are like, before this one has said anything: (level at 1 m, fading, a floor) and how far a
# house strays from it. Four boards give six distances, too few to fit three numbers freely (fit_env).
ENV_PRIOR, ENV_SD, PAIR_VAR = (-38.0, 3.0, 6.0), (15.0, 0.5, 5.0), 72.0
SIGMA_DB = 6.0                   # a level's scatter indoors (walls, people, fading), until measured
SIGMA_MIN, SIGMA_MAX = 2.0, 10.0 # the measured scatter (the boards' pairs' rms) kept within these
SIGMA_P = 15.0                   # how far a target's power may be from typical
SIGMA_P_BOARD = 6.0              # a board sends like the others: its power is known better
BACK = 0.45                      # a board's back: 45 % of the amplitude (track.BACK)
STEP = 0.25                      # the grid (m)
PAD = 8.0                        # how far beyond the boards the grid reaches (m)
MAX_CELLS = 40000                # at most this many grid cells per target (the Pi solves dozens every 30 s)
CUT = 6.0                        # the region around the best spot: misfit within this of it (~95 %)
ALT_CUT = 3.0                    # a spot apart from it this close to the best is said as another answer
LINE_RATIO = 0.15                # boards this close to a line (thin / long spread) can't tell sides


def gain_db(a, px, py):
    """A board's antenna pattern towards (px, py) in dB: 0 ahead, about -7 behind."""
    f = a.get('facing')
    if f is None:
        return np.zeros_like(np.asarray(px, dtype=float))
    dx, dy = np.asarray(px, dtype=float) - a['x'], np.asarray(py, dtype=float) - a['y']
    c = np.cos(np.arctan2(dy, dx) - f)
    g = BACK + (1 - BACK) * ((1 + c) / 2) ** 1.5
    return np.where(dx * dx + dy * dy < 0.09, 0.0, 20 * np.log10(g))


def _z(a, floor_h, hub_floor):
    return ((a.get('floor') or hub_floor) - 1) * floor_h


def fit_env(anchors, hearings, floor_h=3.0, hub_floor=1, skip=()):
    """The house's fading from boards whose spots you know hearing each other:
    least squares for A (a board's level at 1 m), n and, when some pairs cross
    floors, lf. anchors: {key: dict(x, y, floor, facing)}; hearings: {target:
    [[observer, dBm], ...]}; skip: keys left out (the target of a check).
    Returns dict(A, n, lf, pairs, rms, measured_lf) or None (too few pairs)."""
    rows = []
    for t, obs in hearings.items():
        if t in skip or t not in anchors:
            continue
        ta = anchors[t]
        for by, dbm in obs:
            if by in skip or by not in anchors or by == t:
                continue
            a = anchors[by]
            d = math.dist((a['x'], a['y'], _z(a, floor_h, hub_floor)), (ta['x'], ta['y'], _z(ta, floor_h, hub_floor)))
            if d < 0.5:
                continue
            g = float(gain_db(a, ta['x'], ta['y'])) + float(gain_db(ta, a['x'], a['y']))
            fl = abs((a.get('floor') or hub_floor) - (ta.get('floor') or hub_floor))
            rows.append((dbm - g, d, fl))
    if len(rows) < 3 or len({round(d) for _r, d, _f in rows}) < 2:
        return None
    cross = sum(1 for *_x, fl in rows if fl) and len(rows) >= 4
    X = np.array([[1, -10 * math.log10(d)] + ([-fl] if cross else []) for _r, d, fl in rows])
    y = np.array([r + (0 if cross else FLOOR_DB0 * fl) for r, _d, fl in rows])
    # pulled towards what houses are like, less the more pairs there are. On the boards' own hidden
    # spots (three layouts, 2027-01-01) a free fit gave n = 1.8 to 2.7 by chance and placed them worse.
    k = X.shape[1]
    W = np.diag([1 / q ** 2 for q in ENV_SD[:k]])
    sol = np.linalg.solve(X.T @ X / PAIR_VAR + W, X.T @ y / PAIR_VAR + W @ np.array(ENV_PRIOR[:k]))
    n = float(min(5.0, max(1.6, sol[1])))
    lf = float(min(25.0, max(0.0, sol[2]))) if cross else FLOOR_DB0
    A = float(np.mean([r + 10 * n * math.log10(d) + lf * fl for r, d, fl in rows]))
    res = [r - (A - 10 * n * math.log10(d) - lf * fl) for r, d, fl in rows]
    return dict(A=A, n=n, lf=lf, pairs=len(rows), rms=float(np.sqrt(np.mean(np.square(res)))), measured_lf=bool(cross))


NEAR_M = 3.0                     # a device no box holds: this far outside the boards costs one sigma
POWER_MIN, POWER_PRIOR_N = 2, 2  # pinned devices before their loudness counts; what the old guess weighs against them
SIGMA_P_MIN = 4.0                # devices differ at least this much from each other


def learn_power(pins, anchors, hearings, env, floor_h=3.0, hub_floor=1):
    """How loud this house's devices are, from the ones you put at their real spot.
    A plug sends far weaker than a board; taken for a board it looks far away.
    pins: {key: dict(x, y, floor)}. Returns dict(p0, sigma, n) for solve(), or None
    (fewer than POWER_MIN pinned devices heard by two or more boards)."""
    if not env:
        return None
    got = []
    for k, t in pins.items():
        obs = [(anchors[by], v) for by, v in hearings.get(k, []) if by in anchors]
        if len(obs) < 2:
            continue
        ps = []
        for a, v in obs:
            d = math.dist((a['x'], a['y'], _z(a, floor_h, hub_floor)), (t['x'], t['y'], _z(t, floor_h, hub_floor)))
            fl = abs((a.get('floor') or hub_floor) - (t.get('floor') or hub_floor))
            ps.append(v + 10 * env['n'] * math.log10(max(0.5, d)) + env['lf'] * fl - float(gain_db(a, t['x'], t['y'])))
        got.append(float(np.mean(ps)))
    n = len(got)
    if n < POWER_MIN:
        return None
    m = float(np.mean(got))
    var = (float(np.sum((np.array(got) - m) ** 2)) + POWER_PRIOR_N * 8.0 ** 2) / (n - 1 + POWER_PRIOR_N)
    return dict(p0=round(m, 1), sigma=round(max(SIGMA_P_MIN, math.sqrt(var * (1 + 1 / n))), 1), n=n)


def _outside(anchors, PX, PY):
    """How far (m) each cell is outside the box around the boards (0 inside)."""
    xs, ys = [a['x'] for a in anchors], [a['y'] for a in anchors]
    dx = np.maximum(0, np.maximum(min(xs) - PX, PX - max(xs)))
    dy = np.maximum(0, np.maximum(min(ys) - PY, PY - max(ys)))
    return np.hypot(dx, dy)


INSIDE_MIN = 2                   # boards in a drawn house before levels place a device in it better than its middle does


def in_house(keys, key, area, inside):
    """A device in a drawn house with fewer than INSIDE_MIN boards in it: levels heard from outside
    place it worse than the middle of the house does, so it is shown there, the circle as wide as
    the house and the reason said. keys: every such device (side by side, not on one dot)."""
    i, n = sorted(keys).index(key), len(keys)
    a, r = 2 * math.pi * i / max(1, n), 0.0 if n < 2 else 0.12
    need = INSIDE_MIN - inside
    return dict(x=round(area['x'] + area['w'] * (0.5 + r * math.cos(a)), 2), y=round(area['y'] + area['h'] * (0.5 + r * math.sin(a)), 2),
                err_m=round(math.hypot(area['w'], area['h']) / 2, 2), resid={}, P=None, alt=None, vague=True,
                warn=[f"somewhere in this house, not known where: put {need} {'more ' if inside else ''}board{'s' if need > 1 else ''} inside it"
                      " (3 is better), or set the device to 'exactly here'"])


def _hull_contains(pts, x, y):
    """(x, y) inside the convex hull of pts (3 or more), with a little slack."""
    P = sorted(set(pts))
    if len(P) < 3:
        return False
    cross = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, hi = [], []
    for p in P:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(P):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], p) <= 0:
            hi.pop()
        hi.append(p)
    h = lo[:-1] + hi[:-1]
    if len(h) < 3:
        return False
    return all(cross(h[i], h[(i + 1) % len(h)], (x, y)) >= -0.5 for i in range(len(h)))


def geometry_warnings(anchors, x=None, y=None):
    """What the boards' layout can't tell: too few, in a line, the spot outside them."""
    pts = [(a['x'], a['y']) for a in anchors]
    out = []
    if len(pts) < 2:
        out.append('one board: only a distance, no direction')
    elif len(pts) == 2:
        out.append('two boards: it could be the mirror spot across their line')
    else:
        c = np.array(pts) - np.mean(pts, axis=0)
        sv = np.linalg.svd(c, compute_uv=False)
        if sv[0] > 0 and sv[-1] / sv[0] < LINE_RATIO:
            out.append('the boards are nearly in a line: sides of that line look alike')
        elif x is not None and not _hull_contains(pts, x, y):
            out.append('outside the boards: the distance is surer than the direction')
    return out


def solve(obs, env=None, floor_h=3.0, hub_floor=1, floor=None, p0=None, sigma_p=SIGMA_P, step=STEP, box=None, near=None):
    """One target from its levels: obs = [(anchor dict(key, x, y, floor, facing), dBm), ...].
    env: fit_env's answer (or the defaults); floor: the target's floor (None: the hub's);
    p0: its likely level at 1 m (None: the boards' own, env A); box: dict(x, y, w, h), the
    area it must be in (the house you drew around the router: far spots that fit by a
    louder power are ruled out); near: the boards it is most likely among (no box; else those that hear it): a spot
    outside them must fit better by its distance (NEAR_M), so a quiet device isn't put far off.
    Returns dict(x, y, err_m, resid {key: dB}, P, heard_by, warn) or None."""
    both = {}                                    # a pair heard both ways is one path: one reading, not two
    for k, (a, v) in enumerate((a, r) for a, r in obs if r is not None):
        both.setdefault(a.get('key', k), (a, []))[1].append(float(v))
    obs = [(a, sum(v) / len(v)) for a, v in both.values()]
    if not obs:
        return None
    n = env['n'] if env else FADE_N0
    lf = env['lf'] if env else FLOOR_DB0
    A = env['A'] if env else -40.0
    p0 = A if p0 is None else p0
    tf = floor or hub_floor
    xs, ys = [a['x'] for a, _r in obs], [a['y'] for a, _r in obs]
    span_x = box['w'] if box else max(xs) - min(xs) + 2 * PAD
    span_y = box['h'] if box else max(ys) - min(ys) + 2 * PAD
    step = max(step, math.sqrt(max(span_x * span_y, 0) / MAX_CELLS))   # a big area: a coarser grid, never a slow one
    if box:
        gx = np.arange(box['x'] + step / 2, box['x'] + box['w'], step)
        gy = np.arange(box['y'] + step / 2, box['y'] + box['h'], step)
    else:
        gx = np.arange(min(xs) - PAD, max(xs) + PAD + 1e-9, step)
        gy = np.arange(min(ys) - PAD, max(ys) + PAD + 1e-9, step)
    if not len(gx) or not len(gy):
        return None
    PX, PY = np.meshgrid(gx, gy)
    tz = (tf - 1) * floor_h
    sd = min(SIGMA_MAX, max(SIGMA_MIN, env['rms'])) if env and env.get('rms') is not None else SIGMA_DB
    wm, wp = 1 / sd ** 2, 1 / sigma_p ** 2       # this house's own scatter: the error radius means what it says
    L = []                                       # each board's loss to every spot (dB)
    for a, _r in obs:
        d = np.sqrt((PX - a['x']) ** 2 + (PY - a['y']) ** 2 + (tz - _z(a, floor_h, hub_floor)) ** 2)
        L.append(10 * n * np.log10(np.maximum(0.5, d)) + lf * abs(tf - (a.get('floor') or hub_floor)) - gain_db(a, PX, PY))
    R = np.array([r for _a, r in obs])[:, None, None]
    L = np.array(L)
    P = ((R + L).sum(0) * wm + p0 * wp) / (len(obs) * wm + wp)   # its power at each spot, solved
    J = ((R - (P[None] - L)) ** 2).sum(0) * wm + (P - p0) ** 2 * wp
    if not box:                                  # the boards that hear it, unless told: a radio is mostly among them
        near = near or [a for a, _r in obs]
        J = J + (_outside(near, PX, PY) / NEAR_M) ** 2
    i = np.unravel_index(np.argmin(J), J.shape)
    bx, by, jb = float(PX[i]), float(PY[i]), float(J[i])
    # a second region apart from the best one that fits nearly as well is said as such
    w = np.exp(-(J - jb) / 2)
    w /= w.sum()
    spread = float(np.sqrt((w * ((PX - bx) ** 2 + (PY - by) ** 2)).sum()))
    alt = None
    far = (J - jb < ALT_CUT) & ~_region(J - jb < CUT, i, grow=2)
    if far.any():
        j = np.unravel_index(np.argmin(np.where(far, J, np.inf)), J.shape)
        alt = [round(float(PX[j]), 2), round(float(PY[j]), 2)]
    res = {}
    for k, (a, r) in enumerate(obs):             # each board's misfit there (both directions averaged)
        res.setdefault(a.get('key', str(k)), []).append(r - float(P[i] - L[k][i]))
    resid = {k: round(float(np.mean(v)), 1) for k, v in res.items()}
    warn = geometry_warnings([a for a, _r in obs], bx, by)
    if box and any(w.startswith('outside the boards') for w in warn):
        warn = [w for w in warn if not w.startswith('outside the boards')] + ['in the area you drew, outside the boards: the distance is surer than the direction']
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    if spread > 0.4 * span:                      # a far loud radio and a near quiet one look alike
        warn.append('loud and far or quiet and near look alike here: anywhere in a wide area')
    if alt:
        warn.append('another spot fits nearly as well (a louder radio farther away, or a quieter one nearer)')
    return dict(x=round(bx, 2), y=round(by, 2), err_m=round(max(spread, step / 2), 2), resid=resid,
                P=round(float(P[i]), 1), heard_by=len(obs), warn=warn, alt=alt, misfit=round(jb, 2))


FLOOR_GAIN = 1.0                 # another floor must fit this much better (misfit) than the one it is on now


def solve_floor(obs, env=None, floor_h=3.0, hub_floor=1, now=None, **kw):
    """solve() for a radio whose floor you haven't set: tried on every floor that has a board, and on
    the hub's. An upstairs plug solved as if it were on the hub's floor lands about twice as far off
    (simulated, four boards: 3.2 m against 1.5 m). now: the floor it was on last time, kept unless
    another clearly fits better. Under three boards the floor can't be told: it stays. The answer has 'floor'."""
    base = now or hub_floor
    floors = {base, hub_floor} | {a.get('floor') or hub_floor for a, _r in obs}
    if len({a.get('key', i) for i, (a, _r) in enumerate(obs)}) < 3:
        floors = {base}
    best = None
    for f in sorted(floors, key=lambda f: f != base):
        g = solve(obs, env, floor_h, hub_floor, floor=f, **kw)
        if g and (best is None or g['misfit'] < best['misfit'] - (FLOOR_GAIN if best['floor'] == base else 0)):
            best = dict(g, floor=f)
    return best


def _region(mask, i, grow=0):
    """The cells of mask joined to cell i (4 neighbours), grown by grow more cells."""
    comp = np.zeros_like(mask)
    if not mask[i]:
        return comp
    comp[i] = True
    while True:
        g = comp.copy()
        g[1:] |= comp[:-1]; g[:-1] |= comp[1:]; g[:, 1:] |= comp[:, :-1]; g[:, :-1] |= comp[:, 1:]
        g &= mask
        if (g == comp).all():
            break
        comp = g
    for _ in range(grow):
        g = comp.copy()
        g[1:] |= comp[:-1]; g[:-1] |= comp[1:]; g[:, 1:] |= comp[:, :-1]; g[:, :-1] |= comp[:, 1:]
        comp = g
    return comp


def anchors_of(layout):
    """The spots you know: the hub (at 0, 0 unless placed otherwise) and every board you placed.
    Without a facing: the map's arrows point to the router by themselves (web.aim_boards), they don't
    say how an antenna really sits, and taken for that they put hidden boards 0.7 to 1.2 m further off."""
    hub_floor = layout.get('hub_floor') or 1
    out = {'hub': dict(key='hub', x=0.0, y=0.0, floor=hub_floor, facing=None)}
    for n in layout.get('nodes', []):
        if n.get('key', '').startswith('sat:') and n.get('placed'):
            out[n['key']] = dict(key=n['key'], x=float(n['x']), y=float(n['y']), floor=n.get('floor') or hub_floor,
                                 facing=None)
    return out


def check(layout, hearings, area=None, was=()):
    """Every target whose real spot is known, located from the others as if it weren't:
    each placed board (and the hub) from the rest, and each router you placed yourself.
    area: the area you drew around the house (dict x, y, w, h): searched inside it, like the
    live placement. Returns dict(env, rows=[dict(key, kind, real, got, err_m, radius, resid, warn)], mean_err)."""
    floor_h, hub_floor = layout.get('floor_h') or 3.0, layout.get('hub_floor') or 1
    anchors = anchors_of(layout)
    targets = [(k, 'board', a) for k, a in anchors.items()]
    for n in layout.get('nodes', []):
        k = n.get('key', '')
        if n.get('placed') and (k.startswith('r:') or k.startswith('ap:')):
            targets.append((k, 'router', dict(key=k, x=float(n['x']), y=float(n['y']), floor=n.get('floor') or hub_floor)))
    rows = _check_rows(targets, anchors, hearings, floor_h, hub_floor, area)
    widen, suspect = honesty(rows, was)
    if suspect:                                  # the others again, without the boards that look misplaced
        keep = {k: a for k, a in anchors.items() if k not in suspect}
        rows = [r for r in rows if r['key'] in suspect] + \
            _check_rows([t for t in targets if t[0] not in suspect], keep, hearings, floor_h, hub_floor, area)
        widen, _s = honesty([r for r in rows if r['key'] not in suspect])
    env = fit_env({k: a for k, a in anchors.items() if k not in suspect}, hearings, floor_h, hub_floor)
    good = [r['err_m'] for r in rows if r['key'] not in suspect]
    return dict(env=env, rows=rows, mean_err=round(float(np.mean(good)), 2) if good else None,
                mean_all=round(float(np.mean([r['err_m'] for r in rows])), 2) if rows else None,
                widen=widen, suspect=suspect)


def _check_rows(targets, anchors, hearings, floor_h, hub_floor, area):
    rows = []
    for k, kind, real in targets:
        others = {kk: a for kk, a in anchors.items() if kk != k}
        env = fit_env(others, hearings, floor_h, hub_floor)
        obs = [(others[by], dbm) for by, dbm in hearings.get(k, []) if by in others]
        # a board answers too: what it hears of the others says as much as what they hear of it
        if kind == 'board':
            for by, lst in hearings.items():
                if by in others:
                    obs += [(others[by], dbm) for o, dbm in lst if o == k]
        if len({a['key'] for a, _r in obs}) < 2:
            continue
        got = solve(obs, env, floor_h, hub_floor, floor=real.get('floor'),
                    p0=None if kind == 'board' else (env['A'] if env else None),
                    sigma_p=SIGMA_P_BOARD if kind == 'board' else SIGMA_P,
                    box=area if area and area['x'] <= real['x'] <= area['x'] + area['w']
                    and area['y'] <= real['y'] <= area['y'] + area['h'] else None)
        if not got:
            continue
        err = math.dist((got['x'], got['y']), (real['x'], real['y']))
        rows.append(dict(key=k, kind=kind, real=[round(real['x'], 2), round(real['y'], 2)], got=[got['x'], got['y']],
                         err_m=round(err, 2), radius=got['err_m'], resid=got['resid'], warn=got['warn'],
                         heard_by=len({a['key'] for a, _r in obs})))
    return rows


def on_edge(got, box, margin=1.0):
    """The spot sits on the edge of the box it was searched in: the radio is most likely outside it."""
    return bool(got and box) and min(got['x'] - box['x'], box['x'] + box['w'] - got['x'],
                                     got['y'] - box['y'], box['y'] + box['h'] - got['y']) < margin


SUSPECT_M = 4.0                  # a check this far off, and 2.5x the typical one: that board's own spot looks wrong
SUSPECT_IN, SUSPECT_STAY = 2.5, 2.0   # x the median: flagged above IN, stays flagged while above STAY (no flapping)
WIDEN_MAX = 6.0


def honesty(rows, was=()):
    """What the check says about the error radii: (widen, suspect).
    widen: how much every radius must grow so it covers what the check really measured
    (the RMS of error / radius, never below 1: walls fade the signal more unevenly than
    the model knows). suspect: the keys located far worse than the rest (more than
    SUSPECT_M and SUSPECT_IN x the median; one flagged before (was) stays while over
    SUSPECT_STAY x), most likely put in the wrong spot, floor or facing; they are left
    out of widen. Needs 3 checks or more, else (1.0, [])."""
    if len(rows) < 3:
        return 1.0, []
    med = float(np.median([r['err_m'] for r in rows]))
    suspect = [r['key'] for r in rows
               if r['err_m'] > max(SUSPECT_M * (0.75 if r['key'] in was else 1),
                                   (SUSPECT_STAY if r['key'] in was else SUSPECT_IN) * med)]
    ok = [r for r in rows if r['key'] not in suspect and r.get('radius')]
    if not ok:
        return 1.0, suspect
    k = math.sqrt(sum((r['err_m'] / max(r['radius'], 0.3)) ** 2 for r in ok) / len(ok))
    return round(min(WIDEN_MAX, max(1.0, k)), 2), suspect
