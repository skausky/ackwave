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
seconds of a recording that also trained it. A model that doesn't pass that
test (verdict) is never sent to the boards.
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


AUTO_SHARE = 0.25                   # the house's own examples (selflearn.py): this share of a label you recorded
AUTO_GAIN = 0.02                    # they are used only when they lift the held-out score by this much
CV_IT = 1000                        # fitting steps while scoring (the model that is sent gets all of them)
FOLDS = 5
# Good enough to send to the boards: (every label at least, their mean at least), on recordings held out
PASS3, PASS2 = (0.5, 0.65), (0.65, 0.75)


def _group(rows):
    """Each row's recording, as you made it (sessions): never split between learning and scoring.
    (Until 2026-12-18 it was the clock minute, so a recording that ran over a minute mark had
    one half scored by a model that had learned the other half.)"""
    out = [''] * len(rows)
    prev, g = None, 0
    for i in sorted(range(len(rows)), key=lambda i: (rows[i]['board'], rows[i]['label'], rows[i]['t'])):
        r = rows[i]
        if not prev or prev['board'] != r['board'] or prev['label'] != r['label'] or r['t'] - prev['t'] > 20.0:
            g += 1
        out[i], prev = f"{r['board']}|{r['label']}|{g}", r
    return np.array(out)


def _fit_rows(rows, labels, final=True):
    """One candidate: its held-out score, and (final) its weights."""
    lab = [r['label'] for r in rows]
    X = np.array([r['f'] for r in rows], float)
    k = len(labels)
    y = np.array([labels.index(l) for l in lab]) if k == 3 else np.array([1 if l == 'moving' else 0 for l in lab])
    # each board's quiet onto a common one (the median of the boards')
    bnames = np.array([r['board'] for r in rows])
    boards = sorted(set(bnames))
    nm = np.array([l != 'moving' for l in lab])
    qs = {}
    for b in boards:
        m = (bnames == b) & nm
        qs[b] = _quiet(X[m]) if m.sum() >= 5 else _quiet(X[bnames == b])
    ref = np.median(np.array(list(qs.values())), axis=0)
    Xs = X.copy()
    for b in boards:
        Xs[bnames == b, :2] += ref - qs[b]
    mu, sd = Xs.mean(0), Xs.std(0) + 1e-6
    Z = (Xs - mu) / sd
    isb = np.array([bool(r.get('base')) for r in rows])
    isa = np.array([bool(r.get('auto')) for r in rows])
    yours = ~isb & ~isa
    w = np.ones(len(rows))
    for c in range(k):                                   # the others: their share of each label you recorded
        u = ((y == c) & yours).sum()
        for src, share in ((isb, BASE_SHARE), (isa, AUTO_SHARE)):
            m = (y == c) & src
            if u and m.any():
                w[m] = share / (1 - share) * u / m.sum()
    # honest score: your recordings held out in turn, whole (with nothing of yours, the starter's),
    # each label's dealt over the folds so one is always left to learn from
    scored = yours if yours.any() else isb if isb.any() else isa
    groups = _group(rows)
    fold = np.full(len(rows), -1)
    for c in range(k):
        for i, g in enumerate(sorted(set(groups[scored & (y == c)]))):
            fold[groups == g] = (i + c) % FOLDS
    pred = np.full(len(y), -1)
    for f in range(FOLDS):
        te = fold == f
        if not te.any():
            continue
        tr = ~te
        W, b = _fit(Z[tr], y[tr], k, w[tr], it=CV_IT)
        got = np.argmax(Z[te] @ W + b, 1)
        known = np.isin(y[te], np.unique(y[tr]))         # a label's only recording: nothing left to learn it from
        pred[te] = np.where(known, got, -1)
    sc = scored & (pred >= 0)
    names = LABELS if k == 3 else ('not moving', 'moving')
    score = {names[c]: round(float((pred[sc & (y == c)] == c).mean()), 2) for c in range(k) if (sc & (y == c)).any()}
    by_board = {b: {names[c]: round(float((pred[sc & (bnames == b) & (y == c)] == c).mean()), 2)
                    for c in range(k) if (sc & (bnames == b) & (y == c)).any()}
                for b in boards if not b.startswith('espectre:') and (bnames[yours] == b).any()}
    out = dict(score=score, by_board=by_board, balanced=round(float(np.mean(list(score.values()))), 3) if score else 0.0,
               recordings={names[c]: len(set(groups[yours & (y == c)])) for c in range(k)}, labels=list(names),
               nh=0, no=3 if k == 3 else 1)
    if final:
        W, b = _fit(Z, y, k, w)
        if k == 2:                          # one output: moving's log-odds
            p = list(mu) + list(sd) + list(ref) + list(W[:, 1] - W[:, 0]) + [b[1] - b[0]]
        else:
            p = list(mu) + list(sd) + list(ref) + list(W.ravel()) + list(b)
        out['params'] = [float(v) for v in p]
    return out


