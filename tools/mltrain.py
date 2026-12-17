"""Train the boards' learned model from labelled seconds (Activity page,
"Teach the boards"): each row is one board's 8 features (mlfeat.FEATURES)
with what you said was happening (empty, still, moving).

Boards differ in their quiet level, so the first two features (the shape's
change) are shifted per board onto a common quiet level first: the same shift
each board makes live (csi_core.h ml_quiet_t), so the weights fit every board.

Three outputs (empty / still / moving) when there are enough of each, else
two (moving or not). Softmax / logistic regression, small L2: a model the
size ESPectre's runs, with weights sent to the boards over the air (MLW).
Its score is measured honestly: whole recordings held out, never single
seconds of a recording that also trained it.
"""
import json
import sys
import time
import math

import numpy as np

from mlfeat import FEATURES

LABELS = ('empty', 'still', 'moving')
MIN_ROWS = 20                      # per label, before it counts
F = len(FEATURES)


def read_rows(path):
    rows = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(r, dict) and r.get('label') in LABELS and isinstance(r.get('f'), list)
                        and len(r['f']) == F and all(isinstance(x, (int, float)) and math.isfinite(x) for x in r['f'])):
                    rows.append(r)
    except OSError:
        pass
    return rows


def sessions(rows, gap=20.0):
    """Recordings as you made them: a board, a label, seconds no further apart
    than gap. [dict(board, label, t0, t1, n)], newest first."""
    out = []
    for r in sorted(rows, key=lambda r: (r['board'], r['label'], r['t'])):
        s = out[-1] if out else None
        if s and s['board'] == r['board'] and s['label'] == r['label'] and r['t'] - s['t1'] <= gap:
            s['t1'], s['n'] = r['t'], s['n'] + 1
        else:
            out.append(dict(board=r['board'], label=r['label'], t0=r['t'], t1=r['t'], n=1))
    return sorted(out, key=lambda s: -s['t0'])


def counts(rows):
    out = {}
    for r in rows:
        b = out.setdefault(r['board'], {k: 0 for k in LABELS})
        b[r['label']] += 1
    return out


def _quiet(X):
    """A board's quiet level of f0, f1: their 20th percentile (as the board does)."""
    return np.percentile(X[:, :2], 20, axis=0)


def _fit(X, y, k, w=None, l2=1e-2, it=2500, lr=0.5):
    W, b = np.zeros((X.shape[1], k)), np.zeros(k)
    Y = np.eye(k)[y]
    # each label counts the same however long it was recorded: 300 s of 'still'
    # and 40 s of 'empty' must not make a model that never says empty
    w = np.ones(len(y)) if w is None else np.asarray(w, float)
    cw = np.bincount(y, weights=w, minlength=k)
    sw = (w * (w.sum() / (k * np.maximum(cw, 1e-9)))[y])[:, None]
    for _ in range(it):
        z = X @ W + b
        z -= z.max(1, keepdims=True)
        P = np.exp(z)
        P /= P.sum(1, keepdims=True)
        G = sw * (P - Y) / len(y)
        W -= lr * (X.T @ G + l2 * W)
        b -= lr * G.sum(0)
    return W, b


BASE_SHARE = 0.35                   # the ESPectre base: this share of a label you recorded (all of one you didn't)
# Their 'empty' (a dead-quiet lab room) doesn't carry over: on this house's recordings (2026-11-29,
# 832 s) it took empty from 46 % right to 14 %; their still and moving lifted every label
# (empty 46 -> 57 %, still 61 -> 66 %, moving 67 -> 73 %). So their empty only until you record yours.
BASE_UNTIL_YOURS = ('empty',)


def base_rows(base):
    """The ESPectre starter set's board-model rows (espectre_prior.py 'ml') as
    training rows: one recording = one group, each recording board its own quiet."""
    out = []
    for i, rec in enumerate(base or []):
        if rec.get('label') not in LABELS:
            continue
        for j, f in enumerate(rec.get('rows') or []):
            if len(f) == F and all(isinstance(x, (int, float)) and math.isfinite(x) for x in f):
                out.append(dict(board=f"espectre:{rec.get('device', i)}", label=rec['label'], f=list(f),
                                t=1e9 + i * 1e5 + j, base=True))
    return out


