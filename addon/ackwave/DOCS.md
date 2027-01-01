# ackwave

The ackwave dashboard in Home Assistant's sidebar. Plug the hub board (the
one the other boards report to) into this machine's USB; other boards can be
anywhere on any power. The page is only reachable through Home Assistant
(its login), never directly on your network.

It opens on the simple app: **Now** (a heat map of where people are, at true scale, over
your own house photo if you add one; a faint, even area means only one board saw the
movement), History, Alerts, Teach and Setup. *Console* at the top
opens the full dashboard; Setup > Display picks which one opens first on this device. The
theme follows Home Assistant's.

Activity recognition starts with a starter set built once from the public
ESPectre dataset (about 45 MB, downloaded to `/share/ackwave` the first time
the add-on starts with internet access). Switch it off on the Activity page.

Options:
- `port`: the hub's serial port, e.g. `/dev/ttyACM0`. Empty: every board on USB.
- `keep_raw`: also keep every board line (several hundred MB a day). Off by default.

- `flash_hub`: allow new hub firmware from `/share/ackwave/firmware`. Off by default;
  switch it on for one update, then off again.

Data and settings are in `/share/ackwave`. The secret the boards' keys come from is
moved out of there on the first start, into the add-on's own storage: uninstalling the
add-on deletes it, and an older version can't find it. Keep a private copy of
`dashboard.json` from before (it holds the secret): putting it back restores the pairing. Flash and pair boards from a PC with the
ackwave repository; copy that PC's `sessions/dashboard.json` here once so the
boards keep their keys.

Firmware for the hub: the PC builds it and copies `flash_args` with the
files it names into `/share/ackwave/firmware`, plus an empty `FLASH_ME`.
With `flash_hub` on, the next start of the add-on flashes the hub (on the Pi's USB) once, then
renames the marker. The hub never has to come back to the PC.

If the hub's USB drops (a glitch, a replug, the board restarting after a
network change), the dashboard reconnects by itself. If the port stays gone
a minute, the add-on exits; with **Watchdog** on (the add-on's Info tab)
Home Assistant starts it again, which also picks up a re-created USB device.

## Using it

- **Home**: one tile per place you watch (movement now, *just moved*, or
  quiet; today's count), a card per board, and **Movement · last 12 hours**:
  every stretch of movement as one row, the whole house, with where it was
  in words: *by a board* (most of its lines reacted), *near* a router or
  device, *along* one line, *A → B* (the boards picked it up one after
  another: someone walking between them) or *seen by several at once*.
  States are steadied: movement ends 3 s after the last of it, one
  link's blip opens nothing, a weak link must last a minute. *Someone still*
  comes from breathing on a board's router link (shown with its rate; a faint
  reading counts once it holds 30 s) or the learned model; no breathing never
  means empty, since a person may be off the line the board listens along.
- **Daily brief** (Home, in full on History): last night, today so far, deviations from
  this house's own baseline and coverage gaps. **Check-ins** (Settings): your phone is
  told when there has been no movement by a time, or for some hours.
- **History**: the same episodes for 6 h to 7 days, by day, with a board
  filter and **Export CSV**; the routine (minutes of movement per hour);
  each board's periods and every link folded underneath.
- **Activity**: pick a board, see its state and its learned model live, and
  teach it: record empty (a 15 s countdown to leave), someone still and
  moving (about a minute of each), then **Train and send to all boards**.
  The table shows each board's recordings, how right the model is on them,
  and whether the model reached it. Postures and moments (the Pi's own
  activity model) are folded underneath.
- **Diagnostics**: the live charts, links, stats, raw data and the classic
  view, as tabs.
- **Map**: place the hub and the boards (square, floor;
  their arrows point to the watched zone's router by themselves). Routers are optional: leave them on *automatic*, or
  give a rough spot (a circle) or an exact one. *Satellite picture* fetches a
  picture of your property once, from your browser (Esri World Imagery),
  given the hub's latitude and longitude; nothing else is sent. *Accuracy*
  colours each spot by how well the boards can pin someone down there;
  *Suggest a spot* tries every place for one board and shows the best move.
- **The router's house** (Setup in the simple app, or the Map page): draw one
  box around the house your router is in. The router and every device on that
  network are kept inside it automatically. Each network remembers its own
  house: switch networks and its house is watched. **Undo** takes back any map
  change, and *Make automatic* frees whatever was placed by hand.
- **Links**: every board's links in one grid, and every device any board has
  heard in the last 2 hours with the reason it isn't used. Only devices on your
  network's 2.4 GHz channel can be heard.
- **Zones** (Map page): draw room-sized areas. The add-on tracks people all
  the time (no page needs to be open) and says when someone walks into one;
  with *notify me*, your phone too.
- **Phone notifications** (Settings): Pushover. Paste your application's API
  token and your user key; one message per stretch of motion, a daily cap,
  optional night hours. The keys stay in `/share/ackwave/dashboard.json`.
- **Several boards** (Settings): which boards count for the light and alerts,
  and each board's *Recalibrate* and *Beep*, sent through the hub over the
  air. Choosing another network in Settings moves every board to it: the hub
  tells the others first, then switches.
- **Learned (experimental)** in the timeline is a small learned motion
  detector running beside the board's own verdict, for comparison only.

**Find my devices** (Setup, or under the map) lists every router and device with how far off its spot
may be: Found (within about 10 ft), Roughly (within 20 ft) or Not sure, and then what would help. Spots you
placed yourself are never changed. A device on another Wi-Fi than the one the boards listen to keeps its last
spot, in its own house.

## Responsible use

Sense only places you own or are allowed to monitor, and tell the people who
live or work there. Wi-Fi sensing works through walls, so check that each
board's links stay on your own property. The boards poke only the routers
and devices you choose. Laws on monitoring and recording people differ by
country and state; following them is up to you.
