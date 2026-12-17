#!/usr/bin/env python3
"""Activity recognition by example (experimental, PC side only).

You show it what an activity looks like by recording a short clip (about 10 s)
of yourself doing it, and it recognises that activity when the signal looks
like one of its clips again. No training sessions: a few clips per activity,
recorded on different days, and corrections (each one becomes a clip) are
enough. When nothing looks close it says "unknown" instead of guessing.

Every board gets its own model (the dashboard keeps one per board):
  full    a board whose CSI reaches the PC (the hub, or any board on USB):
          the router link's ACKs, as below
  basic   a board heard only over the air: its sealed reports carry its two
          motion scores twice a second, nothing else. LiteFeatures turns
          them into a few numbers (how much and how steadily it moves), so
          states can be learned (empty, still, moving, your own), but not
          postures or moments. Plug the board in for those.

A starter set (espectre_prior.py) is used before you record anything: windows
of the public ESPectre dataset (empty room, someone still, someone moving),
run through these same features. Your own clips replace it activity by
activity: record "empty" and the starter's empty is no longer used.

What the full model looks at: the router link's ACKs (the link the board decides with).
Every HOP_S it takes the last WIN_S of normalised amplitudes and describes
them with a few numbers that say *how* the signal moves, more than *how much*:
  e_short, e_long   movement energy over the last 3 s and 20 s (log)
  spread, burst     whether the movement fills the window (walking) or comes
                    in one burst (sitting down, getting up)
  bands (4)         where the movement's power sits: 0.3-1, 1-3, 3-8, 8-20 Hz
  breath            a steady 8-36 /min rhythm over the last 20 s (log ratio)
  rssi_sd           signal-strength spread over the window
  shift             how far the channel's static shape moved over 20 s
plus the channel's static shape itself (52 values): where a still body is,
which is what tells sitting from lying. The shape only means something on the
channel it was recorded on, so it is compared only between clips and windows
on the same channel.

Two kinds of label:
  state   lasts (empty, still, sitting, lying, walking): every window is matched
  event   a moment (sitting down, getting up): recorded as a clip holding one
          event; it is found in the clip by its burst, and matched live only
          in windows that hold a burst

Your own activities (any label but empty, still, moving, walking) sit on top of
that: each window gets a chance for every activity (how close its two nearest
clips are), averaged over OWN_N windows, and one of yours is said when it leads
by OWN_MARGIN. Until 2026-12-16 the movement always renamed them ("sleeping" ->
"still"), so in two weeks 14 of 59,900 logged periods were the house's own.

How far to trust each one is measured, not assumed (check): every clip is
guessed from the others, and an activity's grade is how often it was right when
it was said. On a board heard over the air many can't be told apart from its two
scores alone, so since then each clip also keeps the board's 8 signal features
(mlfeat.py, sent once a second); they are used once the check shows they help.

    python activity.py sessions/raw-....log.gz      # windows of a recording
"""
import json
import math
import os
import sys
import time
from collections import deque

import numpy as np

from analyze import MAX_APS, parse_line

HOP_S = 0.5                       # a feature window every this often
WIN_S = 3.0                       # short window
LONG_S = 20.0                     # long window (breathing, energy, shape drift)
CHUNK_S = 0.25                    # sub-windows for spread / burst
FS = 50.0                         # resampling rate for the spectrum (Hz)
MIN_RATE = 15.0                   # ACKs/s below this: no verdict (a weak link reads as movement)
GLITCH_SHIFT = 0.25               # static shape jumped this far: a router glitch, not a person
USED = np.r_[1:27, 38:64]         # the LLTF's 52 used subcarriers
K = 3                             # neighbours per label
TRIM_HEAD_S, TRIM_TAIL_S = 2.0, 1.0   # a clip's start and end are dropped (tapping the button)
EVENT_HALF_S = 1.0                # an event's windows: centres within this of its peak
MAX_CLIPS = 30                    # per label; the oldest go first
SHAPE_W = 0.5                     # weight of the static shape against the movement features
UNKNOWN_X = 3.0                   # farther than this x the typical distance: "nothing close"...
FAR_X = 4.5                       # ...unless one activity wins clearly (its distance at least
CLEAR_MARGIN = 0.3                # CLEAR_MARGIN below the next one's) within this x
SAME_CLIP_X = 1.6                 # an activity with one clip: its yardstick is widened this much
# smallest per-feature spread used for scaling (so a feature that barely varies
# in the clips can't blow small differences up)
MIN_SD = np.array([0.1, 0.1, 0.15, 0.1, 0.08, 0.08, 0.08, 0.08, 0.2, 0.1, 0.02])
BANDS = ((0.3, 1.0), (1.0, 3.0), (3.0, 8.0), (8.0, 20.0))
DYN_NAMES = ('e_short', 'e_long', 'spread', 'burst', 'b_0.3-1', 'b_1-3', 'b_3-8', 'b_8-20',
             'breath', 'rssi_sd', 'shift')
N_DYN = len(DYN_NAMES)

# Labels the dashboard offers; any other name works too (kind 'state')
LABELS = {
    'empty':       dict(kind='state', name='Empty', hint='Leave the room. It waits 10 s for you to go, then records 20 s.',
                        delay=10, secs=20),
    'still':       dict(kind='state', name='Still', hint='Stay where you usually are and keep still.', delay=3, secs=10),
    'sitting':     dict(kind='state', name='Sitting', hint='Sit where you usually sit and keep still.', delay=3, secs=10),
    'lying':       dict(kind='state', name='Lying', hint='Lie where you usually lie and keep still.', delay=3, secs=10),
    'walking':     dict(kind='state', name='Walking', hint='Walk around normally.', delay=3, secs=10),
    'sit_down':    dict(kind='event', name='Sitting down', hint='Stand, then sit down once while it records.',
                        delay=3, secs=10),
    'stand_up':    dict(kind='event', name='Getting up', hint='Sit, then stand up once while it records.',
                        delay=3, secs=10),
    'lie_down':    dict(kind='event', name='Lying down', hint='Lie down once while it records.', delay=3, secs=10),
    'get_up_bed':  dict(kind='event', name='Getting out of bed', hint='Get up from lying once while it records.',
                        delay=3, secs=10),
    'standing':    dict(kind='state', name='Standing', hint='Stand where you usually stand and keep still.', delay=3, secs=10),
    'sitting_moving': dict(kind='state', name='Sitting, moving', hint='Sit and move about in your seat (typing, eating, '
                           'gesturing).', delay=3, secs=10),
    'lying_moving': dict(kind='state', name='Lying, moving', hint='Lie down and shift or turn over now and then.',
                         delay=3, secs=10),
    'moving':      dict(kind='state', name='Moving', hint='Move about where you are (tidying, getting dressed), '
                        'without walking across the room.', delay=3, secs=10),
}
# the labels a board heard only over the air can learn (no posture, no moments)
LITE_LABELS = ('empty', 'still', 'moving', 'walking')

