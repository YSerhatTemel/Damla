/* The dashboard script, run without a browser:  node --test tests/dashboard.test.js
 *
 * A minimal page stands in for the DOM: every selector returns one element that remembers what was written to it.
 * That is enough to draw every view of recorded seasons and to press the buttons against a fake server. */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.join(__dirname, '..');
const SCRIPT = fs.readFileSync(path.join(ROOT, 'damla', 'web', 'app.js'), 'utf8');
const DEMO = fs.readFileSync(path.join(ROOT, 'dist', 'damla-pano-demo.html'), 'utf8')
  .match(/window\.DAMLA_DEMO = (.*);<\/script>/)[1];

function element() {
  const listeners = {};
  return {
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false, clientWidth: 640, offsetWidth: 120, offsetHeight: 40,
    style: {}, dataset: {}, attributes: {}, children: [],
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(k, v) { this.attributes[k] = v; },
    addEventListener(type, f) { (listeners[type] ||= []).push(f); },
    querySelector() { return element(); },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 640, height: 300, right: 640, bottom: 300 }; },
    appendChild() {}, append() {}, remove() {}, closest() { return element(); },
    fire(type, event = {}) { return Promise.all((listeners[type] || []).map(f => f({ target: this, ...event }))); }
  };
}

/* Starts the page; returns its elements by selector. */
async function open({ demo, fetch, hash = '' } = {}) {
  const found = {}, ready = [];
  const $ = s => (found[s] ||= element());
  const document = { querySelector: $, querySelectorAll: () => [], body: element(), createElement: element, createElementNS: element,
    addEventListener: (type, f) => { if (type === 'DOMContentLoaded') ready.push(f); } };
  const location = { hash, search: '', protocol: 'http:' };
  const context = {
    document, location, history: { replaceState: (_, __, url) => { location.hash = url; } }, console, fetch, setTimeout, clearTimeout, setInterval, clearInterval, Intl, URLSearchParams,
    navigator: {}, EventSource: class { addEventListener() {} close() {} },
    innerWidth: 1000, innerHeight: 800, scrollX: 0, scrollY: 0, addEventListener() {},
    getComputedStyle: () => ({ getPropertyValue: () => '#000' })
  };
  context.window = context;
  vm.createContext(context);
  if (demo) vm.runInContext(`window.DAMLA_DEMO = ${demo};`, context);
  vm.runInContext(SCRIPT, context);
  for (const f of ready) await f();
  return { $, location };
}

