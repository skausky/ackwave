// The page scripts must load without throwing (a constant used before its line,
// a typo at the top level...): node --check only reads the syntax. Runs map.js
// and app.js in a fake browser where every DOM call returns something harmless.
const fs = require('fs'), vm = require('vm'), path = require('path');
const any = () => new Proxy(function () {}, {
  get: (t, k) => (k === Symbol.toPrimitive ? () => '' : k === 'length' ? 0 : k === Symbol.iterator ? function* () {} : any()),
  apply: () => any(), construct: () => any(), set: () => true,
});
const ctx = { console, setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0, requestAnimationFrame: () => 0,
  performance: { now: () => 0 }, Math, JSON, Date, Promise, Map, Set, Float32Array, Uint8Array, Array, Object, Number, String,
  parseInt, parseFloat, isFinite, encodeURIComponent, fetch: () => new Promise(() => {}), EventSource: function () { return any(); },
  localStorage: { getItem: () => null, setItem: () => {} }, matchMedia: () => any(), navigator: any(), location: any(),
  getComputedStyle: () => any(), document: any(), Image: function () { return any(); }, devicePixelRatio: 1,
  addEventListener: () => {}, alert: () => {}, confirm: () => false, prompt: () => null };
ctx.window = ctx;
vm.createContext(ctx);
for (const f of ['map.js', 'app.js', 'home.js', 'episodes.js', 'sensors.js', 'visits.js', 'night.js', 'stats-live.js', 'buzzer.js', 'simple-tune.js', 'tof.js', 'graphs.js', 'insights.js', 'links.js']) {
  try { vm.runInContext(fs.readFileSync(path.join(__dirname, 'web', f), 'utf8'), ctx, { filename: f }); }
  catch (e) {
    if (e instanceof ReferenceError || e instanceof SyntaxError || /before initialization/.test(e.message)) {
      console.error(`${f} fails to load: ${e.message}`); process.exit(1);
    }
  }
}
if (typeof ctx.AckMap !== 'object') { console.error('map.js loaded but set no AckMap'); process.exit(1); }
if (typeof ctx.Overview !== 'object') { console.error('home.js loaded but set no Overview'); process.exit(1); }
if (typeof ctx.Episodes !== 'object') { console.error('episodes.js loaded but set no Episodes'); process.exit(1); }
if (typeof ctx.Sensors !== 'object') { console.error('sensors.js loaded but set no Sensors'); process.exit(1); }
if (typeof ctx.Buzzer !== 'object') { console.error('buzzer.js loaded but set no Buzzer'); process.exit(1); }
if (typeof ctx.Visits !== 'object') { console.error('visits.js loaded but set no Visits'); process.exit(1); }
if (typeof ctx.Night !== 'object') { console.error('night.js loaded but set no Night'); process.exit(1); }
{
  const T = ctx.SimpleTune, ok = T && T.parsePres('LEDPRES,glow,00ff00').color === '#00ff00' && T.parsePres('LEDPRES,off').on === false
    && T.toX(T.toPos(140)) === 140 && T.toPos(110) > T.toPos(300) && T.sensWord(140) === 'Recommended' && T.same([1, 1]) === 1 && T.same([1, 2]) === undefined;
  if (!ok) { console.error('simple-tune.js loaded but SimpleTune is wrong'); process.exit(1); }
}
if (typeof ctx.Insights !== 'object') { console.error('insights.js loaded but set no Insights'); process.exit(1); }
if (typeof ctx.LinkGrid !== 'object') { console.error('links.js loaded but set no LinkGrid'); process.exit(1); }
if (typeof ctx.StatsLive !== 'object') { console.error('stats-live.js loaded but set no StatsLive'); process.exit(1); }
if (typeof ctx.Graphs !== 'object' || typeof ctx.Graphs.open !== 'function') { console.error('graphs.js loaded but set no Graphs'); process.exit(1); }
// The top bar's link status covers every board, not the hub alone
{
  const say = (boards, word = 'GOOD') => { ctx.__b = boards; ctx.__l = { word, color: '#111111', detail: 'R 86/s' };
    return JSON.parse(vm.runInContext('JSON.stringify(boardLinks(__l, { name: "Hub" }, __b))', ctx)); };
  const ok = { name: 'A', state: 'still', weak: false, acks: 70, router_rssi: -60 };
  const t = [[[], 'GOOD', 'link GOOD', 'R 86/s', '#111111'], [[ok], 'GOOD', '2 of 2 links good', '', '#3ecf8e'],
    [[ok, { ...ok, name: 'B', weak: true }], 'GOOD', '2 of 3 good', 'B weak', '#f0a83a'], [[ok, { ...ok, name: 'B', state: 'gone' }], 'GOOD', '2 of 3 good', 'B not reporting', '#ff5d55'],
    [[{ ...ok, state: 'quiet', acks: 0 }], 'GOOD', '1 of 2 good', 'A not reporting', '#ff5d55'],
    [[ok], 'WEAK', '1 of 2 good', 'Hub weak', '#f0a83a'], [[ok], 'NO SIGNAL', '1 of 2 good', 'Hub no good signal', '#ff5d55']];
  for (const [b, w, word, detail, color] of t) { const g = say(b, w);
    if (g.word !== word || g.detail !== detail || g.color !== color) { console.error('the link status is wrong:', g, 'wanted', word, detail, color); process.exit(1); } }
}
// With a payload from the dashboard (test_multi.py passes one): Home renders it without an error
if (process.argv[2]) {
  ctx.__slow = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
  try { vm.runInContext('slow = __slow; Overview.render(); Overview.render(); Overview.rules(); Sensors.logPage(slow); Sensors.heroSig(slow); Visits.build.draw({ path: [[0, 0], [1, 1]], boards: [] }, true);', ctx);
  // the tripwire editor opens, both ways (it once threw: a new tripwire has no board list)
  vm.runInContext('Overview.newAlert(); Overview.newAlert("boards"); if (slow.wires && slow.wires.wires.length) Overview.addTrip([slow.wires.wires[0].a, slow.wires.wires[0].b]);', ctx); }
  catch (e) { console.error(`home.js fails to render: ${e.stack}`); process.exit(1); }
}
console.log('PAGES LOAD TESTS PASSED');
