# Host-side tests and demo (firmware is built with idf.py)
CC     ?= gcc
CFLAGS  = -std=c11 -Wall -Wextra -Werror -g -fsanitize=address,undefined -Imain
# Use the project venv when there is one (pip install -r requirements.txt into .venv)
PY     ?= $(if $(wildcard .venv/bin/python),$(CURDIR)/.venv/bin/python,python3)

.PHONY: test test-c test-py demo gui-demo record gui clean

test: test-c test-py

test-c: build-host/test_core
	./build-host/test_core

build-host/test_core: test/test_core.c test/aes128.h main/csi_core.h main/ota_core.h main/seal.h
	@mkdir -p build-host
	$(CC) $(CFLAGS) test/test_core.c -o $@ -lm

build-host/score_lines: test/score_lines.c main/csi_core.h main/seal.h
	@mkdir -p build-host
	$(CC) $(CFLAGS) test/score_lines.c -o $@ -lm

test-py: build-host/score_lines
	cd tools && $(PY) test_pipeline.py && $(PY) test_probe_report.py && \
		$(PY) test_gui.py && $(PY) test_record.py && $(PY) test_history.py && \
		$(PY) test_devices.py && $(PY) test_doppler.py && $(PY) test_breathing.py && $(PY) test_stats.py && $(PY) test_light.py && $(PY) test_notify.py && $(PY) test_track.py && $(PY) test_poscal.py && $(PY) test_devfit.py && $(PY) test_tof.py && $(PY) test_tof_replay.py && $(PY) test_sign_fw.py && $(PY) test_selfcheck.py && $(PY) test_autofit.py && $(PY) test_linkpick.py && $(PY) test_wires.py && $(PY) test_triggers.py && $(PY) test_sensors.py && $(PY) test_visits.py && $(PY) test_sounds.py && $(PY) test_settings_sync.py && $(PY) test_mlfeat.py && $(PY) test_breath_lite.py && $(PY) test_presence.py && $(PY) test_localize.py && $(PY) test_mltrain.py && $(PY) test_guided.py && node test_pages_load.js && node test_planfit.js && node test_find.js && $(PY) test_web.py && $(PY) test_activity.py && $(PY) test_timeline.py && $(PY) test_graphs.py && $(PY) test_keys.py && $(PY) test_multi.py && $(PY) test_hotspots.py && $(PY) test_insights.py

demo:
	$(PY) tools/fake_csi.py | $(PY) tools/analyze.py -

record:          # log motion with clock times until Ctrl+C (e.g. overnight)
	$(PY) tools/record.py

gui:             # live GUI on the board
	$(PY) tools/gui.py $$(ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null | head -1)

gui-demo:
	$(PY) tools/fake_csi.py --realtime --loop | $(PY) tools/gui.py -

clean:
	rm -rf build-host