def verdict(m):
    """(passed, why not) for a candidate: may the boards have it?"""
    names = m['labels']
    few = [k for k in names if m['recordings'].get(k, 0) == 0]
    if few:
        return False, f"record {' and '.join(few)} in your own rooms first"
    few = [k for k in names if k not in m['score']]
    if few:
        return False, f"one recording of {' and '.join(few)} can't be checked against another: make a second one"
    lo, mean = PASS3 if m['no'] == 3 else PASS2
    bad = [f"{k} {round(100 * v)} %" for k, v in m['score'].items() if v < lo]
    if bad or m['balanced'] < mean:
        return False, f"it isn't right often enough on recordings it hadn't seen ({', '.join(bad) or f'{round(100 * m["balanced"])} % on average'})"
    return True, ''


def train(rows, base=None, auto=None):
    """dict(params, nh, no, labels, score, passed, why, n, ...) or dict(error=...).
    base: the ESPectre starter set's rows (base_rows input); auto: what the house labelled
    by itself (selflearn.py). Both are learned from, never scored on, and auto only when it
    helps. Empty / still / moving when that passes; else movement or not, if that does."""
    user = [r for r in rows if not r.get('base') and not r.get('auto')]
    yours = {r['label'] for r in user}
    brows = [r for r in base_rows(base) if not (r['label'] in BASE_UNTIL_YOURS and r['label'] in yours)]
    arows = [dict(r, auto=True) for r in auto or [] if r.get('label') in LABELS and len(r.get('f') or []) == F]
    plain = user + brows or arows
    if not plain:
        return dict(error='nothing recorded yet')

    def labels_of(rs):
        n = {k: sum(r['label'] == k for r in rs) for k in LABELS}
        if all(n[k] >= MIN_ROWS for k in LABELS):
            return LABELS
        return ('not moving', 'moving') if n['moving'] >= MIN_ROWS and n['empty'] + n['still'] >= MIN_ROWS else None

    labels = labels_of(plain)
    if not labels and arows:
        plain, arows = plain + arows, []
        labels = labels_of(plain)
    if not labels:
        n = {k: sum(r['label'] == k for r in plain) for k in LABELS}
        return dict(error=f"need at least {MIN_ROWS} s of 'moving' and {MIN_ROWS} s of 'empty' or 'still' "
                          f"(have: {n['empty']} empty, {n['still']} still, {n['moving']} moving)")

    def best(labs):
        rs, m = plain, _fit_rows(plain, labs, final=False)
        if arows and user:
            more = _fit_rows(plain + arows, labs, final=False)
            if set(more['score']) >= set(m['score']) and more['balanced'] >= m['balanced'] + AUTO_GAIN:
                rs, m = plain + arows, more
        return rs, m

    rs, m = best(labels)
    ok, why = verdict(m)
    if not ok and len(labels) == 3 and user:             # three is too much to ask here: movement or not?
        rs2, m2 = best(('not moving', 'moving'))
        if verdict(m2)[0]:
            rs, m, ok, why, labels = rs2, m2, True, '', ('not moving', 'moving')
    out = _fit_rows(rs, labels)
    used = sum(bool(r.get('auto')) for r in rs)
    return dict(out, passed=ok, why=why, n=len(user), n_base=len(brows), n_auto=used,
                boards=sorted({r['board'] for r in rs if not r['board'].startswith('espectre:')}),
                at=time.time(), base_only=not user and not used)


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
        json.dump(train(_in['rows'], base=_in.get('base'), auto=_in.get('auto')), sys.stdout)
