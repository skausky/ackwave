#!/usr/bin/env python3
"""How good is placement really? Saved timing runs, with one known spot hidden at a time.

    python3 tof_replay.py sessions/tof-runs [--truth spots.json]

Every radio whose spot is known (the boards, what you placed, and --truth: {mac: [x, y, z]} in metres from
the hub, z up from the ground floor; measured with a tape) is taken off the map in turn and placed from the
rest, three ways: signal strength (localize.py), timing (tof.py), and a guess, the middle of the boards that
are left, which anything useful must beat. Hiding a board leaves one board less to time it with, so four
boards can score timing on routers and devices only. Reads files; changes nothing.
"""
import argparse
import glob
import json
import math
import os

import numpy as np

import localize
import tof

PAD = 8.0                       # the search reaches this far past the boards


def _box(at):
    xs, ys = [p[0] for p in at.values()], [p[1] for p in at.values()]
    return dict(x=min(xs) - PAD, y=min(ys) - PAD, w=max(xs) - min(xs) + 2 * PAD, h=max(ys) - min(ys) + 2 * PAD)


def _signal(got, boards, t, head, hidden_board):
    """localize.solve from the answers' own levels, the target's spot unknown to every part of it."""
    fh, hf = head.get('floor_h') or 3.0, head.get('hub_floor') or 1
    an = {m: dict(key=m, x=p[0], y=p[1], floor=round(p[2] / fh) + 1, facing=None) for m, p in boards.items()}
    lv = {}
    for (li, _po, ta), e in got.items():
        if e['n'] >= 100:
            lv.setdefault(ta, {}).setdefault(li, []).append(e['rssi'] / e['n'])
    hear = {k: [[b, float(np.median(v))] for b, v in d.items()] for k, d in lv.items()}
    env = localize.fit_env(an, {k: [q for q in v if q[0] in an] for k, v in hear.items() if k in an}, fh, hf)
    obs = [(an[b], v) for b, v in hear.get(t, []) if b in an]
    if hidden_board:                             # what it heard of the others counts too, as in localize.check
        obs += [(an[k], v) for k, lst in hear.items() if k in an for b, v in lst if b == t]
    if len({a['key'] for a, _v in obs}) < 2:
        return None, f"{len({a['key'] for a, _v in obs})} boards hear it, 2 needed"
    g = localize.solve_floor(obs, env, fh, hf, p0=None if hidden_board or not env else env['A'],
                             sigma_p=localize.SIGMA_P_BOARD if hidden_board else localize.SIGMA_P)
    return g, None if g else 'no answer'


def _timing(got, at, t, head):
    ls = tof.links(got, at, t)
    if len(ls) < tof.MIN_LINKS:
        return None, f'{len(ls)} two-way pairs, {tof.MIN_LINKS} needed'
    fh, hf = head.get('floor_h') or 3.0, head.get('hub_floor') or 1
    return tof.solve_floor(ls, _box(at), {round(p[2] / fh) + 1 for p in at.values()} | {hf}, hf, fh), None


def replay(head, got, truth=None):
    """One run: [dict(target, board, guess, signal, timing, pairs)], errors on the floor plan in metres, each
    way dict(err, said, held) or dict(why)."""
    listeners = {k[0] for k in got}
    if head.get('moved'):                        # no one place to hold it against
        return []
    known = {m: tuple(p) for m, p in {**head['spots'], **{k.lower(): v for k, v in (truth or {}).items()}}.items()}   # a tape beats the map, for the boards it is timed from too
    boards = {m: p for m, p in known.items() if m in listeners}
    rows = []
    for t, real in sorted(known.items()):
        rest = {m: p for m, p in boards.items() if m != t}
        if t not in {k[2] for k in got} or len(rest) < 2:
            continue
        mine = {k: e for k, e in got.items() if t not in k[:2]}   # its own clock as a listener: hidden too
        row = dict(target=t, board=t in boards, pairs=len(tof.links(mine, rest, t)))
        row['guess'] = dict(err=round(math.dist(real[:2], np.mean([p[:2] for p in rest.values()], 0)), 2))
        for name, (g, why) in (('signal', _signal(got, rest, t, head, t in boards)), ('timing', _timing(mine, rest, t, head))):
            row[name] = dict(why=why) if g is None else dict(err=round(math.dist(real[:2], (g['x'], g['y'])), 2), said=g['err_m'], at=(g['x'], g['y']),
                                                            held=math.dist(real[:2], (g['x'], g['y'])) <= g['err_m'])
        rows.append(row)
    return rows


def score(rows):
    """{way: dict(n, mean, median, held)}; each way also against the guess on the very same targets."""
    out = {}
    for w in ('guess', 'signal', 'timing'):
        r = [q for q in rows if 'err' in q[w]]
        e = [q[w]['err'] for q in r]
        out[w] = dict(n=len(e)) if not e else dict(n=len(e), mean=round(float(np.mean(e)), 2), median=round(float(np.median(e)), 2),
                                                 guess=round(float(np.mean([q['guess']['err'] for q in r])), 2),
                                                 held=None if w == 'guess' else round(float(np.mean([q[w]['held'] for q in r])), 2))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('runs', nargs='+', help='run files, or the folder they are in')
    ap.add_argument('--truth', help='spots measured with a tape, JSON')
    a = ap.parse_args()
    truth = json.load(open(a.truth)) if a.truth else {}
    files = [f for p in a.runs for f in (sorted(glob.glob(os.path.join(p, '*.log'))) if os.path.isdir(p) else [p])]
    every = []
    for f in files:
        head, got, _raw = tof.read_run(f)
        rows = replay(head, got, truth)
        every += rows
        print(f"{os.path.basename(f)}  channel {', '.join(str(c) for _t, c in head['channels']) or 'unknown'}{'  (a board was moved during it: not scored)' if head.get('moved') else ''}")
        for r in rows:
            say = lambda q: q['why'] if 'why' in q else f"{q['err']:.1f} m (said {q['said']:.1f})"
            print(f"  {r['target'][-5:]} {'board ' if r['board'] else 'device'}  guess {r['guess']['err']:.1f} m  signal {say(r['signal'])}  timing {say(r['timing'])}")
    print(f"{len({r['target'] for r in every})} different radios; the same one in two runs isn't two independent spots. Errors are on the floor plan, a wrong floor isn't counted")
    for w, s in score(every).items():
        print(f"{w}: " + (f"{s['n']} spots, mean {s['mean']} m, median {s['median']} m" + ('' if w == 'guess' else f", the guess on the same {s['guess']} m, inside its margin {100 * s['held']:.0f} %") if s['n'] else 'nothing could be scored'))


if __name__ == '__main__':
    main()
