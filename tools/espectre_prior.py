#!/usr/bin/env python3
"""The activity starter set, built from the public ESPectre dataset.

ESPectre (https://github.com/francescopace/espectre) publishes labelled CSI
recordings from ESP32 boards: an empty room, someone present but still, and
someone moving. This script downloads the ESP32-S3 ones (about 45 MB, once),
runs them through ackwave's own activity features and keeps a sample of the
windows as "starter" clips:

    empty            -> empty
    static_presence  -> still
    motion           -> moving

Two sets are made: one for the full model (CSI features, without the
channel's shape, which only means something in your own room) and one for
the basic model of boards heard over the air (their motion scores, worked out
by ackwave's detector with the quiet level of each recording board's empty or
still recordings, as a board measures its own).

The dataset and its derived windows stay on this PC (sessions/): ESPectre is
GPLv3, so nothing of it is copied into ackwave's code or repository.

    python espectre_prior.py                     # sessions/espectre_prior.json
    python espectre_prior.py --from ~/espectre   # use a local clone instead of downloading
"""
import argparse
import json
import os
import sys
import time
import urllib.request

import numpy as np

import mlfeat
from activity import WIN_S, Features, LiteFeatures
from analyze import MotionDetector

REPO = 'francescopace/espectre'
REF = 'd6f731b6d39a089c99de08377315da217aaef336'   # pinned: the dataset this was tested with
RAW = f'https://raw.githubusercontent.com/{REPO}/{REF}/data'
MAP = {'empty': 'empty', 'static_presence': 'still', 'motion': 'moving'}
CHIPS = ('S3',)                   # ackwave runs on the ESP32-S3
SKIP_S = 20.0                     # the first seconds of a recording: the features are still filling
KEEP_EVERY = 4                    # one window in this many (they overlap: every 0.5 s over 3-20 s)
MAX_WINS = 60                     # per recording, so no recording outweighs the others
ML_EVERY = 2                      # the board model's 1 s rows: one in this many
VERSION = 2                       # 2: also rows for the boards' learned model (mltrain's base)


def _status(path, **kw):
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(dict(kw, at=time.time()), f)
    os.replace(tmp, path)


def _fetch(url, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + '.part'
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, 'wb') as f:
        while True:
            b = r.read(1 << 16)
            if not b:
                break
            f.write(b)
    os.replace(tmp, dest)
    return dest


def packets(path):
    """The recording's packets as ackwave's CSI dicts (amplitudes of 64 subcarriers)."""
    z = np.load(path)
    c = z['csi_data'].astype(float).reshape(-1, 64, 2)
    amp = np.sqrt((c * c).sum(2))
    ts = z['device_ticks_us'].astype(np.int64)
    ch, rssi = z['channel'], z['rssi_dbm']
    for i in range(len(ts)):
        yield dict(ts=int(ts[i]), kind=1, src=0, ch=int(ch[i]), rssi=int(rssi[i]), amp=amp[i])


def quiet_level(paths):
    """A board's quiet level, as it would measure it: its detector over its
    empty / still recordings (the median of their final levels)."""
    got = []
    for p in paths:
        det = MotionDetector()
        for d in packets(p):
            det.on_csi(d)
            det.evaluate(d['ts'])
        if det.floor > 0:
            got.append(det.floor)
    return float(np.median(got)) if got else None


def ml_rows(path):
    """The boards' learned-model features (mlfeat, as the firmware computes
    them) every second of one recording: the base every training starts from."""
    ts, amp, rssi = [], [], []
    for d in packets(path):
        ts.append(d['ts'])
        amp.append(d['amp'])
        rssi.append(d['rssi'])
    if len(ts) < mlfeat.MIN_PKTS:
        return []
    t = (np.array(ts, float) - ts[0]) / 1e6
    tt, ff = mlfeat.stream_features(t, np.array(amp)[:, mlfeat.USED], np.array(rssi, float))
    rows = [[round(float(x), 4) for x in f] for ti, f in zip(tt, ff) if ti >= SKIP_S and np.all(np.isfinite(f))]
    return rows[::ML_EVERY][:MAX_WINS]