# What a board tells by itself. Any other label you taught is one of your own activities.
BASE = ('empty', 'still', 'moving', 'walking')
NOT_LABELS = ('unknown', 'no-data', 'uncalibrated')   # verdicts that name no activity
OWN_N = 8                         # an own activity's chance: the mean of this many windows (4 s)
OWN_MARGIN = 0.05                 # ...and it must lead the next activity by this much to be said
CHANCE_B = 3.0                    # how fast a chance falls with distance
ONE_CLIP_X = 1.15                 # an activity with a single clip: its distance is widened this much
CHECK_MIN = 3                     # clips an activity needs before its grade means anything
SURE, LIKELY = 0.8, 0.55          # right this often when said (the same steps as the boards' states)
KIND_SHARE = 0.7                  # an own activity counts as still (or moving) when this much of it is
N_X = 8                           # the board's own signal features (mlfeat.FEATURES), kept with each window
X_MIN_CLIPS = 6                   # clips with them before they are tried
LONG_TRIM_S = 10.0                # a recording of 20 s or more: its first 10 s still hold what came before it

# Starter set (espectre_prior.py): its labels, and which of your own labels
# replace each one (record any of them and the starter's is no longer used)
PRIOR_CH = -2                     # the starter's channel: never matches a real one (no shape compared)
PRIOR_COVER = {
    'empty': lambda lab: lab == 'empty',
    'still': lambda lab: lab != 'empty' and AXES_MOVE(lab) == 'still',
    'moving': lambda lab: AXES_MOVE(lab) in ('moving', 'walking'),
}

# Two answers at once: each activity says what it means for the posture (where a
# still body is: compared only at the same placement) and for the movement (how
# the signal moves: compared across placements, so it survives moving the board).
# None = says nothing about that one (your own activities say nothing).
AXES = {
    'empty': ('away', 'still'), 'still': (None, 'still'), 'standing': ('standing', 'still'),
    'sitting': ('sitting', 'still'), 'lying': ('lying', 'still'), 'walking': ('standing', 'walking'),
    'sitting_moving': ('sitting', 'moving'), 'lying_moving': ('lying', 'moving'),
    'standing_moving': ('standing', 'moving'), 'moving': (None, 'moving'),
}


def AXES_MOVE(lab):
    return AXES.get(lab, (None, None))[1]


# a posture and a movement together, as the label you would record for it
_KEY = {('sitting', 'still'): 'sitting', ('lying', 'still'): 'lying', ('standing', 'still'): 'standing'}
POSTURE_NAMES = {'away': 'Away', 'standing': 'Standing', 'sitting': 'Sitting', 'lying': 'Lying'}
MOVE_NAMES = {'still': 'still', 'moving': 'moving', 'walking': 'walking'}
POSTURE_X = 1.6                   # a posture this far (in shape units) from every clip: not sure
POSTURE_MARGIN = 0.25             # ...or not this much closer than the next posture: not shown
POSTURE_TRUST = 0.8               # a posture is shown only if, tested on your own clips, its guesses
POSTURE_MIN_GUESSES = 15          # were right this often (and it was guessed at least this many times)


def combined(posture, movement):
    """(key, name) of a posture and a movement together: ('sitting_moving',
    'Sitting · moving'), ('walking', 'Walking'), ('empty', 'Empty')."""
    if posture == 'away':
        return 'empty', 'Empty'
    if movement == 'walking':
        return 'walking', 'Walking'
    if posture and movement:
        return (_KEY.get((posture, movement), f'{posture}_{movement}'),
                f'{POSTURE_NAMES[posture]} · {MOVE_NAMES[movement]}')
    if movement:
        return movement, MOVE_NAMES[movement].capitalize()
    return posture, POSTURE_NAMES[posture]


def label_info(label):
    if label not in LABELS and isinstance(label, str):   # a posture and movement together
        for p in POSTURE_NAMES:
            for m in MOVE_NAMES:
                if label == f'{p}_{m}':
                    return dict(kind='state', name=combined(p, m)[1], hint='', delay=3, secs=10)
    return LABELS.get(label, dict(kind='state', name=label.replace('_', ' ').capitalize(), hint='', delay=3,
                                  secs=10))


def _top_mean(v, k=8):
    v = np.sort(v)
    return float(v[-k:].mean())


def _pc1(x):
    """The strongest pattern common to all subcarriers of x (time x 52, each
    column centred and detrended): its time series."""
    if x.shape[0] < 4:
        return np.zeros(x.shape[0])
    # x projected on the top eigenvector of x'x: the same as the SVD's
    # u[:, 0] * s[0] (up to sign, which no spectrum sees), much cheaper
    _w, v = np.linalg.eigh(x.T @ x)
    return x @ v[:, -1]


def _detrend(x, t):
    """Remove each column's mean and straight-line trend."""
    tc = t - t.mean()
    d = float((tc * tc).sum()) or 1.0
    slope = (tc[:, None] * (x - x.mean(0))).sum(0) / d
    return x - x.mean(0) - tc[:, None] * slope


def _resample(t, x, fs):
    """x (time x n) at irregular times t onto a regular grid; (grid, values)."""
    n = int((t[-1] - t[0]) * fs)
    if n < 8:
        return None, None
    g = t[0] + np.arange(n) / fs
    return g, np.stack([np.interp(g, t, x[:, j]) for j in range(x.shape[1])], 1)


