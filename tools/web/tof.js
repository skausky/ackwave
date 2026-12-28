// Measure distances (Settings): time of flight between the boards (tools/tof.py). An
// experiment: it starts and stops the measuring and shows what came out, nothing else.
(function () {
  'use strict';
  function settings() {
    const go = document.getElementById('tof-go'), state = document.getElementById('tof-state'), out = document.getElementById('tof-out');
    if (!go || !slow) return;
    const t = slow.tof, left = t ? Math.ceil((t.until * 1000 - Date.now()) / 60000) : 0, on = left > 0;
    go.textContent = on ? 'Stop' : 'Measure for 30 minutes';
    go.onclick = () => cmd({ cmd: 'tof', minutes: on ? 0 : 30 });
    state.textContent = on ? `measuring, ${left} min left` : t ? 'done' : '';
    out.hidden = !(t && t.lines && t.lines.length);
    out.textContent = t && t.lines ? t.lines.join('\n') : '';
  }
  window.Tof = { settings };
}());
