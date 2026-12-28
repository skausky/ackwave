# Placing people: the map corrected by your walk check (built)

`tools/poscal.py`: each walk-check tap says what every line read with you at a known
spot. The difference from the model (walls and furniture bend each line its own way) is
kept and spread about 1.2 m around the tap. From 20 taps on it is tried; it is used only
when it places held-out taps at least 15 % better. It covers the space you walked in and
nothing past it. Moving a board more than 0.5 m drops its lines' old taps.

Simulated only (16 random 12 x 9 m houses each, one person walking, boards placed 0.3 m
off), median error: 3 boards 1.6 m, 4: 1.1, 5: 0.70, 6: 0.52, 8: 0.39; with 80 taps
4: 0.85, 5: 0.61, 6: 0.46. Five boards placed 2 m off: 1.4 m, with taps 0.9. Real houses
are worse than these: go by the held-out number the log prints for yours.

# Placing devices: quiet ones are not far ones (built)

A smart plug sends far weaker than a board; taken for a board it lands far off. Two or
more devices put at "exactly here" now teach how loud this house's devices are
(`localize.learn_power`), and an automatic device no box holds must fit clearly better
to be put outside the boards. Used only when a board is in the drawn house (or none is
drawn): from outside it, levels can't say where in it something is.

**A second building (a guest house).** With fewer than two boards inside it, its devices
are shown around its middle with a circle as wide as the house, and the page says so.
Simulated (9 x 7 m, four boards in all, median error): the old way from outside 4.3 m,
its middle 2.8 m, and no better with pinned devices to learn from; two boards inside
3.1 m (2.1 m corrected by pinned ones, not built), three inside 1.7 m, 1.4 m with three
devices pinned.

# Placing devices from your walk (built)

`tools/devfit.py`: every board stays where it is, nothing is flashed. A link reacts most
to someone near its line and its ends, so walk-check taps inside the drawn house say
where each router and device a board links to is. Set a router or device to "somewhere in
<zone>" on the map (its row in the list) and it is looked for in that zone only, which
places far more of them. Two boards' lines to it must react. Each zone keeps its newest 150 taps. Every zone you walked (16 taps or more) counts, watched
or not: each router and device goes in the one it fits best. At the edge of all you
walked it is not told: it may be beyond. Told only when two halves of the taps
agree within 2.5 m; the ones you placed yourself are only checked, and the log says how
far off they came out. A device no board links to can't be placed this way.
Simulated only, four boards 10 m from a 9 x 7 m house: about 0.6-0.8 m (median) at 40 taps.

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

## Rung 3: time of flight, one board listening (built, not yet proven on the boards)

Earlier versions of this page ruled this out because the radio stamps frames in whole
microseconds, 300 m of light. That was wrong. Both frames of a poke and its ACK can be
stamped by one *listening* board, so no clocks need synchronising, and the poker's and the
listener's crystals drift past each other, so the rounding averages out: about 0.41 us /
sqrt(pokes), under half a metre of path in 10 minutes at 100 pokes/s. PeepLoc (Sie et al.,
2025, arXiv 2506.18317) places access points this way with a pair of ESP32-S3s, one poking
and one listening, to about 1.4 m.

Each poker-listener pair puts a device on an ellipse with the two boards at its ends; the
device's own turnaround (about 10 us) is the same in every pair and is solved for. `tools/tof.py`
does it, and places nothing unless the boards' answers to each other fit where they are.

**Try it**: Settings, Measure distances, 30 minutes (every board with the firmware from 2026-12-27; or
`TOF,30` to each board over USB). Every board listens at once, each from its own spot. The satellites
send their totals to the hub in their reports. The card first says how well the boards' own answers fit
their spots on the map. Under 2 m: worth using for placement. The S3's radio header holds a finer clock
than the documented microsecond, found here on 2026-12-27: bits 25 to 30 of its third word count 0..39 in each
one (40 MHz, 25 ns). It takes a router's times from 286 ns of scatter to 115 ns (the ESP32-C3 has one too:
Tschirschnitz et al., WiSec 2026). Each pair's whole spread of times is kept, not only its average: over a weak link
part of the answers read early or late (20 m of path in the average, about 7 m in the peak, seen here), and errors on this
chip lean one way (Rösler et al., HopFTM, 2025).
When the check holds,
the spots go into the automatic placement (never over one you placed, and only until a board is moved).
The totals are kept in `tof.log` next to map.json: `python3 tools/tof.py tof.log --map map.json --hub <the hub's MAC>` works them out again.

Simulated only, four boards 10 m from a 9 x 7 m house: about 0.6-0.8 m (median) at 40 taps.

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

## Rung 3: time of flight, one board listening (built, not yet proven on the boards)

Earlier versions of this page ruled this out because the radio stamps frames in whole
microseconds, 300 m of light. That was wrong. Both frames of a poke and its ACK can be
stamped by one *listening* board, so no clocks need synchronising, and the poker's and the
listener's crystals drift past each other, so the rounding averages out: about 0.41 us /
sqrt(pokes), under half a metre of path in 10 minutes at 100 pokes/s. PeepLoc (Sie et al.,
2025, arXiv 2506.18317) places access points this way with a pair of ESP32-S3s, one poking
and one listening, to about 1.4 m.

Each poker-listener pair puts a device on an ellipse with the two boards at its ends; the
device's own turnaround (about 10 us) is the same in every pair and is solved for. `tools/tof.py`
does it, and places nothing unless the boards' answers to each other fit where they are.

**Try it** (one satellite on USB, nothing else reflashed; the others' ordinary pokes are what it times):

1. Leave the satellite at its spot on the map, with a laptop on its USB port.
   `CSI_DEFS="CSI_TOF=1" idf.py build flash`
2. Capture 20 minutes: `idf.py monitor | tee tof-south.log`. There should be `TOF,` lines
   with thousands of answers for each pair.
3. `python3 tools/tof.py tof-south.log --map map.json` (the add-on's map.json). It says how well the
   boards' own answers fit their spots. Under 2 m: worth building into the satellites. It also
   says whether the radio header hides a finer clock (one was found on the ESP32-C3:
   Tschirschnitz et al., WiSec 2026).
4. One listener gives three pairs a device; a spot needs four. Repeat at a second satellite and
   give both logs.

Simulated only, four boards, three listening: 0.7 m (median) for a plug outside the ring of
boards, where signal strength gave 1.9 m. Real walls delay the signal, always longer, never shorter.

Not known until the check has run on real boards: whether the S3 stamps both frames at the same point, and whether a weak
signal shifts the stamp.

## What would help most now

- Set each device's floor, or let it be found: with three or more boards hearing it, a device you gave no
  floor is tried on each (`localize.solve_floor`). An upstairs plug taken for one on the hub's floor came
  out twice as far off (simulated).
- A board beyond the device: outside the ring of boards signal strength is weakest.
- Put the boards around the house, not in a line (the check says when they are).
- Place one router at its real spot: it becomes a second check.
- Set each board's facing: a board's back costs about 7 dB, and the fit
  accounts for it only when it knows.
