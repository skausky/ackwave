#!/bin/sh
# Starts the ackwave dashboard for Home Assistant's sidebar (ingress only).
# Data and settings live in /share/ackwave; the secret the boards' keys come from in
# /data (this add-on's own: no share or other add-on shows it).
OUT=/share/ackwave
mkdir -p "$OUT" && chmod 700 "$OUT"
opt() { python3 -c "import json,sys; v=json.load(open('/data/options.json')).get(sys.argv[1]); print(v if v not in (None, False) else '')" "$1"; }
PORT=$(opt port)
NORAW=--no-raw
[ "$(opt keep_raw)" = "True" ] && NORAW=
while :; do
    if [ -n "$PORT" ]; then PORTS=$PORT; [ -e "$PORT" ] || PORTS=; else PORTS=$(ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null); fi
    [ -n "$PORTS" ] && break
    echo "No board on USB yet: plug the hub into this machine (checking every 10 s)."
    sleep 10
done
echo "Boards on: $PORTS"
# New firmware for the hub (copied to $OUT/firmware by the PC, with a FLASH_ME
# marker): flashed on the first port before the dashboard starts, then the
# marker is renamed so it runs once. Only with the flash_hub option on: whoever can write
# to /share could otherwise put their own firmware on the board that holds every key.
FW="$OUT/firmware"
if [ -f "$FW/FLASH_ME" ] && [ "$(opt flash_hub)" != "True" ]; then
    echo "New hub firmware is waiting but flash_hub is off (add-on options): NOT flashed. If you did not put it there, delete $FW."
elif [ -f "$FW/FLASH_ME" ] && [ -f "$FW/flash_args" ]; then
    HUBPORT=${PORTS%% *}
    BUILD=$(head -c 40 "$FW/BUILD" 2>/dev/null | tr -cd 'A-Za-z0-9._+-')
    echo "Flashing new firmware (build ${BUILD:-unknown}) on $HUBPORT ..."
    # two slots need 4 MB: a smaller board keeps what it has
    SIZE=$(python3 -m esptool --chip esp32s3 -p "$HUBPORT" flash_id 2>/dev/null | sed -n 's/^Detected flash size: \([0-9]*\)MB.*/\1/p')
    echo "Flash memory: ${SIZE:-unknown} MB"
    if [ "${SIZE:-0}" -ge 4 ] && (cd "$FW" && python3 -m esptool --chip esp32s3 -p "$HUBPORT" -b 460800 \
            --before default_reset --after hard_reset write_flash "@flash_args"); then
        mv "$FW/FLASH_ME" "$FW/flashed-$(date +%Y%m%d-%H%M%S)"
        echo "Firmware flashed: build ${BUILD:-unknown} (the hub says it too: BUILD,<build>,<compiled> in its log)."
        sleep 4                                   # the board restarts
    else
        mv "$FW/FLASH_ME" "$FW/failed-$(date +%Y%m%d-%H%M%S)"
        echo "Flashing failed: the board keeps its old firmware."
    fi
fi
# numpy's math threads spin while waiting (seen: 3 of them ~50 % CPU each on the Pi);
# the dashboard's arrays are small, one thread does them faster
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
# shellcheck disable=SC2086
exec python3 -u /app/tools/web.py $PORTS --ingress --port 8765 --out "$OUT" --secret-file /data/board-secret --give-up 60 $NORAW
