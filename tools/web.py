#!/usr/bin/env python3
"""Web dashboard for the CSI motion sensor: the live view in a browser.

    python web.py /dev/ttyACM0                 # real board, http://localhost:8765
    python fake_csi.py --realtime --loop | python web.py -      # demo, no hardware

Same processing as gui.py (its State class), and with a board it logs to
sessions/ exactly like record.py. The server listens on 127.0.0.1 only, so
nothing else on your network can reach it; from a phone, use an SSH tunnel
(ssh -L 8765:localhost:8765 you@this-pc, then open http://localhost:8765).
--host 0.0.0.0 opens it to your LAN instead (anyone there can then see it and
send commands to the board).

Live data reaches the page as Server-Sent Events; commands come back as JSON
POSTs, which must carry an X-Ackwave header (a cross-site page can't add it
without a CORS preflight, which this server never grants) and a Host header
naming this server (no DNS rebinding).
"""
import argparse
import datetime
import json
import zlib
import math
import os
import queue
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np

from collections import deque

import subprocess

import espectre_prior
import actlog
import busy
from activity import BASE, LABELS, LITE_LABELS, Activities, label_info
from analyze import MAX_APS, MotionDetector, open_port, parse_line
from breathing import Breathing
from presence import Presence, StillSpots, describe as presence_text
from timeline import Timeline
from keys import SECRET_RE, Pairing, new_secret, read_secret, redact, write_secret
from boards import HOUSE_RULES, HOUSE_TEXT, House, OtherBoard, SatLink, Travel, split_tag
from devices import MAX_DEVS, MODES, SLOTS_MAX, Devices, Oui, fmt_age, mac_is_random
from stats import Sessions, summarize
from doppler import FREQS, LOW_HZ, Doppler
from light import Light, http_call
from notify import Notify, pushover_call
from track import MODEL_ERR, SOLO_R, End, Tracker, cloud, in_zone
import visits as visits_mod
import insights
import sounds
from mlfeat import Shadow
import mltrain
import guided
from selflearn import SelfLearn
import autofit
import localize
import poscal
import tof
import devfit
import linkpick
import wires
import triggers
import selfcheck
import sensors
import graphs
import hotspots
from gui import (BRIEF_C, BRIEF_S, CAL_C, COLORS, DIM, FG, LED_MODES, LED_PATTERNS, PRES_PATTERNS, LONG_C, MOTION_C,
                 SCAN_C, STILL_C, SENS_RANGE, SOUND_MODES, STAT_RATES, WINDOWS, State, reader, thin)

HERE = os.path.dirname(os.path.abspath(__file__))
_CTYPES = {'.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8'}
# The page and every script and stylesheet next to it: listed from the folder, so a new page
# script can't be left out (home.js once was, and Home stayed empty; night.js and
# stats-live.js were on 2026-12-09, and History's activity log and Stats' live card never loaded).
STATIC = {'/': ('simple.html', 'text/html; charset=utf-8'),   # the simple app opens first
          '/simple.html': ('simple.html', 'text/html; charset=utf-8'),
          '/index.html': ('index.html', 'text/html; charset=utf-8'),   # the full dashboard, one link away
          **{'/' + f: (f, _CTYPES[os.path.splitext(f)[1]]) for f in sorted(os.listdir(os.path.join(HERE, 'web')))
             if os.path.splitext(f)[1] in _CTYPES and re.fullmatch(r'[\w.-]+', f)}}
MAP_MAX = 256 * 1024                        # the Map page's saved layout (no pictures): bytes
MAP_NODES = 64
PLAN_MAX = 12 * 1024 * 1024                 # one map picture (satellite, floor plan): bytes
PLAN_IDS = ('p1', 'p2', 'p3', 'p4')         # up to 4 picture layers, bottom first
PLAN_MAGIC = ((b'\x89PNG\r\n\x1a\n', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'))
MAP_UNITS, MAP_ENVS = ('ft', 'm'), ('outdoor', 'open', 'home', 'cluttered')
FAST_S, SLOW_S, DEBUG_S = 0.25, 1.0, 2.0     # update periods of the three event types
TAIL_N = 250                                # board lines kept for the Debug page (not CSI)
TODAY_S = 10.0                              # today's totals: recomputed this often
SETTINGS = {'per_link': False, 'peer_links': True, 'peer_auto': True, 'hub_devices': False, 'act_prior': True, 'self_learn': True}   # dashboard settings (sessions/dashboard.json)
# hub_devices: the hub pokes devices too. Off (recommended): its 100 pokes/s, shared with its USB
# stream, go to the routers and boards only; the satellites (200 device pokes/s) poke the devices.
# Measured 11-26/27: with the hub on devices its own router links read ~50 % busier at night.

# Each satellite's recommended settings: what a board gets for every setting you never changed,
# again each time it restarts or comes back (newer firmware: once it reports what it has).
# A setting you change is yours from then on (board_cfg), until 'back to recommended'.
# Detection settings only: the buzzer and the LED are yours, never reset for you (the firmware's
# default buzzer beeps on motion: a 'recommended' reset switched quiet boards back to beeping).
RECOMMENDED = {'SENS': 'SENS,default',      # the firmware's tested threshold
               'DEVHZ': 'DEVHZ,default',    # 200 device pokes/s on a satellite
               'OUT': 'OUT,off,60'}         # the wired light pin stays off until you wire one and switch it on


THRESHOLD_KEYS = ('on_short', 'off_short', 'on_long', 'off_long', 'short_gate')
MAC_RE = re.compile(r'[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}')
SPARK_S = 30.0                              # a link's score trace in its card
# ACKs a second (over its last 2 s) a link needs for a verdict of its own: weak
# under the first, until back over the second
# (replayed on recordings, 2026-12-18: at 8 to 20 answers a second a link invents next to no movement,
# at 5 up to a minute an hour, at 3 four). Links get LINK_HZ pokes each, so one that misses a few
# must still count: it was 15 and 20, and every link would have read weak.
LINK_MIN_RATE, LINK_OK_RATE = 8.0, 11.0
LINK_HZ = 20                                # pokes a second each device link gets at least: no more links than that allows
SATC_WAIT_S = 60                 # after a start: wait this long for a board to say its slots (older firmware never does)
LINK_EVENTS = 400                           # device-link motion periods remembered
ALERT_MAX = 8                               # device links that may drive the alerts
EXT_EVERY_S = 1.0                           # EXT,1 repeated this often (the board holds it 5 s)
PRES_HOLD_S, PRES_EVERY_S = 150, 60          # PRES,<secs> to a board showing presence: held 150 s, sent each minute
ACT_LABEL_RE = re.compile(r'[a-z0-9_]{1,24}')  # an activity's key (own names allowed)
ROUTER_NAME_MAX, ROUTER_NAMES_MAX = 24, 32    # nicknames you give routers (by BSSID)
BOARD_NAMES_MAX = 16                           # ...and other ackwave boards (by MAC), same length
OVERLOAD_DROPS_S = 100                         # hub frames thrown away per second: overloaded
STILL_S = 15 * 60                                  # a board that moved this recently, quiet since: someone still there (presence.HOLD_S)
SAT_GONE_S = 10                                # another board not heard this long: gone
# Fast end (2026-12-09): a satellite stops 'moving' FAST_END_TAIL_S after its fast (0.5 s) window
# drops, instead of waiting for the slow 4 s window to decay. Against the bedroom radar the two
# bedroom boards' moving periods ended a median ~7 s after its motion did; the slow window alone
# made that tail, and every satellite runs the same windows. Movement only the slow window ever
# saw (gentle, no fast start) is left as it was.
FAST_END_TAIL_S = 1.0
FAST_END_OFF = 2.0 / 2.8                         # off_short / on_short: k_short is reported over on_short
SAT_MAX = 16
PEER_POKE_MAX, PEER_MIN_RSSI = 3, -82          # each board pokes up to 3 other boards it hears this well
PEER_HZ, PEER_HZ_CHOICES = 20, (10, 20, 40, 100)   # pokes/s each board sends each other board (POLICY's rate)
CMP_KEEP = 60                                    # counter samples kept per board, links on / off (10 min of SATS)
PEER_RETRY_S, PEER_TRIES = 120, 3              # a poke that didn't take: tried again after 2 min, 3 times at most
PEER_RESET_S = 1800                            # ...and, used up, a fresh 3 after this long (2026-12-09: links between
                                               # boards dropped once their 3 were spent stayed off until a restart)
OUT_MODES = ('off', 'motion', 'on')


def out_line(c):
    """('OUT,<mode>,<s>', words) from a page command, or None."""
    mode, secs = c.get('mode'), c.get('secs', 60)
    if mode == 'default':
        return 'OUT,default', "light output back to the firmware's (with motion, off after 1 min)"
    if mode not in OUT_MODES or isinstance(secs, bool) or not isinstance(secs, int) or not 0 <= secs <= 65535:   # 18 h: the board reports it in 16 bits
        return None
    words = {'off': 'light output off', 'on': 'light output always on',
             'motion': f'light on with motion, off after {fmt_age(secs) if secs else "the motion ends"}'}[mode]
    return f'OUT,{mode},{secs}', words


SAT_CMD_WAIT_S = 150                           # a command the hub never answered for: tried again (the hub gives up at 120 s)
SAT_CMD_TRIES = 3                              # a command that failed this often is dropped (and said)
BOARD_CFG_KINDS = ('SENS', 'LEDSET', 'LEDPRES', 'SOUND', 'OUT', 'DEVHZ')   # settings kept per board here and applied again
FOLLOW_WAIT_S = 25                             # a network switch waits this long for the boards to confirm
OTHERS_HOLD_S = 15.0
EVENTS_MAX = 300                               # events kept for the live stream
EVENT_TYPES = ('motion', 'automation', 'health', 'calib', 'device', 'network')                           # another board's motion keeps the alert on this long after
SAT_SAME_S = 1.0                                # the same setting again sooner than this waits, and the newest wins
SOUND_REARM_S = 60                              # an alert's sound plays at most this often (one alert chimed 1,064 times in 60 h)
TEACH_DELAY_S = dict(empty=15, still=5, moving=5)   # the countdown before a teach recording (empty: time to leave)
TEACH_GOAL_S = 60                                  # seconds of each state per board that make a good model
ACT_HOLD_S = 8.0                              # an activity counts once it lasts this long (no flicker)
OWN_HOLD_S = 4.0                              # one of your own (its chance is already a 4 s mean): standing up is over in 8
ACT_LOG_S = 5.0                               # the activity log is read from the files at most this often
ACT_NOT_KEPT = ('uncalibrated', 'no-data', 'unknown')   # shown, but not filed in the timeline


def ledpres_line(c):
    """LEDPRES,off or LEDPRES,<pattern>,<rrggbb> from the page's {pattern, color}, or None."""
    if c.get('pattern') == 'off':
        return 'LEDPRES,off'
    color = c.get('color')
    if c.get('pattern') not in PRES_PATTERNS or not isinstance(color, str) or not re.fullmatch(r'#?[0-9a-fA-F]{6}', color):
        return None
    return f"LEDPRES,{c['pattern']},{color.lstrip('#').lower()}"


def det_levels(det, now_s):
    """A detector's fast and slow window now, each 1.0 at its own motion threshold; None: nothing to say."""
    f = det.floor
    if not f or f <= 0 or not now_s:
        return None
    ms, ml = det.max_scores(int(now_s * 1e6))
    if ms is None:
        return None
    return ms / (det.c['on_short'] * f), ml / (det.c['on_long'] * f)


def det_level(det, now_s):
    """A detector's level now: 1.0 = at its motion threshold (the larger of its two windows)."""
    two = det_levels(det, now_s)
    return round(max(two), 2) if two else 0.0


class ActTrack:
    """One board's activity model and its history. key: 'hub' (the primary
    board) or another board's MAC. mode: 'csi' (full: its CSI reaches this PC)
    or 'lite' (basic: only its reports, heard over the air)."""

    def __init__(self, key, mode, path, now):
        self.key, self.mode = key, mode
        self.act = Activities(path, mode=mode)
        self.now = now                           # () -> the model's clock (s), for recording
        self.log = deque(maxlen=300)             # [wall0, wall1, state] periods, oldest first
        self.cur = None                          # [wall0, state]: the activity now (held ACT_HOLD_S)
        self.cand = None                         # [wall0, state]: a different one, not held long enough yet
        self.moment = None                       # the last moment (event) filed in the timeline


class LinkDetector:
    """One link's own motion verdict (experimental, display only): the board's
    algorithm fed just this link's ACKs, with its own quiet level, so a device
    link is judged against its own noise, not the router's. A link that
    answers too rarely gets no verdict at all ("weak"): a handful of ACKs a
    second reads as motion that isn't there. Spans are in board time
    (State.now) and kept for the longest window."""

    def __init__(self):
        self.det = MotionDetector()
        self.spans = []                          # motion: [t0, t1 or None]
        self.weak_spans = []                     # too weak to judge: [t0, t1 or None]
        self.scores = deque()                    # (t, its short score) for SPARK_S
        self.recent = deque()                    # times (us) of the last 2 s of ACKs
        self.weak = True                         # until it shows a steady rate
        self.motion = False                      # the verdict shown: never while weak
        self.last_ts = self.ch = None

    def feed(self, d, t, thresholds):
        """One ACK. Returns +1 / -1 when the link's motion starts / ends, else 0."""
        if self.last_ts is not None and d['ts'] < self.last_ts - 1_000_000:
            self.__init__()                      # board restarted: a new time base
        self.last_ts = d['ts']
        if self.ch is not None and d['ch'] != self.ch:
            self.det.on_channel(d['ts'])         # new channel: new baselines
        self.ch = d['ch']
        self.det.c.update(thresholds)            # the board's (SENS can change them)
        sc = self.det.on_csi(dict(d, src=0))     # scored as this detector's only link
        if sc is not None:
            self.scores.append((t, sc))
        while self.scores and self.scores[0][0] < t - SPARK_S:
            self.scores.popleft()
        self.recent.append(d['ts'])
        while self.recent[0] < d['ts'] - 2_000_000:
            self.recent.popleft()
        return self._verdict(d['ts'], t, len(self.recent) / 2.0)

    def silent(self, now_us):
        return self.last_ts is None or now_us - self.last_ts > self.det.c['stale_s'] * 1e6

    def idle(self, now_us, t):
        """Another link's packet arrived: a link that went silent ends its
        motion (as the board's detector would) and counts as weak from here."""
        if (self.motion or not self.weak) and self.silent(now_us):
            self.recent.clear()
            return self._verdict(now_us, t, 0.0)
        return 0

    def _verdict(self, now_us, t, rate):
        self.det.evaluate(now_us)
        weak = rate < (LINK_OK_RATE if self.weak else LINK_MIN_RATE)
        if weak or self.weak_spans:
            self._span(self.weak_spans, weak, t)
        self.weak = weak
        motion = self.det.motion and not weak
        change = int(motion) - int(self.motion)
        self.motion = motion
        self._span(self.spans, motion, t)
        return change

    @staticmethod
    def _span(spans, on, t):
        """Open, keep or close the last span; forget those older than the longest window."""
        is_open = bool(spans) and spans[-1][1] is None
        if on and not is_open:
            spans.append([t, None])
        elif not on and is_open:
            spans[-1][1] = t
        while spans and spans[0][1] is not None and spans[0][1] < t - WINDOWS[-1]:
            spans.pop(0)

    def state(self, now_us):
        if self.silent(now_us):
            return 'silent'
        if self.weak:
            return 'weak'
        if self.det.floor <= 0 or self.det.phase in ('wait', 'collect'):
            return 'calibrating'
        return 'motion' if self.motion else 'still'


def strength(peak, on_short):
    """A motion period's strength in a word, from its peak short-window score
    (× quiet level) against the short window's threshold."""
    if peak is None or not on_short:
        return ''
    r = peak / on_short
    return 'gentle' if r < 1 else 'moderate' if r < 1.8 else 'strong'


def pc_timezone():
    """The PC's time zone name (e.g. 'America/Chicago'), so every page shows
    the PC's time whatever device views it; None if it can't be found."""
    ok = lambda z: bool(z) and re.fullmatch(r'[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+){0,2}', z) is not None
    z = os.environ.get('TZ', '').lstrip(':')
    if ok(z):
        return z
    try:
        with open('/etc/timezone') as f:
            z = f.read().strip()
        if ok(z):
            return z
    except OSError:
        pass
    try:
        z = os.path.realpath('/etc/localtime').split('zoneinfo/', 1)[1]
        if ok(z):
            return z
    except (OSError, IndexError):
        pass
    return None


PC_TZ = pc_timezone()
_ENV_TZ = os.environ.get('TZ')
CLOCKS = ('auto', '12', '24')


def tz_ok(name):
    """A real IANA zone name ('America/Chicago'), known to this system."""
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z]+(/[A-Za-z0-9_+\-]+){1,2}', name):
        return False
    try:
        import zoneinfo
        zoneinfo.ZoneInfo(name)
        return True
    except Exception:                            # unknown zone, no zone data
        return False


def set_process_tz(name):
    """Every time this process writes (alerts, notifications, the logs' days)
    in this zone; None: back to the system's."""
    if name:
        os.environ['TZ'] = name
    elif _ENV_TZ is None:
        os.environ.pop('TZ', None)
    else:
        os.environ['TZ'] = _ENV_TZ
    if hasattr(time, 'tzset'):
        time.tzset()


def r2(x):
    return None if x is None else round(float(x), 2)


class Dashboard:
    """Owns the State; turns it into JSON for the page and runs its commands."""

    def __init__(self, state, send=None, log_name=None, prefs=None, settings=None, sessions_dir=None,
                 light_call=http_call, light_run=None, demo=False, notify_call=pushover_call, prior_path=None,
                 secret_file=None):
        self.s, self.send, self.log_name, self.prefs = state, send, log_name, prefs
        self.demo = demo                 # demo mode: a simulated light, nothing sent anywhere
        state.devices.router_name = self._router_name   # nicknames on every page
        state.devices.board_name = lambda m: self.cfg['board_names'].get(m)
        self.sats = {}                   # other boards heard through ours: MAC -> latest report
        self.sat_cmds = {}               # MAC -> the command in flight to it through the hub, and its state
        self.sat_q = {}                  # MAC -> deque of commands waiting for it (one in flight at a time:
                                         # the hub holds one order per board and a newer one replaces it)
        self.sat_applied = {}            # MAC -> {setting kind: 'verified' | 'done' | 'pending' | 'failed'} (board_cfg)
        self._rec_sent = set()           # boards sent their recommended settings since they (re)started
        self.sat_cfg = {}                # MAC -> what the board itself says it is set to, and what its slots poke (SATC)
        self.hub_pol = None              # the hub's own poke policy as it says (POLICY lines; newer firmware)
        self.sat_stats = {}              # MAC -> its counters per second (SATS, every 10 s; newer firmware)
        self.ota_asked = {}              # MAC -> when it last looked for an update
        self.builds = {}                 # 'hub' / MAC -> dict(ver, when): the firmware each board says it runs (BUILD / SATB)
        self.link_cmp = {}               # 'hub' / MAC -> {links on?: deque of samples}: router ACK/s and counters
        self._cfg_fix_at = {}            # (board, kind) -> when a setting the board doesn't show was sent again
        self.follow = None               # a network switch waiting for the other boards to confirm
        self._overload_said = False      # "Hub overloaded" said, until it recovers
        self.peer_tries = {}             # (board, other board) -> (pokes asked, when): links between the boards
        self.policy_log = deque(maxlen=40)  # (when, board, command, why): settings enforced on the boards (Debug)
        self.sat_policy_state = {}       # board -> why it is being brought in line with the settings now (None: it is)
        self._sat_policy_at, self._usb_policy_at, self._ghost_since = {}, {}, {}
        self.out = None                  # the hub's light output as it last said (OUT lines)
        self.breath = {}                 # 'hub' / 'sat:<mac>' -> its latest breathing reading (BREATH lines)
        self.mlb = {}                    # 'hub' / 'sat:<mac>' -> its learned model's last second (ML lines)
        self.feat = {}                   # 'hub' / 'sat:<mac>' -> deque of (wall, 8 features) (FEAT lines)
        self.teach = None                # recording labelled features: dict(board, label, until)
        self.mlw_q = {}                  # board key -> commands still to send (weights, one at a time)
        self.model_state = {}            # board key -> the trained model on it: sending (n left) / on / failed
        self.out_pin = None
        # Where people are, all the time (track.py: the Map's tracker on the Pi); zones on the map
        self.tracker = Tracker()
        self.track_layout = (None, {})   # (map file mtime, layout)
        self.zone_in = {}                # zone id -> people inside now
        self.zone_said = {}              # zone id -> when it last notified
        self.hot = hotspots.HotSpots(sessions_dir)   # where people were placed, by the hour (the maps' hot spots)
        self.snaps = deque(maxlen=300)   # moments of movement: every link's level (self-calibration's data)
        self.user_touch = {}             # node key -> when you last moved it (the automatic fit leaves it a day)
        data = lambda f: os.path.join(sessions_dir, f) if sessions_dir else None
        self.selflearn = SelfLearn(data('ml_auto.jsonl'))     # examples the house labels by itself
        self.room = guided.RoomModel(data('room_model.jsonl'))   # your activities from every board at once
        self.guide = None                        # a guided teaching run (guided.Guide)
        self._guide_rows, self._room_at, self._room_fit_on = [], 0.0, None
        self.teach_checks = []                   # recordings set aside: the signal contradicts their label
        self._train_job = {}                     # the boards' small model being trained (its own process)
        self.rule_rang = {}                      # alert rule -> when its sound last played
        self.autofit_state = dict(at=None, note='', moved={})   # the Pi's last automatic router fit
        self._autofit_busy = False
        self.wires = wires.Wires()               # which end of the wires movement is near (no map needed)
        self.wv = None                           # the wires as last judged (tick)
        self.wire_ok = {}                        # the hub's link src -> its motion confirmed by the slow window
        self.bstates = {}                        # board key -> its one state for the page and the alerts
        self.last_moving = {}                    # board key -> when it last said moving (someone still after)
        self.tof = None                          # time of flight, measuring or measured (tof.py; tof_start)
        self.tof_spots = self._tof_load()        # what it said, kept: dict(boards=where they were, spots={mac: spot})
        self.still = StillSpots()                # where people stopped, for the maps
        self.presence = {}                       # board key -> Presence (movement, then small moves and breathing)
        self._pres_sent = {}                     # board key -> (here, when): PRES sent to its LED
        self._heard_avg = {}                     # (target, observer) -> (smoothed dBm, when last heard)
        self.dev_use = {}                        # device key -> dict(name, since, last): someone handling it
        self.walk_dev, self.walk_spots = None, {}   # routers and devices placed by your walk check (devfit.py)
        self.located = {}                        # unplaced radio -> its spot from signal (localize.solve)
        self.located_at = 0.0                    # when that was last worked out
        self._homes = None                       # radio -> the network it belongs to and its last good spot (_homes_load)
        self._loc_net, self._loc_since = None, 0.0   # the network the levels are of, since when
        self.loc_check = None                    # how far off that is where the real spot is known
        self._pres_refused = set()               # boards whose hub or firmware refused PRES (older firmware)
        self.fast_end = {}                       # satellite key -> dict(seen, off_at, cut) (_fast_end)
        self._route_rec = None                   # recording a walk: dict(t0, id, name) (id/name: the named walk it is for)
        self._route_found = None                 # ...and what it held: dict(t0, t1, auto, id, name, walks, dots, why, final)
        self._visits_lock = threading.Lock()     # History's stories: the tracking log's index (visits.py)
        self.sensorlog = sensors.SensorLog(sessions_dir)
        self.selfcheck = selfcheck.SelfCheck()    # how good the Map's dot is, from the house itself   # each board's periods: moving / still / empty ..., how sure
        self.board_since = {}                    # board key -> (state, since)
        self.trig = triggers.Triggers()          # the alert rules (Home: Alerts)
        self.alerts_path = os.path.join(sessions_dir, 'alerts-today.json') if sessions_dir else None
        if self.alerts_path:                     # today's counts per alert survive a restart (Home: places)
            try:
                with open(self.alerts_path) as f:
                    self.trig.load_history(json.load(f))
            except (OSError, ValueError):
                pass
        self.trig_active = []
        self.rule_off_at = {}                    # rule id -> when it last ended (phone: quiet_min before the next)
        self.picker = linkpick.LinkPicker()      # which devices each board pings: learned over time
        self.picker_off = {}                     # (board, device) -> when the picker dropped it
        self._sat_first = {}                         # board -> when this run first planned its links
        self._picker_loaded = False
        self.heard_dev = {}              # other board -> {device: (rssi, when last in its survey)}, kept HEARD_KEEP_S
        self._mute_since = {}            # (board, device in a slot) -> since when it gives no answer
        self.house = House()             # every board's verdict combined (boards.py)
        self.travel = Travel()           # someone walking from board to board (boards.py)
        self.travel_ev = None            # its live-stream entry while the path grows
        self.events = deque(maxlen=EVENTS_MAX)   # the live stream on Home: what happened, newest last
        self.event_id = 0
        self.started_wall = time.time()
        self.graphs = graphs.Graphs()    # every board's history for the Live charts
        self.sat_links = {}              # other board -> {its link's far end: SatLink}
        self.demo_people = {}            # demo: where the simulated people really are
        self.lost_since = None           # monotonic: when the hub's port went away (None: connected)
        self.surveys = {}                # other board -> {who it hears: {kind, rssi, at}}
        self.house_now = (False, [])     # (motion, the boards that count)
        # Several boards on USB (boards.py): the primary is self.s; the rest are watched
        self.others = {}                 # MAC -> OtherBoard
        self.log = None                  # the session log, when lines come from several ports
        self.src_board = {}              # port index -> the MAC its ME line said
        self.src_send = {}               # port index -> send() to that board
        self.primary = None              # the primary board's MAC, once chosen
        self.n_src = 1
        self.sessions_dir = sessions_dir
        self.sessions = Sessions(sessions_dir) if sessions_dir else None
        # Where and when motion happened, on disk (timeline.py): the periods
        # still open are kept here until they end
        self.timeline = Timeline(sessions_dir) if sessions_dir else None
        self._open = {}                          # key -> [wall0, name]
        self.started = time.time()
        self._today = (0.0, None)                # (when, today's totals)
        # For the Debug page: recent board lines (not CSI), commands sent,
        # commands the board refused, and the calibration history
        self.tail = deque(maxlen=TAIL_N)         # (wall, line)
        self.sent_cmds = deque(maxlen=50)        # (wall, command)
        self.refused = deque(maxlen=50)          # (wall, board line, last command sent before it)
        self.calibs = deque(maxlen=100)          # dict(t, phase, why, floor) at each phase change
        self.lock = threading.Lock()
        self._map_lock = threading.RLock()       # the map's read-change-write (taken after self.lock, never before)
        self.version = 0                         # bumps on every line fed
        self.settings_path = settings
        self.cfg = dict(SETTINGS, tz='', clock='auto', sound=None, sens=None, alerts=[], router_names={}, board_names={}, act_place=0, act_log_off={}, hub=None, paired=[],
                        peer_hz=PEER_HZ, house_rule='confirm', house_off=[], rules=None, board_cfg={})   # house_off: boards that don't count   # sound, sens: kept on the board; None = its own
        # Device links that drive the alerts (light, buzzer, LED) besides the board:
        # src -> True once that link's slow window confirmed its current motion
        self.confirmed = {}
        self.ext_sent, self.ext_at = False, 0.0       # what the board was last told (EXT)
        # sound: [mode, vol, hz]; sens: long-window threshold x100
        got = {}
        if settings:
            try:
                with open(settings) as f:
                    got = json.load(f)
                if not isinstance(got, dict):    # damaged: same as missing
                    got = {}
                self.cfg.update({k: got[k] for k in SETTINGS if k in got})
                al = got.get('alerts')
                if isinstance(al, list) and len(al) <= ALERT_MAX and all(
                        isinstance(k, str) and MAC_RE.fullmatch(k) for k in al):
                    self.cfg['alerts'] = [k.lower() for k in al]
                ap = got.get('act_place')
                if isinstance(ap, int) and not isinstance(ap, bool) and 0 <= ap < 10 ** 6:
                    self.cfg['act_place'] = ap
                lo = got.get('act_log_off')
                if isinstance(lo, dict) and len(lo) <= SAT_MAX + 1:
                    self.cfg['act_log_off'] = {k: sorted({x for x in v if isinstance(x, str) and ACT_LABEL_RE.fullmatch(x)})
                                               for k, v in lo.items() if (k == 'hub' or MAC_RE.fullmatch(k)) and isinstance(v, list)}
                rn = got.get('router_names')
                if isinstance(rn, dict) and len(rn) <= ROUTER_NAMES_MAX:
                    self.cfg['router_names'] = {k.lower(): v for k, v in rn.items()
                                                if isinstance(k, str) and MAC_RE.fullmatch(k) and _router_nick(v)}
                bn = got.get('board_names')
                if isinstance(bn, dict) and len(bn) <= BOARD_NAMES_MAX:
                    self.cfg['board_names'] = {k.lower(): v for k, v in bn.items()
                                               if isinstance(k, str) and MAC_RE.fullmatch(k) and _router_nick(v)}
            except (OSError, ValueError):
                got = {}
        try:                                     # re-applied whenever the board differs
            if got.get('sound') is not None:
                state.want_sound(*got['sound'])
                self.cfg['sound'] = list(state.sound_want)
        except (ValueError, TypeError):
            pass
        try:
            if got.get('sens') is not None:
                state.want_sens(got['sens'])
                self.cfg['sens'] = state.sens_want
        except (ValueError, TypeError):
            pass
        # Keys for the boards' sealed reports (keys.py): one secret, kept like the light URLs
        sec = got.get('board_secret')
        self.board_secret = sec if isinstance(sec, str) and SECRET_RE.fullmatch(sec) else None
        self.secret_file, self.secret_lost = secret_file, False
        if secret_file:                          # its own private file (the add-on: /data, which no share shows)
            kept = read_secret(secret_file)
            if kept:
                self.board_secret = kept         # one put in the settings file since is ignored
            elif self.board_secret:
                if not write_secret(secret_file, self.board_secret):
                    print('board keys: could not move the secret to its private file; it stays in the settings file', flush=True)
                    self.secret_file = None
            elif got.get('board_secret_moved'):
                self.secret_lost = True          # never re-key the hub by itself: the other boards would go silent
                print('board keys: the private key file is gone. Put a saved dashboard.json (with board_secret) back, or remove '
                      'board_secret_moved from it to start over (then every board must be plugged in once).', flush=True)
        self.pair = Pairing(self.board_secret)
        hub = got.get('hub')
        if isinstance(hub, str) and MAC_RE.fullmatch(hub):
            self.cfg['hub'] = hub.lower()
        if got.get('house_rule') in HOUSE_RULES:
            self.cfg['house_rule'] = got['house_rule']
        ho = got.get('house_off')
        if isinstance(ho, list) and len(ho) <= SAT_MAX + 1:
            self.cfg['house_off'] = sorted({k.lower() for k in ho if isinstance(k, str) and
                                            (k == 'board' or MAC_RE.fullmatch(k))})
        rl = got.get('rules')
        if isinstance(rl, list):                 # the alert rules (None: made from the old settings at the first tick)
            try:
                self.cfg['rules'] = [triggers.clean_rule(r, i) for i, r in enumerate(rl[:triggers.MAX_RULES])]
            except ValueError:
                self.cfg['rules'] = None
        # the smarter buzzer (sounds.py): quiet hours, a mute, and the boards the Pi muted for them
        self.cfg['quiet'] = sounds.clean_quiet(got.get('quiet'))
        mu = got.get('mute_until')
        self.cfg['mute_until'] = float(mu) if isinstance(mu, (int, float)) and math.isfinite(mu) else 0.0
        self.cfg['muted'] = sounds.clean_targets(got.get('muted') if isinstance(got.get('muted'), list) else [])
        self._mute_at, self._mute_fresh = 0.0, True
        self._walk_at, self._walk_fired = 0.0, {}
        # check-ins (insights.py): the rules, and the day each last told the phone
        self.cfg['checkins'] = insights.clean_rules(got.get('checkins'))
        cs = got.get('checkin_sent')
        self.cfg['checkin_sent'] = {k: v for k, v in cs.items() if isinstance(v, str) and len(v) == 10} if isinstance(cs, dict) else {}
        self.insights = insights.Insights(sessions_dir)
        self._checkin_at, self._checkin_busy, self._checkin_held, self._brief = 0.0, False, {}, (0.0, None)
        pr = got.get('paired')
        if isinstance(pr, list) and len(pr) <= SAT_MAX:
            self.cfg['paired'] = sorted({m.lower() for m in pr if isinstance(m, str) and MAC_RE.fullmatch(m)})
        self.cfg['peer_links'] = bool(self.cfg.get('peer_links', True))
        if got.get('peer_hz') in PEER_HZ_CHOICES:
            self.cfg['peer_hz'] = got['peer_hz']
        bc = got.get('board_cfg')                # each board's settings as you last set them (applied again after a restart)
        if isinstance(bc, dict) and len(bc) <= SAT_MAX:
            self.cfg['board_cfg'] = {m.lower(): {k: v for k, v in d.items() if k in BOARD_CFG_KINDS and isinstance(v, str)
                                                 and v.startswith(k) and len(v) < 80}
                                     for m, d in bc.items() if isinstance(m, str) and MAC_RE.fullmatch(m) and isinstance(d, dict)}
        self.cfg['peer_auto'] = bool(self.cfg.get('peer_auto', True))
        state.devices.allow_boards = self._peer_on()   # the hub's own board links follow it too
        self.cfg['hub_devices'] = bool(self.cfg.get('hub_devices', False))
        state.devices.allow_devices = self.cfg['hub_devices']
        self.cfg['tz'] = got.get('tz') if tz_ok(got.get('tz')) else ''   # your time zone ('' = the system's)
        self.cfg['clock'] = got.get('clock') if got.get('clock') in CLOCKS else 'auto'
        if self.cfg['tz']:
            set_process_tz(self.cfg['tz'])
        self._clock_apply()
        state.devices.known_boards = set(self.cfg['paired'])  # boards even when their hello isn't heard
        # Smart plug on motion: web hooks called when motion starts / the room goes still
        if demo:                         # a light that only pretends: the demo shows the automation
            self.light = Light(dict(enabled=True, on_url='http://demo.invalid/on', off_url='http://demo.invalid/off',
                                    off_after=20, name='Desk lamp'), call=lambda url: (True, 'demo'), run=light_run)
        else:
            self.light = Light(got.get('light') if isinstance(got.get('light'), dict) else None,
                               call=light_call, run=light_run)
        # Phone notifications (Pushover): the demo pretends, nothing leaves the PC
        nc = got.get('notify') if isinstance(got.get('notify'), dict) else None
        if demo:
            self.notify = Notify(nc, call=lambda *_a: (True, 'demo: not sent', None), run=light_run)
        else:
            self.notify = Notify(nc, call=notify_call, run=light_run)
        if send and state.sound_want is None:
            state.outbox.append('SOUND')         # ask the board for its buzzer settings
        if send and state.sens_want is None:
            state.outbox.append('SENS')
        if send:
            state.outbox.append('OUT')           # its light output (older firmware: REFUSED, harmless)
        # Per-link analysis (experimental, off unless switched on): node -> analysers
        self.links = {}                          # src -> dict(br=Breathing, dop=Doppler, hist=deque, md)
        # Activity recognition by example (activity.py): one model per board.
        # The hub's clips are in sessions/activities.json, another board's in
        # activities-<mac>.json (or -basic.json for one heard only over the air)
        self.act_dir = os.path.dirname(settings) if settings else None
        self.prior_path = prior_path or (os.path.join(self.act_dir, 'espectre_prior.json') if self.act_dir else None)
        self.prior = espectre_prior.load(self.prior_path) if self.prior_path else None
        self.prior_proc = None                   # the starter set being built (a subprocess)
        self.acts = {}
        self.act = self._track('hub').act
        self.csi_ts = None                       # last CSI time seen with per-link on
        # When each device link saw motion, on the wall clock (survives board
        # restarts): [wall0, wall1 or None, node, name]. Says where a motion was.
        self.link_events = []
        state.on_csi = self._on_csi
        try:                                     # the learned detector, beside the board (experimental)
            self.ml = Shadow()
        except (OSError, ValueError, KeyError) as e:
            print(f"learned detector off: {e}", file=sys.stderr)
            self.ml = None
        if self.secret_file and got.get('board_secret'):
            self._save_settings()                # moved: no longer in the settings file

    def _on_csi(self, d, t):
        """Every CSI packet (called inside State.feed, lock held)."""
        # where the board and router are: the router heard most (by its address),
        # the channel, and how often you said you moved them. Posture clips only
        # count at the placement they were recorded at.
        src = self.act.feat.src
        self.act.place = f"{self.s.nodes.get(src, src)}|{d['ch']}|{self.cfg['act_place']}"
        self.act.motion = self._steady_moving('hub')
        if self.ml is not None and 'hub' not in self.mlb:      # the hub's own model wins once it reports
            ch = self.ml.feed(src, d, t)
            if ch is not None:
                self._ml_period(ch, self.s.wall(t) if self.s.wall_off is not None else time.time())
        r = self.act.feed(d, t)
        if r is not None:
            if (mv := self._steady_moving('hub')) is not None:
                r = self.act.result = self.act.agree(r, mv)
            self._act_period(r['state'], self.s.wall(t) if self.s.wall_off is not None else time.time())
            self._act_moments('hub')
        if not self.cfg['per_link']:
            return
        if self.csi_ts is not None and d['ts'] < self.csi_ts - 1_000_000:
            self._drop_links()                   # board restarted: old times mean nothing now
        self.csi_ts = d['ts']
        for node, ln in self.links.items():
            self._link_change(node, ln['md'].idle(d['ts'], t), t)
        if d['kind'] != 1:
            return
        src = d['src']
        if src not in self.links:
            self.links[src] = dict(br=Breathing(src), dop=Doppler(WINDOWS[-1], src), hist=deque(),
                                   md=LinkDetector())
        ln = self.links[src]
        self._link_change(src, ln['md'].feed(d, t, {k: self.s.det.c[k] for k in THRESHOLD_KEYS}), t)
        ln['dop'].feed(d, t)
        r = ln['br'].feed(d, t)
        if r is not None:
            ln['hist'].append((t, r))
            while ln['hist'] and ln['hist'][0][0] < t - WINDOWS[-1]:
                ln['hist'].popleft()

    # ---------- activity, one model per board ----------
    act_log = property(lambda self: self.acts['hub'].log)
    act_cur = property(lambda self: self.acts['hub'].cur)

    def _act_path(self, key, mode):
        if not self.act_dir:
            return None
        if key == 'hub':
            return os.path.join(self.act_dir, 'activities.json')
        return os.path.join(self.act_dir, f"activities-{key.replace(':', '')}{'-basic' if mode == 'lite' else ''}.json")

    def _track(self, key, mode='csi', now=None):
        """The board's activity track, made on first use. A board that shows up
        on USB later gets a full model in place of its basic one."""
        tr = self.acts.get(key)
        if tr is not None and tr.mode == mode:
            return tr
        tr = ActTrack(key, mode, self._act_path(key, mode), now or (lambda: self.s.now))
        if self.prior and self.cfg.get('act_prior', True):
            tr.act.set_prior(self.prior.get(mode))
        tr.act.extra = lambda: self._feat_now(key)
        self.acts[key] = tr
        return tr

    def _feat_now(self, key):
        """The board's own 8 signal features now (FEAT lines, one a second): the mean of the
        last 4 s, or None. Each clip keeps them: they say far more than two scores."""
        q = self.feat.get('hub' if key == 'hub' else 'sat:' + key)
        now = time.time()
        rows = [f for t, f in list(q or ())[-8:] if 0 <= now - t <= 4]
        return [round(sum(v) / len(rows), 4) for v in zip(*rows)] if rows else None

    def _act_check_step(self):
        """After a board's clips changed: how right each activity is, guessed from the others
        (activity.py check). Up to a second of work, so it runs beside the lock, one at a time."""
        if getattr(self, '_check_run', None) is not None and self._check_run.is_alive():
            return
        tr = next((tr for tr in self.acts.values() if tr.act.check_due), None)
        if tr is not None:
            self._check_run = threading.Thread(target=tr.act.check, args=(tr.act._mat, tr.act._scale), daemon=True)
            self._check_run.start()

    def _act_key(self, key):
        """A board key from the page: 'hub', the hub's own MAC, or another board's."""
        if key in (None, '', 'hub') or key in (self.primary, self.s.me):
            return 'hub'
        return key.lower() if isinstance(key, str) and key.lower() in self.acts else None

    def _steady_moving(self, key):
        """The board's steadied state (sensors.py: movement held through short
        gaps, blips ignored) as moving or not; None while it can't say (not
        heard, weak link, calibrating, no state yet). The activity follows it."""
        cur = self.sensorlog.cur.get('hub' if key == 'hub' else 'sat:' + key)
        if cur is None or cur['state'] in ('gone', 'weak', 'calibrating'):
            return None
        return cur['state'] == 'moving'

    def _act_period(self, st, w, key='hub'):
        """The activity verdict (every 0.5 s) as periods: a new one starts only
        after it held ACT_HOLD_S, so a second of 'unknown' between two walks
        doesn't split the walk. Finished periods go in the log and, when they
        are a real activity, in the timeline (lane 'activity' for the hub,
        'act:<mac>' for another board)."""
        tr = self.acts[key]
        cur = tr.cur
        if cur is None:
            tr.cur = [w, st]
            return
        if st == cur[1]:
            tr.cand = None
            return
        if tr.cand is None or tr.cand[1] != st:
            tr.cand = [w, st]
            return
        if w - tr.cand[0] < (OWN_HOLD_S if tr.act.is_own(st) else ACT_HOLD_S):
            return
        w0, w1 = cur[0], tr.cand[0]
        tr.log.append([w0, w1, cur[1]])
        if cur[1] not in ACT_NOT_KEPT and self.timeline and w1 > w0:
            self.timeline.add(w0, w1, 'activity' if key == 'hub' else 'act:' + key, cur[1])
        tr.cur, tr.cand = tr.cand, None

    def _act_moments(self, key):
        """Moments (sitting down, getting up): each new one goes in the timeline too. They only
        ever showed for a while on the Activity page before."""
        tr = self.acts[key]
        ev = tr.act.events[-1] if tr.act.events else None
        if ev is None or ev is tr.moment:
            return
        tr.moment = ev
        w = self._act_wall(key, ev['t'])
        if w is not None and self.timeline:
            self.timeline.add(w, w + 3.0, 'activity' if key == 'hub' else 'act:' + key, ev['label'])

    def _other_csi(self, mac, ob, d, t):
        """A packet of another board on USB: its own full activity model."""
        tr = self._track(mac, 'csi', lambda: ob.s.now)
        a = tr.act
        a.place = f"{ob.s.nodes.get(a.feat.src, a.feat.src)}|{d['ch']}|{self.cfg['act_place']}"
        a.motion = self._steady_moving(mac)
        r = a.feed(d, t)
        if r is not None:
            if (mv := self._steady_moving(mac)) is not None:
                r = a.result = a.agree(r, mv)
            self._act_period(r['state'], ob.clock.wall(d['ts'], time.time()), mac)
            self._act_moments(mac)

    def _sat_act(self, d, now):
        """A sealed report of a board heard over the air: its basic model."""
        tr = self.acts.get(d['mac'])
        ob = self.others.get(d['mac'])
        if tr is not None and tr.mode == 'csi' and ob and ob.last and now - ob.last < SAT_GONE_S:
            return                               # on USB too: its full model says more
        tr = self._track(d['mac'], 'lite')
        tr.now = lambda: tr.act.feat.last_t or time.time()   # its clock: when its reports arrived
        if not d['calibrated']:
            return
        mv = self._steady_moving(d['mac'])
        r = tr.act.feed_scores(d['k_short'], d['k_long'], now, bool(d['motion']) if mv is None else mv)
        if r is not None:
            self._act_period(r['state'], now, d['mac'])

    # ---------- the starter set (espectre_prior.py) ----------
    def prior_build(self):
        """Build the starter set in the background (once; a subprocess, so the
        dashboard stays quick). Returns False when there is nowhere to put it."""
        if not self.prior_path or (self.prior_proc and self.prior_proc.poll() is None):
            return bool(self.prior_path)
        try:
            self.prior_proc = subprocess.Popen(
                [sys.executable, os.path.join(HERE, 'espectre_prior.py'), '--out', self.prior_path,
                 '--status', self.prior_path + '.status'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    def _prior_poll(self):
        """The build finished: use the new starter set on every board."""
        p = self.prior_proc
        if p is None or p.poll() is None:
            return
        self.prior_proc = None
        got = espectre_prior.load(self.prior_path)
        if got:
            self.prior = got
            self._prior_apply()
            print('Activity starter set ready (ESPectre dataset)', flush=True)

    def _prior_apply(self):
        on = self.cfg.get('act_prior', True) and self.prior
        for tr in self.acts.values():
            tr.act.set_prior(self.prior.get(tr.mode) if on else [])

    def _prior_status(self):
        st = dict(on=bool(self.cfg.get('act_prior', True)), ready=bool(self.prior), building=False, msg='', pct=None)
        if self.prior_proc is not None and self.prior_proc.poll() is None:
            st['building'] = True
        if self.prior_path and (st['building'] or not self.prior):
            try:
                with open(self.prior_path + '.status') as f:
                    j = json.load(f)
                st['msg'] = str(j.get('msg', ''))[:120]
                st['failed'] = j.get('state') == 'failed'
                if j.get('total'):
                    st['pct'] = round(100 * j.get('done', 0) / j['total'])
            except (OSError, ValueError, AttributeError):
                pass
        return st

    def _event(self, kind, text, key=None, important=False, t=None):
        """One entry of the live stream. key: the map node it is about (or None)."""
        self.event_id += 1
        e = dict(id=self.event_id, t=r2(t or time.time()), type=kind, text=str(text)[:120], key=key,
                 important=important)
        self.events.append(e)
        return e

    def _event_name(self, key, name):
        if key == 'board':
            return 'Hub' if self.sats else 'Board'
        if key.startswith('sat:') and '>' not in key:
            return self.board_label(key[4:])
        return name or key

    def _paths_now(self, most=3):
        """The links seeing motion right now, as paths: '4 → router front, 3 → Sonos'
        (the board you know, the far end it watches). The strongest first."""
        now = time.time()
        rows = []
        for mac, links in self.sat_links.items():
            for tmac, ln in links.items():
                if ln.moving and ln.at is not None and now - ln.at <= SAT_GONE_S:
                    tkey, tname = self._target_key(tmac, ln.flags)
                    if tkey == 'hub' and 'hub' in set(self._layout().get('track_off', [])):
                        continue
                    rows.append((ln.level(), f"{self.board_label(mac)} → {tname}"))
        rows.sort(reverse=True)
        return [t for _, t in rows[:most]]

    def _board_key(self, mac):
        mac = mac.lower()
        hubs = {(self.s.me or '').lower(), (self.cfg.get('hub') or '').lower()} - {''}
        return 'hub' if mac in hubs else 'sat:' + mac

    def _ml_line(self, line):
        """ML,<board>,<moving>,<p empty>,<p still>,<p moving> / FEAT,<board>,<8 numbers>."""
        p = line.split(',')
        if len(p) < 3 or not MAC_RE.fullmatch(p[1]):
            return
        key, now = self._board_key(p[1]), time.time()
        try:
            if p[0] == 'ML' and len(p) == 6:
                was = self.mlb.get(key, {}).get('motion')
                motion = p[2] == '1'
                self.mlb[key] = dict(motion=motion, p=[int(p[3]), int(p[4]), int(p[5])], at=now)
                if motion != was and self.timeline:
                    name = ('Hub' if key == 'hub' else self.board_label(key[4:])) + ' · learned'
                    if motion:
                        self.ml_open_b = getattr(self, 'ml_open_b', {})
                        self.ml_open_b[key] = now
                    elif getattr(self, 'ml_open_b', {}).get(key) is not None:
                        self.timeline.add(self.ml_open_b.pop(key), now, 'ml:' + key, name)
            elif p[0] == 'FEAT' and len(p) == 10:
                f = [float(x) for x in p[2:]]
                if all(math.isfinite(x) for x in f):
                    self.feat.setdefault(key, deque(maxlen=120)).append((now, f))
                    tc = self.teach
                    if tc and key in tc.get('boards', (tc['board'],)) and tc['start'] <= now <= tc['until']:
                        self._teach_save(key, tc['label'], f, now)
        except ValueError:
            pass

    def _teach_save(self, key, label, f, now):
        if not self.sessions_dir:
            return
        try:
            with open(os.path.join(self.sessions_dir, 'ml_labels.jsonl'), 'a') as fh:
                fh.write(json.dumps(dict(t=round(now, 2), board=key, label=label, f=[round(x, 4) for x in f])) + '\n')
            self.teach['n'] = self.teach.get('n', 0) + 1
            nb = self.teach.setdefault('nb', {})
            nb[key] = nb.get(key, 0) + 1
        except OSError:
            pass

    def _mlw_line(self, line):
        """The hub's own answers to weights: the next command goes once one is taken."""
        q = self.mlw_q.get('hub')
        if q and (line.startswith('MLW,got,') or line.startswith(('MLW,loaded', 'MLW,built-in'))):
            self.s.outbox.append(q.pop(0))
            self._model_mark('hub', None, len(q))
            if not q:
                del self.mlw_q['hub']
        elif q and line.startswith('MLW,error'):
            del self.mlw_q['hub']
            self._model_mark('hub', False)
            self._event('health', f"Hub refused the new model ({line[10:40]})", 'hub', important=True)
        elif not q and line.startswith('MLW,loaded'):
            self._model_mark('hub', True)
        elif not q and line.startswith('MLW,error'):
            self._model_mark('hub', False)

    def _mlw_step_sat(self, mac, done):
        """A board confirmed an order: its next weights command, through the hub."""
        key = 'sat:' + mac
        q = self.mlw_q.get(key)
        if not q:
            self._model_mark(key, done)                  # its last step answered
            return
        if not done:
            del self.mlw_q[key]
            self._model_mark(key, False)
            self._event('health', f"{self.board_label(mac)}: the new model didn't arrive (older firmware?)", key, important=True)
            return
        cmd = q.pop(0)
        self._model_mark(key, None, len(q) + 1)
        self._sat_send(mac, cmd, 'the new model', front=True)
        if not q:
            del self.mlw_q[key]

    def _model_mark(self, key, ok, left=None):
        """The trained model's way to one board: ok True = on it, False = failed,
        None = still sending (left: steps to go). Only while it was being sent."""
        m = self.model_state.get(key)
        if not m or m['state'] != 'sending':
            return
        if ok is None:
            m['left'] = left if left is not None else m['left']
        else:
            m.update(state='on' if ok else 'failed', left=0, at=time.time())

    def _ml_period(self, on, wall):
        """The learned detector's periods: the timeline only (a lane to compare
        with the board's), never the live stream, the light or the alerts."""
        if on:
            self.ml_open = wall
        elif getattr(self, 'ml_open', None) is not None:
            if self.timeline:
                self.timeline.add(self.ml_open, max(self.ml_open, wall), 'ml', 'Learned (experimental)')
            self.ml_open = None

    def _period(self, key, on, wall, name=''):
        """A link's (or the board's) motion period opens or closes; a closed one
        is filed in the timeline. Each one is also one entry of the live stream
        (open: 'now'; closed: its length)."""
        if on and key not in self._open:
            self._open[key] = [wall, name]
            mk = 'hub' if key == 'board' else None if key == 'house' else key.split('>')[0]
            e = self._event('motion', self._event_name(key, name), mk, t=wall)
            e['open'], e['house'] = True, key == 'house'
            self._open_ev = getattr(self, '_open_ev', {})
            self._open_ev[key] = e
            if key == 'board' or key.startswith('sat:'):
                self._travel(mk, wall)
        elif not on and key in self._open:
            w0, nm = self._open.pop(key)
            if self.timeline:
                self.timeline.add(w0, max(w0, wall), key, nm)
            e = getattr(self, '_open_ev', {}).pop(key, None)
            if e:
                e['open'], e['dur'] = False, r2(max(0.0, wall - w0))

    def _travel(self, key, wall):
        """A board's motion started: maybe the next step of someone walking."""
        if not self.sats:
            return
        path = self.travel.start(key, wall)
        if path is None:
            return
        names = [self._event_name('board' if k == 'hub' else k, '') for _t, k in path]
        text = ' → '.join(names)
        keys = [k for _t, k in path]
        e = self.travel_ev
        if e is not None and e.get('path_n') == self.travel.n and e in self.events:
            e.update(text=text, keys=keys, key=keys[-1], dur=r2(path[-1][0] - path[0][0]))
        else:
            e = self._event('travel', text, keys[-1], t=path[0][0])
            e.update(keys=keys, path_n=self.travel.n, dur=r2(path[-1][0] - path[0][0]))
            self.travel_ev = e

    def _board_period(self):
        """The board's own verdict as timeline periods."""
        s = self.s
        if s.wall_off is None:
            return
        sp = s.motion_spans
        on = bool(sp) and sp[-1][1] is None
        if on:
            self._period('board', True, s.wall(sp[-1][0]), 'Board')
        elif 'board' in self._open:
            end = sp[-1][1] if sp and sp[-1][1] is not None else None
            self._period('board', False, s.wall(end) if end is not None else (s.last_wall or time.time()))

    # ---------- other boards (their hellos, heard by ours) ----------
    def board_label(self, mac):
        return self.cfg['board_names'].get(mac) or f"Board {mac[-5:]}"

    def _sat(self, line):
        ev = parse_line(line)
        if not ev or ev[0] != 'sat':
            return
        d, now = ev[1], time.time()
        old = self.sats.get(d['mac'])
        if old is None and len(self.sats) >= SAT_MAX:
            return
        if old and old['seq'] == d['seq'] and now - old['at'] < SAT_GONE_S:
            return                                   # the same hello, heard twice
        if old and old.get('via') == 'usb' and now - old['at'] < SAT_GONE_S:
            return                                   # on USB too: its own lines say more
        if old and d.get('up_s') is not None and old.get('up_s') is not None and d['up_s'] + 5 < old['up_s']:
            self._event('health', f"{self.board_label(d['mac'])} restarted (up {d['up_s']} s)", 'sat:' + d['mac'], important=True)
            self._sat_reapply(d['mac'], 'restarted')
            self.sat_links.pop(d['mac'], None)           # its links start again: their quiet levels too
            for k in [k for k in self._sat_policy_at if k[0] == d['mac']]:
                del self._sat_policy_at[k]               # it pokes what it saved again: judged afresh
        elif old is None or old.get('gone_said'):
            self._sat_reapply(d['mac'], 'back' if old else 'first heard')
        if old and old.get('gone_said'):
            self._event('health', f"{self.board_label(d['mac'])} back", 'sat:' + d['mac'])
        elif old is None and (self.demo or now - self.started_wall > 60):
            self._event('health', f"{self.board_label(d['mac'])} joined", 'sat:' + d['mac'])
        d['at'] = now
        d['since'] = old['since'] if old and old['motion'] == d['motion'] and now - old['at'] < SAT_GONE_S else now
        self.sats[d['mac']] = d
        self._period('sat:' + d['mac'], d['motion'] and d['calibrated'], now, self.board_label(d['mac']))
        self._sat_act(d, now)

    def _hub_boards(self):
        """The other boards the hub should hold keys for: every board paired on
        this PC (its reports find the hub on any channel) and those it hears."""
        heard = {m for m, dv in self.s.devices.devs.items() if dv.board and dv.same}
        return sorted((heard | set(self.cfg['paired'])) - {self.cfg['hub']})

    def _note_paired(self, pair):
        """A board now holds its key: remember it, so the hub gets its key too."""
        if pair.key_ok() and pair.me != self.cfg['hub'] and pair.me not in self.cfg['paired'] \
                and len(self.cfg['paired']) < SAT_MAX:
            self.cfg['paired'] = sorted(self.cfg['paired'] + [pair.me])
            self._save_settings()

    def _pair_cmds(self):
        """Hand the connected board its key and, if it is the hub, its boards' keys."""
        if not self.send or not self.pair.me or not self.settings_path:
            return
        changed = False
        if self.secret_lost:
            return
        if not self.board_secret:
            self.board_secret = self.pair.secret = new_secret()
            changed = True
        if not self.cfg['hub']:                      # the first board ever connected is the hub
            self.cfg['hub'] = self.pair.me
            changed = True
        if changed:
            self._save_settings()
        self._note_paired(self.pair)
        self.s.outbox += self.pair.commands(self.pair.me == self.cfg['hub'], self._hub_boards(), time.time(),
                                            hub_mac=self.cfg['hub'])

    # ---------- several ports (step A) ----------
    def set_sources(self, sends, log=None):
        """Lines will come from several ports (feed_src); sends[i] writes to port i."""
        self.n_src = len(sends)
        self.src_send = dict(enumerate(sends))
        self.log = log
        self.send = None                             # until the primary is known

    def _choose_primary(self, now):
        """The hub's saved MAC if it is plugged in, else the first board that
        said who it is. Waits (up to 8 s) until every port has said."""
        known = {i: m for i, m in self.src_board.items()}
        if not known:
            return
        if self.cfg['hub'] in known.values():
            pick = self.cfg['hub']
        elif len(known) == self.n_src or now - self._started_src > 8:
            pick = known[min(known)]
        else:
            return
        self.primary = pick
        port = next(i for i, m in known.items() if m == pick)
        self.send = self.src_send.get(port)
        self.s.live = self.send is not None

    def feed_src(self, src, line, now=None):
        """One line from port `src`. Tagged lines ('@<mac>,') name their board."""
        now = time.time() if now is None else now
        mac, body = split_tag(line)
        if mac is None:
            if body.startswith('ME,'):
                m = body.strip()[3:].lower()
                if len(m) == 17:
                    self.src_board[src] = m
            mac = self.src_board.get(src)
        if self.primary is None:
            if not hasattr(self, '_started_src'):
                self._started_src = now
            with self.lock:
                self._choose_primary(now)
            if self.primary is None:
                return                               # the first seconds: who is who
        if mac is None or mac == self.primary:
            if self.log and mac == self.primary:
                self.log.feed(body)
            self.feed(body)
            return
        if self.log:
            self.log.feed_raw(f'@{mac},{body}')
        self.feed_other(mac, body, self.src_send.get(src) if self.src_board.get(src) == mac else None, now)

    def feed_other(self, mac, line, send=None, now=None):
        """A line of a board that isn't the primary one."""
        now = time.time() if now is None else now
        with self.lock:
            ob = self.others.get(mac)
            if ob is None:
                if len(self.others) >= SAT_MAX:
                    return
                ob = self.others[mac] = OtherBoard(mac, State(WINDOWS[-1]), send, self.board_secret,
                                                   lambda k, on, w: self._period(k, on, w, self.board_label(k[4:])))
                ob.s.on_csi = lambda d, t, ob=ob: self._other_csi(mac, ob, d, t)
            if send is not None:
                ob.send = send
            ob.feed(line, now)
            if line.startswith('BUILD,'):                # a board on USB here says its firmware itself
                ev = parse_line(line)
                if ev:
                    self.builds[mac] = dict(ver=ev[1]['ver'], when=ev[1]['when'])
            if ob.send and line.startswith('KEY,') and self.board_secret:
                self._note_paired(ob.pair)
                for c in ob.pair.commands(False, self._hub_boards(), now, hub_mac=self.cfg['hub']):
                    try:
                        ob.send(c)
                        self.sent_cmds.append((now, f'{mac[-5:]}: {redact(c)}'))
                    except Exception as e:
                        print(f"command not sent ({redact(c)[:40]!r}): {e}", file=sys.stderr)
            if line.startswith(('STATE,', 'STATS,', 'CALIB,')) or mac not in self.sats:
                self.sats[mac] = ob.report()

    BOARD_CMDS = ('cal', 'sound', 'sens', 'led', 'ledpres', 'out', 'restart')

    def _board_command(self, mac, c):
        """A command for another board: recalibrate, buzzer, sensitivity, LED.
        On USB here: sent straight to it. Otherwise through the hub, from the
        air (SATCMD; firmware with orders). The board saves each one itself."""
        what = c.get('cmd')
        with self.lock:
            mac = mac.lower() if isinstance(mac, str) else mac
            ob = self.others.get(mac) if isinstance(mac, str) else None
            air = (ob is None or not ob.send) and isinstance(mac, str) and mac in self.sats and bool(self.send)
            if not air and (ob is None or not ob.send):
                return False, 'that board is not on USB here, nor heard through the hub'
            if what not in self.BOARD_CMDS:
                return False, 'only the hub takes that command'
            name = self.board_label(mac)
            if what == 'cal':
                line, msg = 'CAL', f'{name}: recalibrating, step away'
            elif what == 'restart':                      # changes nothing: it starts again with what it saved
                line, msg = 'RESTART', f'{name}: restarting (back in about 15 s, then it recalibrates)'
            elif what == 'out':
                got = out_line(c)
                if not got:
                    return False, 'bad light output setting'
                line, msg = got[0], f'{name}: {got[1]}'
            elif what == 'ledpres':
                got = ledpres_line(c)
                if not got:
                    return False, 'bad presence LED setting'
                line, msg = got, f"{name}: presence on its LED {'off' if got == 'LEDPRES,off' else 'on'}"
                self._pres_refused.discard(mac)
                self._pres_sent.pop('sat:' + mac, None)
            elif what == 'sound':
                if c.get('test'):
                    line, msg = 'SOUND,test', f'{name}: playing the motion sound'
                    if self._sat_settings_view(mac)['HW']['buzzer'] is False:
                        msg = f'{name}: no buzzer on this board (wire one to GPIO 4), nothing will sound'
                elif c.get('mode') == 'default':
                    line, msg = 'SOUND,default', f"{name}: buzzer back to the firmware's settings"
                else:
                    try:
                        mode, vol, hz = c.get('mode'), int(c.get('vol')), int(c.get('hz'))
                    except (TypeError, ValueError):
                        return False, 'bad buzzer setting'
                    if mode not in SOUND_MODES or not 1 <= vol <= 50 or not 500 <= hz <= 6000:
                        return False, 'bad buzzer setting'
                    line, msg = f'SOUND,{mode},{vol},{hz}', f'{name}: buzzer {mode}'
            elif what == 'sens':
                x = c.get('x100')
                if x == 'default':
                    line, msg = 'SENS,default', f"{name}: sensitivity back to the firmware's"
                elif isinstance(x, int) and not isinstance(x, bool) and SENS_RANGE[0] <= x <= SENS_RANGE[1]:
                    line, msg = f'SENS,{x}', f'{name}: long-window threshold x{x / 100:.1f}'
                else:
                    return False, 'bad sensitivity'
            else:
                if c.get('mode') == 'default':
                    line, msg = 'LEDSET,default', f"{name}: LED back to the firmware's settings"
                else:
                    color, bright = c.get('color'), c.get('bright')
                    if c.get('mode') not in LED_MODES or c.get('pattern') not in LED_PATTERNS \
                            or not isinstance(bright, int) or isinstance(bright, bool) or not 1 <= bright <= 255 \
                            or not isinstance(color, str) or not re.fullmatch(r'#?[0-9a-fA-F]{6}', color):
                        return False, 'bad LED setting'
                    line = f"LEDSET,{c['mode']},{bright},{c['pattern']},{color.lstrip('#').lower()}"
                    msg = f"{name}: LED {c['mode']}"
            if air:
                kind = line.split(',')[0]
                if kind in BOARD_CFG_KINDS and line != 'SOUND,test':   # kept here: applied again after a restart
                    mine = self.cfg['board_cfg'].setdefault(mac, {})
                    if line == RECOMMENDED.get(kind):
                        mine.pop(kind, None)             # the recommended value: no longer one of yours
                    else:
                        mine[kind] = line
                    self.sat_applied.setdefault(mac, {})[kind] = 'pending'
                    self._save_settings()
                    held = kind == 'SOUND' and not line.startswith('SOUND,off') and self._quiet_why('sat:' + mac)
                    if held:                             # muted now: kept, and sent when that ends (_mute_step)
                        self.sat_applied[mac][kind] = 'held'
                        return True, f'{msg}: saved, but {held}'
                self._sat_send(mac, line, 'your setting')
                self._flush()
                return True, msg + ' (through the hub: it takes it at its next report, a few seconds; Boards shows when it confirmed)'
            try:
                ob.send(line)
            except Exception as e:
                self.refused.append((self._now(), f'not sent: {e}'[:120], line))
                return False, f'not sent: {e}'
            self.sent_cmds.append((self._now(), f'{mac[-5:]}: {line}'))
            return True, msg

    def _recommend_cmd(self, board):
        """'Back to recommended': forget your settings for one satellite ('all': every one)
        and send it the recommended ones."""
        with self.lock:
            if board == 'all':
                macs = sorted(self.sats)
            elif isinstance(board, str) and board.lower() in self.sats:
                macs = [board.lower()]
            else:
                return False, 'no such board'
            if not self.send:
                return False, 'settings need a board'
            for mac in macs:
                self.cfg['board_cfg'].pop(mac, None)
                for kind, line in sorted(RECOMMENDED.items()):
                    self.sat_applied.setdefault(mac, {})[kind] = 'pending'
                    self._sat_send(mac, line, 'back to recommended')
                self._rec_sent.add(mac)
            self._save_settings()
            self._flush()
            who = 'every board' if board == 'all' else self.board_label(macs[0])
            return True, f'{who}: back to the recommended settings (through the hub, a few seconds each)'

    def _board_settings(self):
        """Each other board on USB: what its buzzer, sensitivity and LED are now."""
        return {m: dict(name=self.board_label(m), sound=ob.s.sound, sens=ob.s.sens, led=ob.s.led)
                for m, ob in sorted(self.others.items()) if ob.send}

    def _sat_extra(self, line):
        """Another board's links (SATL) and who it hears (SURV), from the hub."""
        ev = parse_line(line)
        if not ev or ev[1]['mac'] not in self.sats:      # only boards whose sealed report opened
            return
        kind, d = ev
        now = time.time()
        if kind == 'satl':
            if d['mac'] not in self.sat_links:           # once per board: the add-on's log says so
                print(f"{self.board_label(d['mac'])}: {len(d['links'])} links reporting", flush=True)
            links = self.sat_links.setdefault(d['mac'], {})
            for e in d['links'][:16]:
                ln = links.get(e['mac'])
                if ln is None:
                    if len(links) >= 16:
                        continue
                    ln = links[e['mac']] = SatLink(e['flags'])
                ln.flags = e['flags']
                was = bool(ln.moving)
                ln.feed(e['ks'], e['kl'], now)
                if bool(ln.moving) != was:               # each link's own history: which path saw it
                    tkey, tname = self._target_key(e['mac'], ln.flags)
                    self._period(f"sat:{d['mac']}>{tkey}", bool(ln.moving), now,
                                 f"{self.board_label(d['mac'])} → {tname}")
        else:
            self.surveys[d['mac']] = {e['mac']: dict(kind=e['kind'], rssi=e['rssi'], at=now) for e in d['seen'][:40]}
            mem = self.heard_dev.setdefault(d['mac'], {})    # a survey holds 2 minutes: a plug that speaks every
            mem.update({e['mac']: (e['rssi'], now) for e in d['seen'][:40] if e['kind'] == 'device'})   # 10 must not be forgotten
            for m in [m for m, (_r, at) in mem.items() if now - at > self.HEARD_KEEP_S]:
                del mem[m]

    def _target_key(self, mac, flags):
        """A satellite link's far end as the Map names it: the hub, another
        board, one of the hub's routers (ap:N), another router (r:<bssid>), or a device (its MAC)."""
        hub = self.cfg['hub'] or self.s.me
        if mac == hub:
            return 'hub', 'Hub'
        if mac in self.sats or mac in self.cfg['paired']:
            return 'sat:' + mac, self.board_label(mac)
        if flags & 2:                                    # a router: on the map by its address
            return 'r:' + mac, self._router_label(mac)
        return mac, self.s.devices.name(mac) or mac[-8:]

    def _overload_check(self):
        """The hub throwing frames away (its queue full, its USB full) starves every
        link: say so once, and again only after it recovered."""
        o = getattr(self.s, 'overload', None)
        bad = bool(o) and (o['qfull_s'] + o['lost_s']) >= OVERLOAD_DROPS_S
        if bad and not self._overload_said:
            self._event('health', f"Hub overloaded: dropping {o['qfull_s']} frames/s in its queue and "
                        f"{o['lost_s']} lines/s on USB, so links answer less (a busy router next to it? "
                        "newer hub firmware thins a router's own traffic)", 'hub', important=True)
        if o:
            self._overload_said = bad or (self._overload_said and (o['qfull_s'] + o['lost_s']) > OVERLOAD_DROPS_S / 4)

    def _sat_stats_line(self, line):
        """SATS: a board's counters per second (newer firmware, every 10 s), and its
        board-link rate as it applies it."""
        ev = parse_line(line)
        if not ev or ev[1]['mac'] not in self.sats:
            return
        d, now = ev[1], time.time()
        self.sat_stats[d['mac']] = dict(d, at=now)
        self._cmp_note(d['mac'], dict({k: d[k] for k in STAT_RATES}, acks=self.sats[d['mac']].get('acks', 0)))

    def _hub_router(self):
        """The hub's router link: (slot, ACK/s) of its best-answering router, as link_health
        picks it (the router it watches is not always slot 0; that read 0/s and 'weak')."""
        s = self.s
        acks = [(s.rate(k), k[0]) for k in list(s.arrivals) if k[0] < MAX_APS and k[1] == 1]
        if not acks or not s.now:
            return 0, 0
        r, slot = max(acks)
        return slot, round(r)

    def _cmp_note(self, key, sample):
        """One sample of a board's router ACK/s and counters, filed under whether
        links between boards are on now: Diagnostics compares the two."""
        on = self._peer_on()
        self.link_cmp.setdefault(key, {}).setdefault(on, deque(maxlen=CMP_KEEP)).append(dict(sample, t=time.time()))

    def _cmp_view(self, key):
        """Means of the last samples with board links off and on (None: none yet)."""
        out = {}
        for on, q in self.link_cmp.get(key, {}).items():
            if q:
                out['on' if on else 'off'] = dict({k: round(sum(x.get(k, 0) for x in q) / len(q))
                                                   for k in ('acks',) + STAT_RATES}, n=len(q))
        return out or None

    def _crowded(self, weak, acks, rssi):
        """A router link gone weak while links between boards are on: likely the
        boards crowding the channel (every board hears every board link)."""
        return self._peer_on() and (bool(weak) or acks < 50) and rssi >= -85

    def _sats_gone(self):
        """A board that went quiet: its open motion period ends when it was last heard."""
        now = time.time()
        for mac, d in self.sats.items():
            if now - d['at'] > SAT_GONE_S:
                self._period('sat:' + mac, False, d['at'])
                for k in [k for k in self._open if k.startswith(f'sat:{mac}>')]:
                    self._period(k, False, d['at'])
                if not d.get('gone_said'):
                    d['gone_said'] = True
                    self._event('health', f"{self.board_label(mac)} not heard", 'sat:' + mac, important=True)
                    if self.send:
                        self.notify.board_offline(f"Board {self.board_label(mac)} is not heard any more")

    def _boards(self):
        """The other boards, as the hub hears them (their hellos). A board heard
        but sending no report yet still needs its key: plug it in here once."""
        now = time.time()
        out = []
        for mac in sorted(set(self._hub_boards()) - set(self.sats)):
            dv = self.s.devices.devs.get(mac)              # paired boards may not be heard at all
            paired = mac in self.cfg['paired']
            out.append(dict(mac=mac, name=self.board_label(mac), nick=self.cfg['board_names'].get(mac, ''),
                            state='quiet' if paired else 'unpaired', level=0, weak=False, acks=0,
                            router_rssi=0, links=0, up_s=0,
                            heard_s=round(now - dv.last_heard, 1) if dv else None,
                            rssi=dv.rssi if dv else 0, since=None))
        for mac, d in sorted(self.sats.items()):
            gone = now - d['at'] > SAT_GONE_S
            out.append(dict(mac=mac, name=self.board_label(mac), nick=self.cfg['board_names'].get(mac, ''),
                            state='gone' if gone else 'calibrating' if not d['calibrated'] else
                            'motion' if d['motion'] else 'still',
                            level=round(max(d['k_short'], d['k_long']), 2), weak=d['weak'],
                            acks=d['acks'], router_rssi=d['router_rssi'], links=d['links'],
                            up_s=d['up_s'], heard_s=round(now - d['at'], 1), rssi=d['rssi'],
                            since=r2(d['since']), via=d.get('via', 'air'),
                            pokes=self._sat_pokes(mac, now), policy=self.sat_policy_state.get(mac),
                            counters=self._sat_counters(mac, now), cmp=self._cmp_view(mac), build=self._build_view(mac),
                            crowd=not gone and d['calibrated'] and self._crowded(d['weak'], d['acks'], d['router_rssi']),
                            reports_cfg=bool(self.sat_cfg.get(mac) and now - self.sat_cfg[mac]['at'] < 60)))
        return out

    OTA_SAYS = {'refused': 'an update was refused', 'error': 'an update failed', 'done': 'the new firmware is in: it restarts, on trial'}

    def _ota_line(self, p):
        """OTASRV,<board>,<at or -1>,<size>: a board fetches the hub's firmware (it had its button
        pressed three times). SLOT / OTA: how the hub's own new firmware does."""
        if p[0] == 'OTASRV':
            if len(p) != 4 or not MAC_RE.fullmatch(p[1]):
                return
            try:
                at, size = int(p[2]), int(p[3])
            except ValueError:
                return
            mac = p[1].lower()
            name, key = self.board_label(mac), 'sat:' + mac
            if at < 0:                           # it only looks (again and again if it can't hear the answer)
                if time.time() - self.ota_asked.get(mac, 0) > 60:
                    self._event('health', f'{name}: looking for an update' + ('' if size else " (the hub's firmware isn't signed: nothing to give)"), key)
                self.ota_asked[mac] = time.time()
            elif at == 0:
                self._event('health', f'{name}: fetching the new firmware over the air', key, important=True)
            elif size - at <= 4096:
                self._event('health', f'{name}: has the new firmware; it checks it and restarts, on trial', key, important=True)
        elif p[0] == 'SLOT' and p[1:]:
            if p[1] == 'undo' or 'undone' in p[2:]:
                self._event('health', 'Hub: the new firmware did not do its job; the old one is back' if p[1] != 'undo' else 'Hub: the new firmware goes: the old one returns', important=True)
        elif len(p) > 1 and p[1] in self.OTA_SAYS:
            self._event('health', f'Hub: {self.OTA_SAYS[p[1]]}' + (f" ({', '.join(p[2:])[:60]})" if p[2:] else ''), important=True)

    def _build_view(self, key):
        """The firmware a board runs, and whether it differs from the hub's (None: it doesn't say: older)."""
        b = self.builds.get(key)
        if not b:
            return None
        hub = self.builds.get('hub')
        return dict(b, differs=bool(key != 'hub' and hub and hub['ver'] != b['ver']), hub=hub['ver'] if hub else None)

    def _sat_counters(self, mac, now):
        """Its counters per second: its own reports (SATS), or its STATS lines on USB here."""
        st = self.sat_stats.get(mac)
        if st and now - st['at'] < 30:
            return {k: st[k] for k in STAT_RATES + ('peer_hz',)}
        ob = self.others.get(mac)
        r = ob.s.rates if ob is not None and ob.send else None
        return dict(r) if r else None

    def _sat_pokes(self, mac, now):
        """What a board says it pokes now (not what was asked): each link it reports, named."""
        ob = self.others.get(mac)
        if ob is not None and ob.send and self.sats.get(mac, {}).get('via') == 'usb':
            keys = sorted(ob.s.devices.poking)
        elif self.sat_cfg.get(mac) and now - self.sat_cfg[mac]['at'] < 30:   # its own list: silent slots too
            keys = sorted(self.sat_cfg[mac]['slots'])
        else:
            keys = sorted(o for o, ln in self.sat_links.get(mac, {}).items()
                          if not (ln.flags & 2) and ln.at is not None and now - ln.at <= SAT_GONE_S)
        return [self._target_key(o, 0)[1] for o in keys]


    def _hub_tile(self):
        """The hub (the board on this PC's USB) as a tile beside the others."""
        s = self.s
        mac = self.primary or s.me
        a = self._activity()
        stale = bool(s.source_status())
        return dict(mac=mac, name=self._act_board_name('hub'), nick=self.cfg['board_names'].get(mac, '') if mac else '',
                    state='gone' if stale and s.wall_off is not None else 'waiting' if stale else
                    'calibrating' if s.det.floor <= 0 else 'motion' if self._motion_now() else 'still',
                    level=round(a['pct'] / 100, 2) if a else 0, acks=self._hub_router()[1],
                    counters=dict(s.rates, peer_hz=(self.hub_pol or {}).get('peer_hz')) if s.rates and not stale else None,
                    cmp=self._cmp_view('hub'), build=self._build_view('hub'),
                    crowd=not stale and s.det.floor > 0 and s.now and self._crowded(False, self._hub_router()[1], 0))

    def _link_key(self, src):
        if src < MAX_APS:
            return f'ap:{src}'
        return next((m for m, i in self.s.devices.poking.items() if i == src), None)

    def _link_change(self, src, change, t):
        """A link's motion started (+1) or ended (-1): filed in the timeline, and
        remembered for device links (Recent motion says where)."""
        if not change:
            return
        key = self._link_key(src)
        if key:
            self._period(key, change > 0, self.s.wall(t), self.s.devices.link_label(src))
        if src < MAX_APS:
            return
        w = self.s.wall(t)
        if change > 0:
            self.link_events.append([w, None, src, self.s.devices.link_label(src)])
            del self.link_events[:-LINK_EVENTS]
        else:
            for e in reversed(self.link_events):
                if e[2] == src and e[1] is None:
                    e[1] = w
                    break

    def _drop_links(self):
        """Forget the per-link analysers; their open motion periods end here."""
        for e in self.link_events:
            if e[1] is None:
                e[1] = max(e[0], self.s.last_wall or e[0])
        for key in [k for k in self._open if k != 'board' and not k.startswith('sat:')]:
            self._period(key, False, self.s.last_wall or time.time())
        self.links.clear()
        self.csi_ts = None

    def _link_motions(self):
        """Device-link motion periods as (wall0, wall1, still going, name)."""
        now = self.s.last_wall or 0
        return [(a, b if b is not None else max(now, a), b is None, name)
                for a, b, _src, name in self.link_events]

    def _recent(self, n=6):
        """Newest first: the last motion periods and, with per-link analysis on,
        where each was: which device links saw it too, plus periods only a
        device link saw (2 s or longer; the board itself stayed still)."""
        s = self.s
        rows = [dict(a=a, b=a + dur, going=going, peak=peak, only=False, where='')
                for a, dur, peak, going in s.recent_motion(n)]
        if self.cfg['per_link']:
            ev = sorted(self._link_motions())
            for r in rows:
                names = sorted({nm for a, b, _g, nm in ev if a <= r['b'] + 1 and b >= r['a'] - 1})
                r['where'] = ' + '.join(['router'] + names)
            now = s.last_wall or 0
            mains = [(a, b if b is not None else now) for a, b in s.hist_motion]
            eps = []                             # periods at most 2 s apart are one
            for a, b, going, nm in ev:
                if eps and a <= eps[-1]['b'] + 2:
                    e = eps[-1]
                    e['b'], e['going'] = max(e['b'], b), e['going'] or going
                    e['names'].add(nm)
                else:
                    eps.append(dict(a=a, b=b, going=going, names={nm}))
            for e in eps[-4 * n:]:
                if e['b'] - e['a'] < BRIEF_S or any(a <= e['b'] + 1 and b >= e['a'] - 1 for a, b in mains):
                    continue
                rows.append(dict(a=e['a'], b=e['b'], going=e['going'], peak=None, only=True,
                                 where=' + '.join(sorted(e['names'])) + ' only'))
        rows.sort(key=lambda r: -r['a'])
        out = []
        on_s = s.det.c['on_short']
        for r in rows[:n]:
            dur = r['b'] - r['a']
            brief = not r['going'] and dur < BRIEF_S
            word = strength(r['peak'], on_s)
            what = ('brief blip (often noise)' if brief else
                    f"{word} motion".strip().capitalize() if not r['only'] else 'Motion on a device link only')
            out.append(dict(at=sensors.fmt_clock(r['a'], True), t=r2(r['a']),
                            dur=('now ' + fmt_age(dur)) if r['going']
                            else ('brief' if dur < BRIEF_S else fmt_age(dur)),
                            secs=r2(dur), strength=word, what=what,
                            peak=r2(r['peak']), going=r['going'], only=r['only'], where=r['where'],
                            brief=brief))
        return out

    def _house_badge(self, hub_moving):
        """With several boards, the top of every page says what the board cards
        say (sensors.py's steadied states: movement held through short gaps,
        one link's blip ignored), not the hub's raw verdict flicking 4 times a
        second. hub: the hub's own verdict (the Map pulses its router link)."""
        cur = self.sensorlog.cur
        if not cur:
            return None
        now = time.time()
        mv = sorted((c for c in cur.values() if c['state'] == 'moving'), key=lambda c: c['t0'])
        if mv:
            return dict(word='MOTION', head=f"Movement: {', '.join(c['name'] for c in mv)}", color=MOTION_C,
                        sub=f"for {fmt_age(now - mv[0]['t0'])}", hub=hub_moving)
        last = next((e for e in reversed(self.sensorlog.log) if e['state'] == 'moving'), None)
        if last is None:
            return dict(word='STILL', head='All quiet', color=STILL_C, sub='no movement yet', hub=hub_moving)
        return dict(word='STILL', head=f"All quiet for {fmt_age(now - last['t1'])}", color=STILL_C,
                    sub=f"last: {last['name']}, {sensors.fmt_clock(last['t0'])}", hub=hub_moving)

    def _meaning(self):
        """The verdict in plain words: (headline, detail) for the header and Home."""
        s, det = self.s, self.s.det
        now = s.last_wall or time.time()
        on_s = det.c['on_short']
        where = 'in the sensing zone'
        near = self._where_now() if self.cfg['per_link'] else []
        if det.motion and s.hist_motion and s.hist_motion[-1][1] is None:
            a = s.hist_motion[-1][0]
            word = strength(s.hist_peak[-1] if s.hist_peak else None, on_s)
            head = f"{word.capitalize() + ' m' if word else 'M'}otion {where}"
            detail = f"for {fmt_age(now - a)}"
            if self.cfg['per_link']:
                detail += ' · seen by ' + ' + '.join(['router'] + near)
            return head, detail
        only = (f" · only the {' + '.join(near)} link{'s see' if len(near) > 1 else ' sees'} motion now"
                if near else '')
        last = [(a, b, pk) for (a, b), pk in zip(s.hist_motion, s.hist_peak)
                if b is not None and b - a >= BRIEF_S]
        if not last:
            return 'All quiet', 'no motion yet this session' + only
        a, b, pk = last[-1]
        word = strength(pk, on_s)
        detail = f"last: {word + ' ' if word else ''}motion for {fmt_age(b - a)}, " \
                 f"{sensors.fmt_clock(a)}"
        return f"All quiet for {fmt_age(now - b)}", detail + only

    def _activity(self):
        """How close the room is to the motion threshold right now (100 = at it)."""
        det = self.s.det
        f = det.floor
        if f <= 0:
            return None
        ms, ml = det.max_scores(int(self.s.now * 1e6))
        if ms is None:
            return None
        rs, rl = ms / (det.c['on_short'] * f), ml / (det.c['on_long'] * f)
        pct = 100 * max(rs, rl)
        word = ('calm' if pct < 50 else 'some movement, under the threshold' if pct < 100
                else 'over the motion threshold')
        return dict(pct=round(min(pct, 400)), word=word, short=r2(ms / f), long=r2(ml / f),
                    on_s=r2(det.c['on_short']), on_l=r2(det.c['on_long']),
                    by='the fast (0.5 s) window' if rs >= rl else 'the slow (4 s) window')

    def _where_now(self):
        """Names of the device links that see motion right now."""
        return sorted({nm for _a, _b, going, nm in self._link_motions() if going})

    # ---------- input ----------
    def feed(self, line):
        with self.lock:
            if line.startswith('DEMO,'):                # the simulated people (demo only): the Map shows the truth
                if self.demo:
                    f = line.strip().split(',')
                    try:
                        if len(f) == 5:
                            self.demo_people[f[1][:16]] = dict(x=float(f[2]), y=float(f[3]), walking=f[4] == '1')
                        elif len(f) == 3 and f[2] == 'out':
                            self.demo_people.pop(f[1][:16], None)
                    except ValueError:
                        pass
                return
            if line.startswith('SATCMD,'):
                self._satcmd_line(line.strip())
            elif line.startswith(('OTASRV,', 'SLOT,', 'OTA,')):    # updates over the boards' own link
                self._ota_line(line.strip().split(','))
            elif line.startswith(('ML,', 'FEAT,')):        # a board's learned model: its verdict, its features
                self._ml_line(line.strip())
            elif line.startswith('MLW,'):
                self._mlw_line(line.strip())
            elif line.startswith(('TOFT,', 'TOFH,', 'TOFRAW,')):  # time of flight: a board's totals, a radio header
                if self.tof:
                    if line.startswith('TOFRAW,'):
                        self.tof['raw'].append(line.strip())
                    else:
                        self.tof['tot'].feed(line)
            elif line.startswith('BREATH,'):             # a board's breathing reading (its router link)
                p = line.strip().split(',')
                if len(p) == 6 and MAC_RE.fullmatch(p[1]) and p[2] in ('none', 'possible', 'clear'):
                    try:
                        mac = p[1].lower()
                        key = 'hub' if mac == (self.s.me or '').lower() else 'sat:' + mac
                        self.breath[key] = dict(level=p[2], rate=round(float(p[3]), 1), prom=float(p[4]),
                                                agree=int(p[5]), at=time.time())
                    except ValueError:
                        pass
            elif line.startswith('OUT,'):                # the hub's light output: OUT,<mode>,<s>,<on|off|none>
                p = line.strip().split(',')
                if len(p) == 4 and p[1] in OUT_MODES and p[2].isdigit():
                    self.out = dict(mode=p[1], secs=int(p[2]), state=p[3])
                elif len(p) == 2:                        # OUT,gpio5 / OUT,nopin at boot
                    self.out_pin = p[1]
            if line.startswith('SAT,'):
                self._sat(line)
            elif line.startswith('SATC,'):
                self._sat_cfg_line(line)
            elif line.startswith('SLOTS,') and line[6:].strip().isdigit():   # the hub's poke slots (newer firmware)
                self.hub_slots = max(1, min(SLOTS_MAX, int(line[6:])))
                self._hub_links()
            elif line.startswith('DEVHZ,') and line.split(',')[1].strip().isdigit():
                self.hub_devhz = int(line.split(',')[1])
                self._hub_links()
            elif line.startswith('POLICY,'):
                ev = parse_line(line)
                if ev:
                    self.hub_pol = dict(ev[1], at=time.time())
            elif line.startswith(('SATL,', 'SURV,')):
                self._sat_extra(line)
            elif line.startswith('SATS,'):
                self._sat_stats_line(line)
            elif line.startswith(('BUILD,', 'SATB,')):
                ev = parse_line(line)
                if ev:
                    self.builds['hub' if ev[0] == 'build' else ev[1]['mac']] = dict(ver=ev[1]['ver'], when=ev[1]['when'])

            if self.pair.feed(line) or line.startswith('ME,'):
                self._pair_cmds()
            if line.startswith('DEV,'):                 # a device heard for the first time
                mac = line[4:21].lower()
                if mac not in self.s.devices.devs and (self.demo or time.time() - self.started_wall > 60) \
                        and self.s.devices.board_seen:
                    self._event('device', f"New device · {self.s.devices.name(mac) or mac}", mac)
            elif line.startswith('CHANNEL,'):
                p = line.strip().split(',')
                if len(p) > 3 and p[3] in ('csa', 'scan') and self.s.channel and p[2] != str(self.s.channel[0]):
                    self._event('network', f"Router channel {self.s.channel[0]} → {p[2]}", 'hub', important=True)
            self.s.feed(line)
            if line.startswith('STATS,') and self.s.rates:   # the hub's own counters: kept for links on / off
                self._cmp_note('hub', dict(self.s.rates, acks=self._hub_router()[1]))
            self.version += 1
            if time.monotonic() - getattr(self, '_track_at', 0.0) >= 0.5:   # twice a second, like the page
                self._track_at = time.monotonic()
                try:
                    self._track_step()
                except Exception as e:
                    print(f"tracking: {e}", file=sys.stderr)
            self._board_period()
            tj = self.s.now or time.monotonic()                     # the data's own clock: a replay too
            if abs(tj - getattr(self, '_judge_at', -9.0)) >= 0.5:  # the rules twice a second
                self._judge_at = tj
                try:
                    self._judge_step()
                except Exception as e:
                    print(f"wires/rules: {e}", file=sys.stderr)
            self._light_rule()
            if not line.startswith('CSI,'):
                self._debug_line(line.rstrip('\r\n'))
            self._flush()

    def _now(self):
        return self.s.last_wall or time.time()

    def _motion_now(self):
        """The verdict the badge shows; no data or calibrating counts as still."""
        s = self.s
        if s.source_status():
            return False
        if s.board_verdict:                  # the board's own verdict (its LED, its light): never the PC's copy
            return bool(s.board_motion) and s.det.floor > 0
        return bool(s.det.motion) and s.det.floor > 0

    # ---------- people and zones, on the Pi ----------
    def _layout(self):
        if time.monotonic() - getattr(self, '_layout_at', -9.0) < 1.0:    # checked at most once a second
            return self.track_layout[1]
        self._layout_at = time.monotonic()
        p = self._map_path()
        try:
            mt = os.path.getmtime(p) if p else None
        except OSError:
            mt = None
        if mt != self.track_layout[0]:
            self.track_layout = (mt, self.map_load() if mt else {})
        return self.track_layout[1]

    LINE_FIX_M = 2.0      # a dot this close to a board the lines say it is NOT near: moved along the line
    LINE_FIX_MIN_M = 6.0  # ...only along a line at least this long: in a small room (two boards ~3.6 m apart)
                          # the dot's own pick of which board you are nearer is right (the user, 2026-12-08)

    @staticmethod
    def _line_fix(people, wv, m):
        """The lines' own verdict over the dot (wires.py). A dot within LINE_FIX_M of a board,
        while that board's lines say the movement is not by it (only one of its lines moved,
        its others quiet: 'between', or 'near the far end or between'), goes along that line to
        where it points, its circle as wide as that stretch. Measured 2026-12-08: with only
        Bedroom Facing South - South Router moving, the dot sat at 2 % of that 9 m line (median),
        90 % of the time within 13 %: always on the board, never out along the line."""
        if not wv or not wv.get('wires'):
            return
        pos = {n['key']: (n['x'], n['y']) for n in m.get('nodes', []) if isinstance(n.get('x'), (int, float))}
        pos['hub'] = (0.0, 0.0)
        ends = wv.get('ends') or {}
        for p in people:
            e = p.est
            if not e:
                continue
            near = [(math.hypot(e['x'] - xy[0], e['y'] - xy[1]), k) for k, xy in pos.items()
                    if (k == 'hub' or k.startswith('sat:')) and k in ends]
            if not near:
                continue
            d, k = min(near)
            if d > Dashboard.LINE_FIX_M or (ends.get(k) or {}).get('hot'):
                continue
            best = None
            for w in wv['wires']:
                if w.get('state') not in ('moving', 'recent') or k not in (w['a'], w['b']):
                    continue
                o = w['b'] if w['a'] == k else w['a']
                away = {'between': True, 'a_or_between': w['a'] == o, 'b_or_between': w['b'] == o}.get(w.get('where'))
                if not away or o not in pos:
                    continue
                s0, s1 = (0.3, 0.7) if w['where'] == 'between' else (0.25, 1.0)   # from this board out (k at 0)
                f = (s0 + s1) / 2
                L = math.hypot(pos[o][0] - pos[k][0], pos[o][1] - pos[k][1])
                if L < Dashboard.LINE_FIX_MIN_M:
                    continue
                cand = (w.get('state') == 'moving', w.get('level') or 0, f, o, L, (s1 - s0) * L / 2)
                if best is None or cand[:2] > best[:2]:
                    best = cand
            if best is None:
                continue
            _mv, _lv, f, o, L, half = best
            (kx, ky), (ox, oy) = pos[k], pos[o]
            p.est = dict(e, x=kx + (ox - kx) * f, y=ky + (oy - ky) * f, r=max(e.get('r') or 0, half), by='line', line=[k, o])

    def _track_links(self):
        """The live links as the Map draws them, with their ends from the saved
        layout: [dict(key, ends, end_keys, level)] for track.Tracker."""
        m = self._layout()
        fh = m.get('floor_h', 3.0)
        hub_fl = m.get('hub_floor', 1)
        nodes = {n['key']: n for n in m.get('nodes', [])}

        def ends_of(key):
            if key == 'hub':
                return [End(0, 0, 0, m.get('hub_facing'))]
            n = nodes.get(key)
            if not n:
                return None
            z = ((n.get('floor') or (not n.get('placed') and (self.located.get(key) or {}).get('floor')) or hub_fl) - hub_fl) * fh
            if n.get('placed') or key.startswith('sat:'):
                return [End(n['x'], n['y'], z, n.get('facing'))]
            wk = self.walk_spots.get(key)        # placed by your walk check (devfit.py)
            if wk:
                return [End(wk['x'], wk['y'], z)] + [End(wk['x'] + wk['err_m'] * c, wk['y'] + wk['err_m'] * k, z) for c, k in ((1, 0), (0, 1), (-1, 0), (0, -1))]
            if n.get('fit'):                     # the Pi fitted it: there, give or take a metre
                fx, fy = n['fit']
                return [End(fx, fy, z)] + [End(fx + math.cos(a), fy + math.sin(a), z) for a in (0, math.pi / 2, math.pi, -math.pi / 2)]
            au = n.get('auto')                   # the map's own estimate: its ellipse (map.js endSamples)
            if au and not n.get('hint'):
                if au[0] < 1:
                    return [End(n['x'], n['y'], z)]
                c, sn = math.cos(au[2]), math.sin(au[2])
                return [End(n['x'], n['y'], z), End(n['x'] + au[0] * c, n['y'] + au[0] * sn, z),
                        End(n['x'] - au[0] * c, n['y'] - au[0] * sn, z)]
            h = n.get('hint')                    # a rough spot, else around where the map last put it
            cx, cy, r = (h[0], h[1], h[2] * 0.6) if h else (n['x'], n['y'], 3.0)
            return [End(cx, cy, z)] + [End(cx + r * math.cos(a), cy + r * math.sin(a), z)
                                       for a in (0, math.pi / 2, math.pi, -math.pi / 2)]
        q = lambda x: round(min(3.0, max(0.0, x)) * 20) / 20
        off = set(m.get('track_off', []))
        now_l = time.time()
        # a board's learned model as a second opinion on its links: 'empty' makes a
        # twitch count less, 'moving' lets it count fully (x0.35 .. x1)
        def trust(key):
            v = self.mlb.get(key)
            if not v or now_l - v['at'] > 10:
                return 1.0
            pm = v['p'][2] / 100.0
            return 1.0 if v['motion'] else max(0.35, min(1.0, 0.35 + 1.3 * pm))
        out = []
        act = self._activity()
        for r in self._radio():
            if r.get('rssi') is not None and r['rssi'] <= -80:
                continue
            node = r.get('node') or r['key']
            if r['src'] == 0:
                level = q(act['pct'] / 100) if act else (1.25 if self._motion_now() else 0.0)
            elif r.get('activity') is not None:
                level = q(r['activity'] / 2.8)
            elif r.get('moving') is not None:            # a verdict without a level (map.js strength())
                level = 1.25 if r['moving'] else 0.0 if r.get('state') == 'still' else None
            else:
                level = None
            a, n = ends_of('hub'), ends_of(node)
            if n and 'hub' not in off and node not in off:
                lvl = None if level is None else q(level * trust('hub'))
                out.append(dict(key=r['key'], ends=[(x, y) for x in a for y in n], end_keys=('hub', node), level=lvl))
        for b in self._map_boards():
            if b['state'] not in ('motion', 'still'):
                continue
            a = ends_of(b['key'])
            if not a:
                continue
            for l in b['links']:
                n = ends_of(l['key'])
                if not n or l['key'] == b['key'] or b['key'] in off or l['key'] in off:
                    continue
                out.append(dict(key=f"{b['key']}>{l['key']}", ends=[(x, y) for x in a for y in n],
                                end_keys=(b['key'], l['key']), level=q(l['level'] * trust(b['key']))))
        return out, m

    def _tripwire(self, m, area, now):
        """A link between two of your boards, both outside the watched area, seeing
        motion right now: movement on your side (not over there)."""
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        where = {n['key']: (n['x'], n['y']) for n in m.get('nodes', [])}
        off = set(m.get('track_off', []))
        pos = lambda mac: (0.0, 0.0) if mac == hub else where.get('sat:' + mac)
        for sat, lk in self.sat_links.items():
            for o, ln in lk.items():
                if not ln.moving or ln.flags & 2 or ln.at is None or now - ln.at > 5:
                    continue
                if not (o == hub or o in self.sats) or (o == hub and 'hub' in off):
                    continue
                a, b = pos(sat), pos(o)
                if a and b and not in_zone(area, *a) and not in_zone(area, *b):
                    return True
        return False

    def _track_step(self):
        if not (self.send or self.demo):
            return
        if not getattr(self, '_walk_err_done', False):   # the walks so far set the circle's floor
            self._walk_err_done = True
            self._walk_err()
        links, m = self._track_links()
        now = time.time()
        # the whole map, every line: a 'watched' zone used to keep people inside it and drop a
        # movement only one board saw; on this house's own log (2026-11-29) that showed a dot
        # 11 % of the time something moved, against 47 % without, at the same ~4 ft by a board
        # (tools/selfcheck.py). Zones now only count who is in them (alerts).
        if not self.tracker.step(links, now, None):
            return
        self._cal_step(links, now)
        self._line_fix(self.tracker.people, self.wv, m)
        pos = {n['key']: (n['x'], n['y']) for n in m.get('nodes', []) if n['key'].startswith('sat:')}
        pos['hub'] = (0.0, 0.0)
        for p in self.tracker.people:
            p.settle(pos, now)
        self.selfcheck.step(links, [(p.est['x'], p.est['y']) for p in self.tracker.people if p.est and not p.est.get('line')], pos, now)
        lv = {l['key']: l['level'] for l in links if l['level'] is not None}
        self._track_log(now, lv)
        if len(lv) >= 3 and max(lv.values()) >= 0.8 and (not self.snaps or now - self.snaps[-1]['t'] >= 3):
            self.snaps.append(dict(t=round(now, 1), links=lv))   # someone moving: a moment to fit routers on
        ppl = [p for p in self.tracker.people if p.est]
        near = self.tracker.near['key'] if self.tracker.near else None
        self.still.step(now, [c for c in self._contacts() if c['id'] >= 0 and not c.get('area')],
                        {k: (*xy, k in self.presence and now < self.presence[k].until) for k, xy in pos.items()})
        far = self._far_spot() if ppl else None
        solo = self._solo_spot(ppl)                      # the heat map counts it as a wide guess, not as a spot
        self.hot.add(now, [(far['x'], far['y'], far['r'], True)] if far else [(*solo[0], math.hypot(SOLO_R, self.tracker.model_err), False)] if solo else
                     [(p.est['x'], p.est['y'], p.est.get('r') or 0, p.est.get('by') == 'line') for p in ppl], self.tracker.model_err, near)
        zones = m.get('zones', [])
        at = dict({n['key']: (n['x'], n['y']) for n in m.get('nodes', [])}, hub=(0.0, 0.0))

        def within(z, e):                                # only which line is known: in it when the whole line is
            return all(k in at and in_zone(z, *at[k]) for k in e['line']) if e.get('line') else in_zone(z, e['x'], e['y'])
        for z in zones:
            if 'near' in z:
                inside = [1] if near == z['near'] else []
            else:
                inside = [p for p in self.tracker.people if p.est and (p.est.get('r') or 0) <= visits_mod.RMAX
                          and within(z, p.est)]   # a wide guess (a haze) is no one *in* it
            was = self.zone_in.get(z['id'], 0)
            self.zone_in[z['id']] = len(inside)
            if inside and not was:
                n = len(self.tracker.people)
                self._event('zone', f"Motion at {z['name']}" if 'near' in z else f"Someone in {z['name']}", None,
                            important=bool(z.get('notify') or z.get('light')))
                if z.get('notify') and not self.cfg.get('rules') and self.send \
                        and now - self.zone_said.get(z['id'], 0) >= 60 * self.notify.cfg['quiet_min']:   # rules replace this
                    paths = self._paths_now()
                    if self.notify.zone(f"Movement in {z['name']}" + (f" · seen on {', '.join(paths)}" if paths else '')
                                        + (f" · {n} people" if n > 1 else ''), z.get('night')):
                        self.zone_said[z['id']] = now

    CAL_EVERY_S, CAL_TAP_S = 1800.0, 60.0          # refitted at most this often: a link end moved / new taps

    def _cal_step(self, links, now):
        """The walk check's taps correct the links' shapes (poscal.py), beside the tracker: refitted
        when there are new taps or an end moved, used only when it does better on held-out taps."""
        if not self.sessions_dir or (getattr(self, '_cal_run', None) and self._cal_run.is_alive()):
            return
        since = now - getattr(self, '_cal_at', 0.0)
        if since < self.CAL_TAP_S:
            return
        try:
            taps = (os.path.getsize(os.path.join(self.sessions_dir, 'walks.jsonl')),
                    str([(n['key'], n.get('hint'), bool(n.get('placed'))) for n in self._layout().get('nodes', [])]),
                    str([(z.get('id'), z.get('x'), z.get('y'), z.get('w'), z.get('h')) for z in self._layout().get('zones', [])]))   # what you put where, too
        except OSError:
            return
        ends = {k: [round(2 * x) for x in v] for k, v in poscal.ends_view(links).items()}
        was = getattr(self, '_cal_sig', None)
        if was == (taps, ends) or was and was[0] == taps and since < self.CAL_EVERY_S:
            return
        self._cal_at, self._cal_sig = now, (taps, ends)
        rows, old = self.walks(hours=24 * poscal.KEEP_DAYS, most=5000)['walks'], self.tracker.cal
        lay = self._layout()
        zones = [z for z in lay.get('zones', []) if z.get('w') and z.get('h') and not z.get('near')]   # every one you drew, not only the watched one
        where = {'hub': (0.0, 0.0), **{n['key']: (float(n['x']), float(n['y'])) for n in lay.get('nodes', []) if n.get('placed') and n['key'].startswith('sat:')}}
        nodes = {n['key']: n for n in lay.get('nodes', [])}
        devs, rough = {}, {n['key']: tuple(n['hint'][:2]) for n in lay.get('nodes', []) if n.get('hint') and not n.get('placed')}
        for ln in links:                         # what your boards link to in the drawn house (never a board)
            k = ln['end_keys'][1]
            n = nodes.get(k)
            if n and k != 'hub' and not k.startswith('sat:') and '>' in ln['key']:
                if n.get('placed'):
                    if any(in_zone(z, n['x'], n['y']) for z in zones):
                        devs[k] = (float(n['x']), float(n['y']))
                elif not n.get('hint') or n['hint'][2] > 1:   # automatic, or roughly placed: in that zone, the walk says where
                    devs[k] = None

        def run():
            if zones and devs:
                try:
                    rep = devfit.fit(rows, where, devs, zones, self.tracker.lam, now, rough=rough)
                    moved = {k: (g['x'], g['y']) for k, g in rep['spots'].items()} != {k: (g['x'], g['y']) for k, g in self.walk_spots.items()}
                    self.walk_dev, self.walk_spots = rep, rep['spots']
                    if moved:
                        off = [c['err_m'] for c in rep['check']]
                        print(f"walk check: {len(rep['spots'])} routers/devices placed from {rep['taps']} taps"
                              + (f"; the {len(off)} you placed yourself come out {sum(off) / len(off):.1f} m off" if off else ''), flush=True)
                        self._cal_sig = None     # the links' ends moved: the map's correction is learned again next time
                        return
                except Exception as e:
                    print(f'walk check: devices not placed ({e})', flush=True)
            c = poscal.PosCal(self.tracker.lam)
            c.version = old.version if old else 0
            try:
                rep = c.fit(rows, links, now)
            except Exception as e:                       # a bad tap file never stops the tracking
                print(f'walk check: not learned from ({e})', flush=True)
                return
            self.tracker.cal = c
            self._walk_err()
            if not old or old.report != rep:
                print(f"walk check: {'correcting the map' if rep['on'] else 'map not corrected'}: {rep['why']}", flush=True)
        self._cal_run = threading.Thread(target=run, daemon=True)
        self._cal_run.start()

    def _walk_view(self):
        """What the walk check has placed, in names: for the simple app's Setup and the log's readers."""
        rep = self.walk_dev
        if not rep:
            return None
        lay = self._layout()
        zones = [z for z in lay.get('zones', []) if z.get('w') and z.get('h') and not z.get('near')]
        names = {n['key']: n.get('name') for n in lay.get('nodes', [])}

        def nm(k):
            e = ((self.wv or {}).get('ends') or {}).get(k) or {}
            return e.get('name') or names.get(k) or k[-5:]
        z_of = lambda g: next((z['name'] for z in sorted(zones, key=lambda z: z['w'] * z['h']) if in_zone(z, g['x'], g['y'])), None)
        return dict(taps=rep['taps'], need=rep['need'],
                    zones=[dict(name=z.get('name') or 'Zone', taps=(rep.get('zones') or {}).get(z.get('id', ''), 0)) for z in zones],
                    placed=[dict(name=nm(k), err_m=g['err_m'], zone=z_of(g)) for k, g in rep['spots'].items()],
                    waiting=[dict(name=nm(k), why=w) for k, w in rep['why'].items()],
                    check=[dict(name=nm(c['key']), err_m=c['err_m']) for c in rep['check']])

    def _walk_err(self):
        """The circle's floor: the median real error of the last week's walk-check
        taps (at least 8), never below the model's own allowance; with the map corrected by
        the taps (poscal.py), what that measured on held-out ones."""
        cal = self.tracker.cal
        if cal and cal.on:
            self.tracker.model_err = max(0.6, cal.report['corrected_m'])
            return self.tracker.model_err
        errs = sorted(math.hypot(r['est'][0] - r['x'], r['est'][1] - r['y'])
                      for r in self.walks(hours=24 * 7)['walks'] if r.get('est'))
        self.tracker.model_err = max(1.2, errs[len(errs) // 2]) if len(errs) >= 8 else MODEL_ERR
        return self.tracker.model_err

    def visits(self, hours=24.0, show_all=False, now=None):
        """History as stories (visits.py): where the tracker placed someone, and the boards' own
        sensors where it placed nobody, newest first. The tracking log is indexed once and read
        on from where it stopped."""
        now = now or time.time()
        hours = min(max(hours if math.isfinite(hours) else 24.0, 0.25), 24 * 7.0)
        t0 = now - hours * 3600
        with self._visits_lock:
            if getattr(self, '_track_ix', None) is None:
                self._track_ix = visits_mod.TrackIndex(self.sessions_dir)
            rows = self._track_ix.rows(t0)
        m = self.map_load() or {}
        rows = visits_mod.off_lines(rows, m.get('nodes'))
        off = set(m.get('track_off') or [])
        boards = [dict(name=n.get('name') or n['key'], x=n['x'], y=n['y']) for n in m.get('nodes') or []
                  if str(n.get('key', '')).startswith('sat:') and n['key'] not in off
                  and isinstance(n.get('x'), (int, float)) and isinstance(n.get('y'), (int, float))]
        zones = [z for z in m.get('zones') or [] if not z.get('watch')]
        motion = [(e['t0'], e['t1'], e.get('name') or e.get('key')) for e in self.sensorlog.history(hours, now)
                  if e.get('state') == 'moving' and any('own verdict' in w for w in e.get('why') or [])]
        with self.lock:
            live = self.sensorlog.view(now)['now']
            own = {k for k, b in self.bstates.items() if b.get('own')}
        motion += [(x['since'], now, x['name']) for x in live if x.get('state') == 'moving' and x.get('key') in own]
        routes = self._routes_ready(m)
        stories = actlog.attach(visits_mod.build(rows, boards, zones, t0, now, motion, show_all=show_all),
                                self.act_history(hours, main=True, now=now)['log'], show_all)
        return dict(visits=stories[:400],
                    moments=visits_mod.moments(rows, boards, zones, t0, now, routes)[:200],
                    routes=[dict(id=r['id'], name=r['name'], examples=len(r['ex']), used=len(r['use']), ex=r['ex'],
                                 warn=r['warn'], sound=r.get('sound'), sound_on=r.get('sound_on') or [],
                                 sound_vol=r.get('sound_vol', 0), nots=len(r['nots']),
                                 path=(r['use'] or [e['path'] for e in r['ex']] or [[]])[-1])
                            for r in routes],
                    recording=self._route_rec_view(now), found=self._route_found_view(now), hours=hours, now=now, tracking=bool(boards),
                    health=self._place_health(rows))

    def act_history(self, hours=24.0, main=False, everything=False, now=None):
        """The activities recognised on every board, newest first (actlog.py): your own and moments,
        or (everything) also what the boards' states say anyway. main: for the main log, without
        those you keep out of it."""
        wall = time.time()
        now = now or wall
        hours = min(max(hours if math.isfinite(hours) else 24.0, 0.25), 24 * 7.0)
        got = getattr(self, '_act_hist', None)
        if not got or wall - got[0] > ACT_LOG_S or got[1] < hours:      # read outside the lock: a week is a few MB
            rows = [p for p in (self.timeline.read(now - hours * 3600, now) if self.timeline else [])
                    if p[2] == 'activity' or p[2].startswith('act:')]
            got = self._act_hist = (wall, hours, rows)
        with self.lock:
            names = {k: self._act_board_name(k) for k in self.acts}
            for k in {p[2] for p in got[2]}:
                kk = 'hub' if k == 'activity' else k[4:]
                names.setdefault(kk, self._act_board_name(kk))
            grades = {(k, lab): tr.act.grade(lab) for k, tr in self.acts.items() for lab in tr.act.labels()}
            off = {k: set(v) for k, v in self.cfg['act_log_off'].items()}
            cur = [(tr.cur[0], now, 'activity' if k == 'hub' else 'act:' + k, tr.cur[1], True) for k, tr in self.acts.items()
                   if tr.cur and tr.cur[1] not in ACT_NOT_KEPT and tr.cur[0] <= now]
        spans = []
        for p in [(*p, False) for p in got[2] if p[1] >= now - hours * 3600] + cur:
            k = 'hub' if p[2] == 'activity' else p[2][4:]
            info, base = label_info(p[3]), p[3] in BASE
            if base and (not everything or p[1] - p[0] < actlog.BASE_MIN_S) or main and p[3] in off.get(k, ()):
                continue
            spans.append(dict(t0=r2(p[0]), t1=r2(max(p[0], p[1])), board=k, name=names[k], label=p[3], text=info['name'], own=not base,
                              moment=info['kind'] == 'event', grade='likely' if base else grades.get((k, p[3]), 'maybe'),
                              live=bool(p[4]), logged=p[3] not in off.get(k, ())))
        return dict(log=actlog.merge(spans)[:600], now=now, hours=hours,
                    boards=[dict(key=k, name=n) for k, n in sorted(names.items(), key=lambda x: (x[0] != 'hub', x[1].lower()))])

    def hotspots(self, hours='24', now=None):
        """Where people were placed, as a heat and the top spots (hotspots.py). hours: a number
        or 'today' (since midnight)."""
        now = now or time.time()
        if hours == 'today':
            t0 = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        else:
            try:
                h = float(hours)
            except ValueError:
                h = 24.0
            t0 = now - 3600 * (min(max(h, 1.0), 24 * 7.0) if math.isfinite(h) else 24.0)
        m = self.map_load() or {}
        off = set(m.get('track_off') or [])
        boards = [dict(name='Hub', x=0.0, y=0.0)] if 'hub' not in off else []
        boards += [dict(name=n.get('name') or n['key'], x=n['x'], y=n['y']) for n in m.get('nodes') or []
                   if str(n.get('key', '')).startswith('sat:') and n['key'] not in off
                   and isinstance(n.get('x'), (int, float)) and isinstance(n.get('y'), (int, float))]
        zones = [z for z in m.get('zones') or [] if not z.get('watch')]
        taps = [r for r in self.walks(hours=24 * hotspots.ERR_DAYS)['walks'] if r.get('est')]
        errs = sorted(math.hypot(r['est'][0] - r['x'], r['est'][1] - r['y']) for r in taps)
        err = errs[len(errs) // 2] if len(errs) >= hotspots.ERR_TAPS else None
        self.hot.load(self.tracker.model_err, now)
        got = self.hot.view(t0, now, boards, zones, err, len(taps), taps[-1]['t'] if taps else None)
        # movement by a router or device in a zone you drew: around it, no closer (the radar's own circle)
        drawn = sorted((z for z in m.get('zones') or [] if z.get('w') and z.get('h')), key=lambda z: z['w'] * z['h'])
        ends = {n['key']: n for n in m.get('nodes') or [] if n.get('key') and not n['key'].startswith('sat:') and n['key'] != 'light'
                and isinstance(n.get('x'), (int, float)) and isinstance(n.get('y'), (int, float))}
        by = []
        for b in got['by']:
            n = ends.get(b['key'])
            z = n and next((z for z in drawn if in_zone(z, n['x'], n['y'])), None)
            if z:
                by.append(dict(b, name=n.get('name') or 'a device', zone=z.get('name') or 'Zone', x=r2(n['x']), y=r2(n['y']), r=SOLO_R))
        return dict(got, by=by)

    def _place_health(self, rows):
        """Why walks may not show: how often the map placed someone (sure dots) in the range,
        when it last did, and how many links between boards answer now (the map needs them)."""
        with self.lock:
            ws = (self.wv or {}).get('wires', [])
            bl = sum(1 for w in ws if self._is_board(w['a']) and self._is_board(w['b']) and w.get('state') != 'off')
            boards = len([k for k, b in (self.bstates or {}).items() if b.get('state') != 'gone'])
            peer_on = self._peer_on()
        return dict(dots=len(rows), last_dot=rows[-1][0] if rows else None, board_links=bl, boards=boards,
                    peer_on=peer_on, up_s=round(time.time() - self.started))

    def sound_command(self, what, c, now=None):
        """The smarter buzzer: sound_test (a preset on one board), quiet (quiet hours), mute
        (minutes, 'morning', or 0 to end it). Lock held."""
        now = now or time.time()
        if what == 'sound_test':
            if not self.send:
                return False, 'sounds need a board'
            k = c.get('on') or 'hub'
            got = self.sound_play(c.get('sound'), sounds.clean_targets([k]), c.get('vol', 0), 'test')
            if not got:
                return False, 'unknown sound or board'
            return True, f"Playing on {got[0]}" + ('' if k == 'hub' else ' (through the hub: a few seconds)')
        if what == 'quiet':
            self.cfg['quiet'] = sounds.clean_quiet(c.get('quiet'))
            self._mute_at = 0.0
            self._save_settings()
            q = self.cfg['quiet']
            h12 = lambda hm: time.strftime('%I:%M %p', time.strptime(hm, '%H:%M')).lstrip('0')
            return True, (f"Quiet hours {h12(q['start'])} – {h12(q['end'])}" if q['on'] else 'Quiet hours off')
        if what == 'mute':
            m = c.get('minutes')
            if m == 'morning':
                self.cfg['mute_until'] = sounds.until_morning(now, (self.cfg['quiet'] or {}).get('end') or '07:00')
            elif isinstance(m, (int, float)) and not isinstance(m, bool) and 0 <= m <= 24 * 60:
                self.cfg['mute_until'] = now + m * 60 if m else 0.0
            else:
                return False, 'bad mute time'
            self._mute_at = 0.0
            self._save_settings()
            if not self.cfg['mute_until']:
                return True, 'Buzzers back on'
            return True, f"Every buzzer quiet until {time.strftime('%I:%M %p', time.localtime(self.cfg['mute_until'])).lstrip('0')}"
        return False, 'unknown command'

    # ---------- the daily brief and the check-ins (insights.py) ----------
    def insights_view(self, trial=None):
        """GET /api/insights: the brief (worked out once a minute) and the check-ins. With
        try=<a rule as JSON>: what that rule would have done on the past days."""
        now = time.time()
        with self.lock:                                  # a snapshot; the files are read outside the lock
            live = self.sensorlog.view(now)['now']
            rules, sent, held = [dict(r) for r in self.cfg['checkins']], dict(self.cfg['checkin_sent']), dict(self._checkin_held)
            n = self.notify.cfg
            phone = dict(on=bool(n['enabled'] and n['token'] and n['user']), hours=n['hours'])
            boards = [dict(key=k, name=self._act_board_name('hub') if k == 'hub' else self.board_label(k[4:])) for k in self._board_keys()]
        if trial is not None:
            try:
                return dict(trial=self.insights.trial(insights.clean_rule(json.loads(trial)), now, live))
            except ValueError as e:
                return dict(error=str(e) if type(e) is ValueError else 'bad check-in')
        if not self._brief[1] or not 0 <= now - self._brief[0] < 60:
            self._brief = (now, self.insights.report(now, live))
        return dict(self._brief[1], phone=phone, boards=boards, live=bool(self.send),
                    checkins=self.insights.checkins(rules, sent, now, live, self.started_wall, held))

    def checkin_command(self, what, c):
        """checkin_save (a new one without an id), checkin_del (lock held)."""
        rs = self.cfg['checkins']
        if what == 'checkin_del':
            if not any(r['id'] == c.get('id') for r in rs):
                return False, 'unknown check-in'
            self.cfg['checkins'] = [r for r in rs if r['id'] != c['id']]
            self.cfg['checkin_sent'].pop(c['id'], None)
            self._save_settings()
            return True, 'Check-in deleted'
        if what != 'checkin_save':
            return False, 'unknown command'
        try:
            r = insights.clean_rule(c.get('rule'))
        except ValueError as e:
            return False, f'Check-in: {e}'
        ids = [x['id'] for x in rs]
        if c['rule'].get('id') in ids:
            old = rs[ids.index(r['id'])]
            rs[ids.index(r['id'])] = r
            if {k: v for k, v in old.items() if k != 'on'} != {k: v for k, v in r.items() if k != 'on'}:
                self.cfg['checkin_sent'].pop(r['id'], None)      # another rule now: today counts again
        elif len(rs) >= insights.MAX_RULES:
            return False, f'at most {insights.MAX_RULES} check-ins'
        else:
            r['id'] = next(f'c{i}' for i in range(1, 99) if f'c{i}' not in ids)
            rs.append(r)
        self._save_settings()
        return True, f"Check-in {'on' if r['on'] else 'saved (off)'}"

    def _checkin_step(self, now):
        """Every 30 s, a live board only: the check-ins that are due, worked out in a thread (the
        first one reads weeks of files), told through the phone settings (hours, daily cap)."""
        if self._checkin_busy or now - self._checkin_at < 30 or not any(r['on'] for r in self.cfg['checkins']):
            return
        self._checkin_at, self._checkin_busy = now, True
        rules, sent = [dict(r) for r in self.cfg['checkins']], dict(self.cfg['checkin_sent'])
        threading.Thread(target=self._checkin_run, args=(rules, sent, now, self.sensorlog.view(now)['now']), daemon=True).start()

    def _checkin_run(self, rules, sent, now, live):
        try:
            for r, day, text in self.insights.due(rules, sent, now, live, self.started_wall):
                with self.lock:
                    if r not in self.cfg['checkins']:            # changed or deleted meanwhile
                        continue
                    if self.notify.zone(text):
                        self.cfg['checkin_sent'][r['id']] = day
                        self._save_settings()
                        self._event('automation', f'Phone notified · {text}', 'checkin', important=True)
                    elif self._checkin_held.get(r['id']) != day:  # phone off, outside its hours or over its cap: said once
                        self._checkin_held[r['id']] = day
                        self._event('automation', f'Not sent (phone settings) · {text}', 'checkin', important=True)
        except Exception as e:                                   # a check-in must never stop the dashboard
            print(f'check-ins: {e}', file=sys.stderr)
        finally:
            self._checkin_busy = False

    def sounds_view(self, now=None):
        now = now or time.time()
        mu = self.cfg.get('mute_until') or 0
        return dict(presets=[dict(key=k, name=v[0]) for k, v in sounds.PRESETS.items()], loud=list(sounds.LOUD),
                    quiet=self.cfg.get('quiet'), quiet_now=sounds.in_quiet(self.cfg.get('quiet'), now),
                    mute_until=mu if mu > now else 0, muted=self.cfg.get('muted', []),
                    boards=[dict(key=k, name=self._act_board_name('hub') if k == 'hub' else self.board_label(k[4:]))
                            for k in self._board_keys()])

    # ---------- named walks (routes): taught from the map's paths, so every board helps ----------
    def _routes_path(self):
        return os.path.join(self.sessions_dir, 'routes.json') if self.sessions_dir else None

    def routes_load(self):
        p = self._routes_path()
        try:
            with open(p) as f:
                got = json.load(f)
            return [r for r in got.get('routes', []) if isinstance(r, dict) and r.get('id') and r.get('name')]
        except (OSError, ValueError, TypeError, AttributeError):
            return []

    def _routes_save(self, routes):
        p = self._routes_path()
        if not p:
            return False
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.tmp', 'w') as f:
            json.dump(dict(version=1, routes=routes), f)
        os.replace(p + '.tmp', p)
        return True

    @staticmethod
    def _route_pts(path):
        try:
            pts = [[round(float(x), 2), round(float(y), 2)] for x, y in path][:200]
        except (TypeError, ValueError):
            return None
        return pts if len(pts) >= 2 and all(math.isfinite(v) for q in pts for v in q) else None

    def _routes_ready(self, m, routes=None):
        """The named walks ready to match: their usable examples, cleaned (visits.route_report)."""
        return [dict(r, **visits_mod.route_report(r, m.get('nodes'))) for r in (self.routes_load() if routes is None else routes)]

    def _walk_rows(self, t0, t1):
        """The positions from t0 to t1 with what walks need: (rows, line points left out, boards, zones, map)."""
        with self._visits_lock:
            if getattr(self, '_track_ix', None) is None:
                self._track_ix = visits_mod.TrackIndex(self.sessions_dir)
            got = [r for r in self._track_ix.rows(t0) if r[0] <= t1]
            lines = sum(t0 <= t <= t1 for t in self._track_ix.lines)
        m = self.map_load() or {}
        rows = visits_mod.off_lines(got, m.get('nodes'))
        off = set(m.get('track_off') or [])
        boards = [dict(name=n.get('name') or n['key'], x=n['x'], y=n['y']) for n in m.get('nodes') or []
                  if str(n.get('key', '')).startswith('sat:') and n['key'] not in off
                  and isinstance(n.get('x'), (int, float)) and isinstance(n.get('y'), (int, float))]
        zones = [z for z in m.get('zones') or [] if not z.get('watch')]
        return rows, lines + len(got) - len(rows), boards, zones, m

    REC_DONE_S = 15.0     # a recording stops by itself this long after a walk arrived
    REC_MAX_S = 600.0     # ...or after this long
    REC_LATE_S = 5.0      # dots come a few seconds behind you: a recording listens on this long

    def _route_find(self, t0, t1):
        rows, lines, boards, zones, m = self._walk_rows(t0, t1)
        return visits_mod.recorded(rows, boards, zones, t0, t1, self._routes_ready(m), lines)

    def _route_stop(self, now, auto=False):
        rec, self._route_rec = self._route_rec, None
        if not rec:
            return None
        got = self._route_find(rec['t0'] - 2, now + 1)
        self._route_found = f = dict(rec, t1=now, auto=auto, final=bool(got['walks']), **got)
        return f

    def _route_found_view(self, now):
        """What the last recording held; one that held nothing is read again once its late dots are in."""
        f = self._route_found
        if f and now - f['t1'] > 3600:
            self._route_found = f = None         # left open an hour: put away
        if f and not f['final'] and now - f['t1'] >= self.REC_LATE_S:
            f.update(self._route_find(f['t0'] - 2, f['t1'] + self.REC_LATE_S), final=True)
        return f

    def _route_rec_view(self, now):
        """The running recording: how long, how many position fixes, the last one's age and place."""
        rec = self._route_rec
        if not rec:
            return None
        rows, lines, boards, zones, _m = self._walk_rows(rec['t0'], now + 1)
        last = rows[-1] if rows else None
        return dict(rec, dots=len(rows), lines=lines, last_s=round(max(0.0, now - last[0])) if last else None,
                    at=visits_mod.place(last[1], last[2], boards, zones)['text'] if last else None)

    def _route_rec_tick(self, now):
        """A recording ends by itself once you arrived and stayed put, or after REC_MAX_S."""
        rec = self._route_rec
        if not rec:
            return
        if now - rec['t0'] < self.REC_MAX_S:
            walks = self._route_find(rec['t0'], now)['walks']
            if not walks or now - walks[-1]['t1'] < self.REC_DONE_S:
                return
        self._route_stop(now, auto=True)

    def route_command(self, what, c, now=None):
        """Named walks: route_add (name or id + a walk's path; pick = which of the recording's walks
        it was), route_not, route_ex_del (one example), route_del, route_rec (start/stop/cancel).
        A recording needs no name: stopping it lists the walks found in it (visits: found), to
        pick from. With a name and one walk found, stop saves it right away."""
        now = now or time.time()
        if not self._routes_path():
            return False, 'named walks need a sessions folder'
        routes = self.routes_load()
        name = c.get('name')
        if what == 'route_rec':
            act = c.get('act')
            if act == 'start':
                r = next((r for r in routes if r['id'] == c.get('id')), {})
                self._route_rec, self._route_found = dict(t0=now, id=r.get('id'), name=r.get('name')), None
                return True, 'Recording. Stand 5 s, walk the route, stand 5 s. It stops on arrival'
            if act == 'cancel':
                self._route_rec = self._route_found = None
                return True, 'Recording closed'
            if act != 'stop' or not self._route_rec:
                return False, 'not recording'
            f = self._route_stop(now)
            if not f['walks']:
                return False, f['why']
            if not (isinstance(name, str) and name.strip() and len(f['walks']) == 1):
                n = len(f['walks'])
                return True, f"{n} walk{'s' if n != 1 else ''} found: {'pick and name it' if n != 1 else 'name it'}"
            c = dict(c, path=f['walks'][0]['path'], pick=0)
            what = 'route_add'
        if what in ('route_add', 'route_not'):
            path = self._route_pts(c.get('path') or [])
            if path is None:
                return False, 'that walk has no path to learn from'
            r = next((r for r in routes if r['id'] == c.get('id')), None)
            if r is None and what == 'route_add':
                if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
                    return False, 'give the walk a name (up to 40 characters)'
                name = name.strip()
                r = next((r for r in routes if r['name'].lower() == name.lower()), None)
                if r is None:
                    r = dict(id=f"r{int(now * 1000):x}", name=name, examples=[], nots=[])
                    routes.append(r)
            if r is None:
                return False, 'no such named walk'
            key = 'examples' if what == 'route_add' else 'nots'
            r.setdefault(key, []).append(path)
            r[key] = r[key][-20:]
            self._routes_save(routes)
            f, k = self._route_found, c.get('pick')
            if what == 'route_add' and f and isinstance(k, int) and 0 <= k < len(f['walks']):
                f['walks'][k]['saved'] = r['name']
            n = len(r['examples'])
            return True, (f"Learned \u201c{r['name']}\u201d ({n} example{'s' if n != 1 else ''}). "
                          'Each walk you confirm makes it surer' if what == 'route_add'
                          else f"Got it: that wasn\u2019t \u201c{r['name']}\u201d")
        if what == 'route_sound':
            r = next((r for r in routes if r['id'] == c.get('id')), None)
            if r is None:
                return False, 'no such named walk'
            r.update(sounds.clean_action(c))
            self._routes_save(routes)
            return True, (f"\u201c{r['name']}\u201d plays {sounds.PRESETS[r['sound']][0].lower()}" if r['sound']
                          else f"\u201c{r['name']}\u201d plays no sound")
        if what == 'route_ex_del':
            r = next((r for r in routes if r['id'] == c.get('id')), None)
            ex, i = (r or {}).get('examples') or [], c.get('i')
            if r is None or not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(ex) or c.get('n') != len(ex):
                return False, 'the examples changed meanwhile: reload and try again'
            del ex[i]
            self._routes_save(routes)
            return True, f"Example {i + 1} deleted, {len(ex)} left"
        if what == 'route_del':
            keep = [r for r in routes if r['id'] != c.get('id')]
            if len(keep) == len(routes):
                return False, 'no such named walk'
            self._routes_save(keep)
            return True, 'Named walk deleted'
        return False, 'unknown command'

    def walks(self, hours=24.0, most=500):
        """The walk check's taps (sessions/walks.jsonl) from the last hours, the newest `most`."""
        out = []
        if self.sessions_dir:
            try:
                with open(os.path.join(self.sessions_dir, 'walks.jsonl')) as f:
                    for line in f:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict) and time.time() - r.get('t', 0) <= hours * 3600:
                            out.append(r)
            except OSError:
                pass
        return dict(walks=out[-most:])

    # ---------- teaching: recordings checked, guided runs, what the house learns by itself ----------
    def _away_on(self):
        """Away: every alert with "away" in its name is on (the same switch as the page's)."""
        r = [r for r in self.cfg.get('rules') or [] if 'away' in r['name'].lower()]
        return bool(r) and all(x['on'] for x in r)

    def _room_look(self, now):
        """Every board's features and every line's level, this second, for the room model."""
        v = {}
        for k, q in self.feat.items():
            if q and now - q[-1][0] <= 3:
                v.update({f'{k}:{i}': round(x, 4) for i, x in enumerate(q[-1][1])})
        for w in (self.wv or {}).get('wires', []):
            if w['state'] != 'off' and isinstance(w.get('level'), (int, float)):
                v[f"w:{w['a']}|{w['b']}"] = round(math.log1p(max(0.0, w['level'])), 4)
        return v

    def _learn_step(self, now):
        """Twice a second, after the boards' states."""
        heard = {k: b for k, b in self.bstates.items() if b['state'] not in ('gone', 'calibrating')}
        tc = self.teach
        if tc and not tc.get('checked'):
            if tc['start'] + 2 <= now <= tc['until']:
                ev = tc.setdefault('ev', {})
                for k in tc.get('boards', (tc['board'],)):
                    if k in heard:
                        e = ev.setdefault(k, [0, 0])
                        e[0] += 1
                        e[1] += bool(heard[k]['own'])
            elif now > tc['until'] + 3:                  # (the clip itself is saved a moment after the end)
                tc['checked'] = True
                self._teach_check(tc)
        if self.cfg.get('self_learn', True) and not (tc and now <= tc['until'] + 3) and self.guide is None:
            self.selflearn.step(now, {k: dict(ok=k in heard, moving=b['own'], f=self.feat[k][-1] if self.feat.get(k) else None)
                                      for k, b in self.bstates.items()}, self._away_on())
        if now - self._room_at >= 1.0:
            self._room_at = now
            if self._room_fit_on != self.cfg['act_place'] and self.room.rows:   # first use, or a board was moved
                self._room_fit_on = self.cfg['act_place']
                self.room.fit(self.cfg['act_place'])
            look = self._room_look(now)
            g = self.guide
            c = g.cur if g else None
            if c and c['rec'] and c['t0'] + guided.SETTLE_S <= now < c['t1'] and look:
                self._guide_rows.append(dict(t=round(now, 1), label=c['label'], g=f"{g.id}-{c['round']}", place=self.cfg['act_place'], v=look))
            self.room.live(look, now)
        if self.guide:
            self._guide_step(now, heard)

    def _guide_step(self, now, heard):
        g = self.guide
        mine = [heard[k]['own'] for k in g.boards if k in heard]
        want = guided.expected(g.cur['label']) if g.cur else None
        # walking: the board that sees it best says whether you did; still: most boards (someone may be about elsewhere)
        share = None if not mine else float(any(mine)) if want in ('moving', 'empty') else sum(mine) / len(mine)
        for what, c in g.step(now, share):
            if what == 'ready':
                self._guide_rows = []
                self._train_many(g.boards, c['label'], dict(delay=c['lead'], secs=guided.REC_S))
            elif what == 'end':
                if c['ok']:
                    self.room.add(self._guide_rows)
                self._guide_rows = []
            elif what == 'done':
                self.guide = None
                self.guide_last = dict(at=now, n=g.n, bad=[dict(r, name=label_info(r['label'])['name']) for r in g.results if not r['ok'] and not r['again']])
                self.room.fit(self.cfg['act_place'])
                sc = self.room.score
                self._event('automation', 'Guided teaching finished' + (f": the room model is right {round(100 * sc['right'])} % of the time on a round it had not seen"
                                                                       if sc and sc['per'] else ''), 'teach', important=True)
            if g.beep and what in ('start', 'end', 'done'):
                self.sound_play({'start': 'rising', 'end': 'falling', 'done': 'whoop'}[what], g.boards, 0, 'guided teaching')

    def _train_many(self, boards, label, c):
        """The same recording on several boards at once; a board that can't take it is left out."""
        ok, bad = [], []
        for b in boards:
            key = self._act_key(b[4:] if b.startswith('sat:') else b)
            got, msg = self._train(key, label, dict(c, label=label, abo=key)) if key else (False, 'no activity model for that board yet')
            (ok if got else bad).append(msg)
        return ok, bad

    def _labels_cut(self, board, label, t0, t1):
        """Take one recording's rows out of the boards' training file; returns the lines taken."""
        path = os.path.join(self.sessions_dir, 'ml_labels.jsonl')
        try:
            with open(path) as fh:
                lines = fh.readlines()
        except OSError:
            return []
        keep, gone = [], []
        for ln in lines:
            try:
                r = json.loads(ln)
                hit = r.get('board') == board and r.get('label') == label and t0 - 0.01 <= r.get('t', -1) <= t1 + 0.01
            except (ValueError, AttributeError):
                hit = False
            (gone if hit else keep).append(ln)
        if gone:
            with open(path + '.bak', 'w') as fh:            # the file before, once per delete (undo by hand)
                fh.writelines(lines)
            with open(path + '.tmp', 'w') as fh:
                fh.writelines(keep)
            os.replace(path + '.tmp', path)
        return gone

    def _teach_check(self, tc):
        """A recording has ended: does each board's own verdict agree with what you said? If not it is
        set aside (not deleted: 'teach_keep' takes it back), so it can't spoil the models."""
        label = tc.get('name') or tc['label']
        for k in tc.get('boards', (tc['board'],)):
            n, mv = tc.get('ev', {}).get(k, (0, 0))
            why = guided.contradicts(label, mv / n) if n >= 6 else ''
            if not why or not self.sessions_dir:
                continue
            lines = self._labels_cut(k, tc['label'], tc['start'], tc['until'])
            clip = None
            tr = self.acts.get('hub' if k == 'hub' else k[4:])
            if tr and tc.get('with'):
                clip = next((c for c in reversed(tr.act.clips) if c['label'] == label and c['t'] >= tc['start']), None)
                if clip:
                    tr.act.delete(clip['id'])
            if lines or clip:
                self.teach_checks = self.teach_checks[-11:] + [dict(
                    id=f"{int(tc['start'])}{k}", key=k, board=self._act_board_name('hub') if k == 'hub' else self.board_label(k[4:]),
                    label=label, name=label_info(label)['name'], why=why, t=tc['start'], lines=lines, clip=clip)]

    def _teach_keep(self, cid):
        x = next((x for x in self.teach_checks if x['id'] == cid), None)
        if not x:
            return False, 'no such recording'
        if x['lines']:
            with open(os.path.join(self.sessions_dir, 'ml_labels.jsonl'), 'a') as fh:
                fh.writelines(x['lines'])
        tr = self.acts.get('hub' if x['key'] == 'hub' else x['key'][4:])
        if x['clip'] and tr:
            tr.act.add_clip(x['clip']['label'], [dict(w, ok=True) for w in x['clip']['wins']], x['clip']['ch'], t=x['clip']['t'])
        self.teach_checks.remove(x)
        return True, f"Kept: {x['name']} on {x['board']}"

    def _guide_command(self, what, c):
        if what == 'guide_stop':
            if not self.guide:
                return False, 'no guided run is on'
            for b in self.guide.boards:
                tr = self.acts.get('hub' if b == 'hub' else b[4:])
                if tr:
                    tr.act.cancel()
            self.guide = self.teach = None
            self.room.fit(self.cfg['act_place'])
            return True, 'Stopped. The steps you finished are kept'
        if what == 'guide_clear':
            self.room.clear()
            return True, 'The room model starts over (its examples are kept as an .old file)'
        labels, boards, rounds = c.get('labels'), c.get('boards'), c.get('rounds', 2)
        if not isinstance(labels, list) or not 2 <= len(labels) <= guided.MAX_STEPS or len(set(map(str, labels))) != len(labels) \
                or not all(isinstance(x, str) and ACT_LABEL_RE.fullmatch(x) and label_info(x)['kind'] == 'state' for x in labels):
            return False, f'pick 2 to {guided.MAX_STEPS} activities'
        if isinstance(rounds, bool) or rounds not in range(1, guided.MAX_ROUNDS + 1):
            return False, f'1 to {guided.MAX_ROUNDS} rounds'
        live = [k for k, b in self.bstates.items() if b['state'] not in ('gone', 'calibrating')]
        boards = live if boards is None else boards
        if not isinstance(boards, list) or not boards or not all(isinstance(b, str) and b in live for b in boards):
            return False, 'pick boards that are heard and ready'
        if self.guide or (self.teach and time.time() <= self.teach['until']):
            return False, 'already recording'
        self.guide = guided.Guide(labels, boards, rounds, c.get('beep', True), time.time())
        return True, f"Guided teaching: {self.guide.total} steps, about {max(1, round(self.guide.left(time.time()) / 60))} min"

    def _teach_fit(self, rows, base, auto=None):
        """Train the boards' small model in its own process. It is 25 s of number crunching on the
        Pi: under the lock (until 2026-12-16) the whole hub stood still for it, boards read 'not
        heard' and thousands of lines waited."""
        try:
            r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mltrain.py'), '--fit'],
                               input=json.dumps(dict(rows=rows, base=base, auto=auto)), capture_output=True, text=True, timeout=600)
            got = json.loads(r.stdout) if r.returncode == 0 else dict(error='training failed')
        except (OSError, ValueError, subprocess.SubprocessError):
            got = dict(error='training failed')
        with self.lock:
            if 'error' in got:
                self._train_job = dict(busy=False, at=time.time(), ok=False, msg=got['error'])
                return
            self.teach_model = got
            sc = ', '.join(f"{k} {int(v * 100)}%" for k, v in got['score'].items())
            if not got.get('passed'):                # a weak model used to go out all the same (until 2026-12-18)
                self._train_job = dict(busy=False, at=time.time(), ok=False,
                                       msg=f"Not sent, the boards keep what they have: {got['why']}" + (f". Now: {sc}" if sc else ''))
                return
            try:
                with open(os.path.join(self.sessions_dir, 'ml_house.json'), 'w') as fh:
                    json.dump(got, fh)
            except OSError:
                pass
            sent = self._send_model(got)
            msg = (f"Trained on {got['n']} s of yours" + (' + the ESPectre base' if got.get('n_base') else '')
                   + (f" + {got['n_auto']} s the house collected" if got.get('n_auto') else '')
                   + f" ({sc} right on recordings it had not seen); "
                   + (f"sending to {', '.join(sent)}" if sent else 'no board to send it to right now'))
            self._train_job = dict(busy=False, at=time.time(), ok=True, msg=msg)
            self._event('automation', msg, 'teach', important=True)
            self._flush()

    def _send_model(self, model):
        """Queue a model's MLW steps for every board that sends features; returns their names."""
        cmds, sent = mltrain.mlw_commands(model), []
        for key in [k for k in self.feat if time.time() - self.feat[k][-1][0] < 30]:
            if key == 'hub':
                if self.send:
                    self.mlw_q['hub'] = cmds[1:]
                    self.s.outbox.append(cmds[0])
                    sent.append('the hub')
                    self.model_state[key] = dict(state='sending', left=len(cmds), total=len(cmds), at=time.time())
            elif key[4:] in self.sats and self.send:
                self.mlw_q[key] = cmds[1:]
                self._sat_send(key[4:], cmds[0], 'the new model')
                sent.append(self.board_label(key[4:]))
                self.model_state[key] = dict(state='sending', left=len(cmds), total=len(cmds), at=time.time())
        self.model_sent = dict(at=time.time(), to=sent, labels=model.get('labels'))
        return sent

    def _clock_apply(self):
        """12-hour or 24-hour: yours, or automatically 12 for a zone in the
        Americas (and the system's zone when automatic), 24 elsewhere."""
        mode = self.cfg.get('clock', 'auto')
        zone = self.cfg.get('tz') or PC_TZ or ''
        sensors.CLOCK12 = mode == '12' or (mode == 'auto' and (not zone or zone.startswith(('America/', 'US/', 'Pacific/Honolulu'))))
        return sensors.CLOCK12

    def _base_n(self):
        """Rows in the ESPectre base for the boards' model (counted once per starter set)."""
        if getattr(self, '_base_n_for', ()) is not self.prior:
            self._base_n_for, self._base_n_v = self.prior, len(mltrain.base_rows((self.prior or {}).get('ml')))
        return self._base_n_v

    def _teach_rows(self):
        """(seconds per board and label, the recordings): the training file, read again only when it changed."""
        path = os.path.join(self.sessions_dir, 'ml_labels.jsonl') if self.sessions_dir else None
        try:
            st = os.stat(path) if path else None
            key = st and (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            key = None
        got = getattr(self, '_teach_rows_c', None)
        if not got or got[0] != key:
            rows = mltrain.read_rows(path) if key else []
            got = self._teach_rows_c = (key, mltrain.counts(rows), mltrain.sessions(rows))
        return got[1], got[2]

    def _teach_view(self):
        now = time.time()
        n_by, recs = self._teach_rows()
        boards = [dict(key=k, name='Hub' if k == 'hub' else self.board_label(k[4:]),
                       live=now - self.feat[k][-1][0] < 30 if self.feat.get(k) else False,
                       ml=self.mlb.get(k)) for k in sorted(self.feat, key=lambda k: (k != 'hub', k))]
        tc = self.teach
        rec = dict(board=tc['board'], boards=list(tc.get('boards', (tc['board'],))), nb=dict(tc.get('nb') or {}),
                   label=tc['label'], n=tc.get('n', 0), secs=tc['secs'],
                   phase='countdown' if now < tc['start'] else 'recording',
                   left=round((tc['start'] if now < tc['start'] else tc['until']) - now, 1)) \
            if tc and now <= tc['until'] else None
        for b in boards:
            b['model'] = self.model_state.get(b['key'])
        m = getattr(self, 'teach_model', None)
        ms = getattr(self, 'model_sent', None)
        return dict(boards=boards, counts=n_by, rec=rec, sending=sorted(self.mlw_q),
                    sessions=[dict(s, t0=r2(s['t0']), t1=r2(s['t1'])) for s in recs[:60]],
                    sent=dict(at=ms['at'], to=ms['to'], labels=ms['labels'], done=not self.mlw_q) if ms else None,
                    model=dict(score=m['score'], labels=m['labels'], n=m['n'], by_board=m.get('by_board') or {}, passed=m.get('passed', True),
                               why=m.get('why', ''), recordings=m.get('recordings') or {}, n_auto=m.get('n_auto', 0),
                               at=m.get('at'), n_base=m.get('n_base', 0)) if m else None,
                    base=self._base_n() if self.cfg.get('act_prior', True) else 0,
                    goal=TEACH_GOAL_S, job=self._train_job or None,
                    checks=[{k: v for k, v in x.items() if k not in ('lines', 'clip')} for x in self.teach_checks[::-1]],
                    auto=dict(on=bool(self.cfg.get('self_learn', True)), counts=self.selflearn.counts(), away=self._away_on()),
                    guide=self.guide.view(now) if self.guide else None, guide_last=getattr(self, 'guide_last', None),
                    room=self.room.view(now, self.cfg['act_place']))

    def _where_words(self):
        """'someone near board 3 (within 6 ft)' for the Pi's best-tracked person, or ''."""
        ppl = sorted((p for p in self.tracker.people if p.est), key=lambda p: p.est['r'])
        if not ppl:
            return ''
        e = ppl[0].est
        nodes = {n['key']: n for n in self._layout().get('nodes', [])}
        spots = [('the hub', 0.0, 0.0)] + [(f"board {self.board_label(k[4:])}" if self.board_label(k[4:]).isdigit()
                                            else self.board_label(k[4:]), n['x'], n['y'])
                                           for k, n in nodes.items() if k.startswith('sat:')]
        name, d = min(((nm, math.hypot(x - e['x'], y - e['y'])) for nm, x, y in spots), key=lambda v: v[1])
        unit = self._layout().get('unit', 'ft')
        r = f"{e['r'] / 0.3048:.0f} ft" if unit == 'ft' else f"{e['r']:.0f} m"
        many = f"{len(ppl)} people · " if len(ppl) > 1 else ''
        return f"{many}someone {'near' if d < 3 else 'closest to'} {name} (within {r})"

    TRACK_LOG_MAX = 40 * 1024 * 1024             # the tracking log rolls over at this size (one .old kept)

    def _track_log(self, now, lv):
        """Once a second, what the tracking saw and decided (sessions/track.jsonl): the
        links' levels, the boards' learned verdicts, where people were put. For tuning
        the tracking on this house's own data; private, kept on the Pi."""
        if not self.sessions_dir or now - getattr(self, '_tlog_at', 0.0) < 1.0:
            return
        self._tlog_at = now
        p = os.path.join(self.sessions_dir, 'track.jsonl')
        rec = dict(t=round(now, 2), links={k: round(v, 3) for k, v in lv.items()},
                   ml={k: v['p'] for k, v in self.mlb.items() if now - v['at'] <= 10},
                   people=[[round(q.est['x'], 2), round(q.est['y'], 2), round(q.est['r'], 2)]
                           + (['line'] if q.est.get('by') == 'line' else [])   # which line, not where (_line_fix)
                           for q in self.tracker.people if q.est],
                   near=self.tracker.near['key'] if self.tracker.near else None,
                   house=bool(self.house_now[0]) if getattr(self, 'house_now', None) else None)
        try:
            if os.path.exists(p) and os.path.getsize(p) > self.TRACK_LOG_MAX:
                os.replace(p, p + '.old')
            with open(p, 'a') as f:
                f.write(json.dumps(rec, separators=(',', ':')) + '\n')
        except OSError:
            pass

    def _wires_view(self, tj=None):
        """Every wire the boards report (their router, device and board links),
        each with which end the movement is near, from which wires share an end.
        Needs no placement: see wires.py."""
        now = time.time()
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        ends, pairs = {}, {}

        def board_end(m):
            k = 'hub' if m == hub else 'sat:' + m
            ml = self.mlb.get(k)
            pres = None
            if ml and now - ml['at'] <= 10:
                pres = ('empty', 'still', 'moving')[max(range(3), key=lambda i: ml['p'][i])]
            br = self.breath.get(k)
            if br and now - br['at'] <= 10 and br['level'] == 'clear' and pres != 'moving':
                pres = 'still'                          # breathing heard: someone there, not moving
            ends[k] = dict(kind='board', name='Hub' if k == 'hub' else self.board_label(m), presence=pres)
            return k

        def far_end(o, flags):
            if o == hub or o in self.sats or o in self.cfg['paired']:
                return board_end(o)
            if flags & 2:
                ends['r:' + o] = dict(kind='router', name=self._router_label(o))
                return 'r:' + o
            ends[o] = dict(kind='device', name=self.s.devices.name(o) or 'device ' + o[-5:])
            return o

        def add(a, b, moving, level):
            key = tuple(sorted((a, b)))
            old = pairs.get(key)
            if old is None or old['moving'] is None:
                pairs[key] = dict(a=a, b=b, moving=moving, level=level)
            elif moving is not None:                    # both directions of a board link: one wire
                old['moving'] = old['moving'] or moving
                old['level'] = max(old['level'], level)

        for sat, lk in self.sat_links.items():
            d = self.sats.get(sat)
            if not d:
                continue
            a = board_end(sat)
            gone = now - d['at'] > SAT_GONE_S
            for o, ln in lk.items():
                fresh = not gone and ln.at is not None and now - ln.at <= SAT_GONE_S
                add(a, far_end(o, ln.flags), ln.confirmed if fresh else None, wires.level_of(ln) if fresh else 0.0)
        if self.s.wall_off is not None:                  # the hub's own links (its address may not be known yet)
            a = board_end(hub)
            fresh = self.s.source_status() is None   # data flowing
            if self.cfg['per_link'] and self.links:
                for src, ln in self.links.items():
                    k = self._src_key(src)
                    if not k:
                        continue
                    mac = self.s.nodes.get(src) if k.startswith('ap:') else k
                    if not mac:
                        continue
                    md = ln['md']
                    ok = fresh and not md.weak
                    if not md.motion:                    # not a lone spike: its slow window confirmed it
                        self.wire_ok[src] = False
                    elif md.det.m_long:
                        self.wire_ok[src] = True
                    add(a, far_end(mac.lower(), 2 if src < MAX_APS else 0), bool(md.motion and self.wire_ok.get(src)) if ok else None,
                        det_level(md.det, self.s.now) if ok else 0.0)
            elif self.s.nodes.get(0):
                f = self.s.det.floor
                add(a, far_end(self.s.nodes[0].lower(), 2), bool(self.s.board_motion) if fresh and f > 0 else None,
                    det_level(self.s.det, self.s.now))
        view = self.wires.update(list(pairs.values()), ends, now if tj is None else tj)
        side, text = wires.headline(view)
        return dict(view, side=side, headline=text)

    def _solo_spot(self, people):
        """((x, y) of the board, which person was seen last) when one board alone sees the movement and
        none of its lines stands out (_line_fix: then it is along that one), else None."""
        k = self.tracker.solo
        if not k or not people or any(p.est.get('by') == 'line' for p in people):
            return None
        at = (0.0, 0.0) if k == 'hub' else next(((n['x'], n['y']) for n in self._layout().get('nodes', []) if n['key'] == k), None)
        return at and (at, max(range(len(people)), key=lambda i: people[i].seen))

    def _far_spot(self):
        """The contact for movement in (or towards) the watched zone, when the lines into it say so
        (track.over_there), else None: around the router it is by, or the whole zone, evenly."""
        m, tr = self._layout(), self.tracker
        z = next((z for z in m.get('zones', []) if z.get('watch') and 'w' in z), None)
        if not z or tr.at is None:
            return None
        nodes = {n['key']: n for n in m.get('nodes', []) if isinstance(n.get('x'), (int, float)) and in_zone(z, n['x'], n['y'])
                 and not n['key'].startswith('sat:')}
        got = tr.over_there(nodes)
        if not got:
            return None
        end, boards, ends = got
        c = dict(id=-1, r=SOLO_R, speed=0.0, heading=None, cloud=None, zone=z.get('name') or 'the watched area', seen_by=boards,
                 to=[nodes[e].get('name') or 'a router' for e in ends],
                 age=r2(max(0.0, tr.at - max(at for k, at in tr.lines.items() if k[1] in ends))))
        if end:
            return dict(c, x=r2(nodes[end]['x']), y=r2(nodes[end]['y']), around=end)
        return dict(c, x=r2(z['x'] + z['w'] / 2), y=r2(z['y'] + z['h'] / 2), area=[r2(z[k]) for k in 'xywh'])

    def _contacts(self):
        """The radar's contacts: each person as _people() has them, with the cloud of
        where they may be and how long ago they were last placed. Made once per
        tracker step, however many pages are open."""
        tr = self.tracker
        if getattr(self, '_contacts_at', -1) != tr.at:
            self._contacts_at = tr.at
            self._contacts_v = [dict(p.view(), cloud=cloud(p, tr.grid, tr.model_err),
                                     age=r2(max(0.0, (tr.at or 0) - p.seen))) for p in tr.people if p.est]   # (line: which line, not where)
            far = self._far_spot()
            got = self._solo_spot([p for p in tr.people if p.est])
            if far:                                      # in the watched zone: that, not a dot on your side
                self._contacts_v = [far]
            elif got:                                    # one board alone: around it, no closer than that
                at, i = got
                self._contacts_v = [dict(self._contacts_v[i], x=r2(at[0]), y=r2(at[1]), r=SOLO_R, speed=0.0, heading=None,
                                         cloud=None, around=tr.solo)]
        return self._contacts_v

    def _people(self):
        """For the page: the Pi's tracking (works with no page open), the zones, and
        who's still but breathing near a board (presence)."""
        nk = self.tracker.near['key'] if self.tracker.near else None
        now = time.time()
        still = {k: dict(level=b['level'], rate=b['rate'], name='Hub' if k == 'hub' else self.board_label(k[4:]))
                 for k, b in self.breath.items() if now - b['at'] <= 10 and b['level'] != 'none'}
        return dict(people=[p.view() for p in self.tracker.people if p.est], near=nk,
                    still=[{k: r2(v) if isinstance(v, float) else v for k, v in s.items()} for s in self.still.spots],
                    your_side=now - (getattr(self.tracker, 'outside_at', None) or 0) < 4,
                    unclear=now - (getattr(self.tracker, 'unclear_at', None) or 0) < 4,
                    zones={k: v for k, v in self.zone_in.items()}, breathing=still,
                    model_err=round(self.tracker.model_err, 2), walk_cal=self.tracker.cal.report if self.tracker.cal else None,
                    learned={k: dict(motion=v['motion'], p=v['p']) for k, v in self.mlb.items() if now - v['at'] <= 10},
                    autofit=dict(self.autofit_state, paused=sorted(k for k, at in self.user_touch.items() if now - at < 86400)))

    def _picker_step(self):
        """Once a second: how each board -> device link behaved (over there, your
        side, quiet); saved every 5 min next to the map."""
        now = time.time()
        last = getattr(self, '_picker_at', 0.0)
        if now - last < 1.0:
            return
        dt = min(5.0, now - last) if last else 1.0
        self._picker_at = now
        p = self._map_path()
        lp = os.path.join(os.path.dirname(p), 'links.json') if p else None
        if not self._picker_loaded:
            self._picker_loaded = True
            try:
                with open(lp) as f:
                    self.picker.from_json(json.load(f))
            except (OSError, ValueError, TypeError):
                pass
        m = self._layout()
        wz = next((z for z in m.get('zones', []) if z.get('watch')), None)
        if not wz:
            return
        mine = now - (getattr(self.tracker, 'outside_at', None) or 0) < 3
        over = not mine and (self.zone_in.get(wz['id'], 0) > 0 or bool(self.tracker.people))
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        links = {}
        for sat, lk in self.sat_links.items():
            off = self.picker_off.get(sat, {})
            for dev, ln in lk.items():
                if ln.flags & 2 or dev in self.sats or dev == hub or dev in off:
                    continue                             # routers and boards always kept; dropped ones not 'dead'
                fresh = ln.at is not None and now - ln.at <= SAT_GONE_S
                links[(sat, dev)] = bool(ln.moving) if fresh else None
        # who sees movement now, per board: a link's reaction that no other board confirms is a lone blip
        moving = {sat: bool(d.get('motion')) and now - d['at'] <= SAT_GONE_S for sat, d in self.sats.items()}
        moving[hub] = bool(self._motion_now())
        others = {sat: any(v for o, v in moving.items() if o != sat) for sat in self.sat_links}
        self.picker.observe(links, over, mine, dt, others)
        if lp and now - getattr(self, '_picker_saved', 0.0) > 300:
            self._picker_saved = now
            try:
                tmp = lp + '.tmp'
                with open(tmp, 'w') as f:
                    json.dump(self.picker.to_json(), f)
                os.replace(tmp, lp)
            except OSError:
                pass

    AUTOFIT_EVERY_S = 900
    LOUD_DB = 20.0                   # a device would have to send this much louder than a board to be in the watched area: it isn't
    LOCATE_EVERY_S, HEARD_EVERY_S, HEARD_GONE_S = 30, 5, 600

    def _locate_step(self):
        """Every radio you haven't placed, placed by the Pi from how loudly your placed boards hear
        it (localize.py), whether a page is open or not: every 5 s the levels are smoothed, every
        30 s each spot is solved, with its error radius. Routers stay inside the area you drew
        around the house; so do devices, unless heard far too loudly for that distance (LOUD_DB). Also the check: each placed board (and any router
        you placed) located from the others, its error in metres. Display only: no verdict uses it."""
        now, net = time.time(), self._net_name()
        ours = lambda k: k == 'hub' or k.startswith('sat:') or k in self.sats or k == (self.s.me or '').lower()
        if net and net != self._loc_net:         # another network: what was heard of the one before says nothing here
            if self._loc_net is not None:
                self._loc_since = now
                self._heard_avg = {k: v for k, v in self._heard_avg.items() if ours(k[0])}
                self._locate_at = 0.0
            self._loc_net = net
        fresh = now - self._loc_since > self.SURVEY_OLD_S   # the boards' surveys are of this network by now
        if now - getattr(self, '_heard_at', 0.0) >= self.HEARD_EVERY_S:
            self._heard_at = now
            for key, obs in self._hearings().items():
                if not fresh and not ours(key):
                    continue
                for by, dbm in obs:
                    k = (key, by)
                    old = self._heard_avg.get(k)
                    self._heard_avg[k] = (dbm if not old else old[0] + 0.25 * (dbm - old[0]), now)
            for k in [k for k, (_v, at) in self._heard_avg.items() if now - at > self.HEARD_GONE_S]:
                del self._heard_avg[k]
        if now - getattr(self, '_locate_at', 0.0) < self.LOCATE_EVERY_S:
            return
        self._locate_at = now
        layout = self._layout()
        anchors = localize.anchors_of(layout)
        if len(anchors) < 2:                     # the hub alone: nothing to place from
            self.located, self.loc_check = {}, None
            return
        heard = {}
        for (key, by), (v, _at) in self._heard_avg.items():
            heard.setdefault(key, []).append([by, round(v, 1)])
        floor_h, hub_floor = layout.get('floor_h') or 3.0, layout.get('hub_floor') or 1
        area = self._watch_area(layout)
        heard = {k: v for k, v in heard.items() if not k.startswith('ap:')}   # kept from before the fix above
        try:                                     # first the check: it says which boards to trust
            was = set((self.loc_check or {}).get('suspect') or [])
            self.loc_check = localize.check(layout, heard, area, was=was)
        except Exception as e:
            print(f"placement check: {e}", file=sys.stderr)
            self.loc_check = None
        suspect = set((self.loc_check or {}).get('suspect') or [])
        if len(anchors) - len(suspect) >= 2:     # a board located far from where you put it doesn't vote
            anchors = {k: a for k, a in anchors.items() if k not in suspect}
        env = localize.fit_env(anchors, heard, floor_h, hub_floor)
        # how loud this house's devices are, from the ones put at their real spot (never routers or boards)
        pins = {n['key']: dict(x=float(n['x']), y=float(n['y']), floor=n.get('floor')) for n in layout.get('nodes', [])
                if n.get('placed') and n.get('key') and not n['key'].startswith(('sat:', 'r:', 'ap:', 'old:')) and n['key'] not in ('hub', 'light')}
        self.dev_power = power = localize.learn_power(pins, anchors, heard, env, floor_h, hub_floor)
        homes, here = self._homes_load(), area
        nodes = layout.get('nodes', [])
        known = {n.get('key') for n in nodes}
        nodes = nodes + [dict(key=k) for k in heard if k not in known and not ours(k) and not mac_is_random(k[2:] if k.startswith('r:') else k)]
        for n in nodes:                          # whose house: the network it has been heard on, not the one listened to now
            k = n.get('key', '')
            if net and fresh and k in heard and not ours(k) and not k.startswith('old:'):
                h = homes.get(k)
                if h and h['net'] != net and h['n'] > 1:
                    h['n'] -= 1
                elif not h or h['net'] != net:
                    homes[k] = dict(net=net, n=1, at=round(now), spot=None)
                else:
                    h.update(n=min(self.HOME_MAX, h['n'] + 1), at=round(now))
        drawn = {z['net']: z for z in layout.get('zones', []) if z.get('net') and 'w' in z}
        away = lambda k: bool(net and k in homes and homes[k]['net'] != net)
        house = lambda k: drawn.get(homes[k]['net']) if away(k) else here
        held = lambda z: sum(in_zone(z, a['x'], a['y']) for a in anchors.values()) if z else 0
        thing = lambda n: not n.get('placed') and not n.get('hint') and bool(n.get('key')) and n['key'] != 'light' \
            and not n['key'].startswith(('sat:', 'r:', 'ap:', 'old:')) and n['key'] not in anchors
        unseen = [n['key'] for n in nodes if thing(n) and any(by in anchors for by, _v in heard.get(n['key'], []))]
        out = {}
        for n in nodes:
            key = n.get('key', '')
            area = house(key)
            inside = held(area)
            amid = not area or inside > 0        # boards in the house that holds them
            blind = [k for k in unseen if house(k) is area] if area and inside < localize.INSIDE_MIN else []
            if n.get('placed') or key == 'light' or key.startswith('old:') or key in anchors:
                continue
            hint = n.get('hint')
            if hint and hint[2] <= 1:            # your own spot
                continue
            obs = [(anchors[by], v) for by, v in heard.get(key, []) if by in anchors]
            if not obs:
                continue
            box = None
            if hint:                             # your rough circle bounds it
                box = dict(x=hint[0] - hint[2], y=hint[1] - hint[2], w=2 * hint[2], h=2 * hint[2])
            elif area and not key.startswith('sat:'):   # heard as part of the watched network: in the house you drew
                box = dict(x=area['x'], y=area['y'], w=area['w'], h=area['h'])
            router = key.startswith(('r:', 'ap:'))
            p0 = (env['A'] if env else None) if not router else (env['A'] + 3 if env else None)
            kw = {}
            if not router and not key.startswith('sat:') and (hint or amid):
                if power:
                    p0, kw = power['p0'], dict(sigma_p=power['sigma'])
                kw['near'] = list(anchors.values())
            own = n.get('floor')
            if own or key.startswith('sat:'):    # your floor, else the one it fits best (a board: the hub's until you say)
                at_floor = lambda own=own, obs=obs, **k: localize.solve(obs, env, floor_h, hub_floor, floor=own, **k)
            else:
                at_floor = lambda obs=obs, was=(self.located.get(key) or {}).get('floor'), **k: \
                    localize.solve_floor(obs, env, floor_h, hub_floor, now=was, **k)
            try:
                got = at_floor(p0=p0,
                                     box=box, step=0.25 if box else 0.5, **kw)
                outside = edge = False
                if router and got and box and not hint and got.get('heard_by', 0) >= 2 and localize.on_edge(got, box):
                    edge = True                  # a router stays in the watched house (as the page and the router fit
                                                 # keep it), but pressed on the edge it may be beyond it: said so
                elif got and box and not hint and key not in blind:
                    # a device stays in there too: how well the levels fit can't tell inside from outside
                    # (a loud radio far off looks like a quiet one near), and half of the devices truly
                    # inside land on the edge. Only one far too loud for that distance is elsewhere:
                    # your own house's printer, on the same network
                    if got['P'] - (p0 if p0 is not None else -40.0) > self.LOUD_DB:
                        got, outside = at_floor(p0=p0, step=0.5), True
                    else:
                        edge = localize.on_edge(got, box)
                elif got and box and not hint:   # too few boards in there: loud enough to be elsewhere, or its middle
                    if got['P'] - (env['A'] if env else -40.0) > self.LOUD_DB:
                        got, outside = at_floor(p0=p0, step=0.5), True
                    else:
                        got = dict(localize.in_house(blind, key, area, inside), heard_by=got.get('heard_by', 0))
            except Exception as e:               # placement must never stop the dashboard
                print(f"placement: {key}: {e}", file=sys.stderr)
                continue
            if got:
                if outside:
                    got['warn'] = ['heard too loudly to be in the area you drew: placed where it fits'] + list(got.get('warn') or [])
                elif edge:
                    got['warn'] = ['at the edge of the area you drew: it may be beyond it (is the area too small?)'] \
                        + list(got.get('warn') or [])
                got.update(at=round(now), in_area=bool(box) and not outside, outside=outside, elsewhere=away(key))
                out[key] = got
                if key in homes and area and box and not hint and not outside:
                    homes[key]['spot'] = dict(x=round(got['x'] - area['x'], 2), y=round(got['y'] - area['y'], 2), err_m=got['err_m'],
                                              floor=got.get('floor') or n.get('floor'), vague=bool(got.get('vague')))
        for n in nodes:                          # not heard now (its network isn't listened to): where it was, in its own house
            k, h = n.get('key', ''), homes.get(n.get('key', ''))
            z = drawn.get(h['net']) if h and h['spot'] else None
            if z and k not in out and not n.get('placed') and not n.get('hint'):
                p = h['spot']
                out[k] = dict(x=round(z['x'] + p['x'], 2), y=round(z['y'] + p['y'], 2), err_m=p['err_m'], floor=p['floor'], vague=p['vague'],
                              resid={}, P=None, alt=None, warn=[], heard_by=0, past=True, at=h['at'], in_area=True, outside=False, elsewhere=away(k))
        self._homes_save(now)
        for n in layout.get('nodes', []):        # your walk check knows better than signal strength
            k = n.get('key', '')
            wk = None if n.get('placed') else self.walk_spots.get(k)
            if wk:
                out[k] = dict(wk, resid={}, P=None, alt=None, warn=[], heard_by=0, vague=True, walk=True,
                              at=round(now), in_area=True, outside=False)
        widen = (self.loc_check or {}).get('widen') or 1.0
        self._tof_place(out, layout, now, widen)
        for got in out.values():                 # each radius as wide as the check says it really is
            got['err_model'] = got['err_m']
            if not got.get('vague') and not got.get('tof'):   # (already as wide as the house; checked on its own)
                got['err_m'] = round(got['err_m'] * widen, 2)
        names = {n.get('key'): n.get('name') for n in nodes}
        for k, got in out.items():
            got['name'] = self.cfg['router_names'].get(k[2:]) or names.get(k) or self.s.devices.name(k[2:] if k.startswith('r:') else k) or ''
        self.located, self.located_at = out, round(now, 1)

    SURVEY_OLD_S, HOME_MAX, HOMES_N = 130.0, 40, 300   # a survey is kept 120 s; looks (30 s each) a radio's network is remembered by; radios

    def _homes_path(self):
        return os.path.join(os.path.dirname(self.settings_path), 'homes.json') if self.settings_path else None

    def _homes_load(self):
        """{radio: dict(net, n, at, spot)}: the network it belongs to, and where it was last placed (from the
        corner of that network's house, so it stays right when the map is shifted)."""
        if self._homes is None:
            self._homes, num = {}, lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            try:
                with open(self._homes_path()) as f:
                    for k, h in json.load(f).items():
                        p = h.get('spot')
                        if isinstance(h['net'], str) and num(h['n']) and num(h['at']):
                            good = isinstance(p, dict) and all(num(p.get(q)) for q in ('x', 'y', 'err_m'))
                            self._homes[k] = dict(net=h['net'], n=h['n'], at=h['at'], spot=dict(x=p['x'], y=p['y'], err_m=p['err_m'],
                                                  floor=p.get('floor'), vague=bool(p.get('vague'))) if good else None)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return self._homes

    def _homes_save(self, now):
        p = self._homes_path()
        if not p or not self._homes or now - getattr(self, '_homes_at', 0.0) < 300:
            return
        self._homes_at = now
        for k in sorted(self._homes, key=lambda k: -self._homes[k]['at'])[self.HOMES_N:]:
            del self._homes[k]
        try:
            with open(p + '.part', 'w') as f:
                json.dump(self._homes, f)
            os.replace(p + '.part', p)
        except OSError as e:
            print(f'homes: {e}', file=sys.stderr)

    def _autofit_step(self):
        """Every 15 min, in the background: the routers that may move (roughly placed
        or automatic, inside the watched area) go where signal strength and everyday
        movement say they fit best. A router you moved in the last day is left alone."""
        now = time.time()
        if self._autofit_busy or not (self.send or self.demo) or now - getattr(self, '_autofit_at', 0.0) < self.AUTOFIT_EVERY_S:
            return
        self._autofit_at = now
        layout = json.loads(json.dumps(self._layout()))
        if not self._watch_area(layout):
            return
        snaps, heard = list(self.snaps)[-120:], self._hearings()
        skip = set()                             # your circle bounds it: the fit works inside where you put it
        self._autofit_busy = True

        def run():
            try:
                t_fit = time.time()
                moved, note = self._autofit_run(layout, snaps, skip, heard)
                print(f"router fit: {note} ({len(moved)} to move, {time.time() - t_fit:.0f} s in its own process)", flush=True)
                with self.lock, self._map_lock:
                    self.autofit_state = dict(at=time.time(), note=note, moved={})
                    if moved:
                        cur = self.map_load()
                        edits = []
                        for n in cur.get('nodes', []):
                            if n['key'] in moved and not n.get('placed'):
                                x, y = moved[n['key']]
                                self.autofit_state['moved'][n['key']] = round(math.dist((x, y), (n['x'], n['y'])), 1)
                                n.update(x=x, y=y, fit=[round(x, 2), round(y, 2)])   # the Pi's spot; your hint stays yours
                                edits.append('node:' + n['key'])
                        if edits:
                            self._merge_auto = True
                            try:
                                self.map_save(dict(cur, edits=edits), who='the automatic router fit')
                            finally:
                                self._merge_auto = False
                            print(f"routers fitted automatically: {note}", flush=True)
            except Exception as e:                       # never take the dashboard down
                print(f"automatic router fit: {e}", file=sys.stderr)
            finally:
                self._autofit_busy = False
        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def _autofit_run(layout, snaps, skip, heard):
        """autofit.fit in its own process (autofit.py's _main): the fit's number crunching
        in this one starved the thread reading the hub, so every board read 'not heard'
        each time it finished. ({}, why) when it can't run; never fitted in this process."""
        try:
            payload = json.dumps(dict(layout=layout, snaps=snaps, skip=sorted(skip), heard=heard), default=float)
            r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'autofit.py')],
                               input=payload, capture_output=True, text=True, timeout=600)
            if r.returncode == 0:
                d = json.loads(r.stdout)
                return {k: (v[0], v[1]) for k, v in d['moved'].items()}, d['note']
            print(f"automatic router fit: its process failed: {r.stderr.strip()[-400:]}", file=sys.stderr, flush=True)
        except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as e:
            print(f"automatic router fit: {e}", file=sys.stderr, flush=True)
        return {}, 'not fitted this time'

    def _sat_policy(self):
        """What the other boards may poke, from the settings (the hub's own pokes
        follow the same Devices mode through devices.py):
          devices  Devices mode not Off (Off: no phone, speaker or other device is poked)
          boards   links between the boards (Settings 'Links between boards', whatever the
                   Devices mode: they are the lines that tell where, and cost the house nothing)
          manual   the devices you ticked, when the mode is Manual (else None)"""
        mode = self.s.devices.mode
        return dict(devices=mode != 'off', boards=self._peer_on(),
                    manual=set(self.s.devices.manual) if mode == 'manual' else None)

    def _sat_unwanted(self, sat, pol, boards, n_dev, links, now):
        """(command, why) that brings one satellite back within the policy, or None.
        Judged on what the board itself reports, not on what was asked: its
        number of device slots in use (n_dev, every hello, silent pokes too) and
        the links whose scores it reports now. So a poke the board restored from
        its own memory after a restart, or one asked for before the setting
        changed, is found and undone too."""
        boards = set(boards) | set(self.sats) | set(self.cfg['paired'])   # one not heard yet (just started) is a board too
        if not pol['devices'] and not pol['boards']:
            return ('UNPOKE,all', 'Devices: Off, links between boards off') if n_dev > 0 or links else None
        if not pol['devices'] and sum(1 for o in links if o not in boards and o not in self.sats) >= 3:
            return 'UNPOKE,all', 'Devices: Off'                   # at once, not one by one; the board links are asked for again
        for o in sorted(links):
            is_board = o in boards or o in self.sats
            if is_board and not pol['boards']:
                return f'UNPOKE,{o}', 'links between boards off'
            if not is_board and not pol['devices']:
                return f'UNPOKE,{o}', 'Devices: Off'
            if not is_board and pol['manual'] is not None and o not in pol['manual']:
                return f'UNPOKE,{o}', 'Devices: Manual, not one of your picks'
        if not pol['boards'] and n_dev > len(links):              # a slot poking something it reports nothing for:
            known = sorted(boards - {sat})   # may be a board that
            for o in known:                                       # never answered: unpoked by its address (harmless if not)
                if now - self._sat_policy_at.get((sat, f'UNPOKE,{o}'), -1e9) >= 3600:   # once, then hourly (cleared on restart)
                    return f'UNPOKE,{o}', 'links between boards off (a slot it reports nothing for)'
        if (pol['manual'] is not None or not pol['devices']) and n_dev > len(links):   # a slot poking something we can't see
            t0 = self._ghost_since.setdefault(sat, now)
            pend = any(now - at < PEER_RETRY_S for (s, _o), (_n, at) in self.peer_tries.items() if s == sat)
            if not pend and now - t0 >= 120:
                self._ghost_since.pop(sat, None)
                return 'UNPOKE,all', ('Devices: Manual' if pol['devices'] else 'Devices: Off') + \
                    ', a slot pokes something that never answers'   # picks and board links asked for again
        else:
            self._ghost_since.pop(sat, None)
        return None

    def _sat_order(self, sat, line, why, now):
        """One command for a satellite, through the hub (one at a time per board)."""
        self._sat_send(sat, line, why, front=True)
        self.policy_log.append((now, sat, line, why))
        verb, _, o = line.partition(',')
        what = o if verb not in ('POKE', 'UNPOKE') else 'all its links' if o == 'all' else self._target_key(o, 0)[1]
        print(f"{self.board_label(sat)}: {verb.lower()} {what} ({why})", flush=True)

    def _enforce_usb_others(self, pol, now):
        """Boards on USB here (not the hub) are watched, not driven, but they
        still follow the poke policy: what they report poking is checked too."""
        boards = set(self.sats) | {(self.cfg['hub'] or self.s.me or '').lower()}
        for m, ob in self.others.items():
            if not ob.send or not ob.s.devices.board_seen:
                continue
            poking = set(ob.s.devices.poking)
            if not pol['devices'] and not pol['boards']:
                bad = ['all'] if poking else []
            else:
                bad = [o for o in sorted(poking) if ((o in boards) and not pol['boards']) or
                       (o not in boards and not pol['devices']) or
                       (o not in boards and pol['manual'] is not None and o not in pol['manual'])]
            if not bad or now - self._usb_policy_at.get(m, 0.0) < 30:
                continue
            self._usb_policy_at[m] = now
            line = f'UNPOKE,{bad[0]}'
            try:
                ob.send(line)
                self.sent_cmds.append((now, f'{m[-5:]}: {line}'))
                self.policy_log.append((now, m, line, 'settings (USB)'))
            except Exception as e:
                print(f"command not sent ({line}): {e}", file=sys.stderr)

    def _hub_links(self):
        """The hub's own links, limited like a satellite's: its pokes are shared too."""
        n = getattr(self, 'hub_slots', MAX_DEVS)
        self.s.devices.slots = min(n, max(MAX_DEVS, getattr(self, 'hub_devhz', 100) // LINK_HZ))

    def _slots_of(self, sat):
        return (self.sat_cfg.get(sat) or {}).get('cap', MAX_DEVS)

    def _link_cap(self, sat):
        """How many links this board is given: its slots, but never so many that each is answered
        less than LINK_HZ times a second (they share its DEVHZ): below that a link invents movement."""
        c = self.sat_cfg.get(sat) or {}
        line = (c.get('lines') or {}).get('DEVHZ', '')
        hz = int(line[6:]) if line[6:].isdigit() else 200
        return min(self._slots_of(sat), max(MAX_DEVS, int(hz // LINK_HZ)))

    def _peer_step(self):
        """What the satellites poke. First the settings are enforced on what each
        board reports (Devices Off: no devices; Links between boards off: no board
        links; both: nothing at all; Manual: only your picks). Then, where allowed, each satellite pokes
        up to PEER_POKE_MAX boards it hears well (other satellites first, then the
        hub), asked through the hub one command at a time. A board link has both
        ends exactly where you placed them: the map's most trustworthy kind. Needs
        firmware that takes POKE from the air."""
        if not self.send:
            return
        now = time.time()
        if now - getattr(self, '_peer_at', 0.0) < 5:
            return
        self._peer_at = now
        if self._peer_on() != self.s.devices.allow_boards:   # automatic: the map or an alert changed
            self.s.outbox += self.s.devices.set_boards(self._peer_on())
        pol = self._sat_policy()
        key = (pol['devices'], pol['boards'], tuple(sorted(pol['manual'])) if pol['manual'] is not None else None)
        if key != getattr(self, '_pol_key', key):
            self.peer_tries.clear()                      # a setting changed: links may be asked for again at once
            self.picker_off.clear()
        self._pol_key = key
        self._enforce_usb_others(pol, now)
        self.s.devices.picks_max = max([self.s.devices.slots] + [c.get('cap', MAX_DEVS) for c in self.sat_cfg.values()])
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        live = {m for m, d in self.sats.items() if now - d['at'] <= SAT_GONE_S and d.get('via') != 'usb'}
        boards = live | ({hub} if hub else set())
        self._policy_step(pol, sorted(live), now)
        for sat in sorted(live):                         # after the policy: recommended settings wait behind it
            c = self.sat_cfg.get(sat)
            if c and now - c['at'] < 60:
                self._sat_recommend(sat, c['lines'])
        for sat in sorted(live):
            if 'sat:' + sat in self.mlw_q:
                continue                                 # (a policy command goes ahead of what waits: front of its queue)
            lk = self.sat_links.get(sat, {})
            reporting = {o for o, ln in lk.items() if not (ln.flags & 2) and ln.at is not None and now - ln.at <= SAT_GONE_S}
            n_dev = self.sats[sat].get('links', 0)
            sc = self.sat_cfg.get(sat)
            if sc and now - sc['at'] < 30:                # newer firmware says what every slot pokes: silent ones too
                reporting, n_dev = set(sc['slots']), len(sc['slots'])
            got = self._sat_unwanted(sat, pol, boards, n_dev, reporting, now)
            self.sat_policy_state[sat] = got[1] if got else None
            if got and now - self._sat_policy_at.get((sat, got[0]), 0.0) >= 30:   # re-sent until the board shows it
                line, why = got
                self._sat_policy_at[(sat, line)] = now
                for o in (reporting if line == 'UNPOKE,all' else {line.split(',', 1)[1]}):
                    lk.pop(o, None)                      # its scores stop: no longer one of its links
                self._sat_order(sat, line, why, now)
        if not pol['devices'] and not pol['boards']:
            return                                       # both off: nothing is ever asked for
        m = self._layout()
        wz = next((z for z in m.get('zones', []) if z.get('watch')), None)
        targets = None
        if wz:                                           # devices you placed inside the watched area
            targets = {n['key'] for n in m.get('nodes', []) if MAC_RE.fullmatch(n['key'])    # placed, rough or auto:
                       and in_zone(wz, *(n['hint'][:2] if n.get('hint') else (n['x'], n['y'])))}  # in that house is enough
        for sat in sorted(live):
            if 'sat:' + sat in self.mlw_q:
                continue                                 # a model is on its way: not now
            if self._sat_busy(sat):
                continue                                 # one command at a time
            first = self._sat_first.setdefault(sat, now)
            if sat not in self.sat_cfg and now - first < SATC_WAIT_S:
                continue                                 # just started: how many slots it has isn't known yet, so nothing is swapped
            heard = self.surveys.get(sat, {})
            cap = self._link_cap(sat)
            sc = self.sat_cfg.get(sat)
            held = set(sc['slots']) if sc and now - sc['at'] < 30 else set()   # what its slots poke, as it says
            phones = [m for m in sorted(held) if m not in boards and m not in self.sats and mac_is_random(m)] \
                if self.s.devices.mode == 'auto' else []
            if phones:                                   # left from All, or from its memory: not in Auto
                self._sat_send(sat, f'UNPOKE,{phones[0]}', 'Devices: Auto leaves phones out')
                continue
            if self._slots_of(sat) <= MAX_DEVS and targets is not None and pol['devices']:   # 4 slots and a watched area: every slot used, the devices worth it learned (linkpick)
                devs = self._heard_devs(sat, boards, now)
                lk = self.sat_links.get(sat, {})
                linked = {m for m, ln in lk.items() if not (ln.flags & 2) and m not in boards and m not in self.sats
                          and ln.at is not None and now - ln.at < 300 and m not in self.picker_off.get(sat, {})}
                # a link to another board with both boards outside the watched area only sees
                # your side: its slot (the 4 are shared) goes to a device over there instead
                where = {n['key']: (n['x'], n['y']) for n in m.get('nodes', [])}
                me_in = in_zone(wz, *where.get('sat:' + sat, (1e9, 1e9)))
                spare = [o for o, ln in lk.items() if (o in boards or o in self.sats) and not (ln.flags & 2)
                         and ln.at is not None and now - ln.at < 300 and o not in self.picker_off.get(sat, {})
                         and not me_in and not in_zone(wz, *((0.0, 0.0) if o == hub else where.get('sat:' + o, (1e9, 1e9))))]
                spare.sort(key=lambda o: (o == hub, -(heard.get(o, {}).get('rssi') or -100)))
                spare = spare[1:]                        # one stays: your side's tripwire (it firing = movement here)
                if spare and pol['boards']:
                    o = spare[-1]
                    self.picker_off.setdefault(sat, {})[o] = now
                    self._sat_send(sat, f'UNPOKE,{o}', 'tripwire slot')
                    self.peer_tries[(sat, o)] = (PEER_TRIES, now)        # and not asked for again
                    print(f"{self.board_label(sat)}: freeing the slot of its link to "
                          f"{'the hub' if o == hub else self.board_label(o)} (keeps one board link as your side's tripwire)", flush=True)
                    continue
                pinned = (pol['manual'] or set()) & set(devs)   # your picks on the Devices page: on every board that hears them
                if pol['manual'] is not None:            # Manual: exactly your picks, nothing learned on top
                    act = next((('poke', d) for d in sorted(pinned - linked)
                                if self._peer_may(sat, d, now)), None)
                    if act:
                        self.peer_tries[(sat, act[1])] = (self.peer_tries.get((sat, act[1]), (0, 0.0))[0] + 1, now)
                else:
                    act = self.picker.choose(sat, devs, linked, pinned)
                if act:
                    verb, dev = act
                    off = self.picker_off.setdefault(sat, {})
                    if verb == 'unpoke':
                        off[dev] = now
                    else:
                        off.pop(dev, None)
                    line = f"{'POKE' if verb == 'poke' else 'UNPOKE'},{dev}"
                    self._sat_send(sat, line, 'link learner')
                    tag = lambda m: f"{self.s.devices.name(m) or 'device'}#{zlib.crc32(m.encode()) % 1000:03d}"
                    print(f"{self.board_label(sat)}: {'trying a link to' if verb == 'poke' else 'dropping its link to'} {tag(dev)} "
                          f"(links now: {', '.join(sorted(tag(m) for m in linked)) or 'none'}; reporting: "
                          f"{', '.join(sorted(tag(m) + ('/r' if ln.flags & 2 else '') + ('' if ln.at and now - ln.at < 300 else '/old') for m, ln in lk.items()))})",
                          flush=True)
                continue
            else:
                cands = sorted((m for m, e in heard.items() if e['kind'] == 'board' and m in boards and m != sat
                                and now - e['at'] < 60 and e['rssi'] > PEER_MIN_RSSI),
                               key=lambda m: (m == hub, -heard[m]['rssi'])) if pol['boards'] else []
                linked = {m for m, ln in self.sat_links.get(sat, {}).items() if m in boards
                          and ln.at is not None and now - ln.at < 300}   # reporting now (a dead one is asked again)
                for m in linked:
                    self.peer_tries.pop((sat, m), None)  # it took: a later drop gets its full retries
                picks = sorted(m for m in (pol['manual'] or ()) if m in heard and heard[m]['kind'] == 'device'
                               and now - heard[m]['at'] < 60 and m not in self.sat_links.get(sat, {}))
                free = cap - (len(held) if sc and now - sc['at'] < 30 else self.sats[sat].get('links', 0))
                ask = [m for m in cands if m not in linked][:max(0, PEER_POKE_MAX - len(linked))]
                # slots the boards hold (one that went quiet still has its slot) or are about to
                n_boards = len(linked | {m for m in held if m in boards or m in self.sats}
                               | {m for m in ask if self.peer_tries.get((sat, m), (0, 0.0))[0] < PEER_TRIES})
                cands = (picks + ask)[:max(0, free)]
            for other in cands:
                if not self._peer_may(sat, other, now):
                    continue
                n = self.peer_tries.get((sat, other), (0, 0.0))[0]
                self.peer_tries[(sat, other)] = (n + 1, now)
                self._sat_send(sat, f'POKE,{other}', 'link between boards')
                print(f"{self.board_label(sat)}: asked to link with "
                      f"{'the hub' if other == hub else self.board_label(other) if other in boards else self.s.devices.name(other) or 'a device'}",
                      flush=True)
                break
            else:                                        # no board or pick left to ask for: the rest goes to devices
                if pol['devices'] and pol['manual'] is None:
                    self._fill_devices(sat, cap, boards, n_boards, now)

    HEARD_KEEP_S = 2 * 3600.0                        # a device is remembered this long after a board last heard it

    def _heard_devs(self, sat, boards, now):
        """{device: rssi} this board could link to: heard within HEARD_KEEP_S; in Auto no phones
        (private addresses): one carried around looks like someone moving."""
        auto = self.s.devices.mode == 'auto'
        return {m: r for m, (r, at) in self.heard_dev.get(sat, {}).items() if now - at < self.HEARD_KEEP_S
                and m not in boards and m not in self.sats and not (auto and mac_is_random(m))}

    def _link_table(self):
        """The Links page: every board's links and their state, every device any board heard lately,
        and why one isn't used."""
        now, dv = time.time(), self.s.devices
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        live = {m for m, d in self.sats.items() if now - d['at'] <= SAT_GONE_S}
        boards = {hub: 'hub', **{m: 'sat:' + m for m in self.sats}}
        ends, out = {}, []

        def end(mac, kind, name):
            return ends.setdefault(mac, dict(key=boards.get(mac, mac), name=name or 'Unknown device', kind=kind, links={}, heard={}, why='',
                                             tail=f"…{mac[-5:]}" if kind == 'device' else ''))

        def far(mac, flags):
            if mac in boards:
                return end(mac, 'board', self._act_board_name('hub') if mac == hub else self.board_label(mac))
            return end(mac, 'router', self._target_key(mac, flags)[1]) if flags & 2 else end(mac, 'device', dv.name(mac))

        used = {}
        for sat in self.sats:
            sc, n = self.sat_cfg.get(sat), 0
            slots = set(sc['slots']) if sc and now - sc['at'] < 30 else set()
            for m, ln in self.sat_links.get(sat, {}).items():
                fresh = sat in live and ln.at is not None and now - ln.at <= SAT_GONE_S
                if not fresh and m not in slots:
                    continue
                st = 'silent' if not fresh else 'learning' if not ln.settled else 'moving' if ln.confirmed else 'brief' if ln.moving else 'quiet'
                far(m, ln.flags)['links'][boards[sat]] = dict(state=st, level=round(wires.level_of(ln), 2) if fresh else 0.0)
                n += not ln.flags & 2
            for m in slots - set(self.sat_links.get(sat, {})):
                far(m, 0)['links'][boards[sat]] = dict(state='silent', level=0.0)
                n += 1
            used[sat] = len(slots) or n
            for m, (r, at) in self.heard_dev.get(sat, {}).items():
                if m not in boards:
                    far(m, 0)['heard'][boards[sat]] = [r, round(now - at)]
        for w in (self.wv or {}).get('wires', []):           # the hub's own
            o = w['b'] if w['a'] == 'hub' else w['a'] if w['b'] == 'hub' else None
            mac = o and o.replace('sat:', '').replace('r:', '')
            if mac and MAC_RE.fullmatch(mac) and (o.startswith('r:') or mac in dv.poking):
                st = {'moving': 'moving', 'off': 'silent'}.get(w['state'], 'quiet')
                far(mac, 2 if o.startswith('r:') else 0)['links']['hub'] = dict(state=st, level=w['level'])
        for m, d in dv.devs.items():
            if m not in boards and not d.board and now - d.last_heard < self.HEARD_KEEP_S:
                far(m, 0)['heard']['hub'] = [round(d.rssi), round(now - d.last_heard)]
        full = all(used.get(s, 0) >= self._link_cap(s) for s in live) if live else False
        for m, e in ends.items():
            if e['kind'] != 'device' or e['links']:
                continue
            rest = [u for s in live if (u := self.picker.rest.get((s, m), 0)) > now]
            by = [r for k, (r, _a) in e['heard'].items() if k != 'hub']
            e['why'] = 'Device links are off' if dv.mode == 'off' else \
                'Not one of your picks (Manual)' if dv.mode == 'manual' and m not in dv.manual else \
                'Private address, so probably a phone. Auto leaves these out' if dv.mode == 'auto' and mac_is_random(m) else \
                "Only the hub hears it, and the hub doesn't link to devices" if not by and not self.cfg['hub_devices'] else \
                'Too faint for a steady link' if by and max(by) <= linkpick.MIN_RSSI else \
                f"Tried, not used for now. Next try in {max(1, round((min(rest) - now) / 60))} min" if rest else \
                'Every slot is taken' if full else 'Next in line'
        out.append(dict(key='hub', name=self._act_board_name('hub'), slots=dv.slots, used=len(dv.poking), old=False))
        out += [dict(key=boards[s], name=self.board_label(s), slots=self._link_cap(s), used=used[s],
                     old=self._slots_of(s) <= MAX_DEVS) for s in sorted(self.sats, key=self.board_label)]
        order = dict(router=0, board=1, device=2)
        return dict(boards=out, ends=sorted(ends.values(), key=lambda e: (order[e['kind']], e['name'], e['key'])), mode=dv.mode,
                    net=self._net_name(), channel=self.s.channel[0] if self.s.channel else None)

    SILENT_S = 150                                   # a slot whose device never answered this long: freed

    def _fill_devices(self, sat, cap, boards, n_boards, now):
        """Auto and All: every slot the board links don't need goes to a device that answers,
        chosen and swapped by what each one shows (linkpick). Auto leaves phones and laptops
        out (private addresses): one carried around looks like someone moving."""
        ours = set(boards) | set(self.sats)
        devs = self._heard_devs(sat, boards, now)
        off = self.picker_off.setdefault(sat, {})
        live = {m for m, ln in self.sat_links.get(sat, {}).items() if not (ln.flags & 2) and m not in ours
                and ln.at is not None and now - ln.at < 60}
        sc = self.sat_cfg.get(sat)
        slots = {m for m in sc['slots'] if m not in ours} if sc and now - sc['at'] < 30 else set()
        for m in [m for (s, m) in self._mute_since if s == sat and (m in live or m not in slots)]:
            self._mute_since.pop((sat, m))
        mute = [m for m in sorted(slots - live) if now - self._mute_since.setdefault((sat, m), now) >= self.SILENT_S]
        if mute:
            act = ('unpoke', mute[0])
            self._mute_since.pop((sat, mute[0]))
            self.picker.silent(sat, mute[0])
        else:
            linked = slots or {m for m in live if m not in off}
            act = self.picker.choose(sat, devs, linked, slots=max(0, cap - n_boards))
        if not act:
            return
        verb, dev = act
        if verb == 'unpoke':
            off[dev] = now
        else:
            off.pop(dev, None)
        self._sat_send(sat, f'{verb.upper()},{dev}', 'link learner')
        print(f"{self.board_label(sat)}: {'trying a link to' if verb == 'poke' else 'dropping its link to'} "
              f"{self.s.devices.name(dev) or 'a device'}#{zlib.crc32(dev.encode()) % 1000:03d}", flush=True)

    # ---------- commands for the other boards: one queue each ----------
    @staticmethod
    def _cmd_kind(line):
        """What a command sets: a newer one of the same kind replaces one still waiting."""
        verb, _, rest = line.partition(',')
        if verb in ('POKE', 'UNPOKE'):
            return 'P:' + rest.split(',')[0]
        if verb in ('USE', 'USE_DEFAULT', 'APS'):
            return 'NET'
        if verb == 'MLW' or line == 'SOUND,test' or verb in ('BEEP', 'GLIDE'):
            return line                                  # each one counts (a model's steps, a test sound)
        return verb

    def _sat_send(self, mac, line, why='', front=False):
        """Queue a command for another board, through the hub. Only one is in flight per
        board (the hub keeps one order per board, and a newer one replaced a waiting one:
        settings and policy commands were lost that way). A command waiting of the same
        kind is replaced (the newest setting wins); UNPOKE,all drops waiting POKEs."""
        q = self.sat_q.setdefault(mac, deque())
        kind = self._cmd_kind(line)
        c = self.sat_cmds.get(mac)
        if self.send and c and c.get('state') in ('sent', 'queued') and c.get('kind') == kind \
                and (kind not in BOARD_CFG_KINDS or time.time() - c.get('at', 0) >= SAT_SAME_S):
            # the same setting again while it is in flight: the hub replaces its waiting order with
            # this newer one, which is what it should do here (nothing else is lost)
            self.s.outbox.append(f'SATCMD,{mac},{line}')
            self.sat_cmds[mac] = dict(line=line, kind=kind, why=why, tries=1, state='sent', at=time.time())
            return
        if line == 'UNPOKE,all':
            for e in [e for e in q if e['kind'].startswith('P:')]:
                q.remove(e)
        e = dict(line=line, kind=kind, why=why, tries=0)
        for i, old in enumerate(q):
            if old['kind'] == kind:
                q[i] = e
                break
        else:
            if front:
                q.appendleft(e)
            else:
                q.append(e)
        self._sat_pump(mac, time.time())

    def _sat_busy(self, mac):
        """A command for this board is in flight or waiting."""
        c = self.sat_cmds.get(mac)
        return bool(self.sat_q.get(mac)) or bool(c and c.get('state') in ('sent', 'queued'))

    def _sat_pump(self, mac, now):
        """Send this board's next command once nothing is in flight. One the hub never
        answered for goes again (SAT_CMD_WAIT_S), at most SAT_CMD_TRIES times."""
        if not self.send:
            return
        c = self.sat_cmds.get(mac)
        if c and c.get('state') in ('sent', 'queued'):
            if now - c.get('at', now) < SAT_CMD_WAIT_S:
                return
            c['state'] = 'failed'                        # no answer at all: as if the hub gave up
            if c.get('line', '').startswith('MLW') and (('sat:' + mac) in self.mlw_q
                                                        or (self.model_state.get('sat:' + mac) or {}).get('state') == 'sending'):
                self._mlw_step_sat(mac, False)           # the model's upload ends (else the board stays skipped)
            self._sat_failed(mac, c)
        q = self.sat_q.get(mac)
        if not q:
            return
        e = q.popleft()
        self.s.outbox.append(f'SATCMD,{mac},{e["line"]}')
        self.sat_cmds[mac] = dict(line=e['line'], kind=e['kind'], why=e['why'], tries=e['tries'] + 1, state='sent', at=now)

    def _sat_failed(self, mac, c):
        """A command the board never confirmed: again (front of its queue), or given up and said."""
        line, kind = c.get('line', ''), c.get('kind') or self._cmd_kind(c.get('line', ''))
        if not line or line.startswith('MLW') or kind == 'NET':
            return                                       # a model's steps: the model is sent again as a whole;
                                                         # a network switch has its own wait (_follow_step)
        q = self.sat_q.setdefault(mac, deque())
        if c.get('tries', 1) < SAT_CMD_TRIES and not any(e['kind'] == kind for e in q):
            q.appendleft(dict(line=line, kind=kind, why=c.get('why', ''), tries=c.get('tries', 1)))
        elif kind in BOARD_CFG_KINDS:
            self.sat_applied.setdefault(mac, {})[kind] = 'failed'

    def _board_want(self, mac):
        """What this board should be set to: the recommended settings, and yours over them."""
        want = dict(RECOMMENDED, **self.cfg['board_cfg'].get(mac, {}))
        if 'sat:' + mac in self.cfg.get('muted', []):  # muted by the Pi (quiet hours / mute): off, at its own volume
            want['SOUND'] = self._muted_line(mac)
        return want

    def _quiet_why(self, key, now=None):
        """Why this board's own beeps are off now ('every buzzer is quiet until 7:00 AM...'), or None."""
        now = now or time.time()
        if key not in sounds.muted_boards(self.cfg, [key], now):
            return None
        mu, q = self.cfg.get('mute_until') or 0, self.cfg.get('quiet') or {}
        h12 = lambda t: time.strftime('%I:%M %p', t).lstrip('0')
        if mu > now:
            return f"every buzzer is muted until {h12(time.localtime(mu))}. Tap 'Buzzers back on' to hear it now"
        return f"quiet hours are on until {h12(time.strptime(q['end'], '%H:%M'))}. Change them in Buzzer settings to hear it now"

    def _muted_line(self, mac):
        """SOUND,off with the board's volume and pitch as it shows them (so its report matches)."""
        have = ((self.sat_cfg.get(mac) or {}).get('lines') or {}).get('SOUND') or \
            self.cfg['board_cfg'].get(mac, {}).get('SOUND') or ''
        p = have.split(',')
        vol, hz = (p[2], p[3]) if len(p) >= 4 and p[2].isdigit() and p[3].isdigit() else ('1', '2700')
        return f'SOUND,off,{vol},{hz}'

    # ---------- the smarter buzzer (sounds.py) ----------
    def _board_keys(self):
        return ['hub'] + ['sat:' + m for m in sorted(self.sats)]

    def sound_play(self, sound, keys, vol=0, why='sound'):
        """Play a preset once on these boards ('hub' / 'sat:<mac>'). Returns the names it went to."""
        ln = sounds.line(sound, vol)
        if not ln:
            return []
        out = []
        for k in keys:
            if k == 'hub':
                self.s.outbox.append(ln)
                out.append(self._act_board_name('hub'))
            elif k.startswith('sat:') and k[4:] in self.sats:
                self._sat_send(k[4:], ln, why, front=True)
                out.append(self.board_label(k[4:]))
        if out:
            self._flush()
        return out

    def _mute_step(self, now):
        """Every 5 s: boards whose own motion beeps should be off now (mute, quiet hours) are
        switched off; when that ends, back to your setting (or the firmware's)."""
        if now - self._mute_at < 5:
            return
        self._mute_at = now
        want = sounds.muted_boards(self.cfg, self._board_keys(), now)
        cur = set(self.cfg['muted'])
        fresh, self._mute_fresh = self._mute_fresh, False
        for k in sorted(want - cur) + (sorted(want & cur) if fresh else []):
            if k == 'hub':
                snd = self.s.sound or {}
                self.s.want_sound('off', snd.get('vol', 1), snd.get('hz', 2700))
            else:
                self._sat_send(k[4:], self._muted_line(k[4:]), 'quiet hours / mute')
        for k in sorted(cur - want):
            if k == 'hub':
                if self.cfg.get('sound'):
                    self.s.want_sound(*self.cfg['sound'])
                else:
                    self.s.kept_sound.set(None)
            elif k[4:] in self.sats:
                self._sat_send(k[4:], self.cfg['board_cfg'].get(k[4:], {}).get('SOUND') or 'SOUND,default',
                               'quiet hours / mute over')
        if want != cur:
            on, off = want - cur, cur - want
            self.cfg['muted'] = sorted(want)
            self._save_settings()
            nm = lambda ks: ', '.join(self._act_board_name('hub') if k == 'hub' else self.board_label(k[4:]) for k in sorted(ks))
            if on:
                self._event('automation', f'Buzzer quiet: {nm(on)}', 'sound')
            if off:
                self._event('automation', f'Buzzer back on: {nm(off)}', 'sound')
        if fresh or want != cur:
            self._flush()

    def _walk_watch(self, now):
        """Every 5 s: a named walk with a sound that just ended plays it (once)."""
        if now - self._walk_at < 5:
            return
        self._walk_at = now
        self._route_rec_tick(now)
        routes = [r for r in self.routes_load() if r.get('sound')]
        if not routes:
            return
        rows, _lines, boards, zones, m = self._walk_rows(now - 1200, now + 1)
        routes = self._routes_ready(m, routes)
        by = {r['id']: r for r in routes}
        self._walk_fired = {k: t for k, t in self._walk_fired.items() if now - t < 3600}
        for mo in visits_mod.moments(rows, boards, zones, now - 1200, now, routes):
            r = by.get(mo['route_id'])
            key = round(mo['t0'])
            # arrived long enough ago that it wasn't a stop on the way, and recent: played once
            if not r or key in self._walk_fired or not visits_mod.DRIFT_S <= now - mo['t1'] <= 180:
                continue
            self._walk_fired[key] = now
            self._event('automation', f"Named walk: {r['name']} ({mo['start']} → {mo['end']})", 'walk', important=True)
            if not sounds.alerts_silenced(self.cfg, now):
                self.sound_play(r['sound'], r.get('sound_on') or ['hub'], r.get('sound_vol', 0), f"walk '{r['name']}'")

    def _sat_recommend(self, mac, have):
        """The recommended settings this board doesn't show yet, sent once per start (newer
        firmware only: it reports what it has, so an older one is never sent what it can't take)."""
        if mac in self._rec_sent:
            return
        self._rec_sent.add(mac)
        mine = self.cfg['board_cfg'].get(mac, {})
        for kind, line in sorted(RECOMMENDED.items()):
            if kind in mine or have.get(kind) == line:
                continue
            self.sat_applied.setdefault(mac, {})[kind] = 'pending'
            self._sat_send(mac, line, 'recommended setting')

    def _sat_reapply(self, mac, why):
        """Every setting you gave this board, sent again (it restarted, or came back):
        the board saves each one itself, so this only repairs one it never got. The
        recommended ones follow once it reports what it has (_sat_recommend)."""
        self._rec_sent.discard(mac)
        if why == 'restarted':
            self.heard_dev.pop(mac, None)                # it forgot them too, and refuses one it hasn't heard
        for kind, line in sorted(self.cfg['board_cfg'].get(mac, {}).items()):
            line = self._board_want(mac)[kind]           # (its buzzer: off while muted)
            if self.sat_applied.get(mac, {}).get(kind) not in ('done', 'verified') or why == 'restarted':
                self.sat_applied.setdefault(mac, {})[kind] = 'pending'
                self._sat_send(mac, line, f'setting again ({why})')

    def _sat_cfg_line(self, line):
        """SATC: a board's own word on its settings and poke slots (newer firmware). A setting
        it shows is 'verified'; one it was sent and confirmed but doesn't show (lost, reset with
        the BOOT button...) goes again."""
        ev = parse_line(line)
        if not ev or ev[1]['mac'] not in self.sats:
            return
        d, now = ev[1], time.time()
        mac = d['mac']
        self.sat_cfg[mac] = dict(d, at=now)
        mine = self.cfg['board_cfg'].get(mac, {})
        for kind, want in self._board_want(mac).items():
            have = d['lines'].get(kind)
            if have is None or want.endswith(',default'):
                continue                                 # 'back to the firmware's': nothing to compare with
            if kind not in mine:                         # recommended: sent once per start (_sat_recommend), here only checked
                if have == want:
                    self.sat_applied.setdefault(mac, {})[kind] = 'verified'
                continue
            if kind == 'OUT':                            # the report holds up to 65535 s (18 h)
                m, _, secs = want.partition(',')[2].partition(',')
                want = f'OUT,{m},{min(int(secs or 0), 65535)}'
            st = self.sat_applied.setdefault(mac, {})
            if have == want:
                st[kind] = 'verified'
                self._cfg_fix_at.pop((mac, kind), None)
            elif st.get(kind) not in ('pending', 'failed') and now - self._cfg_fix_at.get((mac, kind), (0.0, 0))[0] >= 120:
                n = self._cfg_fix_at.get((mac, kind), (0.0, 0))[1] + 1
                self._cfg_fix_at[(mac, kind)] = (now, n)
                if n > 3:                                # it takes it but never shows it: said, not sent for ever
                    st[kind] = 'failed'
                    self._event('health', f"{self.board_label(mac)}: {kind} doesn't stay as set (shows {have})", 'sat:' + mac, important=True)
                    continue
                st[kind] = 'pending'
                self._sat_send(mac, want, f'setting again (the board shows {have})')

    def _policy_step(self, pol, live, now):
        """The poke policy kept ON each board too (newer firmware: POLICY, saved there), so a
        restart or a Pi that is away never brings back pokes the settings don't allow."""
        want = self._fw_policy(pol)
        hz = self.cfg.get('peer_hz', PEER_HZ)
        line = f'POLICY,{int(want[0])},{int(want[1])}'
        hp = self.hub_pol
        if hp and hp.get('peer_hz') is not None:       # newer firmware: the board-link rate goes with it
            hline = f'{line},{hz}'
            off = (hp['devices'], hp['boards'], hp['peer_hz']) != want + (hz,)
        else:
            hline, off = line, bool(hp) and (hp['devices'], hp['boards']) != want
        if hp and now - hp['at'] < 30 and off \
                and now - self._sat_policy_at.get(('hub', hline), 0.0) >= 30:
            self._sat_policy_at[('hub', hline)] = now
            self.s.outbox.append(hline)
            self.policy_log.append((now, 'hub', hline, 'poke policy on the board'))
        for sat in live:
            c = self.sat_cfg.get(sat)
            st = self.sat_stats.get(sat)
            has_hz = bool(st and now - st['at'] < 60)  # it reports its rate: newer firmware, takes the 4-number form
            sline = f'{line},{hz}' if has_hz else line
            off = c and ((c['devices'], c['boards']) != want or (has_hz and st['peer_hz'] != hz))
            if c and now - c['at'] < 60 and off \
                    and now - self._sat_policy_at.get((sat, sline), 0.0) >= 30:
                self._sat_policy_at[(sat, sline)] = now
                self._sat_order(sat, sline, 'poke policy on the board', now)

    @staticmethod
    def _fw_policy(pol):
        """The policy as the firmware keeps it. Its devices bit is a master switch
        (off refuses and drops board links too), so with board links on it stays
        on: the dashboard keeps devices off itself (_sat_unwanted drops any device
        link a board reports, and none is ever asked for)."""
        return (pol['devices'] or pol['boards'], pol['boards'])

    def _peer_may(self, sat, other, now):
        """A link not asked for too often: PEER_TRIES times, PEER_RETRY_S apart."""
        n, at = self.peer_tries.get((sat, other), (0, 0.0))
        if n >= PEER_TRIES and now - at >= PEER_RESET_S and other not in self.picker_off.get(sat, {}):
            self.peer_tries.pop((sat, other), None)          # a fresh try (not a slot freed on purpose)
            n = 0
        return n < PEER_TRIES and now - at >= PEER_RETRY_S

    def _switch_network(self, line, what):
        """A new network for the hub: the other boards are told first (through
        the hub, from the air) and the hub switches once they confirmed, or
        after FOLLOW_WAIT_S (a board with older firmware never confirms)."""
        now = time.time()
        boards = [m for m, d in self.sats.items() if now - d['at'] <= SAT_GONE_S and d.get('via') != 'usb']
        if not boards:
            self.s.outbox.append(line)
            return f'{what}: the board restarts (about 15 s)'
        for m in boards:
            self._sat_send(m, line, 'network', front=True)
        self.follow = dict(line=line, boards=boards, at=now)
        names = ', '.join(self.board_label(m) for m in boards)
        return f'{what}: telling {names} first, then the hub restarts (up to {FOLLOW_WAIT_S} s)'

    def _follow_step(self):
        f = self.follow
        if not f:
            return
        states = {m: self.sat_cmds.get(m, {}).get('state') for m in f['boards']}
        if all(st in ('done', 'failed', 'error') for st in states.values()) or time.time() - f['at'] > FOLLOW_WAIT_S:
            self.follow = None
            self.s.outbox.append(f['line'])
            ok = [self.board_label(m) for m, st in states.items() if st == 'done']
            bad = [self.board_label(m) for m, st in states.items() if st != 'done']
            self._event('network', ('Boards switched too: ' + ', '.join(ok) if ok else 'No board confirmed') +
                        (f" · not confirmed: {', '.join(bad)} (older firmware? reflash it)" if bad else '') +
                        ' · the hub switches now', 'hub', important=True)

    def _satcmd_line(self, line):
        """SATCMD,<board>,queued|done|failed|error,<n or why> from the hub."""
        p = line.split(',')
        if len(p) >= 3 and p[1] == 'error':          # the hub couldn't read the command at all
            print(f"hub: board command refused ({p[2]})", flush=True)
            for m, c in self.sat_cmds.items():
                if c.get('state') == 'sent':
                    c['state'], c['detail'] = 'error', p[2]
                    self._sat_pump(m, time.time())
            return
        if len(p) < 3 or not MAC_RE.fullmatch(p[1]):
            return
        mac, st = p[1].lower(), p[2]
        if st not in ('queued', 'done', 'failed', 'error'):
            return
        c = self.sat_cmds.setdefault(mac, dict(line='', at=time.time()))
        c['state'], c['detail'] = st, p[3] if len(p) > 3 else ''
        kind = c.get('kind') or self._cmd_kind(c.get('line', ''))
        if kind != 'PRES' or st == 'error':              # presence goes each minute: only a refusal is news
            print(f"{self.board_label(mac)}: command {st} {p[3] if len(p) > 3 else ''}", flush=True)   # the add-on's log
        if kind in ('PRES', 'LEDPRES') and st == 'error':
            self._pres_refused.add(mac)                  # an older hub or board: not sent again until set again
        if kind == 'PRES' and st in ('done', 'queued'):
            if st == 'done':
                self._sat_pump(mac, time.time())
            return
        if kind == 'PRES' and st == 'failed':
            self._pres_sent.pop('sat:' + mac, None)      # it never arrived: send it again at the next step, not in a minute
        if kind in BOARD_CFG_KINDS and st in ('done', 'error'):
            self.sat_applied.setdefault(mac, {})[kind] = 'done' if st == 'done' else 'failed'
        if st == 'failed':
            self._sat_failed(mac, c)
        if st in ('done', 'failed', 'error'):
            if c.get('line', '').startswith('MLW') and (('sat:' + mac) in self.mlw_q
                                                        or (self.model_state.get('sat:' + mac) or {}).get('state') == 'sending'):
                self._mlw_step_sat(mac, st == 'done')
            self._sat_pump(mac, time.time())
            if c.get('line', '').startswith('MLW'):
                return
        if st in ('done', 'failed', 'error') and not self.follow and kind != 'PRES':
            self._event('health', f"{self.board_label(mac)}: " + {
                'done': f"done ({c.get('line', '').split(',')[0].lower() or 'command'})",
                'failed': 'never confirmed the command (older firmware? reflash it)',
                'error': f"command refused by the hub ({c['detail']})"}[st], 'sat:' + mac, important=st != 'done')

    pages = 0                                    # live pages open now (_events)

    def tick(self):
        """Once a second from a timer, so the light still goes off when no data
        comes, and the board keeps hearing that a device link sees motion."""
        with self.lock:
            self._sats_gone()
            self._overload_check()
            self.s.devices.known_boards = set(self.sats) | set(self.cfg['paired'])   # the hub never pokes them as 'devices'
            for m in list(self.sat_q) + list(self.sat_cmds):
                self._sat_pump(m, time.time())
            self._follow_step()
            self._peer_step()
            self._autofit_step()
            try:
                self._zone_follow()
                self._locate_step()
            except Exception as e:               # placement must never stop the dashboard
                print(f"placement: {e}", file=sys.stderr)
            self._picker_step()
            try:
                self._track_step()
            except Exception as e:           # tracking must never stop the dashboard
                print(f"tracking: {e}", file=sys.stderr)
            try:
                self._judge_step()
            except Exception as e:           # the wires and rules must never stop the dashboard
                print(f"wires/rules: {e}", file=sys.stderr)
            self._prior_poll()
            self._light_rule()
            self._flush()

    def _judge_clock(self):
        """The clock the wires and rules hold and wait by: the data's own time while
        the hub's data flows (a replay runs at its own pace), real time when it
        stalls (so a rule that is on still ends). Never goes back."""
        w = time.time()
        prev, prev_w = getattr(self, '_tj', None), getattr(self, '_tj_w', w)
        lw = self.s.last_wall if self.s.source_status() is None else None
        if prev is None:
            tj = lw or w
        elif lw is None:
            tj = prev + (w - prev_w)
        else:
            tj = max(prev, lw)
        self._tj, self._tj_w = tj, w
        return tj

    def _judge_step(self):
        """Twice a second: the wires, each board's one state, and the alert rules on them."""
        now = self._judge_clock()
        if self.cfg.get('rules') is None:                # first run: the old settings become a rule
            self.cfg['rules'] = triggers.migrate(self.cfg, self._layout().get('zones', []))
            if self.send:                                # a file or demo input writes no settings
                self._save_settings()
        self.trig.rules = self.cfg['rules']
        if self.send:
            self._mute_step(time.time())
            self._walk_watch(time.time())
            self._checkin_step(time.time())
        self._act_check_step()
        self.wv = self._wires_view(now)
        self.bstates = self._board_states(self.wv, time.time())
        try:
            self._learn_step(time.time())
        except Exception as e:                           # teaching must never stop the alerts
            if getattr(self, '_learn_err', None) != repr(e):
                print(f"teaching: {e!r}", file=sys.stderr)
            self._learn_err = repr(e)
        try:
            self._graphs_step(time.time())
        except Exception as e:                           # the charts' history must never stop the alerts
            if not getattr(self, '_graphs_err', None):
                print(f"graphs: {e}", file=sys.stderr)
            self._graphs_err = repr(e)
        if self.send:
            self._pres_led_step(time.time())
        try:
            self._tof_step(time.time())
        except Exception as e:                           # an experiment must never stop the alerts
            print(f'time of flight: {e!r}', file=sys.stderr)
        self._wires_log(self.wv, time.time())
        for kind, e in self.sensorlog.update(self.bstates, time.time()):
            if kind == 'close' and (e['state'] in ('moving', 'gone') or e['t1'] - e['t0'] >= 60):
                self._event('sensor', sensors.SensorLog.text(e), e['key'],
                            important=e['state'] == 'gone' or (e['state'] == 'moving' and e['grade'] != 'possible'))
                if self.send:
                    print(sensors.SensorLog.text(e), flush=True)     # the add-on's log
            elif kind == 'open' and e['state'] == 'gone':
                self._event('sensor', sensors.SensorLog.text(e), e['key'], important=True)
        conf = {k: (c['peak'] if c['state'] == 'moving' else c['conf']) for k, c in self.sensorlog.cur.items()}
        self.trig_active = self.trig.update({k: dict(moving=b['moving_alert'], near_me=b['near_me'] and b['moving_alert'],
                                                     where=b['where'] if b['moving_alert'] else None, conf=conf.get(k, 0.0))
                                             for k, b in self.bstates.items() if b['state'] not in ('gone', 'calibrating')}, now,
                                            self._wire_states(),
                                            [e for e, x in (self.wv or {}).get('ends', {}).items() if x.get('kind') == 'board' and x.get('hot')])
        if self.trig.changed:
            self.trig.changed = False
            if self.send and self.alerts_path:       # a live board: a file or demo input writes nothing
                try:
                    with open(self.alerts_path + '.tmp', 'w') as f:
                        json.dump(self.trig.history(), f)
                    os.replace(self.alerts_path + '.tmp', self.alerts_path)
                except OSError:
                    pass
        on = {r['id'] for r, _s in self.trig_active}
        for r in self.cfg['rules']:
            if r['id'] not in on and self.trig.state.get(r['id'], {}).get('since') is not None:
                self.rule_off_at.setdefault(r['id'], now)
        for r, started in self.trig_active:
            off_at = self.rule_off_at.pop(r['id'], None) if started else None
            if not started:
                self.rule_off_at.pop(r['id'], None)
                continue
            names = ', '.join(self.bstates[k]['name'] for k in self.trig.state[r['id']]['boards'] if k in self.bstates)
            where = next((w['text'] for w in (self.wv or {}).get('words', [])), '')
            ws = ', '.join(f"{self.bstates[k]['name']} {self.trig.where_seen.get(k) or 'unclear'}"
                           for k in self.trig.state[r['id']]['boards'] if k in self.bstates)
            if r.get('lines'):                           # a line alert: which of its lines, and near what
                lit = [ln for ln in r['lines'] if (self._wire_states().get(triggers.wire_key(*ln)) or {}).get('on')]
                names = ', '.join(self._wire_name(ln) for ln in (lit or r['lines'])[:3])
                where = f"near {self._end_name(r['near'])}" if r.get('near') else ''
                ws = f"lines {names}" + (f" · {where}" if where else '')
            self._event('automation', f"Alert '{r['name']}': {names}" + (f" · {where}" if where else ''), 'rule:' + r['id'],
                        important=True)
            if r.get('sound') and self.send and not sounds.alerts_silenced(self.cfg) and now - self.rule_rang.get(r['id'], -1e9) >= SOUND_REARM_S:
                self.rule_rang[r['id']] = now
                self.sound_play(r['sound'], r.get('sound_on') or ['hub'], r.get('sound_vol', 0), f"alert '{r['name']}'")
            if self.send:                                # the add-on's log: which alerts fired, and why
                print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Alert '{r['name']}' ({r['where']}): {ws}", flush=True)
            quiet = 60 * self.notify.cfg['quiet_min']
            if r['notify'] and self.send and (off_at is None or now - off_at >= quiet):   # quiet_min since it ended
                if self.notify.zone(f"{r['name']}: {names}" + (f" · {where}" if where else '')):
                    self._event('automation', f"Phone notified · {r['name']}", 'notify')
                    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  Phone notified: {r['name']}", flush=True)

    @staticmethod
    def _is_board(e):
        return e == 'hub' or e.startswith('sat:')

    def board_lines_wanted(self):
        """An alert that is on uses a line between two boards."""
        return any(r.get('on') and any(self._is_board(a) and self._is_board(b) for a, b in r.get('lines') or [])
                   for r in self.cfg.get('rules') or [])

    def map_tracks(self):
        """The map places people: two or more boards on it that tracking uses. It needs
        the links between boards (2026-12-08: with them off for 13 h nobody was placed and
        History had no walks)."""
        try:
            m = self._layout()
        except Exception:                                # (before the map's first read)
            return False
        off = set(m.get('track_off') or [])
        n = sum(1 for nd in m.get('nodes') or [] if str(nd.get('key', '')).startswith('sat:') and nd['key'] not in off
                and isinstance(nd.get('x'), (int, float)) and isinstance(nd.get('y'), (int, float)))
        return n + ('hub' not in off) >= 2 and n >= 1

    def _peer_on(self):
        """Links between boards: automatic (on while the map places people, or an alert uses
        a line between two boards; off otherwise: they cost the router links some airtime,
        ~10-20 % measured 12-05), or by hand."""
        if self.cfg.get('peer_auto', True):
            return self.board_lines_wanted() or self.map_tracks()
        return bool(self.cfg.get('peer_links', True))

    def _peer_apply(self):
        """The hub's own board links follow, and the other boards at the next tick."""
        on = self._peer_on()
        if on != self.s.devices.allow_boards:
            self.s.outbox += self.s.devices.set_boards(on)
        self._peer_at = 0.0

    def _wire_states(self):
        """Each line now, for the line alerts: on (True moving, False quiet, None not
        answering) and the end it's near (wires.py: that end's other lines react too,
        the other end's don't; None: between, both, or can't tell)."""
        out = {}
        for w in (self.wv or {}).get('wires', []):
            near = w['a'] if w.get('where') == 'a' else w['b'] if w.get('where') == 'b' else None
            out[triggers.wire_key(w['a'], w['b'])] = dict(on=None if w['state'] == 'off' else w['state'] == 'moving', near=near)
        return out

    def _end_name(self, e):
        ends = (self.wv or {}).get('ends', {})
        return (ends.get(e) or {}).get('name') or ('Hub' if e == 'hub' else self.board_label(e[4:]) if e.startswith('sat:')
                                                   else self._router_label(e[2:]) if e.startswith('r:') else e[-5:])

    def _wire_name(self, wire):
        """'Bedroom back – Stairs': a line's two ends by name."""
        return ' – '.join(self._end_name(e) for e in wire)

    def _board_states(self, wv, now):
        """One state per board, from everything it has: its own verdict, every
        wire it reports, its learned model and its breathing reading. The page
        and the alerts both use this, so a tile never says 'still' while one of
        that board's wires moves."""
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        rows = []
        if hub or self.s.wall_off is not None:
            fresh = self.s.source_status() is None   # data flowing
            slot, acks = self._hub_router()
            g = self.s.devices.gate.get(slot) or {}
            rows.append(('hub', 'Hub', fresh, self.s.det.floor > 0, self._motion_now(),
                         dict(acks=acks, router_rssi=g.get('rssi', 0) or 0,
                              weak=g.get('state') in ('weak', 'silent'), via='usb', level=det_level(self.s.det, self.s.now))))
        for m, d in sorted(self.sats.items()):
            rows.append(('sat:' + m, self.board_label(m), now - d['at'] <= SAT_GONE_S, d['calibrated'], bool(d['motion']),
                         dict(acks=d['acks'], router_rssi=d['router_rssi'], weak=d['weak'], via=d.get('via', 'air'),
                              heard_rssi=d.get('rssi'), slots=d.get('links', 0),
                              level=round(max(d['k_short'], d['k_long']), 2), up_s=d.get('up_s'),
                              k_short=d['k_short'])))
        out = {}
        names = {e: (wv['ends'].get(e) or {}).get('name', e) for e in wv['ends']}
        in_use = self._devices_in_use(wv, {k: own and online for k, _n, online, _c, own, _x in rows}, now)
        for k, name, online, cal, own, extra in rows:
            mine = [w for w in wv['wires'] if k in (w['a'], w['b'])]
            moving_w = [w for w in mine if w['state'] == 'moving']
            far = lambda w: w['b'] if w['a'] == k else w['a']
            end = wv['ends'].get(k, {})
            ml = self.mlb.get(k)
            model = bool(ml and now - ml['at'] <= 10)
            br = self.breath.get(k)
            breathing = br['level'] if br and now - br['at'] <= 10 else None
            br_rate = br['rate'] if breathing in ('possible', 'clear') and br.get('rate') else None
            # moving: what the buzzer follows (its own verdict) or its lines to routers and devices
            # (the board alerts' rule). A line between two boards alone doesn't: it stays over its
            # threshold while someone sits still between them (2026-12-08 test) and it is the line
            # alerts' to report. Someone still: presence.py (it moved here, quiet since; small movements
            # and breathing keep it, never start it); the learned model and breathing alone don't say still
            # or empty: in that test a person at the desk read 75-90 % empty and an empty room read breathing.
            moving = online and cal and (own or any((wv['ends'].get(far(w)) or {}).get('kind') != 'board' for w in moving_w))
            if k.startswith('sat:'):
                moving = self._fast_end(k, moving, extra.get('k_short'), now)
            if moving:
                self.last_moving[k] = now
            ago = now - self.last_moving[k] if k in self.last_moving else None
            # someone here: movement starts it, small movements and breathing keep it (presence.py)
            dev_used = any(far(w) in in_use for w in mine)
            pres = self.presence.setdefault(k, Presence()).step(
                now, moving, extra.get('level') if online and cal else None, breathing if online and cal else None,
                device=dev_used and online and cal)
            state = ('gone' if not online else 'calibrating' if not cal else 'moving' if moving else
                     'still' if pres['here'] else 'quiet')
            was = self.board_since.get(k)
            if not was or was[0] != state:
                self.board_since[k] = (state, now)
            agree = sorted({names.get(far(w), far(w)) for w in moving_w if (wv['ends'].get(far(w)) or {}).get('hot')})
            # away: a router or device it reaches is hot (most wires to it react); a hot board end is your side
            away = any((wv['ends'].get(far(w)) or {}).get('hot') and (wv['ends'].get(far(w)) or {}).get('kind') != 'board'
                       for w in moving_w)
            near = bool(end.get('hot')) and moving
            # for a board's alerts: its own verdict and its lines to routers and devices, never its lines
            # to the other boards (those belong to the line alerts that pick them: one walk, one message)
            moving_alert = moving
            out[k] = dict(key=k, name=name, state=state, since=r2(self.board_since[k][1]), moving=moving, agree=agree,
                          moving_alert=bool(moving_alert),
                          own=bool(own) and online, near_me=near, moved_ago=r2(ago) if ago is not None else None,
                          where='yours' if near else 'over' if moving and away else None,
                          by=[names.get(far(w), far(w)) for w in moving_w],
                          wires=[dict(to=names.get(far(w), far(w)), state=w['state'], level=w['level']) for w in mine],
                          model=model, learned=(('empty', 'still', 'moving')[max(range(3), key=lambda i: ml['p'][i])]
                                                if model else None), p=ml['p'] if model else None,
                          breathing=breathing, breathing_rate=br_rate,
                          presence=dict(here=pres['here'] and online, why=pres['why'], since=r2(pres['since']) if pres['since'] else None,
                                        until=r2(pres['until']) if pres['until'] else None,
                                        text=presence_text(pres, fmt_age) if online else 'not heard'),
                          **extra)
        return out

    GRAPH_STALE_S = 3.0                          # a report older than this draws a gap, not a flat line

    def _graphs_step(self, now):
        """One row per board for the Live charts (graphs.py): the same numbers for the
        hub, a board on USB and a board heard over the air."""
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        ends, rows = self.wv['ends'], {}
        for k, b in self.bstates.items():
            on, cal = b['state'] != 'gone', b['state'] == 'calibrating'
            two = None
            if on and k == 'hub':
                two = det_levels(self.s.det, self.s.now)
            elif on and not cal and k[4:] in self.others:         # on USB here: from its own signal, like the hub
                ob = self.others[k[4:]]
                two = det_levels(ob.s.det, ob.s.now) if now - (ob.last or 0) <= self.GRAPH_STALE_S else None
            elif on and not cal:
                d = self.sats.get(k[4:])
                if d and now - d['at'] <= self.GRAPH_STALE_S:
                    two = d['k_short'], d['k_long']
            br, ml = self.breath.get(k), self.mlb.get(k)
            br = br if on and br and now - br['at'] <= 10 else None
            p = ml['p'] if on and ml and now - ml['at'] <= 10 else (None,) * 3
            links = []
            for w in self.wv['wires']:
                if k not in (w['a'], w['b']):
                    continue
                far = w['b'] if w['a'] == k else w['a']
                e = ends.get(far) or {}
                links.append((far, e.get('name', far), e.get('kind', 'device'), w['level'] if on and w['state'] != 'off' else None))
            rows[k] = dict(name=b['name'], via=b.get('via'), state=b['state'],
                           fast=two and two[0], slow=two and two[1], moving=b['moving'], cal=cal, gone=not on,
                           acks=b['acks'] if on else None, dbm=(b['router_rssi'] or None) if on else None,
                           empty=p[0], still=p[1], move=p[2],
                           breath=graphs.BREATH.index(br['level']) if br else None,
                           rate=br['rate'] if br and br['level'] != 'none' else None, links=links)
        self.graphs.step(rows, self._graph_clock())

    def _graph_clock(self):
        """The time the rows are filed at: the data's own (as the hub's stream charts), so a hub whose
        lines arrive late still lines up with them; the PC's when the two are far apart."""
        w = time.time()
        tj = getattr(self, '_tj', None)
        if tj is None:
            return w
        tj += min(max(w - self._tj_w, 0.0), 1.0)
        return tj if abs(w - tj) < 60 else w

    def _graph_key(self, key):
        """A board from the page ('hub', its own address, another board's) as its history's key; None: none such."""
        if key in (None, '', 'hub') or key in (self.primary, self.s.me):
            return 'hub'
        return 'sat:' + key.lower() if MAC_RE.fullmatch(key) else None

    def graphs_view(self, key, win, points=None):
        """For /api/graphs: one board's history (or every board's motion score, 'all') over the
        last win seconds; a board on USB here also gives its own Doppler. None: no such board."""
        dop = None
        with self.lock:                                  # only copied here; shaped outside the lock
            now = self._graph_clock()
            k = 'all' if key == 'all' else self._graph_key(key)
            got = self.graphs.copy(k, win, now) if k else None
            if got is None:
                return None
            ob = self.others.get(k[4:]) if k.startswith('sat:') else None
            if ob and ob.s.wall_off is not None and win <= graphs.FULL_S:
                dop = self._doppler(ob.s.now - win, ob.s.now, ob.s.dop, ob.s)
        out = self.graphs.view(got, win, now, small=key == 'all', points=points)
        if key != 'all':
            out['boards'][0].update(usb=k == 'hub' or ob is not None, doppler=dop)
        return out

    DEV_USE_HOLD_S = 20                          # a device stays 'in use' this long after its links last reacted

    def _devices_in_use(self, wv, own, now):
        """Devices someone is holding or typing on (Polite WiFi, Waterloo: a handled device's
        ACKs swing): its links react (most of them, at least one) while no board that links
        to it sees movement itself (that would be someone moving by the board, not the device).
        {device key: dict(name, since, last)}, kept DEV_USE_HOLD_S after the last reaction."""
        by_dev = {}
        for w in wv.get('wires', []):
            for d_end, b_end in ((w['b'], w['a']), (w['a'], w['b'])):
                if (wv['ends'].get(d_end) or {}).get('kind') == 'device':
                    by_dev.setdefault(d_end, []).append((w, b_end))
        for d, ws in by_dev.items():
            live = [(w, b) for w, b in ws if w['state'] != 'off']
            react = [(w, b) for w, b in live if w['state'] == 'moving']
            if live and react and len(react) >= 0.6 * len(live) and not any(own.get(b) for _w, b in live):
                e = self.dev_use.get(d)
                self.dev_use[d] = dict(name=(wv['ends'].get(d) or {}).get('name', d[-5:]),
                                       since=e['since'] if e and now - e['last'] <= self.DEV_USE_HOLD_S else now, last=now)
        for d in [d for d, e in self.dev_use.items() if now - e['last'] > self.DEV_USE_HOLD_S]:
            del self.dev_use[d]
        return self.dev_use

    TOF_EVERY_S = 60.0                           # its answer is worked out this often while it runs
    TOF_FIRST_S = 150.0                          # nothing timed by then: something is wrong

    def tof_start(self, minutes):
        """Every board times the others' pokes for this many minutes (TOF,<min>; 0 = stop). (lock held)"""
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 0 <= minutes <= 720:
            return False, 'bad length'
        if not self.send:
            return False, 'measuring distances needs the boards'
        now = time.time()
        if minutes and not (self.tof and now < self.tof['until']):
            self.tof = dict(tot=tof.Totals(), raw=deque(maxlen=300), since=now, until=now, at=0.0, lines=[], found={})
        if self.tof:
            self.tof['until'] = now + 60 * minutes
        self.s.outbox.append(f'TOF,{minutes}')
        for mac in self.sats:
            self._sat_send(mac, f'TOF,{minutes}', 'measuring distances')
        return True, f'Measuring distances for {minutes} minutes' if minutes else 'Measuring distances: stopped'

    def _tof_step(self, now):
        """The answer so far, once a minute until 3 minutes after the end (the last totals come in
        then). (lock held)"""
        t = self.tof
        if not t or now - t['at'] < self.TOF_EVERY_S or t['at'] > t['until'] + 180:
            return
        t['at'] = now
        got, raw = tof.sharpen(t['tot'].got(), t['tot'].spread()), tof.parse(t['raw'])[1]
        me = (self.s.me or '').lower()
        if got:
            lines, t['found'] = tof.report(got, raw, self._layout(), hub=me)
            if t['found']:                       # its check held: these place what you haven't placed
                self.tof_spots = dict(boards=self._tof_boards(self._layout()), spots={m: dict(g, at=round(now)) for m, g in t['found'].items()})
                self._tof_save()
        elif now - t['since'] < self.TOF_FIRST_S:    # the boards have only just been asked
            lines = ['started: the first answers show in a minute or two' if now < t['until'] else 'stopped before anything was timed']
        else:
            lines = ['nothing timed: do the boards poke each other, and have the firmware from 2026-12-27 or later?']
        for m in {m for k in got for m in k}:
            nm = 'Hub' if m == me else self.board_label(m) if m in self.sats else self.cfg['router_names'].get(m)
            if nm:
                lines = [ln.replace(m, nm) for ln in lines]
        t['lines'] = lines
        if self.settings_path:                   # kept for a closer look (tof.py reads the same lines)
            p = os.path.join(os.path.dirname(self.settings_path), 'tof.log')
            with open(p + '.part', 'w') as f:
                f.writelines(ln + '\n' for ln in t['tot'].lines())
                f.writelines(r + '\n' for r in t['raw'])
            os.replace(p + '.part', p)
            self._tof_keep(t, now, me)

    def _tof_keep(self, t, now, me):
        """Each run in its own file, tof-runs/<when it started>.log, never written over by the next: the same
        lines under one of what they need to be read later (tof.read_run): when, the channels, and where
        everything you placed stood at the start and now. (lock held)"""
        lay, ch = self._layout() or {}, self.s.channel[0] if self.s.channel else None
        spots = {m: [round(v, 2) for v in p] for m, p in tof.spots(lay, me).items()}
        t.setdefault('spots', spots)
        chans = t.setdefault('channels', [])
        if ch and (not chans or chans[-1][1] != ch):
            chans.append([round(now), ch])
        head = dict(since=round(t['since']), last=round(min(now, t['until'])), channels=chans, hub=me, spots=t['spots'],
                    moved=spots != t['spots'], floor_h=lay.get('floor_h') or 3.0, hub_floor=lay.get('hub_floor') or 1)
        where = os.path.join(os.path.dirname(self.settings_path), 'tof-runs')
        try:
            os.makedirs(where, exist_ok=True)
            p = os.path.join(where, t.setdefault('file', time.strftime('%Y-%m-%d_%H%M%S', time.localtime(t['since'])) + '.log'))
            with open(p + '.part', 'w') as f:
                f.write('# ' + json.dumps(head) + '\n')
                f.writelines(ln + '\n' for ln in t['tot'].lines())
                f.writelines(r + '\n' for r in t['raw'])
            os.replace(p + '.part', p)
        except OSError as e:                     # a full card must not stop the measuring
            print(f'this timing run could not be kept: {e}')

    def _tof_path(self):
        return os.path.join(os.path.dirname(self.settings_path), 'tof.json') if self.settings_path else None

    def _tof_load(self):
        try:
            with open(self._tof_path()) as f:
                got = json.load(f)
            spots = {k: v for k, v in got['spots'].items() if MAC_RE.fullmatch(k) and all(isinstance(v[q], (int, float)) for q in ('x', 'y', 'err_m', 'floor'))}
            return dict(boards=got['boards'], spots=spots)
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            return {}

    def _tof_save(self):
        p = self._tof_path()
        if p:
            with open(p + '.part', 'w') as f:
                json.dump(self.tof_spots, f)
            os.replace(p + '.part', p)

    @staticmethod
    def _tof_boards(layout):
        return {n['key']: [round(float(n['x']), 1), round(float(n['y']), 1), n.get('floor') or 0]
                for n in layout.get('nodes', []) if n.get('placed') and str(n.get('key', '')).startswith('sat:')}

    def _tof_place(self, out, layout, now, widen=1.0):
        """Time of flight's spots into the automatic placement: only for what you haven't placed,
        inside your rough circle if you drew one, and only where it is surer than what is there.
        A board moved since it was measured: none of it holds."""
        spots = self.tof_spots.get('spots') or {}
        if not spots or self.tof_spots.get('boards') != self._tof_boards(layout):
            return
        for n in layout.get('nodes', []):
            k = n.get('key', '')
            g = spots.get(k[2:] if k.startswith('r:') else k)
            if not g or n.get('placed') or (n.get('floor') and n['floor'] != g['floor']):
                continue
            h, old = n.get('hint'), out.get(k)
            if h and math.dist((g['x'], g['y']), h[:2]) > h[2]:
                continue
            if old and old['err_m'] * (1 if old.get('vague') else widen) <= g['err_m']:
                continue
            out[k] = dict(x=g['x'], y=g['y'], err_m=g['err_m'], floor=g['floor'], resid={}, P=None, alt=None, warn=[],
                          heard_by=max(3, (old or {}).get('heard_by') or 0), tof=True, at=g['at'], in_area=True, outside=False)

    def _tof_view(self):
        t = self.tof
        return t and dict(since=r2(t['since']), until=r2(t['until']), lines=t['lines'])

    def _pres_leds(self):
        """The boards whose LED shows presence: {key: True}. The hub from what it reports
        (LEDPRES), the others from the setting you gave them here."""
        out = {}
        lp = getattr(self.s, 'ledpres', None)
        if lp and lp.get('on') and 'hub' not in self._pres_refused:
            out['hub'] = True
        for mac, d in self.cfg['board_cfg'].items():
            if d.get('LEDPRES', 'LEDPRES,off') != 'LEDPRES,off' and mac not in self._pres_refused and mac in self.sats:
                out['sat:' + mac] = True
        return out

    def _pres_led_step(self, now):
        """Tell each board that shows presence whether someone is here: PRES,<secs> when it
        starts and each minute while it lasts (the board holds it PRES_HOLD_S, so a stopped
        Pi never leaves it lit), PRES,0 when it ends."""
        for k in self._pres_leds():
            b = self.bstates.get(k) or {}
            here = bool((b.get('presence') or {}).get('here'))
            was = self._pres_sent.get(k)
            if here and (not was or not was[0] or now - was[1] >= PRES_EVERY_S):
                line = f'PRES,{PRES_HOLD_S}'
            elif not here and was and was[0]:
                line = 'PRES,0'
            else:
                continue
            self._pres_sent[k] = (here, now)
            if k == 'hub':
                self.s.outbox.append(line)
            else:
                self._sat_send(k[4:], line, 'presence on its LED')

    def _fast_end(self, k, moving, k_short, now):
        """A satellite: end a movement that the fast window started FAST_END_TAIL_S after
        that window drops, even while the slow window still holds it; it comes back as soon
        as the fast window rises again."""
        st = self.fast_end.setdefault(k, dict(seen=False, off_at=None, cut=False))
        if not moving or k_short is None:
            st.update(seen=False, off_at=None, cut=False)
            return moving
        if k_short >= FAST_END_OFF:
            st.update(seen=True, off_at=None, cut=False)
            return True
        if not st['seen']:
            return True                          # slow-window-only movement: as before
        if st['off_at'] is None:
            st['off_at'] = now
        if now - st['off_at'] >= FAST_END_TAIL_S:
            st['cut'] = True
        return not st['cut']

    def _src_key(self, src):
        """A link's key as the Map page and the alerts list name it."""
        if src < MAX_APS:
            return f'ap:{src}'
        for mac, i in self.s.devices.poking.items():
            if i == src:
                return mac
        return None

    def _alerting(self):
        """Device links you ticked that see motion now. One counts once its slow
        (4 s) window has confirmed the motion, and until that motion ends, so a
        lone spike on a noisy link never sets off the light or the buzzer."""
        out = []
        if not self.cfg['per_link'] or not self.cfg['alerts']:
            self.confirmed.clear()
            return out
        for src, ln in self.links.items():
            if src < MAX_APS or self._src_key(src) not in self.cfg['alerts']:
                self.confirmed.pop(src, None)
                continue
            md = ln['md']
            if not md.motion:
                self.confirmed[src] = False
            elif md.det.m_long:
                self.confirmed[src] = True
            if md.motion and self.confirmed.get(src):
                out.append(src)
        return out

    def _light_rule(self):
        """The alerts, all from the rules (Home: Alerts): the light, and the hub's
        LED and buzzer (EXT). The phone is told in _judge_step when a rule starts.
        Only a live board drives them: demo or file input (no board to send to)
        never does, or a demo's fake motion would switch a real plug."""
        self._house()                                # the House lane on the timeline
        if not self.send and not self.demo:
            return
        active = self.trig_active
        light_rules = [r for r, _s in active if r['light']]
        ext = any(r['buzz'] for r, _s in active)
        was = self.light.on
        self.light.update(bool(light_rules))
        if self.light.on != was and self.light.on is not None and self.light.cfg.get('enabled'):
            nm = self.light.cfg['name']
            self._event('automation', f"{nm} on · {', '.join(r['name'] for r in light_rules)}" if self.light.on
                        else f'{nm} off · its alerts are quiet', 'light', important=True)
        now = time.monotonic()
        if ext and (not self.ext_sent or now - self.ext_at >= EXT_EVERY_S):
            self.s.outbox.append('EXT,1')
            self.ext_sent, self.ext_at = True, now
        elif not ext and self.ext_sent:
            self.s.outbox.append('EXT,0')
            self.ext_sent = False

    def _house(self):
        """Every board's own verdict combined by the rule you chose (boards.House).
        One board alone: its verdict, exactly as before."""
        now = time.time()
        off = set(self.cfg['house_off']) if self.sats else set()   # alone, the hub always counts
        states = {} if 'board' in off else {'board': self._motion_now()}
        for mac, d in self.sats.items():
            if now - d['at'] <= SAT_GONE_S and d['calibrated'] and mac not in off:
                states[mac] = bool(d['motion'])
        self.house.update(states, now)
        motion, by = self.house.verdict(self.cfg['house_rule'], now, len(states))
        if len(states) > 1 or len(self.sats):
            self._period('house', motion, now, 'House')
        self.house_now = (motion, by)
        return motion, by

    def _map_boards(self):
        """For the Map: every other board as a point, with its link to its own
        router. A router the hub also watches shares the hub's dot (r:<bssid>)."""
        now = time.time()
        out = []
        for mac, d in sorted(self.sats.items()):
            gone = now - d['at'] > SAT_GONE_S
            b = d.get('bssid')
            if b:
                rkey, rname = f'r:{b}', self._router_label(b)
            else:
                rkey = rname = None
            now_l = []
            for tmac, ln in sorted(self.sat_links.get(mac, {}).items()):
                if ln.at is None or now - ln.at > SAT_GONE_S:
                    continue
                tkey, tname = self._target_key(tmac, ln.flags)
                now_l.append(dict(key=tkey, name=tname, moving=ln.moving and not gone,
                                  level=round(ln.level(), 2), router=bool(ln.flags & 2)))
            out.append(dict(key='sat:' + mac, label=self.board_label(mac), links=now_l,
                            state='gone' if gone else 'calibrating' if not d['calibrated'] else
                            'motion' if d['motion'] else 'still',
                            rssi=d.get('rssi') or None, router=rkey, router_name=rname,
                            router_rssi=d.get('router_rssi') or None, level=round(max(d['k_short'], d['k_long']), 2),
                            via=d.get('via', 'air')))
        return out

    def _hearings(self):
        """Who hears whom, how strongly: {target key: [[observer key, dBm], ...]}.
        The Map places what you haven't (routers, devices, unplaced boards)
        from these and the boards you placed. Observers: 'hub' (its own links
        and the boards' hellos) and 'sat:<mac>' (their surveys, every 10 s)."""
        now = time.time()
        out = {}
        add = lambda key, by, rssi: rssi and -100 < rssi < 0 and key != by and \
            out.setdefault(key, []).append([by, int(rssi)])
        for r in self._radio():
            key = r.get('node') or r['key']
            if key.startswith('ap:'):            # the router before the hub said its address (just after a
                continue                         # restart): the same router as its r:<mac>, never a second one
            add(key, 'hub', r['rssi'])
        for mac, d in self.sats.items():
            if now - d['at'] > SAT_GONE_S:
                continue
            add('sat:' + mac, 'hub', d.get('rssi'))
            for tmac, e in self.surveys.get(mac, {}).items():
                if now - e['at'] > 120:
                    continue
                key, _nm = self._target_key(tmac, 2 if e['kind'] == 'router' else 0)
                add(key, 'sat:' + mac, e['rssi'])
        return out

    def _sat_cmd_view(self, mac):
        """The last command sent to a board through the hub, for the page."""
        c = self.sat_cmds.get(mac)
        if not c:
            return None
        return dict(what=c.get('line', '').split(',')[0].lower(), state=c.get('state'), age=round(time.time() - c['at']),
                    waiting=len(self.sat_q.get(mac, ())))

    def _sat_settings_view(self, mac):
        """Each setting you gave this board and whether the board confirmed it."""
        c = self.sat_cfg.get(mac)
        fresh = bool(c and time.time() - c['at'] < 60)
        st = lambda k: self.sat_applied.get(mac, {}).get(k, 'unknown')
        mine = self.cfg['board_cfg'].get(mac, {})
        out = {k: dict(line=v, state='done' if st(k) == 'verified' and not fresh else st(k),   # 'verified' only while it reports
                       yours=k in mine, recommended=RECOMMENDED.get(k))
               for k, v in sorted(self._board_want(mac).items())}
        for k in ('SOUND', 'LEDSET'):                    # what the board itself says it uses now
            e = out.setdefault(k, dict(line=None, state='unknown', yours=False, recommended=None))
            e['have'] = c['lines'].get(k) if fresh else None
        if 'sat:' + mac in self.cfg.get('muted', []):    # what you chose, while the Pi keeps it quiet
            out['SOUND']['held'] = mine.get('SOUND') or RECOMMENDED.get('SOUND')
        ob = self.others.get(mac)
        if ob is not None and ob.send:                   # on USB here: its own SOUND / LEDSET lines
            so, le = ob.s.sound, ob.s.led
            if so and not out['SOUND']['have']:
                out['SOUND']['have'] = f"SOUND,{so['mode']},{so['vol']},{so['hz']}"
            if le and not out['LEDSET']['have']:
                out['LEDSET']['have'] = f"LEDSET,{le['mode']},{le['bright']},{le['pattern']},{le['color'].lstrip('#').lower()}"
        if fresh and c.get('buzzer') is not None:
            buzzer = c['buzzer']
        elif ob is not None and ob.send and ob.s.sound:          # on USB here: its SOUND line says
            buzzer = ob.s.sound.get('buzzer', True)
        else:
            buzzer = None                                        # unknown (older firmware)
        out['HW'] = dict(buzzer=buzzer)
        if 'LEDPRES' in out:                             # presence on its LED: refused = older firmware
            out['LEDPRES']['refused'] = mac in self._pres_refused
            lp = ob.s.ledpres if ob is not None and ob.send else None
            if lp:
                out['LEDPRES']['have'] = 'LEDPRES,off' if not lp['on'] else f"LEDPRES,{lp['pattern']},{lp['color'].lstrip('#')}"
        pol = self._sat_policy()
        out['POLICY'] = dict(line=f"devices {'on' if pol['devices'] else 'off'}, board links {'on' if pol['boards'] else 'off'}",
                             state=('verified' if (c['devices'], c['boards']) == self._fw_policy(pol) else 'pending')
                             if fresh else 'unknown')
        return out

    def _house_slow(self):
        motion, by = self.house_now
        off = set(self.cfg['house_off'])
        sources = [dict(key='board', name='Hub', use='board' not in off)] + \
            [dict(key=m, name=self.board_label(m), use=m not in off, cmd=self._sat_cmd_view(m)) for m in sorted(self.sats)]
        return dict(motion=motion, by=['Hub' if b == 'board' else self.board_label(b) for b in by],
                    sources=sources, rule=self.cfg['house_rule'], rules={k: HOUSE_TEXT[k] for k in HOUSE_RULES},
                    boards=1 + sum(1 for d in self.sats.values() if time.time() - d['at'] <= SAT_GONE_S))

    def _debug_line(self, line):
        t = self._now()
        self.tail.append((t, line[:300]))
        if line.startswith('REFUSED'):
            last = self.sent_cmds[-1][1] if self.sent_cmds else ''
            self.refused.append((t, line[:120], last))
        elif line.startswith('CALIB,'):
            c = self.s.board_calib
            if c and line.startswith('CALIB,') and (
                    not self.calibs or (self.calibs[-1]['phase'], self.calibs[-1]['why']) != (c['phase'], c['why'])):
                self.calibs.append(dict(t=r2(t), phase=c['phase'], why=c['why'], floor=c['floor']))
                prev = self.calibs[-2]['phase'] if len(self.calibs) > 1 else None
                if c['phase'] in ('wait', 'collect') and prev not in ('wait', 'collect'):
                    self._event('calib', f"Calibrating ({c['why']})", 'hub')
                elif c['phase'] in ('fast', 'track') and prev in ('wait', 'collect'):
                    self._event('calib', 'Calibrated, watching', 'hub')

    def _flush(self):
        # Taken off the outbox first: a command that fails (serial unplugged, a
        # bad character) is reported and dropped, never retried on every line
        cmds, self.s.outbox[:] = list(self.s.outbox), []
        for cmd in cmds:
            if not self.send:
                continue
            try:
                self.send(cmd)
            except Exception as e:
                print(f"command not sent ({redact(cmd)[:40]!r}): {e}", file=sys.stderr)
                self.refused.append((self._now(), f'not sent: {e}'[:120], redact(cmd)))
                continue
            self.sent_cmds.append((self._now(), redact(cmd)))

    # ---------- commands from the page ----------
    def command(self, c):
        """Run one command dict; returns (ok, message)."""
        what = c.get('cmd')
        if not isinstance(what, str):
            return False, 'unknown command'
        if what == 'recommend':
            return self._recommend_cmd(c.get('board'))
        board = c.get('board')
        if board is not None and board != self.primary and board != self.s.me:
            return self._board_command(board, c)
        with self.lock:
            if what == 'cal':
                if not self.send:
                    return False, 'recalibrate needs a board (this is a demo or a file)'
                self.s.outbox.append('CAL')
                msg = 'Recalibrating: step away, the quiet level is measured again in 5 s'
            elif what == 'restart':                      # the hub: it answers, then starts again (settings kept)
                if not self.send:
                    return False, 'restart needs a board'
                self.s.outbox.append('RESTART')
                msg = 'The hub restarts: back in about 15 s (the other boards wait for it), then it recalibrates'
            elif what == 'scan':
                if not self.send:
                    return False, 'scanning needs a board'
                if self.s.scanning():
                    return True, 'Already scanning'
                self.s.start_scan()
                msg = 'Scanning all channels (about 4 s)'
            elif what == 'use':
                name = c.get('name', '')
                if not isinstance(name, str) or not 1 <= len(name.encode()) <= 32 \
                        or any(ch in name for ch in '\r\n'):
                    return False, 'bad network name'
                if not self.send:
                    return False, 'choosing a network needs a board'
                msg = self._switch_network(f'USE,{name}', f'Switching to "{name}"')
            elif what == 'aps':
                macs = c.get('macs')
                if not isinstance(macs, list) or not 1 <= len(macs) <= MAX_APS:
                    return False, f'pick 1 to {MAX_APS} access points'
                if not all(isinstance(m, str) and MAC_RE.fullmatch(m) for m in macs):
                    return False, 'bad access point address'
                macs = [m.lower() for m in macs]
                if len(set(macs)) != len(macs) or any(int(m[:2], 16) & 1 for m in macs):
                    return False, 'bad access point list'
                if not self.send:
                    return False, 'choosing access points needs a board'
                msg = self._switch_network('APS,' + ','.join(macs),
                                    f"Watching {len(macs)} chosen access point{'s' if len(macs) > 1 else ''}")
            elif what == 'aps_clear':
                if not self.send:
                    return False, 'choosing access points needs a board'
                msg = self._switch_network('APS,clear', 'Back to every access point of the network')
            elif what == 'use_default':
                if not self.send:
                    return False, 'choosing a network needs a board'
                msg = self._switch_network('USE_DEFAULT', 'Back to the default network')
            elif what == 'net_sync':                     # the other boards onto the hub's network, the hub stays
                st = self.s
                if st.ap_list:
                    line = 'APS,' + ','.join(st.ap_list)
                elif st.network and st.network[0] in ('default', 'chosen') and st.network[1]:
                    line = f'USE,{st.network[1]}'
                else:
                    return False, "the hub hasn't said its network yet"
                now = time.time()
                boards = [m for m, dd in self.sats.items() if now - dd['at'] <= SAT_GONE_S and dd.get('via') != 'usb']
                if not boards or not self.send:
                    return False, 'no other board heard right now'
                for m in boards:
                    self._sat_send(m, line, 'network', front=True)
                msg = (f"Sending the hub's network to {', '.join(self.board_label(m) for m in boards)}: each restarts on it "
                       '(about 15 s); the hub stays as it is')
            elif what == 'house_use':                    # a board counts for the house, or not
                key, use = c.get('key'), c.get('use')
                if not isinstance(key, str) or not (key == 'board' or MAC_RE.fullmatch(key)) \
                        or not isinstance(use, bool):
                    return False, 'bad board'
                key = key.lower()
                off = set(self.cfg['house_off'])
                (off.discard if use else off.add)(key)
                if len(off) > SAT_MAX + 1:
                    return False, 'too many boards'
                self.cfg['house_off'] = sorted(off)
                self._save_settings()
                name = 'The hub' if key == 'board' else self.board_label(key)
                msg = f"{name} {'counts' if use else 'no longer counts'} for the light and alerts"
            elif what == 'rules':                    # the alert rules, the whole list from the page
                rl = c.get('rules')
                if not isinstance(rl, list) or len(rl) > triggers.MAX_RULES:
                    return False, 'bad rules'
                try:
                    rules = [triggers.clean_rule(r, i) for i, r in enumerate(rl)]
                except ValueError as e:
                    return False, f'bad rule: {e}'
                if len({r['id'] for r in rules}) != len(rules):
                    return False, 'two rules with one id'
                self.cfg['rules'] = rules
                self.trig.rules = rules
                self._save_settings()
                self._peer_apply()                       # a line between two boards picked: the boards link up
                msg = f"Alerts saved ({len(rules)} rule{'s' if len(rules) != 1 else ''})"
            elif what == 'house_rule':
                if c.get('rule') not in HOUSE_RULES:
                    return False, 'bad rule'
                self.cfg['house_rule'] = c['rule']
                self._save_settings()
                msg = f"Motion when {HOUSE_TEXT[c['rule']]}"
            elif what == 'clock':                        # 12-hour or 24-hour times ('auto': 12 in the Americas)
                if c.get('mode') not in CLOCKS:
                    return False, 'auto, 12 or 24'
                self.cfg['clock'] = c['mode']
                self._clock_apply()
                self._save_settings()
                msg = f"Clock: {'12-hour' if sensors.CLOCK12 else '24-hour'}{' (automatic)' if c['mode'] == 'auto' else ''}"
            elif what == 'timezone':                     # the house's time zone, every page and message ('' = automatic)
                name = c.get('name') or ''
                if name and not tz_ok(name):
                    return False, 'unknown time zone'
                self.cfg['tz'] = name
                set_process_tz(name or None)
                self._clock_apply()                      # automatic follows the zone
                self._save_settings()
                msg = f"Time zone: {name.replace('_', ' ')}" if name else f"Time zone: automatic ({(PC_TZ or 'this system').replace('_', ' ')})"
            elif what == 'peer_hz':                      # pokes/s each board sends each other board
                if c.get('hz') not in PEER_HZ_CHOICES:
                    return False, f"one of {', '.join(map(str, PEER_HZ_CHOICES))}"
                self.cfg['peer_hz'] = c['hz']
                self._save_settings()
                self._peer_at = 0.0                      # sent with the poke policy at the next tick
                msg = f"Links between boards: at most {c['hz']} pokes/s each (sent to every board)"
            elif what == 'settings':
                changed = {k: bool(v) for k, v in c.items() if k in SETTINGS}
                if not changed:
                    return False, 'nothing to change'
                self.cfg.update(changed)
                if 'peer_links' in changed:          # switching it by hand: no longer automatic
                    self.cfg['peer_auto'] = False
                self._peer_apply()                   # the hub's own board links too
                if 'hub_devices' in changed:
                    self.s.outbox += self.s.devices.set_devices(self.cfg['hub_devices'])
                if not self.cfg['per_link']:
                    self._drop_links()               # free the analysers
                self._save_settings()
                self._peer_at = 0.0                  # the boards are brought in line at the next tick
                words = {'per_link': ('Per-link analysis on (experimental)', 'Per-link analysis off'),
                         'peer_links': ('Links between boards on', 'Links between boards off: the boards stop poking each other'),
                         'peer_auto': ('Links between boards: automatic (on while the map places people or an alert uses a line between two boards)',
                                       'Links between boards: set by hand'),
                         'self_learn': ('The house collects examples by itself', 'No examples collected by itself'),
                         'hub_devices': ('The hub pokes devices too', 'The hub pokes only routers and boards (recommended)')}
                msg = ' · '.join(words[k][0 if v else 1] for k, v in changed.items())
            elif what == 'sound':
                if not self.send:
                    return False, 'the buzzer needs a board'
                if c.get('test'):
                    self.s.outbox.append('SOUND,test')
                    msg = 'Playing the motion sound'
                elif c.get('mode') == 'default':
                    self.s.want_sound(None)
                    self.cfg['sound'] = None
                    self._save_settings()
                    msg = "Buzzer back to the firmware's settings"
                else:
                    try:
                        self.s.want_sound(c.get('mode'), int(c.get('vol')), int(c.get('hz')))
                    except (TypeError, ValueError):
                        return False, 'bad buzzer setting'
                    self.cfg['sound'] = list(self.s.sound_want)
                    self._save_settings()
                    msg = 'Buzzer off' if c['mode'] == 'off' else f"Buzzer: {c['mode']}"
                    held = c['mode'] != 'off' and self._quiet_why('hub')
                    if held:                             # muted now: kept, and used when that ends (_mute_step)
                        self.s.want_sound('off', self.cfg['sound'][1], self.cfg['sound'][2])
                        msg += f': saved, but {held}'
            elif what == 'sens':
                if not self.send:
                    return False, 'sensitivity needs a board'
                x = c.get('x100')
                if x == 'default':
                    self.s.want_sens(None)
                    self.cfg['sens'] = None
                    msg = "Sensitivity back to the firmware's"
                else:
                    if x is None:                # only 'default' resets it
                        return False, 'bad sensitivity'
                    try:
                        self.s.want_sens(x)      # a whole number, 110-300
                    except ValueError:
                        return False, 'bad sensitivity'
                    self.cfg['sens'] = self.s.sens_want
                    msg = f'Long-window threshold x{self.s.sens_want / 100:.1f}'
                self._save_settings()
            elif what == 'router_name':
                bssid, name = c.get('bssid'), c.get('name')
                if not isinstance(bssid, str) or not MAC_RE.fullmatch(bssid):
                    return False, 'bad router address'
                if not isinstance(name, str):
                    return False, 'bad name'
                name = ' '.join(name.split())
                names = self.cfg['router_names']
                if not name:
                    names.pop(bssid.lower(), None)
                    msg = 'Name removed'
                elif not _router_nick(name):
                    return False, f'a name is 1-{ROUTER_NAME_MAX} characters'
                elif bssid.lower() not in names and len(names) >= ROUTER_NAMES_MAX:
                    return False, 'too many router names: remove one first'
                else:
                    names[bssid.lower()] = name
                    msg = f'Router named "{name}"'
                self._save_settings()
            elif what == 'board_name':
                mac, name = c.get('mac'), c.get('name')
                if not isinstance(mac, str) or not MAC_RE.fullmatch(mac):
                    return False, 'bad board address'
                if not isinstance(name, str):
                    return False, 'bad name'
                name = ' '.join(name.split())
                names = self.cfg['board_names']
                if not name:
                    names.pop(mac.lower(), None)
                    msg = 'Name removed'
                elif not _router_nick(name):
                    return False, f'a name is 1-{ROUTER_NAME_MAX} characters'
                elif mac.lower() not in names and len(names) >= BOARD_NAMES_MAX:
                    return False, 'too many board names: remove one first'
                else:
                    names[mac.lower()] = name
                    msg = f'Board named "{name}"'
                self._save_settings()
            elif what == 'alerts':
                keys = c.get('keys')
                if not isinstance(keys, list) or len(keys) > ALERT_MAX or not all(
                        isinstance(k, str) and MAC_RE.fullmatch(k) for k in keys):
                    return False, 'bad list of device links'
                self.cfg['alerts'] = sorted({k.lower() for k in keys})
                self._save_settings()
                n = len(self.cfg['alerts'])
                msg = (f"Alerts: the board plus {n} device link{'s' if n != 1 else ''}" if n
                       else 'Alerts: the board only')
                if n and not self.cfg['per_link']:
                    msg += ' (switch on per-link analysis for them to count)'
            elif what == 'light':
                try:
                    self.light.set(**{k: c.get(k) for k in ('enabled', 'on_url', 'off_url', 'off_after', 'name')})
                except (ValueError, TypeError) as e:
                    return False, str(e) if isinstance(e, ValueError) else 'bad light setting'
                self._save_settings()
                cf = self.light.cfg
                msg = (f"{cf['name']}: off" if not cf['enabled'] else
                       f"{cf['name']}: on with its alerts, off as soon as they are quiet" if not cf['off_after'] else
                       f"{cf['name']}: on with its alerts, off after {fmt_age(cf['off_after'])} quiet")
            elif what == 'teach':                        # record labelled seconds of one or more boards' features
                board, label = c.get('which'), c.get('label')
                secs = c.get('secs', 30)
                if label == 'stop':
                    self.teach = None
                    return True, 'stopped'
                boards = board if isinstance(board, list) else [board]   # several at once: the same label on each
                if not boards or len(boards) > 9 or not all(isinstance(b, str) and b in self.feat for b in boards) \
                        or label not in mltrain.LABELS or isinstance(secs, bool) \
                        or not isinstance(secs, int) or not 5 <= secs <= 600:
                    return False, 'pick a board that sends its features (new firmware) and a label'
                boards = sorted(set(boards), key=lambda k: (k != 'hub', k))
                delay = c.get('delay', TEACH_DELAY_S.get(label, 5))
                if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not 0 <= delay <= 60:
                    return False, 'countdown 0-60 s'
                start = time.time() + delay
                self.teach = dict(board=boards[0], boards=boards, label=label, start=start, until=start + secs,
                                  secs=secs, n=0, nb={})
                names = ['the hub' if b == 'hub' else self.board_label(b[4:]) for b in boards]
                name = names[0] if len(names) == 1 else (', '.join(names[:-1]) + ' and ' + names[-1])
                msg = (f"'{label}' on {name}: starts in {delay:.0f} s, records {secs} s" if delay
                       else f"Recording '{label}' on {name} for {secs} s")
            elif what == 'teach_train':                  # train on everything recorded, send to the boards
                if not self.sessions_dir:
                    return False, 'nowhere to keep the recordings'
                if self._train_job.get('busy'):
                    return False, 'already training'
                rows = mltrain.read_rows(os.path.join(self.sessions_dir, 'ml_labels.jsonl'))
                base = (self.prior or {}).get('ml') if self.cfg.get('act_prior', True) else None
                self._train_job = dict(busy=True, at=time.time())
                auto = self.selflearn.all() if self.cfg.get('self_learn', True) else None
                threading.Thread(target=self._teach_fit, args=(rows, base, auto), daemon=True).start()
                msg = 'Training started (about half a minute); the result shows here'
            elif what == 'teach_send':                   # the saved model (sessions/ml_house.json), to every board again
                try:
                    with open(os.path.join(self.sessions_dir or '', 'ml_house.json')) as fh:
                        got = json.load(fh)
                    assert isinstance(got.get('params'), list) and got.get('no') in (1, 3) and got.get('nh') == 0
                    assert len(got['params']) == mltrain.mlw_param_count(got) and all(
                        isinstance(v, (int, float)) and math.isfinite(v) for v in got['params'])
                except (OSError, ValueError, AssertionError, TypeError):
                    return False, 'no saved model to send'
                self.teach_model = got
                sent = self._send_model(got)
                msg = (f"Sending the saved model ({', '.join(got.get('labels', []))}) to {', '.join(sent)}"
                       if sent else 'no board to send it to right now')
            elif what == 'teach_delete':                 # one recording session (board, label, from-to)
                board, label = c.get('which'), c.get('label')
                try:
                    t0, t1 = float(c.get('t0')), float(c.get('t1'))
                except (TypeError, ValueError):
                    return False, 'bad recording'
                if not self.sessions_dir or label not in mltrain.LABELS or not isinstance(board, str):
                    return False, 'bad recording'
                gone = len(self._labels_cut(board, label, t0, t1))
                if not gone:
                    return False, 'no such recording'
                msg = f"Deleted {gone} s of '{label}' ({'the hub' if board == 'hub' else self.board_label(board[4:])}); train again to use the change"
            elif what == 'teach_keep':                   # one that was set aside: you know better
                return self._teach_keep(c.get('id'))
            elif what in ('guide_start', 'guide_stop', 'guide_clear'):
                return self._guide_command(what, c)
            elif what == 'teach_clear':
                if self.sessions_dir:
                    try:
                        os.replace(os.path.join(self.sessions_dir, 'ml_labels.jsonl'),
                                   os.path.join(self.sessions_dir, f'ml_labels-{int(time.time())}.jsonl.old'))
                    except OSError:
                        pass
                msg = 'Recordings put aside (kept as a .old file)'
            elif what == 'walk_mark':                    # the walk check: where you really are now
                try:
                    x, y = _num(c.get('x'), -10000, 10000), _num(c.get('y'), -10000, 10000)
                except ValueError:
                    return False, 'bad spot'
                ppl = [p for p in self.tracker.people if p.est and not p.est.get('line')]   # (a line's middle is no one's spot)
                near = min(ppl, key=lambda p: math.hypot(p.est['x'] - x, p.est['y'] - y)) if ppl else None
                err = math.hypot(near.est['x'] - x, near.est['y'] - y) if near else None
                links, _m = self._track_links()
                rec = dict(t=round(time.time(), 2), x=round(x, 2), y=round(y, 2),
                           est=[round(near.est['x'], 2), round(near.est['y'], 2)] if near else None,
                           links={l['key']: l['level'] for l in links if l['level'] is not None},
                           base={k: round(v, 3) for k, v in self.tracker.base.items()}, ends=poscal.ends_view(links))   # for poscal.py
                if self.sessions_dir:
                    try:
                        with open(os.path.join(self.sessions_dir, 'walks.jsonl'), 'a') as f:
                            f.write(json.dumps(rec) + '\n')
                    except OSError:
                        pass
                self._walk_err()
                msg = (f"Marked · the Pi's tracking was {err:.1f} m off [pi {err:.2f}]" if err is not None
                       else 'Marked · the Pi has no position for anyone right now')
            elif what == 'out':                          # the hub's own light output pin
                got = out_line(c)
                if not got:
                    return False, 'bad light output setting'
                if not self.send:
                    return False, 'that needs the board'
                self.s.outbox.append(got[0])
                msg = f'Hub: {got[1]}'
            elif what == 'notify':
                try:
                    always = c.get('hours') == 'always'
                    self.notify.set(**{k: (None if k == 'hours' and always else c.get(k))
                                       for k in ('enabled', 'token', 'user', 'quiet_min', 'max_day',
                                                 'hours', 'urgent', 'offline', 'zones_only')}, clear_hours=always)
                except (ValueError, TypeError) as e:
                    return False, str(e) if isinstance(e, ValueError) else 'bad notification setting'
                self._save_settings()
                cf = self.notify.cfg
                msg = ('Phone notifications: off' if not cf['enabled'] else
                       f"Phone notifications: on, at most one per {cf['quiet_min']} min of quiet")
            elif what == 'notify_test':
                return self.notify.test()
            elif what == 'light_test':
                if c.get('what') not in ('on', 'off'):
                    return False, 'bad test'
                return self.light.test(c['what'])
            elif what == 'led':
                if not self.send:
                    return False, 'the LED needs a board'
                if c.get('mode') == 'default':
                    self.s.outbox.append('LEDSET,default')
                    msg = "LED back to the firmware's settings"
                else:
                    color = c.get('color')
                    bright = c.get('bright')
                    if c.get('mode') not in LED_MODES or c.get('pattern') not in LED_PATTERNS \
                            or not isinstance(bright, int) or isinstance(bright, bool) or not 1 <= bright <= 255 \
                            or not isinstance(color, str) or not re.fullmatch(r'#?[0-9a-fA-F]{6}', color):
                        return False, 'bad LED setting'
                    self.s.outbox.append(f"LEDSET,{c['mode']},{bright},{c['pattern']},{color.lstrip('#').lower()}")
                    msg = {'off': 'LED off', 'motion': 'LED: motion only', 'status': 'LED: status'}[c['mode']]
            elif what == 'ledpres':
                if not self.send:
                    return False, 'the LED needs a board'
                got = ledpres_line(c)
                if not got:
                    return False, 'bad presence LED setting'
                self.s.outbox.append(got)
                self._pres_sent.pop('hub', None)
                msg = f"Hub: presence on its LED {'off' if got == 'LEDPRES,off' else 'on'}"
            elif what == 'find':                         # Find my devices: work the spots out now, not in half a minute
                self._locate_at = self._heard_at = 0.0
                return True, 'Looking'
            elif what == 'tof':
                return self.tof_start(c.get('minutes'))
            elif what == 'act_prior':
                on = c.get('on')
                if c.get('rebuild'):
                    if not self.prior_build():
                        return False, 'the starter set needs a sessions folder'
                    return True, 'Building the starter set from the ESPectre dataset (a few minutes)'
                if not isinstance(on, bool):
                    return False, 'bad setting'
                self.cfg['act_prior'] = on
                self._save_settings()
                if on and not self.prior:
                    self.prior_build()
                self._prior_apply()
                msg = ('Starter set on: it fills in until you record your own' if on else
                       'Starter set off: only your own clips are used')
            elif what.startswith('act_') or what == 'train':
                abo = c.get('abo')
                if what in ('act_record', 'act_cancel', 'train') and isinstance(abo, list):   # several boards at once
                    if not 1 <= len(abo) <= 9 or len(set(map(str, abo))) != len(abo):
                        return False, 'pick 1 to 9 boards'
                    got = [self._act_command(what, dict(c, abo=b)) for b in abo]
                    ok = [m for g, m in got if g]
                    bad = [m for g, m in got if not g]
                    if not ok:
                        return False, '; '.join(bad)
                    return True, '; '.join(ok) + (f" (not started: {'; '.join(bad)})" if bad else '')
                return self._act_command(what, c)
            elif what.startswith('route_'):
                return self.route_command(what, c)
            elif what.startswith('checkin_'):
                return self.checkin_command(what, c)
            elif what in ('sound_test', 'quiet', 'mute'):
                return self.sound_command(what, c)
            elif what in ('map_undo', 'map_auto'):
                return self.map_command(what)
            elif what == 'mode':
                if c.get('mode') not in MODES:
                    return False, 'bad mode'
                self.s.outbox += self.s.devices.set_mode(c['mode'])
                self._save_prefs()
                self._peer_at = 0.0                  # every board follows at the next tick, not just the hub
                msg = f"Device mode: {c['mode']}" + (' (every board stops poking devices and each other)'
                                                     if c['mode'] == 'off' else '')
            elif what == 'toggle':
                mac = c.get('mac', '')
                if mac not in self.s.devices.devs:
                    return False, 'unknown device'
                self.s.outbox += self.s.devices.toggle(mac)
                self._save_prefs()
                self._peer_at = 0.0
                msg = 'Device list updated'
            else:
                return False, 'unknown command'
            self._flush()
            return True, msg

    def _act_command(self, what, c):
        """Activity calibration commands (lock held), for the board in c['abo']
        (default: the hub). Work with demo data too."""
        key = self._act_key(c.get('abo'))
        if key is None:
            return False, 'no activity model for that board yet: wait for its data'
        tr = self.acts[key]
        a = tr.act
        label = c.get('label')
        if what in ('act_record', 'act_fix') and (not isinstance(label, str) or not ACT_LABEL_RE.fullmatch(label)):
            return False, 'bad activity name (a-z, 0-9 and _ only)'
        if what in ('act_record', 'act_fix') and tr.mode == 'lite' and label_info(label)['kind'] == 'event':
            return False, 'moments need the board on USB (its reports alone are too coarse)'
        if what == 'act_record':
            if (self.s.wall_off is None if key == 'hub' else a.feat.last is None):
                return False, 'no data yet: wait for the board'
            if a.rec is not None:
                return False, 'already recording: wait for it or cancel'
            info = label_info(label)
            try:
                delay = info['delay'] if c.get('delay') is None else float(c['delay'])
                secs = info['secs'] if c.get('secs') is None else float(c['secs'])
            except (TypeError, ValueError):
                return False, 'bad timing'
            if not (0 <= delay <= 60 and 6 <= secs <= 180):
                return False, 'countdown 0-60 s, recording 6-180 s'
            a.start(label, tr.now(), delay, secs)
            return True, f"{self._act_board_name(key)} · {info['name']}: recording starts in {delay:.0f} s"
        if what == 'train':
            return self._train(key, label, c)
        if what == 'act_log':                        # does this activity go in the main log (Home, History)?
            if not isinstance(label, str) or not ACT_LABEL_RE.fullmatch(label) or not isinstance(c.get('on'), bool):
                return False, 'bad setting'
            off = set(self.cfg['act_log_off'].get(key, ()))
            (off.discard if c['on'] else off.add)(label)
            self.cfg['act_log_off'] = {k: v for k, v in dict(self.cfg['act_log_off'], **{key: sorted(off)}).items() if v}
            self._save_settings()
            return True, f"{label_info(label)['name']}: {'in' if c['on'] else 'kept out of'} the main log"
        if what == 'act_rename':                     # a new name, or into another activity (two that look alike)
            to = c.get('to')
            if not all(isinstance(x, str) and ACT_LABEL_RE.fullmatch(x) for x in (label, to)) or label == to:
                return False, 'bad activity name (a-z, 0-9 and _ only)'
            if label_info(label)['kind'] != label_info(to)['kind']:
                return False, "a moment can't become something that lasts"
            joined = any(x['label'] == to for x in a.clips)
            n = a.rename(label, to)
            if not n:
                return False, 'no clips of that activity'
            return True, (f"{n} clip{'s' if n != 1 else ''} moved into {label_info(to)['name'].lower()}" if joined
                          else f"Renamed to {label_info(to)['name'].lower()}")
        if what == 'act_moved':
            self.cfg['act_place'] += 1
            self._save_settings()
            return True, ('Noted: the board or router moved. Movement keeps working; record a short '
                          'still clip of each posture here (sitting, lying, standing) to see postures again')
        if what == 'act_cancel':
            a.cancel()
            if self.teach and key in (self.teach.get('with') or ()):
                self.teach = None
            return True, 'recording cancelled'
        if what == 'act_delete':
            ok = a.delete(str(c.get('id', '')))
            return (True, 'clip deleted') if ok else (False, 'no such clip')
        if what == 'act_clear':
            if label is not None and (not isinstance(label, str) or not ACT_LABEL_RE.fullmatch(label)):
                return False, 'bad activity name'
            n = sum(1 for x in a.clips if label is None or x['label'] == label)
            a.clear(label)
            return True, f"{n} clip{'s' if n != 1 else ''} deleted"
        if what == 'act_fix':
            clip = a.correct(label, tr.now())
            if clip is None:
                return False, 'nothing recent to learn from (no usable data in the last 6 s)'
            return True, f"Learned: that was {label_info(label)['name'].lower()} (clip of {len(clip['wins'])} windows)"
        return False, 'unknown command'

    def _train(self, key, label, c):
        """The Activity page's one Record button: a clip for this board's activity model and, for what
        the board itself tells apart (empty, still, moving), the same seconds for its own small model."""
        if not isinstance(label, str) or not ACT_LABEL_RE.fullmatch(label):
            return False, 'bad activity name (a-z, 0-9 and _ only)'
        event = label_info(label)['kind'] == 'event'
        c = dict(c, delay=c.get('delay', 3 if event else TEACH_DELAY_S.get(label, 5)), secs=c.get('secs', 10 if event else 30))
        ok, msg = self._act_command('act_record', c)
        if not ok:
            return ok, msg
        board = 'hub' if key == 'hub' else 'sat:' + key
        tl = 'moving' if label == 'walking' else label
        if board in self.feat and tl in mltrain.LABELS:
            start, secs, tc = time.time() + float(c['delay']), int(float(c['secs'])), self.teach
            if tc and time.time() <= tc['until']:
                if tc.get('name') == label and abs(tc['start'] - start) < 2:   # the same one, on several boards at once
                    tc['boards'].append(board)
                    tc['with'].append(key)
            else:
                self.teach = dict(board=board, boards=[board], label=tl, name=label, start=start, until=start + secs,
                                  secs=secs, n=0, nb={}, **{'with': [key]})
        return ok, msg

    def _act_board_name(self, key):
        if key == 'hub':
            mac = self.primary or self.s.me
            return self.cfg['board_names'].get(mac) if mac and mac in self.cfg['board_names'] else 'Hub'
        return self.board_label(key)

    def _act_wall(self, key, t):
        """Wall time of a model's time t."""
        if key == 'hub':
            return self.s.wall(t) if self.s.wall_off is not None else None
        if self.acts[key].mode == 'lite':
            return t
        ob = self.others.get(key)
        return ob.clock.wall(int(t * 1e6)) if ob else None

    def _acts_now(self):
        """Each board's recognised activity now (the one that held ACT_HOLD_S), for Home's
        board cards: {board key: dict(state, name, since)}."""
        out = {}
        for key, tr in self.acts.items():
            cur = getattr(tr, 'cur', None)
            if not cur or cur[1] in ACT_NOT_KEPT or not isinstance(cur[1], str):
                continue
            if cur[1] == 'empty' and (self.bstates.get('hub' if key == 'hub' else 'sat:' + key) or {}).get('state') in ('moving', 'here'):
                continue                         # the board's one state says someone is there: it wins
            out[key] = dict(state=cur[1], name=label_info(cur[1])['name'], since=r2(cur[0]))
            if tr.act.is_own(cur[1]):
                out[key].update(own=True, grade=tr.act.grade(cur[1]))
        return out

    def _activity_fast(self, key='hub'):
        """The live activity, recording progress and recent events (4 times a second)."""
        key = self._act_key(key) or 'hub'
        tr = self.acts[key]
        a = tr.act
        r = dict(a.result) if a.result else dict(state='uncalibrated' if not a._used() else 'no-data')
        r.pop('scores', None)
        r['chances'] = [dict(key=k, name=label_info(k)['name'], p=v, own=a.is_own(k), grade=a.grade(k))
                        for k, v in sorted((r.get('chances') or {}).items(), key=lambda kv: -kv[1])]
        r = self._act_held(tr, r)
        out = dict(board=key, name=self._act_board_name(key), mode=tr.mode, now=r,
                   recording=a.recording(tr.now()), saved=a.last_saved)
        out['events'] = [dict(e, wall=r2(w)) for e in list(a.events)[-5:]
                         if (w := self._act_wall(key, e['t'])) is not None]
        if 't' in r and (w := self._act_wall(key, r['t'])) is not None:
            r['wall'] = r2(w)
        return out

    @staticmethod
    def _act_held(tr, r):
        """What the page shows: the activity that held ACT_HOLD_S (tr.cur), not
        the half-second guess, so it doesn't flick between walking and moving;
        'next' says what it may be changing to. Live states the log doesn't
        keep (no data, not taught) are shown as they are."""
        st = r.get('state')
        if not tr.cur or st in ACT_NOT_KEPT[:2] or st is None or tr.cur[1] == st or tr.cur[1] in ACT_NOT_KEPT:
            return r
        held = tr.cur[1]
        own = tr.act.is_own(held)
        return dict(r, state=held, name=label_info(held)['name'], next=st, since=tr.cur[0], own=own,
                    conf=tr.act.grade(held) if own else r.get('conf'))

    def _act_boards(self):
        """Every board with an activity model: what each one sees now."""
        out = []
        for key in sorted(self.acts, key=lambda k: (k != 'hub', self._act_board_name(k).lower())):
            tr = self.acts[key]
            r = self._act_held(tr, tr.act.result or {})
            st = r.get('state') or ('uncalibrated' if not tr.act._used() else 'no-data')
            out.append(dict(key=key, mac=(self.primary or self.s.me) if key == 'hub' else key,
                            name=self._act_board_name(key), mode=tr.mode, state=st,
                            label=r.get('name') or label_info(st)['name'] if st not in ACT_NOT_KEPT else None,
                            clips=len(tr.act.clips), recording=tr.act.rec is not None))
        return out

    def _activity_slow(self, key='hub'):
        """Clips by activity, the label list and the recent changes (once a second)."""
        key = self._act_key(key) or 'hub'
        tr = self.acts[key]
        a = tr.act
        labels = a.labels()
        offer = LABELS if tr.mode == 'csi' else {k: LABELS[k] for k in LITE_LABELS}
        used = a.prior_used()
        known = [dict(key=k, name=v['name'], kind=v['kind'], hint=v['hint'], delay=v['delay'], secs=v['secs'],
                      starter=used.get(k),
                      **{kk: vv for kk, vv in labels.get(k, {}).items() if kk in ('clips', 'last', 'chs')})
                 for k, v in offer.items()]
        own = [dict(key=k, name=v['name'], kind=v['kind'], hint='', delay=3, secs=10, clips=v['clips'],
                    last=v['last'], chs=v['chs']) for k, v in labels.items() if k not in offer]   # incl. a built-in name a lite board doesn't offer (sitting...): its clips were hidden
        clips = [dict(id=c['id'], label=c['label'], name=label_info(c['label'])['name'], t=r2(c['t']), ch=c['ch'],
                      source=c.get('source', 'recorded'), windows=len(c['wins'])) for c in reversed(a.clips)]
        return dict(board=key, name=self._act_board_name(key), mode=tr.mode, boards=self._act_boards(),
                    starter=self._prior_status(),
                    labels=known + own, clips=clips[:100], log=[[r2(a), r2(b), st] for a, b, st in list(tr.log)[-39:]]
                    + ([[r2(tr.cur[0]), None, tr.cur[1]]] if tr.cur else []),
                    channel=a.feat.ch, place=a.place,
                    posture_check={k: list(v) for k, v in a.posture_check.items()},
                    posture_ok=sorted(a.posture_ok),
                    quality={k: dict(q, grade=a.grade(k), mixed=[[m, label_info(m)['name'], n] for m, n in q['mixed']])
                             for k, q in a.quality.items()},
                    checking=a.check_due, use_x=a.use_x,
                    with_x=sum(1 for x in a.clips if any(w.get('x') for w in x['wins'])),
                    sends_x=self._feat_now(key) is not None,
                    log_off=self.cfg['act_log_off'].get(key, []))

    def _save_settings(self):
        if self.settings_path:
            own = self.secret_lost or bool(self.secret_file and self.board_secret and (
                read_secret(self.secret_file) == self.board_secret or write_secret(self.secret_file, self.board_secret)))
            keys = dict(board_secret_moved=True) if own else dict(board_secret=self.board_secret)
            try:
                os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
                # The light URLs hold secret tokens: owner-only from the start
                tmp = self.settings_path + '.tmp'    # whole or not at all: a full disk or a power cut keeps the old one
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.fchmod(fd, 0o600)                 # an older file may have been readable
                with os.fdopen(fd, 'w') as f:
                    json.dump(dict(self.cfg, light=self.light.config(), notify=self.notify.config(),
                                   **keys), f)
                os.replace(tmp, self.settings_path)
            except OSError as e:
                print(f'settings not saved: {e}', file=sys.stderr)

    def _save_prefs(self):
        if self.prefs:
            try:
                os.makedirs(os.path.dirname(self.prefs), exist_ok=True)
                self.s.devices.save(self.prefs)
            except OSError:
                pass

    # ---------- output ----------
    def _pick(self, link):
        """(breathing, its history, doppler) for the chosen link: None = the router."""
        ln = self.links.get(link) if self.cfg['per_link'] and link is not None else None
        if ln:
            return ln['br'], ln['hist'], ln['dop']
        return self.s.br, self.s.br_hist, self.s.dop

    def fast(self, win, link=None, abo=None, lite=False):
        """Header, tiles, score chart and breathing strip (4 times a second). lite: the simple app,
        which draws neither the chart nor the strip: not worked out for it."""
        with self.lock:
            s = self.s
            br, hist, dop = self._pick(link)
            out = dict(header=self._header(br, dop), have_time=s.wall_off is not None,
                       settings=self.cfg, activity=self._activity_fast(abo),
                       people=self._contacts())
            if s.wall_off is None or lite:
                return out
            t1 = max(s.now, win)
            t0 = t1 - win
            out['score'] = self._score(t0, t1, win)
            out['breathing'] = [[r2(s.wall(t)), r2(r['rate']), r['level']]
                                for t, r in hist if t >= t0]
            out['window'] = [r2(s.wall(t0)), r2(s.wall(t1))]
            out['filling'] = s.now < win           # the window stands still until it has filled
            return out

    def slow(self, win, link=None, abo=None, lite=False):
        """Doppler, session timeline, links, devices, networks, raw counters (once a second)."""
        with self.lock:
            s = self.s
            out = dict(devices=self._devices(), network=self._network(), details=self._details(),
                       routers=self._routers(), boards=self._boards(), hub_board=self._hub_tile(),
                       house=self._house_slow(), tz=self.cfg.get('tz') or PC_TZ, tz_auto=PC_TZ, tz_set=self.cfg.get('tz') or '',
                       clock12=sensors.CLOCK12, clock=self.cfg.get('clock', 'auto'),
                       wires=self.wv or self._wires_view(),
                       bstates=list(self.bstates.values()),
                       acts_now=self._acts_now(),
                       sensors=self.sensorlog.view(time.time()),
                       sat_settings={m: self._sat_settings_view(m) for m in self.sats},
                       sat_cmds={m: self._sat_cmd_view(m) for m in self.sats},
                       rules=dict(list=self.cfg.get('rules') or [], state=self.trig.view(time.time()),
                                  notify_ready=bool(self.notify.cfg.get('enabled') and self.notify.cfg.get('token')),
                                  light_ready=bool(self.light.cfg.get('enabled')), light_name=self.light.cfg['name']),
                       sounds=self.sounds_view(),
                       map_boards=self._map_boards(), hearings=self._hearings(), tracked=self._people(),
                       located=self.located, located_at=self.located_at, walk_dev=self._walk_view(), loc_check=self.loc_check, map_state=self._map_state(), link_table=self._link_table(),
                       devices_in_use={k: dict(e, since=r2(e['since']), last=r2(e['last'])) for k, e in self.dev_use.items()},
                       selfcheck=self.selfcheck.view(dict({'hub': 'Hub'}, **{'sat:' + mm: self.board_label(mm) for mm in self.sats})),
                       teach=self._teach_view(),
                       demo_people=list(self.demo_people.values()) if self.demo else None, events=list(self.events)[-80:],
                       board_settings=self._board_settings(), primary=self.primary or self.s.me,
                       pairing=self.pair.status(self.pair.me == self.cfg['hub'], self._hub_boards()),
                       settings=self.cfg, peer_on=self._peer_on(), map_tracks=self.map_tracks(), sound=s.sound, sens=s.sens, led=s.led, ledpres=s.ledpres, ledpres_refused='hub' in self._pres_refused, tof=self._tof_view(), gates=self._gates(),
                       thresholds=self._thresholds(), today=self._today_totals(),
                       radio=self._radio(), channel=s.channel[0] if s.channel else None,
                       act=self._activity_slow(abo))
            if s.wall_off is None or lite:
                return out
            t1 = max(s.now, win)
            out['doppler'] = self._doppler(t1 - win, t1, self._pick(link)[2])
            out['timeline'] = self._timeline()
            if self.cfg['per_link']:
                out['links'] = self._links(t1 - win, t1)
                out['board_spans'] = self._board_spans(t1 - win, t1)
            return out

    def debug(self, win):
        """The Debug page: router ACK traces, calibration history, board lines,
        commands sent and refused (every 2 s)."""
        with self.lock:
            s = self.s
            out = dict(calibs=list(self.calibs),
                       tail=[[r2(t), line] for t, line in self.tail],
                       sent=[[r2(t), c] for t, c in self.sent_cmds],
                       policy=[[r2(t), 'Hub' if m == 'hub' else self.board_label(m), c, why] for t, m, c, why in self.policy_log],
                       refused=[[r2(t), line, last] for t, line, last in self.refused])
            if s.wall_off is None:
                return out
            t1 = max(s.now, win)
            t0 = t1 - win
            pts = [p for p in s.trace if p[0] >= t0]
            traces = []
            for node in sorted({p[1] for p in pts}):
                mine = [p for p in pts if p[1] == node]
                t = np.array([p[0] for p in mine])
                bins = np.floor((t - t0) / max(win / 600, 0.05)).astype(int)
                rows = {}
                for b, (_t, _n, j, g) in zip(bins, mine):   # each bin's largest jump and gap
                    r = rows.setdefault(b, [_t, j, g])
                    r[1], r[2] = max(r[1], j), max(r[2], g)
                rows = [rows[k] for k in sorted(rows)]
                traces.append(dict(node=int(node), label=s.devices.link_label(int(node)),
                                   color=COLORS[(int(node) * 2 + 1) % len(COLORS)],
                                   t=[r2(s.wall(r[0])) for r in rows], jump=[round(r[1], 3) for r in rows],
                                   gap=[round(r[2], 1) for r in rows]))
            c = s.det.c
            out.update(window=[r2(s.wall(t0)), r2(s.wall(t1))], traces=traces,
                       glitch=c['glitch_shape'], scan_shape=c['scan_shape'],
                       scan_gap_ms=c['scan_gap_us'] / 1e3)
            return out

    def stats(self):
        """The Stats page: past sessions (sessions/events-*.log) plus this one."""
        with self.lock:
            live = self._live_session()
        past = self.sessions.load(exclude=self.log_name) if self.sessions else []
        return summarize(past, live)

    def _live_session(self):
        s = self.s
        end = s.last_wall or time.time()
        start = min([self.started] + [a for a, _b in s.hist_motion])
        return dict(start=start, end=end, path=self.log_name or 'live session',
                    motion=[(a, b if b is not None else end) for a, b in s.hist_motion])

    def _today_totals(self):
        when, val = self._today
        if val is None or time.time() - when >= TODAY_S:
            past = self.sessions.load(exclude=self.log_name) if self.sessions else []
            midnight = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
            past = [p for p in past if p['end'] >= midnight]   # the rest can't add to today (weeks of logs, over and over)
            val = summarize(past, self._live_session())['today']
            self._today = (time.time(), val)
        return val

    # ---------- the Map page ----------
    def _map_path(self):
        return os.path.join(os.path.dirname(self.settings_path), 'map.json') if self.settings_path else None

    def _plan_path(self, pid):
        return os.path.join(os.path.dirname(self.settings_path), f'map-{pid}.img') if self.settings_path else None

    @staticmethod
    def plan_type(data):
        """The picture's type from its first bytes (PNG, JPEG or WebP), else None."""
        for magic, ctype in PLAN_MAGIC:
            if data.startswith(magic):
                return ctype
        if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
            return 'image/webp'
        return None

    def plan_save(self, pid, data):
        """Store (or with empty data, delete) map picture `pid`; (ok, message)."""
        if pid not in PLAN_IDS:
            return False, 'bad picture slot'
        p = self._plan_path(pid)
        if not p:
            return False, 'nowhere to save the picture (no sessions folder)'
        if not data:
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
            except OSError as e:
                return False, f'could not remove the picture ({e.strerror})'
            return True, 'picture removed'
        if len(data) > PLAN_MAX:
            return False, 'picture too big (12 MB at most)'
        if not self.plan_type(data):
            return False, 'not a PNG, JPEG or WebP picture'
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p + '.tmp', 'wb') as f:
                f.write(data)
            os.replace(p + '.tmp', p)
        except OSError as e:
            return False, f'could not save the picture ({e.strerror})'
        return True, 'picture saved'

    def plan_load(self, pid):
        """(bytes, content type) of map picture `pid`, or None."""
        p = self._plan_path(pid) if pid in PLAN_IDS else None
        try:
            with open(p, 'rb') as f:
                data = f.read(PLAN_MAX + 1)
        except (OSError, TypeError):
            return None
        ctype = self.plan_type(data)
        return (data, ctype) if ctype and len(data) <= PLAN_MAX else None

    def map_load(self):
        """The saved layout ({} if none or unreadable)."""
        p = self._map_path()
        try:
            with open(p) as f:
                got = json.load(f)
            return aim_boards(clean_map(got))
        except (OSError, ValueError, TypeError):
            return {}

    MAP_SECTIONS = {'zones': ('zones',), 'track_off': ('track_off',), 'plans': ('plans',), 'unit': ('unit',),
                    'env': ('env',), 'view': ('view',), 'hub': ('hub_floor', 'floor_h', 'hub_facing')}

    def _map_merge(self, new, edits):
        """Several open pages each save the whole layout: merge instead of the last
        writer winning. Only what this page changed (edits) replaces what is stored;
        a node placed by you is never replaced by another page's automatic guess."""
        old = self.map_load()
        if not old:
            return new
        out = dict(old)
        for sec, keys in self.MAP_SECTIONS.items():
            if sec in edits:
                for k in keys:
                    if k in new:
                        out[k] = new[k]
                    else:
                        out.pop(k, None)
        mine = lambda n: bool(n.get('placed') or n.get('hint'))
        nodes = {n['key']: n for n in old.get('nodes', [])}
        for n in new.get('nodes', []):
            ex = nodes.get(n['key'])
            if ex is not None and mine(ex) and not mine(n) and ('node:' + n['key']) not in edits:
                continue                                 # an automatic guess never beats your placement
            if ex is None or ('node:' + n['key']) in edits or (not mine(ex) and not mine(n)):
                if ex is not None and ('node:' + n['key']) in edits and mine(n) and (
                        ex.get('hint') != n.get('hint') or ex.get('placed') != n.get('placed') or
                        (n.get('placed') and (ex['x'], ex['y']) != (n['x'], n['y']))):
                    if not getattr(self, '_merge_auto', False):
                        self.user_touch[n['key']] = time.time()    # you moved it: the automatic fit leaves it a day
                if ex is not None and ex.get('fit') and 'fit' not in n:   # the Pi's fitted spot: kept unless you moved it
                    moved_by_you = (ex.get('hint') != n.get('hint') or ex.get('placed') != n.get('placed'))
                    if not moved_by_you or getattr(self, '_merge_auto', False):
                        n = dict(n, fit=ex['fit'])
                nodes[n['key']] = n
        out['nodes'] = list(nodes.values())[:64]
        return out

    def map_save(self, m, who='', internal=False):
        """One at a time: two pages saving at once each read the old map, and one change was lost."""
        with self._map_lock:
            return self._map_save(m, who, internal)

    def _map_save(self, m, who, internal):
        """Validate and store a layout; (ok, message). Written atomically. With
        'edits' (what this page changed), merged into what is stored (_map_merge)."""
        edits = m.pop('edits', None) if isinstance(m, dict) else None
        try:
            m = clean_map(m)
        except ValueError as e:
            return False, str(e)
        before = self.map_load()
        if isinstance(edits, list) and len(edits) <= 200 and all(isinstance(e, str) for e in edits):
            m = self._map_merge(m, set(edits))
        elif edits is None and self.map_load():
            # a page from before the merge (still open somewhere): it may only add what's new,
            # never replace your zones, settings or placements with its old copy
            m = self._map_merge(m, set())
        if isinstance(edits, list) and 'zones' in edits and not internal:
            self._zone_net_keep(before, m)
        p = self._map_path()
        if not p:
            return False, 'nowhere to save the map (no sessions folder)'
        if before:                                   # zones or boards left out changed: said in the add-on's log
            zn = lambda mm: sorted(z.get('name', '') for z in mm.get('zones', []))
            if zn(before) != zn(m) or sorted(before.get('track_off', [])) != sorted(m.get('track_off', [])):
                print(f"map: zones {zn(before)} -> {zn(m)}, left out {before.get('track_off', [])} -> "
                      f"{m.get('track_off', [])} (edits: {sorted(edits) if isinstance(edits, list) else 'an old page'}; {who[:60]})",
                      flush=True)
        if not internal and isinstance(edits, list):   # (the very first change too: back to an empty map)
            self._undo_note(before, m, edits)
        return self._map_write(m)

    def _map_write(self, m):
        p = self._map_path()
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(m, f)
            os.replace(tmp, p)
        except OSError as e:
            return False, f'could not save the map ({e.strerror})'
        self._layout_at = -9.0                       # read again at once, not in a second
        return True, 'saved'

    # ---------- the watched house follows the network; every layout change can be undone ----------
    UNDO_MAX, UNDO_JOIN_S, NET_STEADY_S = 20, 3.0, 10.0

    def _net_name(self):
        how, name = self.s.network or ('none', '')
        return name if name and how not in ('none', 'switching') and len(name) <= 32 else ''

    def _zone_net_keep(self, before, m):
        """Zones edited by a page: the network each belongs to is kept (an older page drops it),
        a newly watched one becomes the house of the network listened to now, and one you stop
        watching is no longer that network's (or it would be watched again at once)."""
        old = {z['id']: z for z in before.get('zones', [])}
        zones = [z for z in m.get('zones', []) if 'near' not in z]
        for z in zones:
            was = old.get(z['id'], {})
            if 'net' not in z and was.get('net'):
                z['net'] = was['net']
        on = [z for z in zones if z.get('watch')]
        new = [z for z in on if not old.get(z['id'], {}).get('watch')]
        net = self._net_name()
        if new:
            if net:
                new[0]['net'] = net
            for z in zones:                          # one house is watched at a time
                if z is not new[0]:
                    z.pop('watch', None)
                    if z.get('net') == new[0].get('net'):
                        z.pop('net', None)
        elif not on:
            for z in zones:
                if old.get(z['id'], {}).get('watch'):
                    z.pop('net', None)

    def _zone_follow(self):
        """The house you drew for the network listened to is the watched one, by itself: switch
        networks and its zone is watched, with that network's routers and devices in it."""
        now, net = time.monotonic(), self._net_name()
        if net != getattr(self, '_net_was', None):
            self._net_was, self._net_since = net, now
        if not net or now - self._net_since < self.NET_STEADY_S:
            return
        zones = [z for z in self._layout().get('zones', []) if 'near' not in z]
        mine = next((z for z in zones if z.get('net') == net), None)
        watched = next((z for z in zones if z.get('watch')), None)
        if mine is not None and mine is watched or mine is None and (watched is None or watched.get('net')):
            return
        with self._map_lock:
            m = self.map_load()
            pick = (mine or watched)['id']           # a watched zone from before this had no network: it is this one's
            for z in m.get('zones', []):
                if z['id'] == pick:
                    z['watch'], z['net'] = True, net
                else:
                    z.pop('watch', None)
            ok, _msg = self._map_write(m)
        if ok and mine is not None:
            print(f"map: now watching {mine['name']!r}, the house of the network listened to", flush=True)

    def _watch_area(self, layout):
        """The watched house, when it is the house of the network listened to (else None: the
        routers heard are not in there)."""
        z, net = next((z for z in layout.get('zones', []) if z.get('watch')), None), self._net_name()
        return None if z and net and z.get('net') and z['net'] != net else z

    def _undo_path(self):
        p = self._map_path()
        return p and p + '.undo'

    def _undo_list(self):
        try:
            with open(self._undo_path()) as f:
                got = json.load(f)
            return [e for e in got if isinstance(e, dict) and isinstance(e.get('map'), dict)] if isinstance(got, list) else []
        except (OSError, ValueError, TypeError):
            return []

    def _undo_write(self, rows):
        p = self._undo_path()
        with open(p + '.tmp', 'w') as f:
            json.dump(rows[-self.UNDO_MAX:], f)
        os.replace(p + '.tmp', p)

    @staticmethod
    def _undo_sig(m):
        """What you decide in a layout; the Pi's own guesses, the view and the unit are not."""
        nodes = sorted((n['key'], bool(n.get('placed')), n.get('hint'), n.get('floor'),
                        (n['x'], n['y']) if n.get('placed') else None) for n in m.get('nodes', [])
                       if n.get('placed') or n.get('hint') or n.get('floor'))   # (not the arrows: aim_boards sets them)
        return json.dumps([nodes] + [m.get(k) for k in ('zones', 'track_off', 'plans', 'hub_floor', 'floor_h')],
                          sort_keys=True)

    def _undo_note(self, before, after, edits):
        if self._undo_sig(before) == self._undo_sig(after):
            return
        try:
            rows, now, what = self._undo_list(), time.time(), sorted(e for e in edits if e not in ('view', 'unit'))
            if rows and rows[-1].get('what') == what and 0 <= now - rows[-1].get('at', 0) < self.UNDO_JOIN_S:
                rows[-1]['at'] = now                 # one drag saves several times: one step back
            else:
                rows.append(dict(at=now, what=what, map=before))
            self._undo_write(rows)
            self._undo_n = len(rows[-self.UNDO_MAX:])
        except OSError as e:
            print(f"map undo: {e}", file=sys.stderr)

    def map_command(self, what):
        with self._map_lock:
            return self._map_command(what)

    def _map_command(self, what):
        """map_undo: the layout from before the last change. map_auto: every router and device
        back to automatic, in the watched house (boards stay where you put them)."""
        cur = self.map_load()
        if what == 'map_auto':
            m = json.loads(json.dumps(cur))
            mine = [n for n in m.get('nodes', []) if n['key'] != 'hub' and not n['key'].startswith('sat:')
                    and (n.get('placed') or n.get('hint'))]
            if not mine:
                return True, 'Everything is automatic already'
            for n in mine:
                n['placed'] = False
                for k in ('hint', 'fit', 'auto'):
                    n.pop(k, None)
                self.user_touch.pop(n['key'], None)
            self._undo_note(cur, m, ['map_auto'])
            ok, msg = self._map_write(m)
            self._locate_at = 0.0
            return ok, f"{len(mine)} back to automatic" if ok else msg
        rows = self._undo_list()
        if not rows:
            return False, 'Nothing to undo'
        try:
            m = clean_map(rows[-1]['map'])
        except ValueError:
            return False, 'That step can\'t be read any more'
        was = {p['id']: p for p in m.get('plans', [])}   # a picture itself isn't kept: one removed stays removed
        m['plans'] = [was.get(p['id'], p) for p in cur.get('plans', [])]
        for k in ('view', 'unit'):
            m.pop(k, None)
            if k in cur:
                m[k] = cur[k]
        seen = {n['key'] for n in m.get('nodes', [])}    # heard since then: kept
        m['nodes'] = (m.get('nodes', []) + [n for n in cur.get('nodes', []) if n['key'] not in seen])[:MAP_NODES]
        ok, msg = self._map_write(m)
        if not ok:
            return False, msg
        try:
            self._undo_write(rows[:-1])
        except OSError as e:
            print(f"map undo: {e}", file=sys.stderr)
        self._undo_n = len(rows) - 1
        self._locate_at = 0.0
        return True, 'Undone'

    def _map_state(self):
        """For the pages: is the house of this network drawn, what you placed by hand, and can it be undone."""
        if getattr(self, '_undo_n', None) is None:
            self._undo_n = len(self._undo_list())
        lay = self._layout()
        z, net = self._watch_area(lay), self._net_name()
        now = time.time()
        lk = {(b, m) for b, ls in self.sat_links.items() for m, ln in ls.items()
              if not (ln.flags & 2) and ln.at is not None and now - ln.at <= SAT_GONE_S}
        hub = (self.cfg['hub'] or self.s.me or '').lower()
        lk |= {(hub, m) for m in self.s.devices.poking}
        ours = set(self.sats) | {hub}
        caps = [self._link_cap(b) for b in self.sats]
        links = dict(devices=sum(1 for _b, m in lk if m not in ours), boards=sum(1 for _b, m in lk if m in ours),
                     max=max(caps, default=MAX_DEVS), old=any(self._slots_of(b) <= MAX_DEVS for b in self.sats))
        return dict(links=links, net=net, house=z['name'] if z else None, house_id=z['id'] if z else None, undo=self._undo_n,
                    by_hand=sum(1 for n in lay.get('nodes', []) if (n.get('placed') or n.get('hint'))
                                and n['key'] != 'hub' and not n['key'].startswith(('sat:', 'old:'))))

    def _radio(self):
        """Every live ACK link (always, not only with per-link analysis): what the
        Map page draws. key: the device's MAC for a poked device, 'ap:<n>' for an
        access point (ap:0 = the router)."""
        s = self.s
        by_idx = {i: mac for mac, i in s.devices.poking.items()}
        out = []
        for (src, kind) in sorted(s.arrivals):
            if kind != 1:
                continue
            rate = s.rate((src, 1))
            if rate <= 0:
                continue
            ap = src < MAX_APS
            key = f'ap:{src}' if ap else by_idx.get(src)
            if key is None:
                continue                         # a device that isn't poked any more
            via = ''
            if not ap:
                d = s.devices.devs.get(key)
                via = s.devices.link_label(d.ap) if d is not None and 0 <= d.ap < MAX_APS else ''
            row = dict(key=key, src=int(src), label=s.devices.link_label(src), ap=ap, via=via,
                       # the map's dot for it: a router by its address, so another
                       # network's router never takes this one's place
                       node='r:' + s.nodes[src].lower() if ap and s.nodes.get(src) else key,
                       rssi=s.rssi.get((src, 1)), rate=round(rate),
                       alerts=key in self.cfg['alerts'],
                       alerting=bool(self.confirmed.get(src)) and src in self.links and self.links[src]['md'].motion)
            ln = self.links.get(src) if self.cfg['per_link'] else None
            if ln:
                md = ln['md']
                now_us = int(s.now * 1e6)
                st = md.state(now_us)
                ms, _ml = md.det.max_scores(now_us)
                f = md.det.floor
                row.update(state=st, moving=st == 'motion',
                           activity=r2(ms / f) if ms is not None and f > 0 and st in ('motion', 'still') else None)
                b = ln['br'].last                    # its own breathing, when it finds one
                if b is not None and b['level'] != 'none':
                    row['breathing'] = dict(rate=r2(b['rate']), level=b['level'])
            out.append(row)
        return out

    def timeline_range(self, hours):
        """Motion periods of the last `hours` (30 s to 7 days), one lane per link:
        the board's verdict first, then routers, then devices."""
        hours = min(max(hours if math.isfinite(hours) else 24.0, 30 / 3600), 168.0)   # 30 s to 7 days
        with self.lock:
            now = max(self.s.last_wall or 0, time.time())    # board periods use the PC clock
            t0 = now - hours * 3600
            spans = [list(p) for p in self.timeline.read(t0, now)] if self.timeline else []
            spans += [[w0, now, k, nm, True] for k, (w0, nm) in self._open.items() if w0 <= now]
            for key, tr in self.acts.items():
                if tr.cur and tr.cur[1] not in ACT_NOT_KEPT and tr.cur[0] <= now:
                    spans.append([tr.cur[0], now, 'activity' if key == 'hub' else 'act:' + key, tr.cur[1], True])
            is_act = lambda k: k == 'activity' or k.startswith('act:')
            names = {}
            for p in spans:
                if not is_act(p[2]):
                    names[p[2]] = p[3]               # the newest name of each link
            for k in {p[2] for p in spans if is_act(p[2])}:   # one lane per board: its periods carry their own names
                names[k] = 'Activity' if k == 'activity' and len(self.acts) < 2 else \
                    f"Activity · {self._act_board_name('hub' if k == 'activity' else k[4:])}"
            for k in names:                          # today's names win (a router renamed since)
                if k.startswith('ap:'):
                    names[k] = self._router_name(int(k[3:]))
                elif k.startswith('sat:') and '>' not in k:
                    names[k] = self.board_label(k[4:])
                elif k != 'board' and not is_act(k) and k in self.s.devices.devs:
                    names[k] = self.s.devices.name(k) or names[k]
            order = lambda k: (-1 if k == 'house' else 0 if k == 'board' else 1.5 if '>' in k else 1 if k.startswith('sat:')
                               else 2 if is_act(k) else 3 if k.startswith('ap:') else 4, k)
            hub_name = 'Hub' if self.sats else 'Board'      # one name for the hub on every page
            lanes = [dict(key=k, name=hub_name if k == 'board' else names[k])
                     for k in sorted(names, key=order)]
            if not any(l['key'] == 'board' for l in lanes):
                lanes.insert(1 if lanes and lanes[0]['key'] == 'house' else 0, dict(key='board', name=hub_name))
            return dict(t0=r2(t0), t1=r2(now), hours=hours, lanes=lanes,
                        spans=[[r2(p[0]), r2(p[1]), p[2], len(p) > 4,
                                label_info(p[3])['name'] if is_act(p[2]) else p[3]] for p in spans],
                        per_link=self.cfg['per_link'])

    def _wires_log(self, wv, now):
        """Every wire's share of time moving, once a minute, in wires-<date>.jsonl (the Log page's
        'where and when'): from the wires themselves, so it works with no map at all, and small."""
        if not self.sessions_dir or not wv:
            return
        acc = getattr(self, '_wacc', None)
        if acc is None or now - acc['t0'] >= 60 or now < acc['t0']:   # a new minute (or the clock was set back)
            if acc and acc['w']:
                rec = dict(t=round(acc['t0'], 1), w={k: round(m / n, 2) for k, (m, n) in acc['w'].items()},
                           names=acc['names'], h=round(acc['h'][0] / acc['h'][1], 2) if acc['h'][1] else None)
                try:
                    p = os.path.join(self.sessions_dir, time.strftime('wires-%Y-%m-%d.jsonl', time.localtime(acc['t0'])))
                    with open(p, 'a') as f:
                        f.write(json.dumps(rec, separators=(',', ':')) + '\n')
                except OSError:
                    pass
            acc = self._wacc = dict(t0=now - now % 60, w={}, names={}, h=[0, 0])
        ends = wv.get('ends') or {}
        for w in wv.get('wires') or []:
            if w.get('state') == 'off':
                continue                                 # not answering: no sample (blank on the chart)
            k = f"{w['a']}>{w['b']}"
            m = acc['w'].setdefault(k, [0, 0])
            m[0] += w.get('state') == 'moving'
            m[1] += 1
            acc['names'][k] = [(ends.get(w['a']) or {}).get('name', w['a']), (ends.get(w['b']) or {}).get('name', w['b'])]
        hm = getattr(self, 'house_now', None)
        if hm:
            acc['h'][0] += bool(hm[0])
            acc['h'][1] += 1

    def wire_history(self, hours):
        """Where and when, per link: for each board -> far end link, the share of each time bin
        it was above its threshold, from the once-a-second tracking log (track.jsonl, kept on
        the Pi). A bin with no samples is None (the link wasn't reporting). Cached 2 min."""
        hours = min(max(hours if math.isfinite(hours) else 24.0, 1.0), 168.0)
        c = getattr(self, '_wh_cache', None)
        if c and c[0] == hours and time.time() - c[1] < (120 if hours <= 6 else 600):   # a day of it: seconds on a Pi
            return c[2]
        bin_s = 60 if hours <= 6 else 300 if hours <= 24 else 900 if hours <= 72 else 1800
        now = time.time()
        t0 = now - hours * 3600
        n = int(math.ceil((now - t0) / bin_s))
        on, cnt = {}, {}
        house = [0] * n
        hn = [0] * n
        labels = {}
        first = None                                     # the first minute the wires log covers
        if self.sessions_dir:
            days, t = set(), t0 - 86400
            while t <= now + 3600:
                days.add(time.strftime('%Y-%m-%d', time.localtime(t)))
                t += 6 * 3600
            days.add(time.strftime('%Y-%m-%d', time.localtime(now)))   # today, always: 6 h steps skipped it just after midnight
            for day in sorted(days):
                try:
                    with open(os.path.join(self.sessions_dir, f'wires-{day}.jsonl')) as f:
                        for line in f:
                            try:
                                r = json.loads(line)
                                t = float(r['t'])
                                if t < t0 or not isinstance(r.get('w'), dict):
                                    continue
                            except (ValueError, KeyError, TypeError):
                                continue
                            first = t if first is None else min(first, t)
                            i = min(n - 1, int((t - t0) / bin_s))
                            for k, v in r['w'].items():
                                if isinstance(v, (int, float)):
                                    cnt.setdefault(k, [0] * n)[i] += 1
                                    on.setdefault(k, [0.0] * n)[i] += v
                            for k, nm in (r.get('names') or {}).items():
                                if isinstance(nm, list) and len(nm) == 2:
                                    labels[k] = nm
                            if isinstance(r.get('h'), (int, float)):
                                hn[i] += 1
                                house[i] += r['h']
                except OSError:
                    continue
        for fn in ('track.jsonl.old', 'track.jsonl'):    # older history: the tracking log (only with a watched area)
            p = os.path.join(self.sessions_dir or '', fn)
            if not self.sessions_dir or not os.path.exists(p):
                continue
            try:
                with open(p) as f:
                    for line in f:
                        try:                      # skip old lines before parsing them: '{"t":<seconds>,...'
                            t = float(line[5:line.index(',', 5)])
                        except ValueError:
                            continue
                        if t < t0 or (first is not None and t >= first):
                            continue
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(r, dict) or not isinstance(r.get('links') or {}, dict):
                            continue
                        i = min(n - 1, int((t - t0) / bin_s))
                        for k, v in (r.get('links') or {}).items():
                            if not k.startswith('sat:') or not isinstance(v, (int, float)):
                                continue
                            cnt.setdefault(k, [0] * n)[i] += 1
                            if v >= 1.0:
                                on.setdefault(k, [0] * n)[i] += 1
                        if r.get('house') is not None:
                            hn[i] += 1
                            house[i] += bool(r['house'])
            except OSError:
                continue
        wires = []
        for k in sorted(cnt):
            b, _, far = k.partition('>')
            if k in labels:                              # from the wires log: its own names
                o = on.get(k, [0] * n)
                wires.append(dict(key=k, board=b, board_name=labels[k][0], far=labels[k][1],
                                  cells=[round(o[i] / cnt[k][i], 2) if cnt[k][i] else None for i in range(n)]))
                continue
            if far == 'hub':
                fname = 'Hub'
            elif far.startswith('r:'):
                fname = self._router_label(far[2:])
            elif far.startswith('sat:'):
                fname = self.board_label(far[4:])
            else:
                fname = self.s.devices.name(far) or far[-8:]
            o = on.get(k, [0] * n)
            wires.append(dict(key=k, board=b, board_name=self.board_label(b[4:]) if b.startswith('sat:') else 'Hub',
                              far=fname, cells=[round(o[i] / cnt[k][i], 2) if cnt[k][i] else None for i in range(n)]))
        seen = {}
        for w in wires:                                  # two Sonos: 'Sonos ·b0' and 'Sonos ·74', only where names repeat
            seen.setdefault((w['board'], w['far']), []).append(w)
        for same in seen.values():
            if len(same) > 1:
                for w in same:
                    w['far'] += f" ·{w['key'][-5:].replace(':', '')}"
        out = dict(t0=r2(t0), bin=bin_s, n=n, wires=wires,
                   house=[round(house[i] / hn[i], 2) if hn[i] else None for i in range(n)])
        self._wh_cache = (hours, time.time(), out)
        return out

    def _router_label(self, mac):
        """A router by its address: your nickname, else the hub's 'Router N' when
        the hub watches it, else 'Router <last digits>'."""
        mac = mac.lower()
        for i, m in self.s.nodes.items():
            if 0 <= i < MAX_APS and m and m.lower() == mac:
                return self._router_name(i)
        return self.cfg['router_names'].get(mac) or f'Router {mac[-5:]}'

    def _router_name(self, idx):
        """A router's name for every page: your nickname for its BSSID, else
        'Router N' (N = its node + 1). Used by Devices.link_label."""
        mac = self.s.nodes.get(idx)
        nick = self.cfg['router_names'].get(mac.lower()) if mac else None
        return nick or f"Router {idx + 1}"

    def _routers(self):
        """The routers (access points) the board learned: name, network,
        channel, signal, ACK rate, and the devices that talk through each."""
        s, dv = self.s, self.s.devices
        ssid_of = {b.lower(): n for n, aps in s.net_aps.items() for b, _c, _r in aps}
        net = s.network[1] if s.network and s.network[0] != 'none' else ''
        on = {}
        for r in dv.rows():
            if 0 <= r['ap'] < MAX_APS and r['status'] != 'gone':
                on.setdefault(r['ap'], []).append(dict(mac=r['mac'], name=r['name'], poked=r['poked']))
        out = []
        for idx, mac in sorted(s.nodes.items()):
            if not 0 <= idx < MAX_APS:
                continue
            g = dv.gate.get(idx)
            rssi = s.rssi.get((idx, 1)) or (g['rssi'] if g else None)
            out.append(dict(idx=int(idx), bssid=mac, name=self._router_name(idx),
                            nick=self.cfg['router_names'].get(mac.lower(), ''),
                            network=ssid_of.get(mac.lower(), net), ch=s.channel[0] if s.channel else None,
                            rssi=rssi, rate=round(s.rate((idx, 1))), state=g['state'] if g else None,
                            devices=on.get(idx, [])))
        return out

    def _gates(self):
        """Each poked link's gating state from the board's GATE lines."""
        dv = self.s.devices
        return [dict(node=i, label=dv.link_label(i), ap=i < MAX_APS, rssi=g['rssi'],
                     answered=g['yield_pct'], sent=g['sent'], state=g['state'])
                for i, g in sorted(dv.gate.items())]

    def _thresholds(self):
        c, det = self.s.det.c, self.s.det
        return dict(on_short=r2(c['on_short']), off_short=r2(c['off_short']),
                    on_long=r2(c['on_long']), off_long=r2(c['off_long']),
                    short_gate=r2(c['short_gate']), floor=det.floor, phase=det.phase,
                    sens=self.s.sens, sens_range=list(SENS_RANGE))

    def _header(self, br=None, dop=None):
        s, det = self.s, self.s.det
        status = s.source_status()
        if status:
            word, col, detail = status
            badge = dict(word=word, color=col, sub=detail)
        elif det.floor <= 0:
            badge = dict(word='CALIBRATING', color=CAL_C, sub='measuring the quiet level: keep still')
        else:
            head, sub = self._meaning()          # the verdict stays the board's
            # the word follows the headline: a detector over its threshold on a weak link opens
            # no motion period (not counted), so it must not read MOTION over "All quiet"
            moving = bool(det.motion and s.hist_motion and s.hist_motion[-1][1] is None)
            if det.motion and not moving:
                sub += ' · the router link is weak: what it sees is not counted'
            badge = dict(word='MOTION' if moving else 'STILL', head=head,
                         color=MOTION_C if moving else STILL_C, sub=sub, hub=moving)
            hm, hby = self.house_now
            others = [self.board_label(b) for b in hby if b != 'board']
            if hm and others and not moving:     # another board sees what the hub doesn't
                badge = dict(word='MOTION', head=f"Motion at {', '.join(others)}", color=MOTION_C,
                             sub="seen by another board; the hub's own links are still", hub=False)
            if self.sats:                        # several boards: the same steadied states as the board cards
                badge = self._house_badge(moving) or badge
            lw = s.link_health()[0]
            if lw in ('WEAK', 'POOR', 'NO SIGNAL') and badge['word'] == 'STILL':
                # a weak router link can't say still: it is noisy and its motion isn't counted
                if self.sats:                    # the other boards still judge: the house verdict stands
                    badge = dict(badge, sub=' · '.join(filter(None, [badge.get('sub'), "the hub's router link is weak: unsure there"])))
                else:
                    badge = dict(badge, word='UNSURE', head='Link weak: unsure', color=BRIEF_C,
                                 sub="the router link is too weak to say still (what it sees isn't counted)")
        hw, hc, hd = s.link_health()
        tiles = {}
        r = (br or s.br).last
        if r is None:
            tiles['breathing'] = ('…', DIM, 'collecting 40 s')
        elif r['level'] == 'none':
            tiles['breathing'] = ('—', DIM, 'none found')
        else:
            tiles['breathing'] = (f"{r['rate']:.0f}/min",
                                  STILL_C if r['level'] == 'clear' else BRIEF_C,
                                  f"{r['level']} · last 40 s")
        d = s.doppler_reading(dop)
        if d is None:
            tiles['doppler'] = ('…', DIM, 'collecting')
        elif not d:
            tiles['doppler'] = ('—', DIM, 'nothing moving')
        elif d.get('scan'):
            tiles['doppler'] = ('scan', SCAN_C, 'router scanning (ignored)')
        elif d['step']:
            tiles['doppler'] = (f"{d['f']:.1f} Hz", BRIEF_C, 'step-like: router?')
        else:
            tiles['doppler'] = (f"{d['f']:.1f} Hz", FG, f"~{d['speed']:.2f} m/s")
        src = 'board' if det.external else 'PC'
        tiles['quiet'] = ((f"{det.floor:.4f}", FG, f"{det.phase} · from {src}") if det.floor > 0
                          else ('measuring', CAL_C, 'keep still'))
        if status:
            tiles = {k: (v, DIM, sub) for k, (v, _c, sub) in tiles.items()}
        recent = self._recent()
        n_long, n_brief = s.session_counts()
        dv = s.devices
        return dict(badge=badge, stale=bool(status), activity=None if status else self._activity(),
                    now=r2(s.last_wall or time.time()),
                    link=dict(word=hw, color=hc, detail=hd),
                    tiles={k: dict(value=v, color=c, detail=t) for k, (v, c, t) in tiles.items()},
                    recent=recent, board={None: 'n/a', True: 'motion', False: 'still'}[s.board_motion],
                    counts=dict(motion=n_long, brief=n_brief, scans=len(s.hist_scans)),
                    devices=f"{len(dv.devs)} heard · poking {len(dv.poking)}/{dv.slots} ({dv.mode})",
                    log=self.log_name, board_connected=bool(self.send),
                    alerting=[s.devices.link_label(x) for x in self._alerting()] if self.send else [],
                    light=dict(self.light.view(), live=bool(self.send) or self.demo),
                    notify=dict(self.notify.view(), live=bool(self.send) or self.demo),
                    out=dict(self.out or {}, pin=self.out_pin, known=self.out is not None))

    def _score(self, t0, t1, win):
        s, det = self.s, self.s.det
        series = []
        for key in sorted(set(s.arrivals) | set(s.scores)):
            pts = s.scores.get(key)
            if not pts or key[0] >= MAX_APS:     # device links: see the Links card
                continue
            t, v = np.array(pts).T
            keep = t >= t0
            if not keep.any():
                continue
            t, v = thin(t[keep], v[keep], 700)
            series.append(dict(label=s.label(key), color=COLORS[(key[0] * 2 + key[1]) % len(COLORS)],
                               dash='solid' if key[1] else 'dash',
                               t=[r2(s.wall(x)) for x in t], v=[r2(x) for x in v]))
        long_ = None
        if s.long:
            t, v = np.array(s.long).T
            keep = t >= t0
            if keep.any():
                t, v = thin(t[keep], v[keep], 700)
                long_ = dict(t=[r2(s.wall(x)) for x in t], v=[r2(x) for x in v])

        def spans(lst, end):
            return [[r2(s.wall(max(a, t0))), r2(s.wall(b if b is not None else end))]
                    for a, b in lst if (b if b is not None else end) >= t0]
        return dict(series=series, long=long_, gap=max(0.5, win / 600),
                    on_s=r2(det.c['on_short']), on_l=r2(det.c['on_long']),
                    calibrating=det.floor <= 0,
                    motion=spans(s.motion_spans, t1), cal=spans(s.cal_spans, t1),
                    scans=spans(s.scan_spans, t1),
                    hops=[r2(s.wall(h)) for h in s.hops if h >= t0],
                    board=[[r2(s.wall(t)), bool(m)] for t, m in s.board_states if t >= t0])

    def _doppler(self, t0, t1, dop=None, s=None):
        s = s or self.s
        dop = dop or s.dop
        rows = [r for r in dop.rows if r[0] >= t0]
        if len(rows) < 2 or dop.base is None:
            return None
        ts = np.array([r[0] for r in rows])
        m = np.array([r[1] for r in rows])
        db = 10 * np.log10(np.maximum(m, 1e-12) / np.maximum(dop.base, 1e-12)[None, :])
        db = np.clip(db, 0, 20)
        k = int(np.ceil(len(ts) / 240))         # at most ~240 columns, each bin's peak
        if k > 1:
            n = len(ts) // k * k
            ts = ts[:n:k]
            db = db[:n].reshape(-1, k, db.shape[1]).max(1)
        return dict(t=[r2(s.wall(x)) for x in ts], fmax=float(FREQS[-1]), low=LOW_HZ,
                    step=r2((ts[1] - ts[0]) if len(ts) > 1 else 0.25),
                    db=np.rint(db).astype(int).tolist())

    def _timeline(self):
        s = self.s
        end = s.last_wall or time.time()
        start = s.hist_t[0] if s.hist_t else end - 60
        start = min(start, end - 60)
        out = dict(start=r2(start), end=r2(end), on_s=r2(s.det.c['on_short']),
                   on_l=r2(s.det.c['on_long']))
        if s.hist_t:
            t = np.array(s.hist_t, float) + 0.5
            tt, vs = thin(t, np.array(s.hist_s), 1200)
            _, vl = thin(t, np.array(s.hist_l), 1200)
            out.update(t=[r2(x) for x in tt], s=[r2(x) for x in vs], l=[r2(x) for x in vl])
        out['motion'] = [[r2(a), r2(b if b is not None else end),
                          ((b if b is not None else end) - a) < BRIEF_S] for a, b in s.hist_motion]
        out['cal'] = [[r2(a), r2(b if b is not None else end)] for a, b in s.hist_cal]
        out['scans'] = [r2(a) for a, _b in s.hist_scans]
        return out

    def _links(self, t0, t1):
        """One row per ACK link: rate, signal, its own motion verdict and scores
        against its own quiet level, when it saw motion in [t0, t1], and its
        own breathing / Doppler."""
        s = self.s
        out = []
        for src in sorted(self.links):
            key, ln = (src, 1), self.links[src]
            md = ln['md']
            pts = [p for p in md.scores if p[0] >= s.now - SPARK_S]
            if not pts and not s.scores.get(key):    # nothing from it in the whole window
                continue
            f = md.det.floor                     # its own quiet level (0 while calibrating)
            # its own scores (not State.scores: those are in units of the board's quiet level)
            t, v = np.array(pts).T if pts else (np.zeros(0), np.zeros(0))
            q = f if f > 0 else max(float(np.percentile(v, 10)), 1e-6) if pts else 1.0
            tt, vv = thin(t, v / q, 150)
            now_us = int(s.now * 1e6)
            ms, ml = md.det.max_scores(now_us)   # None once its data is stale
            state = md.state(now_us)
            judged = f > 0 and state in ('motion', 'still')
            short = ms / f if ms is not None and judged else None
            long_ = ml / f if ml is not None and judged else None

            def clip(spans):
                return [[r2(s.wall(max(a, t0))), r2(s.wall(min(b if b is not None else t1, t1)))]
                        for a, b in spans if (b is None or b >= t0) and a <= t1]
            row = dict(src=key[0], label=s.devices.link_label(key[0]), ap=key[0] < MAX_APS,
                       rate=round(s.rate(key)), rssi=s.rssi.get(key, 0), state=state,
                       activity=r2(short or 0.0), long=r2(long_), moving=state == 'motion',
                       spans=clip(md.spans), weak=clip(md.weak_spans),
                       spark=dict(t=[r2(s.wall(x)) for x in tt], v=[r2(x) for x in vv]),
                       breathing=None, doppler=None)
            b = ln['br'].last
            row['breathing'] = None if b is None else dict(rate=r2(b['rate']), level=b['level'])
            d = s.doppler_reading(ln['dop'])
            row['doppler'] = None if d is None else (
                {} if not d else dict(f=r2(d['f']), scan=bool(d.get('scan')), step=bool(d.get('step'))))
            out.append(row)
        return out

    def _board_spans(self, t0, t1):
        """The board's own verdict (router link) as motion spans in [t0, t1]."""
        s = self.s
        spans, start = [], None
        # The board reports changes only (older ones are dropped): the state
        # before the first change kept is its opposite, or with none kept, the
        # current verdict
        before = (not s.board_states[0][1]) if s.board_states else bool(s.board_motion)
        if before:
            start = -float('inf')
        for t, m in s.board_states:
            if m and start is None:
                start = t
            elif not m and start is not None:
                if t >= t0:
                    spans.append([r2(s.wall(max(start, t0))), r2(s.wall(min(t, t1)))])
                start = None
        if start is not None:
            spans.append([r2(s.wall(max(start, t0))), r2(s.wall(t1))])
        return spans

    def _devices(self):
        dv = self.s.devices
        rows = []
        for r in dv.rows():
            rows.append(dict(mac=r['mac'], name=r['name'], rssi=r['rssi'], tx=r['tx'],
                             rate=round(r['rate'] * 60), heard=fmt_age(r['heard']) + ' ago',
                             why=r['why'], link=r['link'], poked=r['poked'], picked=r['picked'],
                             status=r['status'], ap=r['ap'], router=r['router'],
                             board=r['board']))
        return dict(mode=dv.mode, modes=list(MODES), rows=rows, max=max(dv.slots, dv.picks_max),
                    poking=len(dv.poking), seen=dv.board_seen)

    def _network(self):
        how, name = self.s.network or ('?', '')
        return dict(how=how, name=name, state=self.s.nets_state, ap_list=self.s.ap_list,
                    channel=self.s.channel[0] if self.s.channel else None,
                    nets=[dict(name=n, ch=ch, rssi=rssi,
                               aps=[dict(bssid=b, ch=c, rssi=r) for b, c, r in self.s.net_aps.get(n, [])])
                          for n, ch, rssi in self.s.nets])

    def _details(self):
        s, det = self.s, self.s.det
        live = [k for k in sorted(set(s.arrivals) | set(s.scores)) if s.rate(k) > 0]
        out = dict(channel=list(s.channel) if s.channel else None, phase=det.phase, why=det.why,
                   floor=det.floor, streams=[dict(label=s.label(k), rate=s.rate(k),
                                                  rssi=s.rssi.get(k, 0)) for k in live])
        if s.stats:
            out['stats'] = {k: v for k, v in s.stats.items() if isinstance(v, (int, float))}
        return out


def _router_nick(v):
    """A router nickname: 1-24 printable characters, no surrounding spaces."""
    return (isinstance(v, str) and 0 < len(v) <= ROUTER_NAME_MAX and v == v.strip()
            and not any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in v))


def _num(v, lo=-1e6, hi=1e6):
    """A finite number in [lo, hi], else ValueError (booleans aren't numbers here)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError('bad number in the map')
    return float(v)


def _text(v, n=64):
    if not isinstance(v, str) or len(v) > n or any(ord(c) < 0x20 for c in v):
        raise ValueError('bad text in the map')
    return v


def aim_boards(m):
    """Every board's arrow towards the router: the one in the watched zone (placed by you first, else
    the nearest to the hub). Set here, never dragged, so it follows when the router or a board moves.
    Without such a router the arrows stay as they are. On the walk check's taps (2026-12-31) arrows
    towards the router placed people 0.37 m closer than away from it, and as well as no arrows."""
    z = next((z for z in m.get('zones', []) if z.get('watch') and 'w' in z), None)
    at = lambda n: n['fit'] if n.get('fit') and not n.get('placed') else (n['x'], n['y'])
    rs = [n for n in m.get('nodes', []) if n['key'].startswith('r:') and z and in_zone(z, *at(n))]
    if not rs:
        return m
    rx, ry = at(min(rs, key=lambda n: (not n.get('placed'), math.hypot(*at(n)))))
    aim = lambda x, y: round(math.atan2(ry - y, rx - x), 3)
    m['hub_facing'] = aim(0.0, 0.0)
    for n in m['nodes']:
        if n['key'].startswith('sat:'):
            n['facing'] = aim(n['x'], n['y'])
    return m


def clean_map(m):
    """The Map page's layout, checked: only known keys, finite numbers, short
    strings. Positions are metres from the board. Raises ValueError."""
    if not isinstance(m, dict):
        raise ValueError('the map must be an object')
    out = {}
    if 'unit' in m:
        if m['unit'] not in MAP_UNITS:
            raise ValueError('bad unit')
        out['unit'] = m['unit']
    if 'env' in m:
        if m['env'] not in MAP_ENVS:
            raise ValueError('bad environment')
        out['env'] = m['env']
    if 'view' in m:
        v = m['view']
        if not isinstance(v, dict):
            raise ValueError('bad view')
        out['view'] = dict(x=_num(v.get('x')), y=_num(v.get('y')), s=_num(v.get('s'), 0.01, 1e5))
        if v.get('w') is not None and v.get('h') is not None:   # the map's size when it was set: another
            out['view'].update(w=_num(v['w'], 50, 1e4), h=_num(v['h'], 50, 1e4))   # screen shows the same area
    if 'hub_floor' in m:
        out['hub_floor'] = int(_num(m['hub_floor'], 1, 9))
    if 'floor_h' in m:
        out['floor_h'] = _num(m['floor_h'], 2, 6)
    if 'hub_facing' in m:
        out['hub_facing'] = _num(m['hub_facing'], -7, 7)
    if 'nodes' in m:
        nodes = m['nodes']
        if not isinstance(nodes, list) or len(nodes) > MAP_NODES:
            raise ValueError('bad nodes')
        out['nodes'] = []
        for n in nodes:
            if not isinstance(n, dict):
                raise ValueError('bad node')
            c = dict(key=_text(n.get('key')), x=_num(n.get('x'), -10000, 10000), y=_num(n.get('y'), -10000, 10000))
            if 'name' in n:
                c['name'] = _text(n['name'])
            if 'eirp' in n:
                c['eirp'] = _num(n['eirp'], -10, 40)
            if 'placed' in n:
                c['placed'] = bool(n['placed'])
            if n.get('floor'):
                c['floor'] = int(_num(n['floor'], 1, 9))
            if 'facing' in n:                    # radians: where its antenna looks
                c['facing'] = _num(n['facing'], -7, 7)
            h = n.get('hint')                    # a rough spot: [x, y, radius in m]
            if isinstance(h, list) and len(h) == 3:
                c['hint'] = [_num(h[0], -10000, 10000), _num(h[1], -10000, 10000), _num(h[2], 1, 100)]
            f = n.get('fit')                     # the Pi's fitted spot (autofit): [x, y]
            if isinstance(f, list) and len(f) == 2:
                c['fit'] = [_num(f[0], -10000, 10000), _num(f[1], -10000, 10000)]
            au = n.get('auto')                   # the map's estimate of an unplaced end: [a, b, rot] (metres, radians)
            if isinstance(au, list) and len(au) == 3:
                c['auto'] = [_num(au[0], 0, 1000), _num(au[1], 0, 1000), _num(au[2], -7, 7)]
            out['nodes'].append(c)
    if 'track_off' in m:                        # boards left out of the tracking: 'hub' / 'sat:<mac>'
        to = m['track_off']
        if not isinstance(to, list) or len(to) > SAT_MAX + 1 or not all(
                isinstance(k, str) and (k == 'hub' or (k.startswith('sat:') and MAC_RE.fullmatch(k[4:]))) for k in to):
            raise ValueError('bad boards left out of the map')
        out['track_off'] = sorted({k.lower() for k in to})
    if 'zones' in m:                            # areas on the map: who's in them, and what to do then
        zs = m['zones']
        if not isinstance(zs, list) or len(zs) > 16:
            raise ValueError('bad zones')
        out['zones'] = []
        for z in zs:
            if not isinstance(z, dict) or not isinstance(z.get('id'), str) or not re.fullmatch(r'[a-z0-9]{1,12}', z['id']):
                raise ValueError('bad zone')
            c = dict(id=z['id'], name=_text(z.get('name', 'Zone'), 32),
                     notify=bool(z.get('notify', False)), night=bool(z.get('night', False)),
                     light=bool(z.get('light', False)))
            if z.get('near') is not None:            # "near <router or board>": the motion's end, no area
                c['near'] = _text(z['near'], 64)
            else:
                c.update(x=_num(z.get('x'), -10000, 10000), y=_num(z.get('y'), -10000, 10000),
                         w=_num(z.get('w'), 0.3, 1000), h=_num(z.get('h'), 0.3, 1000))
            if z.get('watch') and 'near' not in c:
                c['watch'] = True                    # the watched area: people placed only in here
            if z.get('net') and 'near' not in c:     # whose house it is: the network its routers and devices are on
                c['net'] = _text(z['net'], 32)
            out['zones'].append(c)
    if 'plans' in m:                            # picture layers: where each sits, in metres
        plans = m['plans']
        if not isinstance(plans, list) or len(plans) > len(PLAN_IDS):
            raise ValueError('bad picture layers')
        out['plans'], seen = [], set()
        for p in plans:
            if not isinstance(p, dict) or p.get('id') not in PLAN_IDS or p['id'] in seen:
                raise ValueError('bad picture layer')
            seen.add(p['id'])
            c = dict(id=p['id'], x=_num(p.get('x'), -100000, 100000), y=_num(p.get('y'), -100000, 100000),
                     w=_num(p.get('w'), 0.1, 100000), rot=_num(p.get('rot', 0), -7, 7),
                     opacity=_num(p.get('opacity', 1), 0, 1), hidden=bool(p.get('hidden', False)))
            if 'name' in p:
                c['name'] = _text(p['name'])
            if p.get('north') is True:            # its top edge looks north: the radar's north arrow
                c['north'] = True
            if p.get('scaled') is True:           # its real size was set: lining it up keeps it
                c['scaled'] = True
            if p.get('credit'):                   # whose picture it is: always shown with it
                c['credit'] = _text(p['credit'], 120)
            out['plans'].append(c)
    return out


def sample_profile(secs, every=0.005):
    """Sample every thread's stack for secs: the functions most often running
    (self) and most often on the stack (total), as % of samples."""
    import collections
    me = threading.get_ident()
    own, tot, n = collections.Counter(), collections.Counter(), 0
    end = time.monotonic() + secs
    while time.monotonic() < end:
        for tid, fr in sys._current_frames().items():
            if tid == me:
                continue
            seen, top = set(), True
            while fr is not None:
                co = fr.f_code
                k = f"{os.path.basename(co.co_filename)}:{co.co_name}"
                if top:
                    own[k] += 1
                    top = False
                if k not in seen:
                    tot[k] += 1
                    seen.add(k)
                fr = fr.f_back
        n += 1
        time.sleep(every)
    pct = lambda c: [[k, round(100 * v / max(n, 1), 1)] for k, v in c.most_common(40)]
    return dict(samples=n, self=pct(own), total=pct(tot))


def make_handler(dash, allowed_hosts):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_a):              # quiet console
            pass

        def _host_ok(self):
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0].strip('[]').lower()
            return host in allowed_hosts

        def _reply(self, code, body, ctype='application/json'):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._host_ok():
                return self._reply(403, {'error': 'host not allowed'})
            u = urlparse(self.path)
            if u.path in STATIC:
                name, ctype = STATIC[u.path]
                with open(os.path.join(HERE, 'web', name), 'rb') as f:
                    return self._reply(200, f.read(), ctype)
            if u.path == '/events':
                return self._events(parse_qs(u.query))
            if u.path.startswith('/api/'):          # data endpoints: same rules as commands
                if self.headers.get('X-Ackwave') != '1':
                    return self._reply(403, {'error': 'missing X-Ackwave header'})
                if u.path == '/api/stats':
                    return self._reply(200, dash.stats())
                if u.path == '/api/wires':
                    try:
                        hours = float(parse_qs(u.query).get('hours', ['24'])[0])
                    except ValueError:
                        hours = 24.0
                    return self._reply(200, dash.wire_history(hours))
                if u.path == '/api/sensors':
                    try:
                        hours = min(24 * 14, max(0.1, float(parse_qs(u.query).get('hours', ['24'])[0])))
                    except ValueError:
                        hours = 24.0
                    with dash.lock:                       # a snapshot; the files are read outside the lock
                        now_v = dash.sensorlog.view(time.time())['now']
                    return self._reply(200, dict(log=dash.sensorlog.history(hours), now=now_v))
                if u.path == '/api/graphs':              # the Live charts: any board's history, or all boards'
                    q = parse_qs(u.query)
                    try:
                        win = float(q.get('win', ['120'])[0])
                        win = min(max(win, 10.0), graphs.DAY_S) if math.isfinite(win) else 120.0
                    except ValueError:
                        win = 120.0
                    n = q.get('n', [''])[0]             # the points the page has room for
                    got = dash.graphs_view(q.get('key', ['hub'])[0], win, min(max(int(n), 50), 2000) if n.isascii() and n.isdigit() and len(n) < 6 else None)
                    return self._reply(200, got) if got else self._reply(404, {'error': 'no such board'})
                if u.path == '/api/map':
                    return self._reply(200, dash.map_load())
                if u.path == '/api/visits':
                    q = parse_qs(u.query)
                    try:
                        hours = float(q.get('hours', ['24'])[0])
                    except ValueError:
                        hours = 24.0
                    return self._reply(200, dash.visits(hours, q.get('all', ['0'])[0] == '1'))
                if u.path == '/api/activities':
                    q = parse_qs(u.query)
                    try:
                        hours = float(q.get('hours', ['24'])[0])
                    except ValueError:
                        hours = 24.0
                    return self._reply(200, dash.act_history(hours, q.get('main', ['0'])[0] == '1', q.get('all', ['0'])[0] == '1'))
                if u.path == '/api/hotspots':
                    return self._reply(200, dash.hotspots(parse_qs(u.query).get('hours', ['24'])[0]))
                if u.path == '/api/insights':
                    return self._reply(200, dash.insights_view(parse_qs(u.query).get('try', [None])[0]))
                if u.path == '/api/walks':
                    return self._reply(200, dash.walks())
                if u.path == '/api/snaps':
                    return self._reply(200, dict(snaps=list(dash.snaps)))
                if u.path == '/api/plan':
                    got = dash.plan_load(parse_qs(u.query).get('id', [''])[0])
                    if not got:
                        return self._reply(404, {'error': 'no picture'})
                    return self._reply(200, got[0], got[1])
                if u.path == '/api/profile':            # where the CPU goes: sampled stacks, all threads
                    try:
                        secs = min(60.0, max(1.0, float(parse_qs(u.query).get('s', ['10'])[0])))
                    except ValueError:
                        secs = 10.0
                    return self._reply(200, sample_profile(secs))
                if u.path == '/api/timeline':
                    try:
                        hours = float(parse_qs(u.query).get('hours', ['24'])[0])
                    except ValueError:
                        hours = 24.0
                    return self._reply(200, dash.timeline_range(hours))
                return self._reply(404, {'error': 'not found'})
            if u.path == '/snapshot':                # one-off (screenshots, debugging)
                q = parse_qs(u.query)
                win, link, abo = self._win(q), self._link(q), q.get('abo', [None])[0]
                return self._reply(200, {'fast': dash.fast(win, link, abo), 'slow': dash.slow(win, link, abo),
                                         'debug': dash.debug(win)})
            self._reply(404, {'error': 'not found'})

        @staticmethod
        def _win(q):
            try:
                win = float(q.get('win', [WINDOWS[0]])[0])
            except ValueError:
                win = WINDOWS[0]
            return min(max(win, 10.0), WINDOWS[-1])

        @staticmethod
        def _link(q):
            try:
                return int(q['link'][0]) if 'link' in q else None
            except ValueError:
                return None

        def _events(self, q):
            win, link, abo = self._win(q), self._link(q), q.get('abo', [None])[0]
            lite = q.get('lite', ['0'])[0] == '1'         # the simple app
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            next_slow = next_debug = 0.0
            dash.pages += 1
            try:
                while True:
                    now = time.monotonic()
                    msgs = [('fast', dash.fast(win, link, abo, lite))]
                    if now >= next_slow:
                        next_slow = now + SLOW_S
                        try:
                            msgs.append(('slow', dash.slow(win, link, abo, lite)))
                        except Exception as e:        # one broken part must not stop the page
                            if not getattr(dash, '_slow_err', None):
                                import traceback
                                traceback.print_exc()
                            dash._slow_err = repr(e)
                    if now >= next_debug and not lite:
                        msgs.append(('debug', dash.debug(win)))
                        next_debug = now + DEBUG_S
                    for ev, data in msgs:
                        self.wfile.write(f"event: {ev}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(FAST_S)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                dash.pages -= 1

        def do_POST(self):
            if not self._host_ok():
                return self._reply(403, {'ok': False, 'msg': 'host not allowed'})
            origin = self.headers.get('Origin')
            host = self.headers.get('Host', '')
            if self.headers.get('X-Ackwave') != '1' or (origin and urlparse(origin).netloc != host):
                return self._reply(403, {'ok': False, 'msg': 'cross-site request refused'})
            path = urlparse(self.path).path
            if path == '/api/map':
                try:
                    n = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    return self._reply(400, {'ok': False, 'msg': 'bad request'})
                if n > MAP_MAX:
                    self.close_connection = True
                    left = min(n, 16 * MAP_MAX)          # read it away so the reply gets through
                    while left > 0:
                        got = self.rfile.read(min(left, 65536))
                        if not got:
                            break
                        left -= len(got)
                    return self._reply(413, {'ok': False, 'msg': 'map too big'})
                try:
                    m = json.loads(self.rfile.read(n) or b'{}')
                except ValueError:
                    return self._reply(400, {'ok': False, 'msg': 'bad request'})
                ok, msg = dash.map_save(m, who=self.headers.get('User-Agent') or '')
                return self._reply(200 if ok else 400, dict(ok=ok, msg=msg, map=dash.map_load() if ok else None))
            if path == '/api/plan':                   # a map picture: raw bytes, empty = remove
                try:
                    n = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    return self._reply(400, {'ok': False, 'msg': 'bad request'})
                if n > PLAN_MAX:
                    self.close_connection = True      # don't read 12+ MB just to refuse it
                    return self._reply(413, {'ok': False, 'msg': 'picture too big (12 MB at most)'})
                ok, msg = dash.plan_save(parse_qs(urlparse(self.path).query).get('id', [''])[0],
                                         self.rfile.read(n) if n else b'')
                return self._reply(200 if ok else 400, {'ok': ok, 'msg': msg})
            if path != '/cmd':
                return self._reply(404, {'ok': False, 'msg': 'not found'})
            try:
                n = int(self.headers.get('Content-Length') or 0)
                c = json.loads(self.rfile.read(min(n, 32768)) or b'{}')   # 12 rules with many boards pass 4 KB
                if not isinstance(c, dict):
                    raise ValueError
            except ValueError:
                return self._reply(400, {'ok': False, 'msg': 'bad request'})
            ok, msg = dash.command(c)
            self._reply(200 if ok else 400, {'ok': ok, 'msg': msg})
    return Handler


INGRESS_PROXY = '172.30.32.2'   # Home Assistant's ingress proxy, the only client in --ingress mode


def serve(dash, host='127.0.0.1', port=8765, only_from=None):
    """Start the HTTP server in a thread; returns it (server.server_address has the port).
    only_from: a client address; every other client is refused (Home Assistant ingress)."""
    if only_from:                                # behind HA's proxy: it sends HA's own Host
        srv = ThreadingHTTPServer(('0.0.0.0', port), make_handler(dash, set()))
        srv.daemon_threads = True
        srv.RequestHandlerClass._host_ok = lambda self: self.client_address[0] == only_from
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv
    allowed = {'localhost', '127.0.0.1', '::1'}
    if host not in ('127.0.0.1', 'localhost', '::1'):
        import socket
        allowed |= {host, socket.gethostname().lower()}
        try:
            allowed |= {socket.gethostbyname(socket.gethostname())}
        except OSError:
            pass
        if host in ('0.0.0.0', '::'):
            allowed.add('*')
    srv = ThreadingHTTPServer((host, port), make_handler(dash, allowed))
    srv.daemon_threads = True
    if '*' in allowed:                           # LAN mode: any Host the user types
        srv.RequestHandlerClass._host_ok = lambda self: True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class LagQueue(queue.Queue):
    """The readers' lines for the pump. If the dashboard falls behind (a busy
    Pi), CSI lines past LIMIT waiting are dropped instead of piling up (memory,
    a live view minutes late); every other line (states, commands, reports)
    always gets through."""
    LIMIT = 4000                                 # ~20 s of CSI from one board

    def __init__(self):
        super().__init__()
        self.dropped = self.n_in = 0

    def put(self, item, block=True, timeout=None):
        self.n_in += 1
        line = item[1] if isinstance(item, tuple) else item
        if isinstance(line, str) and self.qsize() > self.LIMIT:
            body = line[19:] if line.startswith('@') else line      # '@<mac>,' tagged: another board's
            if body.startswith('CSI,'):
                self.dropped += 1
                return
        super().put(item, block, timeout)


def pump(dash, q):
    """Feed lines from the reader thread into the dashboard until input ends."""
    s = dash.s
    while True:
        line = q.get()
        if line is None:
            with dash.lock:
                s.ended = s.lost is None
            return
        if line.startswith('#ERR'):
            print(line[1:], file=sys.stderr, flush=True)
            with dash.lock:
                s.lost = line[5:].strip() or 'connection lost'
                dash.lost_since = dash.lost_since or time.monotonic()
            continue
        if line.startswith('#OK'):               # the port is back (SerialSource)
            print('Board reconnected', flush=True)
            with dash.lock:
                s.lost, dash.lost_since = None, None
            continue
        try:
            if line.startswith('@'):             # another board, in a tagged stream
                mac, body = split_tag(line)
                if mac:
                    dash.feed_other(mac, body)
                    continue
            dash.feed(line)
        except Exception as e:                   # one odd line must not stop the dashboard
            print(f"skipped a line ({e})", file=sys.stderr)


def reader_src(i, lines, q):
    """One port of several: (port index, line) into the queue."""
    try:
        for line in lines:
            if line:                             # '#ERR' / '#OK' too: the port went away / came back
                q.put((i, line))
    except Exception as e:                       # unplugged etc.
        q.put((i, f"#ERR {e}"))
    q.put((i, None))


def pump_multi(dash, q, n):
    """Lines from several ports until they all end."""
    open_ = n
    while open_:
        i, line = q.get()
        if line is None:
            open_ -= 1
            continue
        if line.startswith('#ERR'):
            print(f"port {i + 1}: {line[1:]}", file=sys.stderr, flush=True)
            if dash.src_board.get(i) == dash.primary:
                with dash.lock:
                    dash.s.lost = line[5:].strip() or 'connection lost'
                    dash.lost_since = dash.lost_since or time.monotonic()
            continue
        if line.startswith('#OK'):
            print(f"port {i + 1}: reconnected", flush=True)
            if dash.src_board.get(i) == dash.primary:
                with dash.lock:
                    dash.s.lost, dash.lost_since = None, None
            continue
        try:
            dash.feed_src(i, line)
        except Exception as e:
            print(f"skipped a line ({e})", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('source', nargs='+', help="serial port(s) (/dev/ttyACM0, COM5), or '-' for stdin; "
                    "several ports: one board each, the hub (saved) is the primary")
    ap.add_argument('--baud', type=int, default=921600)
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--host', default='127.0.0.1',
                    help='127.0.0.1 = this PC only (default); 0.0.0.0 = whole LAN')
    ap.add_argument('--open', action='store_true', help='open it in the browser')
    ap.add_argument('--ingress', action='store_true',
                    help=f"Home Assistant add-on: answer only HA's ingress proxy ({INGRESS_PROXY})")
    ap.add_argument('--no-log', action='store_true', help="don't log to sessions/")
    ap.add_argument('--no-raw', action='store_true', help="log events only, not every board line (small disks)")
    ap.add_argument('--demo', action='store_true', help='demo data: a simulated light, nothing switched for real')
    ap.add_argument('--give-up', type=float, default=0, metavar='S',
                    help="exit (code 1) when the hub's port has been gone S seconds, so a supervisor "
                         "restarts it (the Home Assistant add-on: 60); 0 = keep waiting")
    ap.add_argument('--secret-file', help="keep the boards' secret in this file instead of the settings file in --out")
    ap.add_argument('--out', default=os.path.join(os.path.dirname(HERE), 'sessions'), help='log folder')
    a = ap.parse_args()

    state = State(WINDOWS[-1])
    multi = len(a.source) > 1
    if multi and '-' in a.source:
        ap.error("'-' (stdin) can't be mixed with ports: tag its lines '@<mac>,' instead")
    log = awake = None
    if a.source[0] != '-' and not a.no_log:
        from record import SessionLog, keep_awake
        log = SessionLog(a.out, raw=not a.no_raw)
        awake = keep_awake('sleep')
        print(f"Logging to {log.ev_path}")
    prefs = os.path.join(a.out, 'devices.json')
    mode, picks = Devices.load_prefs(prefs)
    oui = Oui()
    state.devices = Devices(oui=oui, mode=mode, manual=picks)

    def say_oui():                               # once: which maker list names the devices
        oui.ready.wait()
        print(f"Device makers: {len(oui.table)} prefixes from {oui.source}" if oui.table else
              "Device makers: no list found (install ieee-data or arp-scan): devices show as 'unknown'",
              flush=True)
    threading.Thread(target=say_oui, daemon=True).start()
    opened = [open_port(src, a.baud, reconnect=True) for src in a.source]
    lines, send = opened[0]
    state.live = send is not None
    dash = Dashboard(state, send, os.path.basename(log.ev_path) if log else None, prefs,
                     os.path.join(a.out, 'dashboard.json'), sessions_dir=a.out, demo=a.demo, secret_file=a.secret_file,
                     # the demo's folder is wiped every run: keep the starter set beside it
                     prior_path=os.path.join(os.path.dirname(os.path.abspath(a.out)) if a.demo else a.out,
                                             'espectre_prior.json'))
    if dash.cfg.get('act_prior', True) and not dash.prior and dash.prior_build():
        print('Building the activity starter set from the ESPectre dataset in the background (once, ~45 MB)')
    q = LagQueue()
    if multi:
        dash.set_sources([sd for _l, sd in opened], log)
        for i, (ls, _sd) in enumerate(opened):
            threading.Thread(target=reader_src, args=(i, ls, q), daemon=True).start()
        print(f"{len(opened)} boards: the hub (saved) is the primary; the others are watched")
    else:
        threading.Thread(target=reader, args=(lines, q, log), daemon=True).start()
    srv = serve(dash, a.host, a.port, only_from=INGRESS_PROXY if a.ingress else None)

    def ticker():
        said, said_at, looked = 0, 0.0, -1e9

        def look():                              # why it can't keep up, in the log
            n = q.n_in
            t = time.monotonic()
            got = busy.sample()
            print(f"{busy.words(got)} ({(q.n_in - n) / (time.monotonic() - t):.0f} lines/s in, {q.qsize()} waiting, "
                  f"{dash.pages} page(s) open)", flush=True)
        while True:
            time.sleep(1.0)
            if q.qsize() > q.LIMIT // 4 and time.monotonic() - looked > 600:
                looked = time.monotonic()
                threading.Thread(target=look, daemon=True, name='busy').start()
            if q.dropped > said and time.monotonic() - said_at > 60:
                print(f"Falling behind: skipped {q.dropped - said} CSI lines to keep up "
                      f"({q.qsize()} waiting)", flush=True)
                said, said_at = q.dropped, time.monotonic()
            try:
                dash.tick()
            except Exception as e:               # the light and EXT must keep running
                print(f"tick failed ({e})", file=sys.stderr)
    threading.Thread(target=ticker, daemon=True).start()
    gave_up = []

    def watch_port():                            # the hub's port gone too long: exit, be restarted
        import _thread
        while True:
            time.sleep(2.0)
            since = dash.lost_since
            if since is not None and time.monotonic() - since > a.give_up:
                print(f"The board has been gone {a.give_up:g} s: exiting so it is restarted", flush=True)
                gave_up.append(1)
                _thread.interrupt_main()
                return
    if a.give_up > 0:
        threading.Thread(target=watch_port, daemon=True).start()
    # Docker / Home Assistant stop with SIGTERM: leave like Ctrl+C, so the logs close cleanly
    def on_term(*_a):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    url = f"http://localhost:{srv.server_address[1]}"
    print(f"Dashboard: {url}   (Ctrl+C to stop)")
    if a.host not in ('127.0.0.1', 'localhost', '::1'):
        print(f"  Open to the network on {a.host}: anyone there can view it and send commands.")
    else:
        print(f"  From a phone: ssh -L {a.port}:localhost:{a.port} <you>@<this-pc>, "
              f"then open {url} on the phone.")
    if a.open:
        import webbrowser
        webbrowser.open(url)
    try:
        if multi:
            pump_multi(dash, q, len(opened))
        else:
            pump(dash, q)
        print("Input ended; the dashboard stays up until Ctrl+C.")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        if log:
            log.close()
        if awake:
            from record import release
            release(awake)
    if gave_up:
        sys.exit(1)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