const BROKEN = /NaN|undefined|Infinity|\[object/;
const drawn = (page, ids) => ids.map(id => page.$(id).innerHTML);

test('every recorded season is drawn in all three views without a broken value', async () => {
  const strategies = Object.keys(JSON.parse(DEMO).strategies);
  assert.deepEqual(strategies, ['geleneksel', 'takvim', 'esik', 'damla', 'kahin']);
  const page = await open({ demo: DEMO });
  for (const strategy of strategies) {
    page.$('#strategy').value = strategy;
    await page.$('#strategy').fire('change');
    await page.$('#reset').fire('click'); // back to the first day
    for (let day = 0; day < 190; day++) {
      if (day % 9 === 0 || day > 186) {
        for (const [tab, ids] of [['today', ['#decision', '#zones', '#plan', '#kpis', '#today']],
          ['season', ['#ch-water', '#ch-flux', '#ch-wt', '#ch-ece']], ['compare', ['#cmp-table', '#rival-table', '#mismatch-table']]]) {
          await page.$(`#tab-${tab}`).fire('click');
          drawn(page, ids).forEach((html, k) => {
            assert.ok(html.length > 20, `${strategy}, day ${day}: ${ids[k]} is empty`);
            assert.doesNotMatch(html, BROKEN, `${strategy}, day ${day}: ${ids[k]}`);
          });
        }
        await page.$('#tab-today').fire('click');
      }
      await page.$('#step').fire('click');
    }
  }
});

test('the decision sentence uses Turkish suffixes and number formats', async () => {
  const page = await open({ demo: DEMO });
  const season = JSON.parse(DEMO).strategies.damla.history;
  const first = season.days.das.indexOf(75);
  const gross = ['A', 'B', 'C'].map(z => season.zones[z].gross[first]);
  const text = page.$('#decision').innerHTML;
  const suffix = { A: "Parsel A'ya", B: "Parsel B'ye", C: "Parsel C'ye" };
  ['A', 'B', 'C'].forEach((z, k) => assert.equal(text.includes(`${suffix[z]} ${Math.round(gross[k])} mm`), gross[k] > 0.05));
});

/* ---------------------------------------------------------------- live mode */
function server({ refuse } = {}) {
  const bundle = JSON.parse(DEMO), season = bundle.strategies.damla;
  const cut = 80, calls = [];
  const columns = o => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, v.slice(0, cut)]));
  const history = { days: columns(season.history.days), zones: Object.fromEntries(Object.entries(season.history.zones).map(([z, c]) => [z, columns(c)])),
    notes: season.history.notes.slice(0, cut), plans: season.history.plans.slice(0, cut), forecasts: season.history.forecasts.slice(0, cut) };
  const replies = {
    '/api/meta': bundle.meta, '/api/history': history, '/api/experiments': {},
    '/api/state': { strategy: 'damla', zones: season.zones, n_days: 190, running: false, config: season.config, t: cut }
  };
  const fetch = async (url, options = {}) => {
    calls.push({ url, ...options });
    const refused = options.method === 'POST' && refuse;
    return { ok: !refused, status: refused ? 401 : 200, json: async () => (refused ? { error: refuse } : replies[url] || {}) };
  };
  return { fetch, calls, history };
}

test('the open tab is kept in the address', async () => {
  const page = await open({ demo: DEMO, hash: '#sezon' });
  assert.equal(page.$('#view-season').hidden, false);
  await page.$('#tab-compare').fire('click');
  assert.equal(page.location.hash, '#karsilastirma');
});

test('the key in the address is sent with every change, also after the tab was changed', async () => {
  const s = server();
  const page = await open({ fetch: s.fetch, hash: '#anahtar=Ab-9_x' });
  await page.$('#tab-season').fire('click');
  await page.$('#step').fire('click');
  const post = s.calls.find(c => c.method === 'POST');
  assert.equal(post.url, '/api/sim/step');
  assert.equal(post.headers.Authorization, 'Bearer Ab-9_x');
  assert.ok(s.calls.filter(c => c.method !== 'POST').every(c => !c.headers), 'reading needs no key');
});

test('a refused change is explained and the page returns to the state of the server', async () => {
  const s = server({ refuse: 'anahtar gerekli' });
  const page = await open({ fetch: s.fetch });
  assert.match(page.$('#mode').textContent, /^Canlı/);
  page.$('#strategy').value = 'takvim';
  await page.$('#strategy').fire('change');
  assert.equal(page.$('#mode').textContent, 'Yapılamadı: anahtar gerekli');
  assert.equal(page.$('#strategy').value, 'damla');
});

test('a zone whose probes sent nothing says so', async () => {
  const s = server();
  const last = s.history.days.t.length - 1, zone = s.history.zones.B;
  zone.probes[last] = []; zone.flags[last] = []; zone.depths[last] = [];
  const page = await open({ fetch: s.fetch });
  assert.match(page.$('#zones').innerHTML, /Bugün sonda okuması gelmedi/);
  assert.doesNotMatch(page.$('#zones').innerHTML, /0\/0/);
});

test('a day without a plan is explained by the backup rule', async () => {
  const s = server();
  s.history.plans[s.history.plans.length - 1] = null;
  const page = await open({ fetch: s.fetch });
  assert.match(page.$('#plan').innerHTML, /yedek kural/);
});
