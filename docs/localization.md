# Placing radios: what works now, and the next rungs

Polite WiFi (Abedi and Abari, Waterloo, HotNets 2020) showed that every Wi-Fi
device ACKs a frame addressed to it, from anyone. ackwave uses that for its
steady CSI stream. Wi-Peep (Abedi and Vasisht, MobiCom 2022) used the same ACKs
to *locate* devices: a drone flies around a building, times each ACK's round
trip, and finds every device to about a metre.

ackwave has no drone, but it has something Wi-Peep didn't: several boards that
stay put, at spots you know. That swaps one moving sensor for fixed anchors.

## Rung 1: signal strength, fitted to this house (built)

`tools/localize.py`, run on the Pi every 30 s (`Dashboard._locate_step`):

1. **This house's fading.** The placed boards hear each other at known
   distances. A least-squares fit of `dBm = A - 10 n log10(d) - lf * floors`
   over those pairs gives `n` (how fast signal fades here, 2 in the open, 3 to
   4 through walls), `lf` (what a floor costs, when pairs cross floors) and
   `A`. The pairs' leftover scatter (rms) is how much to trust one reading.
2. **Each radio's spot.** For every router, device and unplaced board, every
   cell of a 25 cm grid is scored by how well "it is here" explains each
   board's smoothed level. Its transmit power is unknown, so it is solved per
   cell with a soft prior. The best cell wins; the error radius is the spread
   of the cells that fit almost as well *in the region joined to it*.
3. **The area you drew.** Signal strength can't tell a loud radio far away
   from a quiet one nearby. The area you drew around the house rules out the
   far answer for the routers and devices your boards link to. Without it,
   a second spot that fits nearly as well is named, not blurred into one circle.
4. **The check.** Every placed board (and any router you placed at its real
   spot) is located from the *other* boards as if its spot were unknown. The
   distance to its real spot is the error, shown on Home ("placement ±…") and
   drawn on the Map under Accuracy, with each board's residual in dB.

What to expect indoors: 1.5 to 3 m with four boards around the target, worse
outside them or with boards in a line (the page says which).

Nothing here changes a motion verdict: it only places things on the map.

## Rung 2: FTM (802.11mc round-trip time)

The ESP32-S3 and C5 support Fine Timing Measurement as initiator and
responder. Between two boards that gives about 1 to 2 m without any signal
model, so it could:

- **measure the boards' own distances** and check (or set) where you placed
  them, the anchors everything else depends on;
- range to a router that answers FTM (some mesh systems do; most consumer
  routers don't).

It doesn't work on an ordinary phone or plug, which never answer FTM
requests from a stranger. Cost: an FTM session takes the radio off its
channel for tens of milliseconds, so it would run rarely (when a board starts
or is moved), never during sensing.

## Rung 3: arrival-time differences across boards (TDoA) — not with this hardware

The idea: several boards hear the *same* ACK. The differences in arrival time
cancel the device's unknown turnaround and give hyperbolas that cross at the
device.

Why it can't work here: a board timestamps a frame (`rx_ctrl.timestamp`,
`probe_rec_t.rx_ts`) in **microseconds**. Radio travels 300 m in one, and a
house is 10 to 20 m across. TDoA needs nanoseconds, plus clocks synchronised to
nanoseconds across boards. The hello exchanges sync to milliseconds at best.
The C5 doesn't change that for frames it receives passively. Recorded here so
it isn't tried blind.

## Rung 4: Wi-Peep's own method, from fixed boards

Wi-Peep times the round trip itself: a poke out, the ACK back. The ACK goes
after a fixed SIFS (10 µs on 2.4 GHz), so the remainder is distance. It needs
nanosecond timestamps of the poke's end and the ACK's start, which Wi-Peep
got from its own radio hardware. The ESP32's public API gives neither. If a
future chip or SDK exposes FTM-grade timestamps on ordinary frames, the fixed
boards would make this better than the drone: four anchors measuring all the
time instead of one flying past.

## What would help most now

- Put the boards around the house, not in a line (the check says when they are).
- Place one router at its real spot: it becomes a second check.
- Set each board's facing: a board's back costs about 7 dB, and the fit
  accounts for it only when it knows.