class Features:
    """Feed it every CSI packet; it makes a feature window every HOP_S from the
    router link (the AP ACK stream heard most). window() gives the latest."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.buf = deque()                       # (t, rssi, x[52]) for the chosen link
        self.counts = {}                         # AP ACK source -> packets lately
        self.src = None
        self.ch = None
        self.next_t = None
        self.last = None                         # the latest window (dict) or None
        self.last_ts = None

    def feed(self, d, t):
        """d = parsed CSI dict, t = its time in seconds (board clock). Returns a
        new window (dict) when one is due, else None."""
        if self.last_ts is not None and d['ts'] < self.last_ts - 1_000_000:
            self.reset()                         # board restarted
        self.last_ts = d['ts']
        if d['kind'] != 1 or d['src'] >= MAX_APS:
            return None
        if self.ch is not None and d['ch'] != self.ch:
            self.reset()                         # new channel: old shapes mean nothing
            self.last_ts = d['ts']               # (still watching for a restart)
        self.ch = d['ch']
        src = d['src']
        self.counts[src] = self.counts.get(src, 0) + 1
        if self.src is None or (src != self.src and self.counts[src] > 2 * self.counts.get(self.src, 0) + 50):
            self.src = src                       # follow the AP that answers most
            self.buf.clear()
        if src != self.src:
            return None
        a = np.asarray(d['amp'], dtype=float)[USED]
        m = a.mean()
        if m <= 0:
            return None
        self.buf.append((t, d['rssi'], a / m))
        while self.buf and self.buf[0][0] < t - LONG_S:
            self.buf.popleft()
        if len(self.counts) > 8 or sum(self.counts.values()) > 100_000:
            self.counts = {k: v // 2 for k, v in self.counts.items()}
        if self.next_t is None:
            self.next_t = t + WIN_S
        if t < self.next_t:
            return None
        self.next_t = t + HOP_S
        self.last = self._window(t)
        return self.last

    @staticmethod
    def is_burst(dyn):
        """One burst in the window (sitting down, getting up), not steady movement."""
        return dyn[3] > 0.6 and dyn[2] < 0.5

    def _window(self, t):
        ts = np.fromiter((p[0] for p in self.buf), float)
        xs = np.stack([p[2] for p in self.buf])
        rs = np.fromiter((p[1] for p in self.buf), float)
        w = ts >= t - WIN_S
        rate = float(w.sum()) / WIN_S
        out = dict(t=t, ch=self.ch, src=self.src, rate=rate, ok=False, glitch=False)
        if rate < MIN_RATE or w.sum() < 16:
            return out
        tw, xw = ts[w], xs[w]
        dx = _detrend(xw, tw)
        e_short = math.log10(_top_mean(dx.var(0)) + 1e-9)
        dl = _detrend(xs, ts)
        e_long = math.log10(_top_mean(dl.var(0)) + 1e-9)
        # spread / burst: energy per 0.25 s chunk
        k = np.floor((tw - tw[0]) / CHUNK_S).astype(int)
        ce = np.array([dx[k == i].var(0).mean() if (k == i).sum() >= 3 else np.nan for i in range(k.max() + 1)])
        ce = ce[np.isfinite(ce)]
        if ce.size < 4:
            return out
        spread = float((ce > 0.5 * ce.max()).mean())
        burst = math.log10((ce.max() + 1e-12) / (np.median(ce) + 1e-12))
        # where the movement's power sits (3 s, strongest common pattern)
        g, xr = _resample(tw, dx, FS)
        bands = [0.0] * len(BANDS)
        if g is not None:
            pc = _pc1(xr - xr.mean(0))
            spec = np.abs(np.fft.rfft(pc * np.hanning(pc.size))) ** 2
            f = np.fft.rfftfreq(pc.size, 1 / FS)
            tot = float(spec[(f >= BANDS[0][0]) & (f < BANDS[-1][1])].sum()) or 1e-12
            bands = [float(spec[(f >= lo) & (f < hi)].sum()) / tot for lo, hi in BANDS]
        # breathing: a peak at 8-36 /min over the long window, against 0.6-3 Hz
        breath = 0.0
        if ts[-1] - ts[0] >= 0.75 * LONG_S:
            g2, xl = _resample(ts, dl, 10.0)
            if g2 is not None:
                pc = _pc1(xl - xl.mean(0))
                spec = np.abs(np.fft.rfft(pc * np.hanning(pc.size))) ** 2
                f = np.fft.rfftfreq(pc.size, 0.1)
                br, ref = spec[(f >= 0.13) & (f <= 0.6)], spec[(f > 0.6) & (f <= 3.0)]
                if br.size and ref.size:
                    breath = math.log10((br.max() + 1e-12) / (np.median(ref) + 1e-12))
        shape = xw.mean(0)
        old = xs[ts < ts[0] + WIN_S].mean(0)
        shift = float(np.abs(shape - old).mean())
        out.update(ok=True, glitch=shift > GLITCH_SHIFT,
                   dyn=[e_short, e_long, spread, burst, *bands, breath, float(rs[w].std()), shift],
                   shape=shape.tolist())
        return out


# ---------------------------------------------------------------- basic model (reports only)
LITE_NAMES = ('k_short_3s', 'k_long_3s', 'k_short_20s', 'k_long_20s', 'k_peak_3s', 'spread_20s', 'k_sd_20s')
N_LITE = len(LITE_NAMES)
LITE_MIN_SD = np.array([0.05, 0.05, 0.05, 0.05, 0.05, 0.15, 0.2])
LITE_MIN_N = 24                   # reports in the long window before a verdict (12 s at 2 a second)


def _lg(x):
    return math.log10(max(float(x), 0.0) + 0.02)


class LiteFeatures:
    """For a board heard only over the air. Its reports (twice a second) say
    its fast and slow motion scores as multiples of its own thresholds (1 =
    at the threshold), measured against its own quiet level, so they compare
    across rooms. Every report makes a window: how much it moves over 3 s and
    20 s, its peak, whether movement fills the 20 s, and how much it varies."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.buf = deque()                       # (t, k_short, k_long)
        self.ch = self.src = None
        self.last = None
        self.last_t = None

    @staticmethod
    def is_burst(_dyn):
        return False                             # no moments from reports

    def feed(self, ks, kl, t):
        if self.last_t is not None and (t < self.last_t or t - self.last_t > 10):
            self.buf.clear()                     # a gap or the clock went back: start over
        self.last_t = t
        self.buf.append((t, float(ks), float(kl)))
        while self.buf and self.buf[0][0] < t - LONG_S:
            self.buf.popleft()
        a = np.array(self.buf)
        s3 = a[a[:, 0] >= t - WIN_S]
        out = dict(t=t, ch=None, src=None, rate=round(len(s3) / WIN_S, 1), ok=False, glitch=False, why='starting')
        if len(a) >= LITE_MIN_N and len(s3) >= 3:
            c = a[:, 1]
            out.update(ok=True, shape=[], dyn=[
                _lg(s3[:, 1].mean()), _lg(s3[:, 2].mean()), _lg(c.mean()), _lg(a[:, 2].mean()), _lg(s3[:, 1].max()),
                float((c > 0.5 * c.max()).mean()) if c.max() > 0 else 1.0, _lg(c.std())])
        self.last = out
        return out


def lite_windows(series):
    """Basic-model windows of a (t, k_short, k_long) series."""
    f = LiteFeatures()
    for t, ks, kl in series:
        yield f.feed(ks, kl, t)


