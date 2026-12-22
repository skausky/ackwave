"""Routers and devices placed by your own walk check, with every board left where it is.

A link reacts most to someone near its line, and near its ends. You stand at known spots
in the house (the walk check: tap where you are); each board's link to a device read some
level at each. The device is where those levels fit best. Signal strength from outside
can't do this: the walls spoil it, and there is nothing to compare it with.

Told only when it holds up: enough taps in the house, a link that reacted, and two
halves of the taps, each on its own, that put the device in the same place. Devices you
placed yourself are placed too, only to say how far off this is (check).
"""
import math

import numpy as np

from poscal import G_MAX, G_MIN, KEEP_DAYS, MAX_TAPS, MOVED_M, _excess
from track import End, G0, SIG0, SIG1, WG, sensitivity

MIN_TAPS = 16          # in the house
AGREE_M = 2.5          # the two halves' spots, at most this far apart
MAX_R = 2.5            # a vaguer spot than this is not a spot
MIN_LEVEL = 0.4        # the link must have reacted this much, at least at three taps
EDGE_M = 0.75          # this near the outside of everything you walked: it may well be beyond it, so not told
NEAR_M = 2.0           # beside a device every board's line to it reacts:
NEAR_LEVEL = 0.1       # at least this much on the mean of the taps this near
SOFT = 4.0             # one tap's links share its surprises: they count this much less


def inside(z, x, y, pad=0.0):
    return (z['x'] - pad <= x) & (x <= z['x'] + z['w'] + pad) & (z['y'] - pad <= y) & (y <= z['y'] + z['h'] + pad)


def walked(taps, zones, now=None):
    """[(zone, taps in it)] of every drawn zone; one with MIN_TAPS or more is walked."""
    ts = [r for r in taps if r.get('links') and (now is None or now - r.get('t', 0) <= KEEP_DAYS * 86400)]
    return [(z, sum(bool(inside(z, r['x'], r['y'], 1.0)) for r in ts)) for z in zones]


def _usable(taps, boards, zones, now):
    """The taps in these zones, oldest first: the newest MAX_TAPS of each zone, so walking one never pushes out another's."""
    out, n = [], [0] * len(zones)
    for r in sorted(taps, key=lambda r: -r.get('t', 0)):
        if not r.get('links') or (now is not None and now - r.get('t', 0) > KEEP_DAYS * 86400):
            continue
        room = [i for i, z in enumerate(zones) if inside(z, r['x'], r['y'], 1.0) and n[i] < MAX_TAPS]
        if not room:
            continue
        for i in room:
            n[i] += 1
        out.append(r)
    return out[::-1]


def _solve(O, T, gx, gy):
    """O: link x tap (nan: not heard); T: cell x link x tap -> (x, y, radius)."""
    ok = np.isfinite(O)
    o = np.where(ok, O, 0.0)
    w = np.where(ok, 1 / (SIG0 + SIG1 * o) ** 2, 0.0)
    g = np.clip(((w * o * T).sum(2) + G0 * WG) / ((w * T * T).sum(2) + WG), G_MIN, G_MAX)[:, :, None]
    J = (w * (o - g * T) ** 2).sum((1, 2)) / SOFT
    p = np.exp(-(J - J.min()) / 2)
    p /= p.sum()
    x, y = float(p @ gx), float(p @ gy)
    d = np.hypot(gx - x, gy - y)
    i = np.argsort(d)
    return x, y, float(d[i][min(len(i) - 1, int(np.searchsorted(np.cumsum(p[i]), 0.68)))])


