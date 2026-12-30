// DOM/canvas stub exercises actual standalone map paging and seek code.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const folder = path.resolve(__dirname, '../outputs/chunked-map-validation/map');
const html = fs.readFileSync(path.join(folder, 'index.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const nodes = new Map();
const canvasContext = new Proxy({ createRadialGradient: () => ({ addColorStop() {} }) }, { get: (target, key) => target[key] || (() => {}), set: (target, key, value) => (target[key] = value, true) });
const makeNode = () => ({ value: '', textContent: '', width: 0, height: 0,
  append() {}, remove() {}, setPointerCapture() {}, getContext: () => canvasContext,
  getBoundingClientRect: () => ({ width: 600, height: 420, left: 0, top: 0 }) });
const sandbox = { Math, Date, Map, Set, Promise, devicePixelRatio: 1,
  requestAnimationFrame() {}, window: {}, document: {
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, makeNode()); return nodes.get(id); },
    createElement: makeNode,
    head: { append(node) {
      assert.match(node.src, /^chunks\/\d{6}\.js$/);
      vm.runInContext(fs.readFileSync(path.join(folder, node.src), 'utf8'), context);
      if (node.onload) node.onload();
    } }
  } };
const context = vm.createContext(sandbox);
vm.runInContext(script, context);
setImmediate(() => {
  assert.equal(vm.runInContext('data.frames[0].t', context), 0);
  vm.runInContext('t=60060; draw()', context);
  assert.equal(vm.runInContext('data.frames[data.frames.length-1].t', context), 60060);
  vm.runInContext('t=1800; draw()', context);
  assert.equal(nodes.get('clock').textContent, '1800.00 s');
  assert.match(nodes.get('world-title').textContent, /50 衛星 \/ 10 未知物/);
  assert.ok(vm.runInContext('chunkCache.size', context) <= 3);
  console.log(JSON.stringify({ passed: true, scope: 'actual map JavaScript with DOM/canvas stub; seek across local chunks, no browser screenshot', llmRequired: false }));
});
