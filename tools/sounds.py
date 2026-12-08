"""Sounds: a smarter buzzer, all from the Pi (no board needs new firmware).

Every board takes BEEP and GLIDE (play once) and SOUND (its own motion beeps on or
off, saved on it) over the air, so the Pi can:
  - play a sound you pick on the boards you pick when an alert starts, or when a
    named walk is seen ("came up to bed": a chime at the desk board)
  - keep boards' own motion beeps quiet in hours you set (each board, each night)
  - mute every buzzer for a while (an hour, until morning) with one tap

Each sound is ONE command (a beep or a pitch glide), so over the air it never
arrives as half a tune. Volume: the board's own (1-50 %); a sound may ask louder.
"""
import time

# key: (name, line without volume). GLIDE,<ms>,<hz>,<hz2>; BEEP,<ms>,<hz>
PRESETS = {
    'chime': ('Chime', 'BEEP,150,2700'),
    'low': ('Low chime', 'BEEP,250,1800'),
    'long': ('Long beep', 'BEEP,700,2700'),
    'rising': ('Rising (someone arrives)', 'GLIDE,450,1800,3600'),
    'falling': ('Falling (someone leaves)', 'GLIDE,450,3600,1800'),
    'whoop': ('Whoop', 'GLIDE,900,1500,4200'),
    'siren': ('Siren (3 s)', 'GLIDE,3000,2000,4500'),
}
MAX_TARGETS = 8
LOUD = (0, 5, 15, 30)     # volume choices: 0 = the board's own, else %


def line(sound, vol=0):
    """The command for a preset (None if unknown)."""
    p = PRESETS.get(sound)
    if not p:
        return None
    return p[1] + (f',{int(vol)}' if vol in LOUD and vol else '')


def clean_targets(keys):
    """'hub' / 'sat:<mac>' board keys, at most MAX_TARGETS."""
    out = []
    for k in keys or []:
        if isinstance(k, str) and (k == 'hub' or (k.startswith('sat:') and len(k) == 21)) and k.lower() not in out:
            out.append(k.lower())
    return out[:MAX_TARGETS]


def clean_action(d):
    """{sound, sound_on, sound_vol} from a rule or a named walk: sound None = silent."""
    s = d.get('sound')
    if s not in PRESETS:
        return dict(sound=None, sound_on=[], sound_vol=0)
    v = d.get('sound_vol', 0)
    return dict(sound=s, sound_on=clean_targets(d.get('sound_on')), sound_vol=v if v in LOUD else 0)


def _mins(hhmm):
    try:
        h, m = (int(x) for x in str(hhmm).split(':'))
    except ValueError:
        return None
    return h * 60 + m if 0 <= h < 24 and 0 <= m < 60 else None


def clean_quiet(q):
    """Quiet hours: dict(on, start 'HH:MM', end 'HH:MM', boards [keys] (none = every board),
    alerts: alert and walk sounds quiet too)."""
    q = q if isinstance(q, dict) else {}
    start = q.get('start') if _mins(q.get('start')) is not None else '22:00'
    end = q.get('end') if _mins(q.get('end')) is not None else '07:00'
    return dict(on=bool(q.get('on')), start=start, end=end, boards=clean_targets(q.get('boards')),
                alerts=bool(q.get('alerts')))


def in_quiet(q, t=None):
    """Is t (local time) inside the quiet hours? (They may run over midnight.)"""
    if not q or not q.get('on'):
        return False
    lt = time.localtime(t if t is not None else time.time())
    now, a, b = lt.tm_hour * 60 + lt.tm_min, _mins(q['start']), _mins(q['end'])
    if a is None or b is None or a == b:
        return False
    return a <= now < b if a < b else now >= a or now < b


def until_morning(t=None, hhmm='07:00'):
    """The next hhmm (local) after t, as epoch seconds."""
    t = t if t is not None else time.time()
    lt = time.localtime(t)
    m = _mins(hhmm) or 7 * 60
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, m // 60, m % 60, 0, 0, 0, -1))
    return base if base > t else time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, m // 60, m % 60, 0, 0, 0, -1))


def muted_boards(cfg, boards, t=None):
    """Which boards' own motion beeps should be off now: all while muted (mute_until),
    the quiet-hours boards (none listed = all) in quiet hours."""
    t = t if t is not None else time.time()
    if (cfg.get('mute_until') or 0) > t:
        return set(boards)
    q = cfg.get('quiet')
    if in_quiet(q, t):
        return set(q['boards']) & set(boards) if q['boards'] else set(boards)
    return set()


def alerts_silenced(cfg, t=None):
    """Alert and walk sounds held back: muted, or quiet hours that include them."""
    t = t if t is not None else time.time()
    q = cfg.get('quiet') or {}
    return (cfg.get('mute_until') or 0) > t or (in_quiet(q, t) and q.get('alerts'))