def fit(taps, boards, devices, zones, lam=0.125, now=None, step=0.5, rough=None):
    """taps: walks.jsonl rows; boards: {key: (x, y)}; devices: {key: None, or your own (x, y)};
    zones: every area you drew (x, y, w, h, id), or one. Only those you walked count: a router or
    device goes where it fits best in any of them, never in one you didn't walk.
    rough: {key: (x, y)}: about where you put it: it is in the zone around that spot, and only
    looked for there. Returns dict(taps, spots {key: dict(x, y, err_m)},
    why {key: text}, check: [dict(key, err_m)])."""
    seen = walked(taps, [zones] if isinstance(zones, dict) else zones, now)
    zones = [z for z, n in seen if n >= MIN_TAPS]
    rows = _usable(taps, boards, zones, now)
    rep = dict(taps=len(rows), need=MIN_TAPS, spots={}, why={}, check=[], zones={z.get('id', ''): n for z, n in seen})
    if len(rows) < MIN_TAPS:
        return rep
    step = max(step, math.sqrt(sum(z['w'] * z['h'] for z in zones) / 1500))
    cells = set()
    for z in zones:                              # one grid over all of them (overlapping zones: each cell once)
        for i in range(math.ceil(z['x'] / step - 0.5), math.floor((z['x'] + z['w']) / step - 0.5) + 1):
            for j in range(math.ceil(z['y'] / step - 0.5), math.floor((z['y'] + z['h']) / step - 0.5) + 1):
                cells.add((i, j))
    if not cells:
        return rep
    gx, gy = ((np.array(v) + 0.5) * step for v in zip(*sorted(cells)))
    within = lambda x, y: any(inside(z, x, y) for z in zones)
    X, Y = np.array([r['x'] for r in rows]), np.array([r['y'] for r in rows])
    shapes = {}
    for dev, mine in devices.items():
        obs, tab = [], []
        for b, at in boards.items():
            key = f'{b}>{dev}'
            lv = [r['links'].get(key) for r in rows]
            for i, r in enumerate(rows):         # a board moved since that tap: not that reading
                e = (r.get('ends') or {}).get(key)
                if e and math.dist(e[:2], at) > MOVED_M:
                    lv[i] = None
            have = [v for v in lv if v is not None]
            if len(have) < MIN_TAPS:
                continue
            low = float(np.quantile(have, 0.1))
            o = np.array([np.nan if v is None else _excess(v, (r.get('base') or {}).get(key, low)) for v, r in zip(lv, rows)])
            if np.sum(np.nan_to_num(o) >= MIN_LEVEL) < 3:
                continue
            if b not in shapes:
                shapes[b] = np.array([sensitivity(X, Y, End(*at), End(x, y), lam) for x, y in zip(gx, gy)])
            obs.append(o)
            tab.append(shapes[b])
        if not obs:
            rep['why'][dev] = 'its links hardly reacted to your walk'
            continue
        if len(obs) < 2:                         # one line says along which way, not how far
            rep['why'][dev] = 'only one board\'s line to it reacted: two are needed'
            continue
        O, T = np.array(obs), np.stack(tab, axis=1)
        hx, hy, mine_in = gx, gy, (rough or {}).get(dev)
        if mine_in:                              # you said which zone: the smallest walked one around your spot
            own = sorted((z for z in zones if inside(z, *mine_in)), key=lambda z: z['w'] * z['h'])
            if not own:
                rep['why'][dev] = f'the zone you put it in needs {MIN_TAPS} taps of its own first'
                continue
            k = inside(own[0], gx, gy)
            hx, hy, T = gx[k], gy[k], T[k]
        x, y, r = _solve(O, T, hx, hy)
        a, b = _solve(O[:, ::2], T[:, :, ::2], hx, hy), _solve(O[:, 1::2], T[:, :, 1::2], hx, hy)
        apart = math.dist(a[:2], b[:2])
        if apart > AGREE_M or r > MAX_R:
            rep['why'][dev] = 'your walk does not settle on one spot yet: more taps'
            continue
        if not mine_in and not all(within(x + dx, y + dy) for dx, dy in ((EDGE_M, 0), (-EDGE_M, 0), (0, EDGE_M), (0, -EDGE_M))):
            rep['why'][dev] = 'at the edge of where you walked: it may be beyond it (walk there too, or draw that zone)'
            continue
        near = np.hypot(X - x, Y - y) <= NEAR_M      # beside its end every board's line to it reacts, not just one
        at = [o[near & np.isfinite(o)] for o in O]
        hot = [float(np.mean(v)) if len(v) >= 2 else 0.0 for v in at]
        if min(hot) < NEAR_LEVEL:
            rep['why'][dev] = 'not every line to it reacted beside that spot: more taps, near it above all'
            continue
        got = dict(x=round(x, 2), y=round(y, 2), err_m=round(max(0.8, r, apart), 2))
        if mine:
            rep['check'].append(dict(key=dev, err_m=round(math.dist((x, y), mine), 2)))
        else:
            rep['spots'][dev] = got
    return rep
