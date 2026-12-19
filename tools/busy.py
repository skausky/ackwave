"""Where the dashboard's own time goes, for the log, when it can't keep up (a Pi has one core
for all of it). A few seconds of looking at what each thread is doing, weighed by the processor
time that thread really used; function names only, no data."""
import collections
import os
import sys
import threading
import time


def sample(secs=8.0, every=0.02):
    """[(share of one core, thread kind, where)] and the whole process's share."""
    me, cpu, own = threading.get_ident(), {}, collections.Counter()
    t0, p0 = time.monotonic(), time.process_time()
    while time.monotonic() - t0 < secs:
        time.sleep(every)
        names = {t.ident: t.name for t in threading.enumerate()}
        for i, f in sys._current_frames().items():
            if i == me or i not in names:
                continue
            try:
                c = time.clock_gettime(time.pthread_getcpuclockid(i))
            except (AttributeError, OSError):        # not on this system, or the thread just ended
                continue
            d, cpu[i] = c - cpu.get(i, c), c
            if d <= 0:
                continue
            path = []
            while f:                                 # our own functions on the way down, outermost first
                if os.path.dirname(os.path.abspath(f.f_code.co_filename)) == os.path.dirname(os.path.abspath(__file__)):
                    path.append(f.f_code.co_name)
                f = f.f_back
            path = [p for p in path[::-1] if p not in ('main', 'pump', 'pump_multi', '<module>')]
            own[' > '.join(path[:5]) or names[i].split(' ')[0]] += d
    took = time.monotonic() - t0
    return [(v / took, k) for k, v in own.most_common(12)], (time.process_time() - p0) / took


def words(got):
    rows, total = got
    return f"Busy: {100 * total:.0f} % of a core. " + '; '.join(f'{100 * v:.0f} % {k}' for v, k in rows if v >= 0.01)