def windows(path, floor):
    """(full windows, basic windows) of one recording."""
    fe, lite, det = Features(), LiteFeatures(), MotionDetector()
    if floor:
        det.set_external(floor, 'track', 'starter')
    full, basic, t0, nxt = [], [], None, None
    for d in packets(path):
        t0 = d['ts'] if t0 is None else t0
        t = (d['ts'] - t0) / 1e6
        w = fe.feed(d, t)
        if w is not None and w['ok'] and not w['glitch'] and t >= SKIP_S:
            full.append(dict(dyn=[round(x, 5) for x in w['dyn']], t=round(t, 2)))
        det.on_csi(d)
        det.evaluate(d['ts'])
        if floor and (nxt is None or t >= nxt):
            nxt = t + 0.5
            ms, ml = det.max_scores(d['ts'])
            if ms is not None:
                lw = lite.feed(ms / (det.c['on_short'] * floor), ml / (det.c['on_long'] * floor), t)
                if lw['ok'] and t >= SKIP_S:
                    basic.append(dict(dyn=[round(x, 5) for x in lw['dyn']], t=round(t, 2)))
    pick = lambda ws: ws[::KEEP_EVERY][:MAX_WINS]
    return pick(full), pick(basic)


def build(out, cache, local=None, status=None, chips=CHIPS):
    _status(status, state='building', done=0, total=0, msg='getting the list of recordings')
    root = local or RAW
    info_path = os.path.join(local, 'data', 'dataset_info.json') if local else \
        _fetch(f'{RAW}/dataset_info.json', os.path.join(cache, 'dataset_info.json'))
    with open(info_path) as f:
        info = json.load(f)
    recs = [(lab, r) for lab, rs in info['files'].items() if lab in MAP for r in rs
            if r.get('chip') in chips and r.get('dataset_role') != 'exclude']
    total = len(recs)
    paths = {}
    for i, (lab, r) in enumerate(recs):
        _status(status, state='building', done=i, total=total * 2, msg=f'downloading {i + 1} of {total}')
        paths[r['filename']] = (os.path.join(local, 'data', lab, r['filename']) if local else
                                _fetch(f'{root}/{lab}/{r["filename"]}', os.path.join(cache, lab, r['filename'])))
    by_dev = {}
    for lab, r in recs:
        by_dev.setdefault(r.get('device_id'), []).append((lab, r))
    full, basic, ml, n = [], [], [], 0
    for dev, rs in by_dev.items():
        base = [paths[r['filename']] for lab, r in rs if lab == 'empty'] or \
               [paths[r['filename']] for lab, r in rs if lab == 'static_presence']
        floor = quiet_level(base) if base else None
        for lab, r in rs:
            _status(status, state='building', done=total + n, total=total * 2, msg=f'learning {n + 1} of {total}')
            n += 1
            fw, bw = windows(paths[r['filename']], floor)
            src = dict(label=MAP[lab], file=r['filename'], environment=r.get('environment'))
            if fw:
                full.append(dict(src, wins=fw))
            if bw:
                basic.append(dict(src, wins=bw))
            mr = ml_rows(paths[r['filename']])
            if mr:
                ml.append(dict(src, device=str(r.get('device_id') or r['filename']), rows=mr))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    got = dict(version=VERSION, source=f'https://github.com/{REPO}', ref=REF, license='GPL-3.0 (ESPectre dataset)',
               made=time.time(), win_s=WIN_S, csi=full, lite=basic, ml=ml)
    tmp = out + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(got, f)
    os.replace(tmp, out)
    _status(status, state='ready', done=total * 2, total=total * 2,
            msg=f'{len(full)} recordings for the full model, {len(basic)} for the basic one, {len(ml)} for the boards')
    return got


def load(path):
    """The starter set ({'csi': clips, 'lite': clips}) or None."""
    try:
        with open(path) as f:
            got = json.load(f)
        if isinstance(got, dict) and got.get('version') == VERSION:
            return got
    except (OSError, ValueError):
        pass
    return None


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', default=os.path.join(here, '..', 'sessions', 'espectre_prior.json'))
    ap.add_argument('--cache', default=None, help='where the downloaded recordings go (default: next to --out)')
    ap.add_argument('--from', dest='local', help='a local clone of the ESPectre repository')
    ap.add_argument('--status', help='write progress to this JSON file')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    cache = a.cache or os.path.join(os.path.dirname(out), 'espectre-data')
    try:
        got = build(out, cache, a.local, a.status)
    except Exception as e:                       # network, disk: say so, the dashboard retries later
        _status(a.status, state='failed', msg=f'{type(e).__name__}: {e}'[:200])
        print(f'starter set not built: {e}', file=sys.stderr)
        sys.exit(1)
    print(f"starter set: {len(got['csi'])} + {len(got['lite'])} recordings -> {out}")


if __name__ == '__main__':
    main()
