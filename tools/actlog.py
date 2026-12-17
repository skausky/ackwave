"""The activities the boards recognised, as a log a person reads.

The timeline (timeline.py) keeps every period of every board's activity model. Most are
what the board's state says anyway (empty, still, moving, walking); the interesting ones
are the house's own (sleeping, cooking...) and moments (sitting down). merge() joins a
board's repeats of one activity into one line; attach() puts them in History's stories:
on the story they happened during, or as a story of their own when nothing moved (someone
asleep moves too little for any other line).

Every line carries how far to trust it (activity.py grade): sure, likely or maybe.
"""
JOIN_S = 90.0         # the same activity on the same board again within this: one line
STORY_JOIN_S = 900.0  # ...and as a story of its own, within this
NEAR_S = 30.0         # this close to a story: part of it
BASE_MIN_S = 10.0     # what the board's state says anyway, shorter than this: left out
BLIP_S = 20.0         # a 'maybe' of its own shorter than this: a blip, only when asked for
RANK = {'sure': 2, 'likely': 1, 'maybe': 0}


def merge(spans, gap=JOIN_S):
    """Rows (dicts with t0, t1, board, label, ... live) joined per board and label, newest first.
    s = the time it was really seen, n = how many times."""
    out, last = [], {}
    for r in sorted(spans, key=lambda r: r['t0']):
        cur = last.get((r['board'], r['label']))
        if cur is not None and r['t0'] - cur['t1'] <= gap:
            cur['s'] += max(0.0, r['t1'] - max(r['t0'], cur['t1']))
            cur['t1'] = max(cur['t1'], r['t1'])
            cur['n'] += r.get('n', 1)
            cur['live'] = cur['live'] or r['live']
            continue
        cur = dict(r, s=r.get('s', r['t1'] - r['t0']), n=r.get('n', 1))
        last[(r['board'], r['label'])] = cur
        out.append(cur)
    out.sort(key=lambda r: -r['t0'])
    return out


def _chip(r):
    return dict(label=r['label'], text=r['text'], name=r['name'], grade=r['grade'], s=round(r['s']), t0=r['t0'], n=r['n'],
                live=r['live'])


def attach(stories, rows, show_all=False):
    """History's stories (visits.build, newest first) with the activities in them: story['acts'],
    the longest first. Those with no story near them become stories (kind 'act'). Returns the
    new list, newest first."""
    alone = []
    for v in stories:
        v['acts'] = []
    for r in rows:
        best, most = None, 0.0
        for v in stories:
            over = min(v['t1'], r['t1']) - max(v['t0'], r['t0'])
            if over >= -NEAR_S and (best is None or over > most):
                best, most = v, over
        # a long one (a night's sleep) isn't part of the one small movement it crosses
        if best is not None and r['t1'] - r['t0'] <= 2 * (best['t1'] - best['t0']) + 2 * NEAR_S:
            best['acts'].append(_chip(r))
        else:
            alone.append(r)
    for v in stories:
        by = {}
        for a in v['acts']:                                    # several boards, one activity: said once
            b = by.get(a['label'])
            if b is None or (RANK[a['grade']], a['s']) > (RANK[b['grade']], b['s']):
                by[a['label']] = a
        v['acts'] = sorted(by.values(), key=lambda a: (-RANK[a['grade']], -a['s']))[:4]
    own = []
    for r in merge(alone, STORY_JOIN_S):
        if not show_all and r['grade'] == 'maybe' and r['s'] < BLIP_S and not r['moment']:
            continue
        own.append(dict(t0=r['t0'], t1=r['t1'], kind='act', text=r['text'], active_s=round(r['s']), boards=[r['name']],
                        path=[], walks=[], parts=[], acts=[_chip(r)]))
    return sorted(stories + own, key=lambda v: -v['t0'])