# ---------------------------------------------------------------- clips + matching
class Activities:
    """The clips you recorded and the matcher. Clips are saved in `path`
    (sessions/activities.json); each holds the feature windows it recorded."""

    def __init__(self, path=None, clock=time.time, mode='csi'):
        self.path, self.clock, self.mode = path, clock, mode
        full = mode == 'csi'
        self.n_dyn, self.n_shape = (N_DYN, len(USED)) if full else (N_LITE, 0)
        self.min_sd = MIN_SD if full else LITE_MIN_SD
        self.clips = []                  # your own clips (saved)
        self.prior = []                  # the starter set's (never saved here; set_prior)
        self._use = []                   # what is matched: your clips + the starter's not replaced
        self.feat = Features() if full else LiteFeatures()
        self.rec = None                  # recording in progress: dict(label, start, end, wins)
        self.recent = deque(maxlen=6)    # the last matches (for smoothing)
        self.recent_pm = (deque(maxlen=6), deque(maxlen=6))   # the same for posture, movement
        self.recent_p = deque(maxlen=OWN_N)   # the last windows' chances, {label: 0..1}
        self.motion = None               # the board's own verdict now (None: it can't say); set by the dashboard
        self.extra = None                # () -> the board's 8 signal features now, or None; set by the dashboard
        self.use_x = False               # the check showed the signal features help
        self.quality, self.own_kind = {}, {}   # check(): how right each activity is; which are still / moving
        self._checked = None             # the matrix the check was made on
        self.place = None                # where the board and router are now (the dashboard sets it)
        self.posture_check, self.posture_ok = {}, set()   # _self_test: which postures can be shown
        self.result = None               # the latest verdict (dict)
        self.events = deque(maxlen=50)   # dict(t, label, dist): events seen
        self._event_hold = 0.0
        self._scale = None
        self.history = deque(maxlen=int(30 / HOP_S))   # recent windows, for corrections
        self.last_saved = None           # dict(label, ok, windows, t) of the last recording
        self.load()

    # ---------- storage ----------
    def load(self):
        if not self.path:
            return
        try:
            with open(self.path) as f:
                got = json.load(f)
            clips = got.get('clips', []) if isinstance(got, dict) else []
            self.clips = [c for c in clips if self._clip_ok(c)]
        except (OSError, ValueError, TypeError, AttributeError):
            self.clips = []
        self._scale = None

    def _clip_ok(self, c):
        try:
            return (isinstance(c['label'], str) and 0 < len(c['label']) <= 32 and c['wins'] and
                    all(len(w['dyn']) == self.n_dyn and len(w.get('shape') or []) == self.n_shape
                        for w in c['wins']))
        except (KeyError, TypeError):
            return False

    def set_prior(self, clips):
        """The starter set: a list of clips (label, wins) for this model's mode."""
        out = []
        for i, c in enumerate(clips or []):
            # no shape in the starter set (it only means something in your room): zeros, never compared
            c = dict(c, wins=[dict(w, shape=[0.0] * self.n_shape) for w in c.get('wins', [])])
            if c.get('label') in PRIOR_COVER and self._clip_ok(c):
                out.append(dict(id=f'p{i:03d}', label=c['label'], kind='state', t=0.0, place=None, source='espectre',
                                ch=PRIOR_CH if self.n_shape else None, wins=c['wins']))
        self.prior = out
        self._scale = None

    def prior_used(self):
        """{starter label: True if used, False if your clips replaced it}."""
        out = {}
        for p in self.prior:
            out[p['label']] = not any(PRIOR_COVER[p['label']](c['label']) for c in self.clips)
        return out

    def _used(self):
        self._prep()
        return self._use

    def save(self):
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path) or '.', exist_ok=True)
        tmp = self.path + '.tmp'
        r = lambda v: [round(x, 5) for x in v]
        clips = [dict(c, wins=[dict(dyn=r(w['dyn']), shape=r(w['shape']), t=w.get('t', 0),
                                    **({'x': r(w['x'])} if w.get('x') else {})) for w in c['wins']])
                 for c in self.clips]
        with open(tmp, 'w') as f:
            json.dump(dict(version=1, clips=clips), f)
        os.replace(tmp, self.path)

    def add_clip(self, label, wins, ch, source='recorded', t=None):
        """Store windows as a clip; returns it (None if there is nothing usable)."""
        wins = [dict(dyn=w['dyn'], shape=w['shape'], t=round(w['t'], 2), **({'x': list(w['x'])} if w.get('x') else {}))
                for w in wins if w.get('ok') and not w.get('glitch')]
        if not wins:
            return None
        c = dict(id=f"{int((t or self.clock()) * 1000):x}{len(self.clips):02x}", label=label, place=self.place,
                 kind=label_info(label)['kind'], t=t or self.clock(), ch=ch, source=source, wins=wins)
        self.clips.append(c)
        mine = [x for x in self.clips if x['label'] == label]
        for old in mine[:-MAX_CLIPS]:            # oldest first
            self.clips.remove(old)
        self._scale = None
        self.save()
        return c

    def delete(self, clip_id):
        n = len(self.clips)
        self.clips = [c for c in self.clips if c['id'] != clip_id]
        if len(self.clips) != n:
            self._scale = None
            self.save()
        return len(self.clips) != n

    def clear(self, label=None):
        self.clips = [c for c in self.clips if label is not None and c['label'] != label]
        self._scale = None
        self.save()

    def rename(self, label, to):
        """Every clip of `label` becomes one of `to` (which may have clips already); how many."""
        mine = [c for c in self.clips if c['label'] == label]
        for c in mine:
            c.update(label=to, kind=label_info(to)['kind'])
        if mine:
            for old in sorted((c for c in self.clips if c['label'] == to), key=lambda c: c['t'])[:-MAX_CLIPS]:
                self.clips.remove(old)
            self._scale = None
            self.save()
        return len(mine)

    # ---------- recording ----------
    def start(self, label, now, delay=None, secs=None):
        """Start recording `label` after `delay` s, for `secs` s (board clock)."""
        info = label_info(label)
        delay = info['delay'] if delay is None else delay
        secs = info['secs'] if secs is None else secs
        self.rec = dict(label=label, kind=info['kind'], start=now + delay, end=now + delay + secs, wins=[],
                        ch=None)

    def cancel(self):
        self.rec = None

    def recording(self, now):
        """What the page shows while recording: dict or None."""
        r = self.rec
        if not r:
            return None
        if now < r['start']:
            return dict(label=r['label'], phase='countdown', left=round(r['start'] - now, 1))
        return dict(label=r['label'], phase='recording', left=round(max(0.0, r['end'] - now), 1),
                    total=round(r['end'] - r['start'], 1), got=len(r['wins']))

    def _finish(self):
        r, self.rec = self.rec, None
        head = LONG_TRIM_S if r['end'] - r['start'] >= LONG_S else TRIM_HEAD_S + WIN_S
        wins = [w for w in r['wins'] if r['start'] + head <= w['t'] <= r['end'] - TRIM_TAIL_S]
        if r['kind'] == 'event':
            wins = self._event_windows(r['wins'])
        c = self.add_clip(r['label'], wins, r['ch'])
        self.last_saved = dict(label=r['label'], ok=c is not None, windows=len(c['wins']) if c else 0,
                               t=self.clock())
        return c

    @staticmethod
    def _event_windows(wins):
        """The windows around a clip's one event: the window whose 3 s holds the
        biggest burst, and its neighbours within EVENT_HALF_S."""
        good = [w for w in wins if w.get('ok') and not w.get('glitch')]
        if not good:
            return []
        peak = max(good, key=lambda w: w['dyn'][0])            # most energy in 3 s
        return [w for w in good if abs(w['t'] - peak['t']) <= EVENT_HALF_S]

    # ---------- matching ----------
    def _prep(self):
        """Per-feature scales (how much each varies across all clips, so no one
        number dominates), the scale of shape differences, and the typical
        distance from a window to its nearest neighbour of the same label: the
        yardstick for "close" and "unknown"."""
        if self._scale is not None:
            return self._scale
        # every clip window as rows of arrays, so distances are computed for
        # all of them at once (a Python loop per pair took seconds with many
        # clips, and the dashboard waits for this)
        used = self.prior_used()
        self._use = self.clips + [p for p in self.prior if used.get(p['label'])]
        rows = [(i, c, w) for i, c in enumerate(self._use) for w in c['wins']]
        if not rows:
            self._scale = dict(sd=np.ones(self.n_dyn), shape=0.02, typ=1.0, sdx=np.ones(N_X))
            self._mat = None
            return self._scale
        labs = sorted({c['label'] for _i, c, _w in rows})
        m = dict(dyn=np.array([w['dyn'] for _i, _c, w in rows], float),
                 shape=np.array([w['shape'] for _i, _c, w in rows], float).reshape(len(rows), self.n_shape),
                 prior=np.array([c.get('source') == 'espectre' for _i, c, _w in rows]),
                 lab=np.array([labs.index(c['label']) for _i, c, _w in rows]),
                 clip=np.array([i for i, _c, _w in rows]),
                 ch=np.array([-1 if c['ch'] is None else c['ch'] for _i, c, _w in rows]),
                 t=np.array([w.get('t', 0) for _i, _c, w in rows], float), labs=labs,
                 post=np.array([AXES.get(c['label'], (None, None))[0] or '' for _i, c, _w in rows]),
                 move=np.array([AXES.get(c['label'], (None, None))[1] or '' for _i, c, _w in rows]),
                 x=np.array([self._x_ok(w.get('x')) for _i, _c, w in rows], float),
                 place=[c.get('place') for _i, c, _w in rows])
        m['starts'] = np.flatnonzero(np.r_[True, np.diff(m['clip']) != 0])   # each clip's first row
        m['clip_lab'] = m['lab'][m['starts']]
        m['has_x'] = np.isfinite(m['x']).all(1)
        # how much each number varies within the same activity (averaged over
        # activities): pooling all windows would let the most uniform activity
        # (a still room) set the scale and blow every other difference up
        spreads = []
        for j in range(len(labs)):
            d = m['dyn'][m['lab'] == j]
            if len(d) >= 3:
                spreads.append(np.median(np.abs(d - np.median(d, 0)), 0) * 1.4826)
        sd = np.mean(spreads, 0) if spreads else np.zeros(self.n_dyn)
        sd = np.maximum(sd, self.min_sd)
        # shape: half the median difference between any two windows, so a
        # typical difference counts about as much as one feature's
        sh = m['shape'][~m['prior']]
        shape = 0.02
        if self.n_shape and len(sh) > 1:
            pick = sh[:: max(1, len(sh) // 60)]
            diffs = np.abs(pick[:, None, :] - pick[None, :, :]).mean(2)
            iu = np.triu_indices(len(pick), 1)
            shape = float(np.median(diffs[iu])) if iu[0].size else 0.02
        self._scale = dict(sd=sd, shape=max(shape, 0.005) * 2.0, typ=1.0, sdx=self._x_scale(m))
        self._mat = m
        # nearest neighbour of the same label: in another clip when there is
        # one, else in the same clip but not overlapping (>= WIN_S apart)
        clips_of = {j: set(m['clip'][m['lab'] == j].tolist()) for j in range(len(labs))}
        near = []
        step = max(2, len(rows) // 600)          # a big starter set: a sample is enough
        for r in range(0, len(rows), step):
            j, ci = m['lab'][r], m['clip'][r]
            dist = self._dists(m['dyn'][r], m['shape'][r], m['ch'][r])
            if len(clips_of[j]) > 1:
                cand, k = (m['lab'] == j) & (m['clip'] != ci), 1.0
            else:                                 # one clip: its own windows are more alike than
                cand = (m['clip'] == ci) & (np.abs(m['t'] - m['t'][r]) >= WIN_S)   # any later moment,
                k = SAME_CLIP_X                                                     # so allow more
            if cand.any():
                near.append(k * float(dist[cand].min()))
        if near:
            self._scale['typ'] = max(float(np.median(near)), 0.3)
        self._self_test()
        return self._scale

    def _self_test(self):
        """Which postures can be trusted: each still or fidgeting window of a
        posture clip is guessed from the *other* clips (same channel); a posture
        is trusted when its guesses were right at least POSTURE_TRUST of the
        time. Stored as self.posture_check = {posture: (right, guessed)}."""
        m, sc = self._mat, self._scale
        self.posture_check, self.posture_ok = {}, set()
        if m is None or not self.n_shape:
            return
        cand = (m['post'] != '') & (m['move'] != 'walking') & ~m['prior']
        idx = np.flatnonzero(cand)
        if len(set(m['post'][idx])) < 2:
            return
        guessed, right = {}, {}
        for r in idx[:: max(1, len(idx) // 400)]:             # at most ~400 windows: quick
            pool = cand & (m['clip'] != m['clip'][r]) & (m['ch'] == m['ch'][r])
            if len(set(m['post'][pool])) < 2:
                continue
            d = np.mean(np.abs(m['shape'] - m['shape'][r]), 1) / sc['shape']
            scores = {}
            for v in set(m['post'][pool]):
                x = d[pool & (m['post'] == v)]
                k = min(K, x.size)
                scores[v] = float(np.partition(x, k - 1)[:k].mean())
            best = min(scores, key=scores.get)
            second = sorted(scores.values())[1]
            if scores[best] > POSTURE_X or (second - scores[best]) / (second + 1e-9) < POSTURE_MARGIN:
                continue                                     # it would not be shown anyway
            guessed[best] = guessed.get(best, 0) + 1
            right[best] = right.get(best, 0) + (best == m['post'][r])
        for v in sorted(set(m['post'][idx])):
            g, ok = guessed.get(v, 0), right.get(v, 0)
            self.posture_check[v] = (ok, g)
            if g >= POSTURE_MIN_GUESSES and ok >= POSTURE_TRUST * g:
                self.posture_ok.add(v)

    @staticmethod
    def _x_ok(x):
        """A window's signal features, or NaNs (older clips have none)."""
        if isinstance(x, (list, tuple)) and len(x) == N_X and all(isinstance(v, (int, float)) and math.isfinite(v) for v in x):
            return list(x)
        return [math.nan] * N_X

    @staticmethod
    def _x_scale(m):
        """Each signal feature's spread within an activity (as for dyn), never under a
        fifth of its spread over everything."""
        hx = m['has_x']
        if hx.sum() < 3:
            return np.ones(N_X)
        spreads = []
        for j in np.unique(m['lab'][hx]):
            d = m['x'][hx & (m['lab'] == j)]
            if len(d) >= 3:
                spreads.append(np.median(np.abs(d - np.median(d, 0)), 0) * 1.4826)
        sd = np.mean(spreads, 0) if spreads else np.zeros(N_X)
        return np.maximum(sd, 0.2 * m['x'][hx].std(0) + 1e-3)

    def _dists(self, dyn, shape, ch, x=None, mat=None, scale=None):
        """Distance from one window to every clip window (an array, in _mat's order).
        x: its signal features, compared with the clips that have them (the rest by dyn alone)."""
        s, m = scale or self._scale, mat or self._mat
        dd = (m['dyn'] - np.asarray(dyn, float)) / s['sd']
        d = np.mean(dd * dd, 1)
        if x is not None and m['has_x'].any():
            hx = m['has_x']
            xx = (m['x'][hx] - np.asarray(x, float)) / s['sdx']
            d[hx] = (d[hx] * self.n_dyn + np.sum(xx * xx, 1)) / (self.n_dyn + N_X)
        same = m['ch'] == (-1 if ch is None else ch)          # where a still body is: same channel only
        if self.n_shape and same.any():
            sh = np.mean(np.abs(m['shape'][same] - np.asarray(shape, float)), 1) / s['shape']
            d[same] += SHAPE_W * sh * sh
            # the starter set has no shape: it pays a typical shape difference,
            # so it doesn't win just by having nothing to compare
            d[m['prior']] += SHAPE_W * float(np.median(sh * sh))
        return np.sqrt(d)

    def match(self, w):
        """Score one window against every clip: {label: mean distance to its K
        nearest windows}."""
        self._prep()
        m = self._mat
        if m is None:
            return {}
        dist = self._dists(w['dyn'], w['shape'], w['ch'], self._x_of(w))
        scores = {}
        for j, lab in enumerate(m['labs']):
            v = dist[m['lab'] == j]
            k = min(K, v.size)
            scores[lab] = float(np.partition(v, k - 1)[:k].mean())
        return scores

    # ---------- your own activities: a chance for each, and how far to trust it ----------
    def _x_of(self, w):
        x = w.get('x') if self.use_x else None
        return x if x and math.isfinite(self._x_ok(x)[0]) else None

    def is_own(self, label):
        """One of your own activities: not what the board tells by itself. With the full model
        the built-in postures keep their own test (posture_ok, this placement only)."""
        return isinstance(label, str) and label not in BASE and label not in NOT_LABELS and \
            label_info(label)['kind'] == 'state' and (not self.n_shape or label not in AXES)

    @staticmethod
    def _chances(dist, m, skip=None, drop=()):
        """{label: chance} from one window's distances: each label by its two nearest clips
        (the nearest window of each), so thirty clips of one don't outweigh three of another."""
        near = np.minimum.reduceat(dist, m['starts'])
        if skip is not None:
            near[skip] = np.inf
        out = {}
        for j, lab in enumerate(m['labs']):
            if lab in drop or label_info(lab)['kind'] != 'state':
                continue
            v = np.sort(near[m['clip_lab'] == j])
            v = v[np.isfinite(v)][:2]
            if v.size:
                out[lab] = float(v.mean()) * (ONE_CLIP_X if v.size == 1 else 1.0)
        if not out:
            return {}, None
        lo = min(out.values())
        p = {k: math.exp(-CHANCE_B * (v - lo)) for k, v in out.items()}
        tot = sum(p.values())
        return {k: v / tot for k, v in p.items()}, lo

    def _ruled_out(self):
        """The labels the board's own verdict rules out now: nothing still while it says
        motion, no walking or moving about while it says none."""
        if self.motion is None:
            return set()
        no = ('still',) if self.motion else ('moving', 'walking')
        return {lab for lab in self._mat['labs'] if AXES_MOVE(lab) in no and (not self.is_own(lab))
                or self.motion and self.own_kind.get(lab) == 'still'}

    def _with_own(self, r, w):
        """Every activity's chance (r['chances'], the page's bars), and one of your own as the
        answer when it has led them all for the last windows."""
        dist = self._dists(w['dyn'], w['shape'], w['ch'], self._x_of(w))
        p, lo = self._chances(dist, self._mat, drop=self._ruled_out())
        if not p:
            return r
        self.recent_p.append(p)
        keys = set(p)
        avg = {k: sum(q.get(k, 0.0) for q in self.recent_p) / len(self.recent_p) for k in keys}
        r['chances'] = {k: round(v, 3) for k, v in avg.items()}
        order = sorted(avg, key=avg.get, reverse=True)
        lead = avg[order[0]] - (avg[order[1]] if len(order) > 1 else 0.0)
        if self.is_own(order[0]) and len(self.recent_p) >= OWN_N // 2 and lead >= OWN_MARGIN \
                and lo <= FAR_X * self._scale['typ']:
            r.update(state=order[0], name=label_info(order[0])['name'], own=True, conf=self.grade(order[0]))
            r.pop('why', None)
        return r

    def grade(self, label):
        """'sure', 'likely' or 'maybe': how often this activity was right when it was said,
        each clip guessed from the others (check)."""
        q = self.quality.get(label)
        if not q or q['clips'] < CHECK_MIN or q['found'] < 2:
            return 'maybe'
        return 'sure' if q['right'] >= SURE and q['found'] >= CHECK_MIN else 'likely' if q['right'] >= LIKELY else 'maybe'

    @property
    def check_due(self):
        return bool(self.clips) and self._scale is not None and self._checked is not self._mat

    def check(self, m=None, sc=None):
        """Guess every clip of yours from the others, with and without the signal features, and
        keep what that says: quality {label: clips, said, found, right, mixed}, own_kind, use_x.
        Takes up to a second with many clips, so the dashboard runs it beside its lock: it works
        on one matrix and its result only counts if the clips haven't changed since."""
        if m is None or sc is None:
            self._prep()
            m, sc = self._mat, self._scale
        if m is None:
            return False
        plain = self._check(m, sc, False)
        best, use = plain, False
        with_x = {int(i) for i in np.unique(m['clip'][m['has_x']])}
        if len(with_x) >= X_MIN_CLIPS:
            a, b = self._check(m, sc, False, with_x), self._check(m, sc, True, with_x)
            if b[2] > a[2]:                          # right on more of the clips that have them
                best, use = self._check(m, sc, True), True
        if self._mat is not m:
            return False
        self.quality, self.own_kind, self.use_x = best[0], best[1], use
        self._checked = m
        return True

    def _check(self, m, sc, use_x, only=None):
        """(quality, own_kind, clips guessed right) for check()."""
        ends = np.r_[m['starts'][1:], len(m['lab'])]
        said, right, n, mixed, still = {}, {}, {}, {}, {}
        for i, (a, b) in enumerate(zip(m['starts'], ends)):
            lab = m['labs'][m['clip_lab'][i]]
            if m['prior'][a] or label_info(lab)['kind'] != 'state' or (only is not None and int(m['clip'][a]) not in only):
                continue
            tot = {}
            for r in range(a, b, 2):                      # every other window: they overlap
                x = m['x'][r] if use_x and m['has_x'][r] else None
                d = self._dists(m['dyn'][r], m['shape'][r], m['ch'][r], x, m, sc)
                p, _lo = self._chances(d, m, skip=i)
                for k, v in p.items():
                    tot[k] = tot.get(k, 0.0) + v
                if self.is_own(lab):                      # does it look still or moving to the board's own labels?
                    base = (m['move'] != '') & ~np.isin(m['lab'], [j for j, x_ in enumerate(m['labs']) if self.is_own(x_)])
                    if base.any():
                        mv = m['move'][base][int(np.argmin(d[base]))]
                        still.setdefault(lab, []).append(mv == 'still')
            n[lab] = n.get(lab, 0) + 1
            if not tot:
                continue
            top = max(tot, key=tot.get)
            said[top] = said.get(top, 0) + 1
            if top == lab:
                right[lab] = right.get(lab, 0) + 1
            else:
                mixed.setdefault(lab, {})[top] = mixed.get(lab, {}).get(top, 0) + 1
        q = {k: dict(clips=n[k], said=said.get(k, 0), found=right.get(k, 0), right=round(right.get(k, 0) / max(1, said.get(k, 0)), 2),
                     mixed=sorted(mixed.get(k, {}).items(), key=lambda kv: -kv[1])[:3]) for k in n}
        kind = {}
        for k, v in still.items():
            f = sum(v) / len(v)
            kind[k] = 'still' if f >= KIND_SHARE else 'moving' if f <= 1 - KIND_SHARE else None
        return q, kind, sum(right.values())

    def labels(self):
        """Your own clips by label."""
        out = {}
        for c in self.clips:
            o = out.setdefault(c['label'], dict(label=c['label'], name=label_info(c['label'])['name'],
                                                kind=c['kind'], clips=0, last=0.0, chs=set()))
            o['clips'] += 1
            o['last'] = max(o['last'], c['t'])
            o['chs'].add(c['ch'])
        for o in out.values():
            o['chs'] = sorted(x for x in o['chs'] if x is not None)
        return out

    # ---------- live ----------
    def feed(self, d, t):
        """Every CSI packet (full model). Returns the new verdict when a window was made."""
        w = self.feat.feed(d, t)
        return None if w is None else self.feed_window(w)

    def feed_scores(self, ks, kl, t, motion=None):
        """Every report of a board heard over the air (basic model). motion:
        the board's own verdict; the activity never contradicts it."""
        self.motion = motion
        r = self.feed_window(self.feat.feed(ks, kl, t))
        if r is not None and motion is not None:
            r = self.result = self.agree(r, motion)
        return r

    def agree(self, r, motion):
        """The board's motion verdict wins: where the model says "empty" or
        "sitting" while the board says motion (or "walking" while the board
        says nothing moves), the board is right, and the activity follows it.
        Used for every model (the dashboard passes the board's steadied state),
        so the Activity page never says walking under "All quiet"."""
        st = r.get('state')
        if st in ('uncalibrated', 'no-data') or r.get('own'):     # yours: _ruled_out has seen to it
            return r
        mv = AXES_MOVE(st) if st in AXES else None
        labs = {c['label'] for c in self._use}
        if motion and (mv == 'still' or st == 'unknown'):
            to = next((x for x in ('moving', 'walking') if x in labs), None)
        elif not motion and mv in ('moving', 'walking'):
            to = 'still' if 'still' in labs else None
        else:
            return r
        if to is None or to == st:
            return r
        return dict(r, state=to, name=label_info(to)['name'], conf='likely', label_only=st, by_board=True)

    def feed_window(self, w):
        if self.extra is not None and w.get('ok') and 'x' not in w and (x := self.extra()) is not None:
            w['x'] = x
        self.history.append(w)
        r = self.rec
        if r is not None and w['t'] < r['start'] - 61:
            self.rec = r = None                  # the board's clock jumped back (restart, demo loop)
        if r is not None:
            if r['start'] <= w['t']:
                r['ch'] = r['ch'] or w['ch']
                r['wins'].append(w)
            if w['t'] >= r['end']:
                self._finish()
        self.result = self._verdict(w)
        return self.result

    def _verdict(self, w):
        r = self._verdict1(w)
        if w.get('ok') and not w.get('glitch') and any(c['label'] in AXES for c in self._used()):
            r = self._with_axes(r, w)
        if w.get('ok') and not w.get('glitch') and self._used():
            r = self._with_own(r, w)
        return r

    def _verdict1(self, w):
        base = dict(t=w['t'], ch=w['ch'], rate=round(w['rate']))
        if not self._used():
            return dict(base, state='uncalibrated')
        if not w['ok']:
            self.recent.clear()
            self.recent_p.clear()
            return dict(base, state='no-data', why=w.get('why') or ('weak link' if w['rate'] < MIN_RATE else 'starting'))
        if w['glitch']:
            return dict(base, state='unknown', why='router glitch')
        scores = self.match(w)
        typ = self._scale['typ']
        kinds = {c['label']: c['kind'] for c in self._use}
        is_burst = self.feat.is_burst(w['dyn'])
        # events: only in a burst, and only once per burst
        ev = sorted((v, lab) for lab, v in scores.items() if kinds[lab] == 'event')
        if ev and is_burst and w['t'] >= self._event_hold and ev[0][0] <= UNKNOWN_X * typ:
            st = sorted(v for lab, v in scores.items() if kinds[lab] == 'state')
            if not st or ev[0][0] < st[0]:
                self.events.append(dict(t=w['t'], label=ev[0][1], name=label_info(ev[0][1])['name'],
                                        dist=round(ev[0][0], 2)))
                self._event_hold = w['t'] + WIN_S
        st = sorted((v, lab) for lab, v in scores.items() if kinds[lab] == 'state')
        if not st:
            return dict(base, state='unknown', why='no states calibrated', scores=self._rounded(scores))
        best, lab = st[0]
        second = st[1][0] if len(st) > 1 else best * 2 + typ
        margin = (second - best) / (second + 1e-9)
        # close to a clip, or a clear winner that is not far off: a match
        near = best <= UNKNOWN_X * typ or (best <= FAR_X * typ and margin >= CLEAR_MARGIN)
        self.recent.append(lab if near else None)
        votes = [x for x in self.recent if x is not None]
        top = max(set(votes), key=votes.count) if votes else None
        if top is None or votes.count(top) < max(2, len(self.recent) // 2):
            return dict(base, state='unknown', why='changing' if near else 'nothing close',
                        scores=self._rounded(scores), best=lab)
        conf = 'close' if best <= 1.5 * typ and margin > 0.2 else 'likely'
        return dict(base, state=top, name=label_info(top)['name'], conf=conf, dist=round(best / typ, 2),
                    scores=self._rounded(scores))

    def _here(self, m, ch):
        """Which clip windows were recorded at the current placement (and channel).
        Clips from before placements were kept count as here until the board is
        first marked as moved."""
        legacy = self.place is None or self.place.endswith('|0')
        return np.array([(p == self.place) if p else legacy for p in m['place']]) & (m['ch'] == (-1 if ch is None else ch))

    def _axes(self, w):
        """(posture, movement): each the best value and whether it is a match,
        or None. Movement compares how the signal moves, against every clip;
        posture compares where a still body is (the channel's shape), only
        against clips recorded here."""
        m, sc = self._mat, self._scale
        if m is None:
            return None, None
        if not self.n_shape:                  # the basic model: movement only
            dd = (m['dyn'] - np.asarray(w['dyn'], float)) / sc['sd']
            dyn = np.sqrt(np.mean(dd * dd, 1))
            vals = {v for v in m['move'] if v}
            sc_ = {v: float(np.sort(dyn[m['move'] == v])[:K].mean()) for v in vals}
            if not sc_:
                return None, None
            best = min(sc_, key=sc_.get)
            return None, (best, sc_[best] <= UNKNOWN_X * sc['typ'])
        dd = (m['dyn'] - np.asarray(w['dyn'], float)) / sc['sd']
        dyn = np.sqrt(np.mean(dd * dd, 1))
        out = []
        for col, dist, lim in (('move', dyn, UNKNOWN_X * sc['typ']), ('post', None, POSTURE_X)):
            if col == 'post':
                # a walking body has no one place: posture comes from still or fidgeting clips,
                # and only when there are two postures to tell apart
                here = self._here(m, w['ch']) & (m['post'] != '') & (m['move'] != 'walking')
                if len(set(m['post'][here])) < 2:
                    out.append(None)
                    continue
                dist = np.full(len(m['post']), np.inf)
                dist[here] = np.mean(np.abs(m['shape'][here] - np.asarray(w['shape'], float)), 1) / sc['shape']
            vals = sorted({v for v in m[col] if v})
            scores = {}
            for v in vals:
                d = dist[(m[col] == v) & np.isfinite(dist)]
                if d.size:
                    k = min(K, d.size)
                    scores[v] = float(np.partition(d, k - 1)[:k].mean())
            if not scores:
                out.append(None)
                continue
            best = min(scores, key=scores.get)
            ok = scores[best] <= lim
            if col == 'post' and len(scores) > 1:     # posture is hard: only when it clearly wins
                second = sorted(scores.values())[1]
                ok = ok and (second - scores[best]) / (second + 1e-9) >= POSTURE_MARGIN
                ok = ok and best in self.posture_ok   # ...and your clips showed it can be trusted
            out.append((best, ok))
        return out[1], out[0]

    def _vote(self, dq, got):
        """Smooth one axis like the main verdict: a value shows once it has most
        of the last few windows."""
        dq.append(got[0] if got and got[1] else None)
        votes = [x for x in dq if x is not None]
        top = max(set(votes), key=votes.count) if votes else None
        return str(top) if top is not None and votes.count(top) >= max(2, len(dq) // 2) else None

    def _with_axes(self, r, w):
        """Add posture and movement to a verdict; their combination names it
        (e.g. 'Sitting · moving') when the movement is known."""
        try:
            post, move = self._axes(w)
        except (ValueError, KeyError):
            return r
        p = self._vote(self.recent_pm[0], post)
        mv = self._vote(self.recent_pm[1], move)
        r['posture'] = p
        r['movement'] = mv
        r['posture_here'] = post is not None          # False: no posture clips at this placement yet
        st = r['state']
        # "empty" is still too, and says more: the movement mustn't rename it
        # (it used to: an empty room read "Still" whenever posture was unsure)
        agrees = st == 'empty' and mv == 'still' and p in (None, 'away')
        if mv and st not in ('uncalibrated', 'no-data') and not agrees and self.events_only is False:
            key, name = combined(p, mv)
            if r['state'] == 'unknown' or key != r['state']:
                r['label_only'] = r['state']          # what the single-label match said
            r['state'], r['name'] = key, name
            r.setdefault('conf', 'likely')
        return r

    events_only = False                           # (all clips are moments: no posture or movement)

    @staticmethod
    def _rounded(scores):
        return {k: round(v, 2) for k, v in scores.items()}

    def correct(self, label, now, secs=6.0):
        """The verdict was wrong (or right): keep the last `secs` of windows as a
        clip of `label`. Returns the clip or None."""
        wins = [w for w in self.history if w['t'] >= now - secs and w['ok'] and not w['glitch']]
        if not wins:
            return None
        return self.add_clip(label, wins, wins[-1]['ch'], source='correction')


def windows_of(lines):
    """Feature windows of a recording (lines of a raw log)."""
    f = Features()
    t0 = None
    for line in lines:
        got = parse_line(line)
        if not got or got[0] != 'csi':
            continue
        d = got[1]
        t0 = d['ts'] if t0 is None else t0
        w = f.feed(d, (d['ts'] - t0) / 1e6)
        if w is not None:
            yield w


def main():
    import gzip
    path = sys.argv[1]
    op = gzip.open if path.endswith('.gz') else open
    with op(path, 'rt', errors='ignore') as fh:
        print('    t  ' + ' '.join(f'{n:>8}' for n in DYN_NAMES))
        for w in windows_of(fh):
            if w['ok']:
                print(f"{w['t']:5.1f}  " + ' '.join(f'{v:8.3f}' for v in w['dyn']) + ('  glitch' if w['glitch'] else ''))


if __name__ == '__main__':
    main()
