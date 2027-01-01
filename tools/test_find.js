// Find my devices: what the list says about each device, and why it isn't sure (web/simple-find.js).
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const spots = new Map([['hub', { x: 0, y: 0 }], ['sat:1', { x: -4, y: 0 }], ['sat:2', { x: -4, y: -5 }], ['sat:3', { x: 3, y: -5 }]]);
const zones = [{ name: 'Home', x: -6, y: -8, w: 12, h: 10 }, { name: 'Barn', x: -6, y: -40, w: 20, h: 18 }];
const slow = { located: {} };
const window = { Ack: { slow, el: () => ({}), list: (a) => a.join(', '), cap: (s) => s[0].toUpperCase() + s.slice(1), nameOf: (k) => k, changed: () => true },
  SimpleMap: { layout: { zones, nodes: [{ key: 'mine', name: 'Plug', placed: true, x: 1, y: 1 }] }, spots: () => spots, len: (m) => `${m} m` } };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, 'web', 'simple-find.js'), 'utf8'), { window, document: { querySelectorAll: () => [] }, Math, Number, Object, Map, Date, JSON });
const says = (g) => { slow.located = { a: { name: 'Lamp', err_m: 9, heard_by: 4, ...g } }; return window.SimpleFind.rows().find((r) => r.key === 'a'); };

let r = says({ x: 2, y: -30 });                          // the other house: every board to one side of it
assert.equal(r.grade, 'no'); assert.equal(r.where, 'Somewhere in Barn'); assert.ok(r.margin);
assert.ok(/same side/.test(r.help) && !/board closer|With two|No board is/.test(r.help), r.help);
assert.ok(!says({ x: 2, y: -30, err_m: 15 }).margin, 'a margin wider than the house is not given');
assert.ok(!says({ x: 2, y: -30, vague: true }).margin);
r = says({ x: -1, y: -3 });                              // among the boards
assert.ok(/more than one spot/.test(r.help) && /board closer/.test(r.help), r.help);
assert.ok(/Only two boards hear/.test(says({ x: -1, y: -3, heard_by: 2 }).help));
assert.ok(/Only one board hears/.test(says({ x: -1, y: -3, heard_by: 1 }).help));
assert.equal(says({ x: -1, y: -3, heard_by: 0 }).help, '', 'not heard: it must not claim that boards hear it');
assert.ok(/last spot/.test(says({ x: -1, y: -3, past: true, elsewhere: true, heard_by: 0 }).help));
r = says({ x: -1, y: -3, err_m: 2 }); assert.equal(r.grade, 'sure'); assert.equal(r.help, '');
assert.equal(says({ x: -1, y: -3, err_m: 5 }).grade, 'about');
assert.equal(window.SimpleFind.rows().find((q) => q.key === 'mine').grade, 'hand');
console.log('FIND TESTS PASSED');