def train(rows, base=None):
    """dict(params, nh, no, labels, score, n) or dict(error=...). base: the
    ESPectre starter set's rows (base_rows input): always learned from, never
    scored on, weighted to BASE_SHARE of each label you recorded, so a model
    trained on a minute of your own house still knows what moving looks like."""
    user = [r for r in rows if not r.get('base')]
    yours = {r['label'] for r in user}
    brows = [r for r in base_rows(base) if not (r['label'] in BASE_UNTIL_YOURS and r['label'] in yours)]
    rows = user + brows
    if not rows:
        return dict(error='nothing recorded yet')
    n = {k: sum(r['label'] == k for r in rows) for k in LABELS}
    if all(n[k] >= MIN_ROWS for k in LABELS):
        labels = LABELS
    elif n['moving'] >= MIN_ROWS and n['empty'] + n['still'] >= MIN_ROWS:
        labels = ('not moving', 'moving')
    else:
        return dict(error=f"need at least {MIN_ROWS} s of 'moving' and {MIN_ROWS} s of 'empty' or 'still' "
                          f"(have: {n['empty']} empty, {n['still']} still, {n['moving']} moving)")
    X = np.array([r['f'] for r in rows], float)
    lab = [r['label'] for r in rows]
    y = np.array([labels.index(l) if l in labels else 0 for l in lab]) if len(labels) == 3 else \
        np.array([1 if l == 'moving' else 0 for l in lab])
    # each board's quiet onto a common one (the median of the boards')
    boards = sorted({r['board'] for r in rows})
    qs = {}
    for b in boards:
        m = np.array([r['board'] == b and r['label'] != 'moving' for r in rows])
        qs[b] = _quiet(X[m]) if m.sum() >= 5 else _quiet(X[np.array([r['board'] == b for r in rows])])
    ref = np.median(np.array(list(qs.values())), axis=0)
    Xs = X.copy()
    for i, r in enumerate(rows):
        Xs[i, :2] += ref - qs[r['board']]
    mu, sd = Xs.mean(0), Xs.std(0) + 1e-6
    Z = (Xs - mu) / sd
    k = len(labels) if len(labels) == 3 else 2
    isb = np.array([bool(r.get('base')) for r in rows])
    w = np.ones(len(rows))
    for c in range(k):                                   # the base: BASE_SHARE of each label you recorded
        u, bb = ((y == c) & ~isb).sum(), ((y == c) & isb).sum()
        if u and bb:
            w[(y == c) & isb] = BASE_SHARE / (1 - BASE_SHARE) * u / bb
    # honest score: your recordings (a board, a label, within a minute) held out in turn,
    # the base always learned from; with nothing of yours, the base's recordings in turn
    scored = ~isb if (~isb).any() else isb
    groups = np.array([f"{r['board']}|{r['label']}|{int(r['t'] // 60)}" for r in rows])
    ug = np.unique(groups[scored])
    rng = np.random.default_rng(0)
    rng.shuffle(ug)
    pred = np.full(len(y), -1)
    for fold in np.array_split(ug, min(5, len(ug))):
        te = np.isin(groups, fold)
        if te.all() or not te.any():
            continue
        W, b = _fit(Z[~te], y[~te], k, w[~te])
        pred[te] = np.argmax(Z[te] @ W + b, 1)
    sc = scored & (pred >= 0)
    score = {labels[c]: round(float((pred[sc & (y == c)] == c).mean()), 2) for c in range(k) if (sc & (y == c)).any()}
    bnames = np.array([r['board'] for r in rows])
    by_board = {b: {labels[c]: round(float((pred[sc & (bnames == b) & (y == c)] == c).mean()), 2)
                    for c in range(k) if (sc & (bnames == b) & (y == c)).any()} for b in boards if not b.startswith('espectre:')}
    W, b = _fit(Z, y, k, w)
    if k == 2:                          # one output: moving's log-odds
        w1, b1 = W[:, 1] - W[:, 0], b[1] - b[0]
        params = list(mu) + list(sd) + list(ref) + list(w1) + [b1]
        nh, no = 0, 1
    else:
        params = list(mu) + list(sd) + list(ref) + list(W.ravel()) + list(b)
        nh, no = 0, 3
    return dict(params=[float(v) for v in params], nh=nh, no=no, labels=list(labels), score=score,
                n=len(user), n_base=len(brows), boards=[b for b in boards if not b.startswith('espectre:')],
                by_board=by_board, at=time.time(), base_only=not user)


def mlw_param_count(model):
    nh, no = int(model['nh']), int(model['no'])
    return 2 * F + 2 + (F * nh + nh + nh * no + no if nh else F * no + no)


def mlw_commands(model, per_line=8):
    """The MLW lines that load a model onto a board."""
    p = model['params']
    out = [f"MLW,begin,{model['nh']},{model['no']}"]
    for i in range(0, len(p), per_line):
        out.append(f"MLW,{i}," + ','.join(f'{v:.6g}' for v in p[i:i + per_line]))
    out.append(f"MLW,commit,{len(p)}")
    return out


if __name__ == '__main__':                    # web.py trains in a process of its own: {rows, base} in, the model out
    if sys.argv[1:] == ['--fit']:
        _in = json.load(sys.stdin)
        json.dump(train(_in['rows'], base=_in.get('base')), sys.stdout)
