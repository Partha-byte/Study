import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { TextEncoder, TextDecoder } from 'node:util';

const ROOT = process.cwd();
const ASSETS = path.join(ROOT, 'app', 'src', 'main', 'assets');
const HTML_PATH = path.join(ASSETS, 'index.html');
const PRESETS_PATH = path.join(ASSETS, 'presets.json');
const RULES_PATH = path.join(ASSETS, 'normalize_rules.json');
const GOLDEN_PATH = path.join(ROOT, 'tests', 'golden_dedup_test.json');

const reportLines = [];
function logPass(name, detail = '') {
  const line = `PASS: ${name}${detail ? ` (${detail})` : ''}`;
  console.log(line);
  reportLines.push(`- [x] **${name}**${detail ? ` — ${detail}` : ''}`);
}

const html = fs.readFileSync(HTML_PATH, 'utf8');
const scripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.ok(scripts.length > 0, 'No <script> tag found in index.html');
const jsCode = scripts.reduce((a, b) => (a.length >= b.length ? a : b), '');

// 1. JS syntax check via node --check
const tmpJs = path.join(ROOT, 'tests', '_extracted_app.js');
fs.writeFileSync(tmpJs, jsCode, 'utf8');
try {
  execFileSync(process.execPath, ['--check', tmpJs], { stdio: 'pipe' });
  logPass('JS Syntax Check', 'node --check passed');
} finally {
  fs.rmSync(tmpJs, { force: true });
}

// 2. presets.json schema check
const presets = JSON.parse(fs.readFileSync(PRESETS_PATH, 'utf8'));
assert.ok(Array.isArray(presets) && presets.length >= 5, 'Expected >= 5 presets');
for (const p of presets) {
  assert.ok(typeof p.source_url === 'string' && p.source_url.startsWith('https://'), `Missing source_url on ${p.id}`);
  assert.ok('verified_on' in p, `Missing verified_on on ${p.id}`);
  assert.equal(p.verified, false, `Preset ${p.id} must default to verified: false`);
}
logPass('presets.json Schema', `${presets.length} entries, all unverified with source_url`);

// 3. Setup Node VM + mock DOM + mock IndexedDB + mock localStorage
const rulesJson = JSON.parse(fs.readFileSync(RULES_PATH, 'utf8'));
const golden = JSON.parse(fs.readFileSync(GOLDEN_PATH, 'utf8'));

const lsStore = new Map();
const idbStores = { qbs: new Map(), user_state: new Map(), attempts: new Map() };
const elements = new Map();
let nextAttId = 1;
let forceTxFail = false;

function makeDummyEl(id) {
  const listeners = {};
  const opts = id === 'cfg-negative' ? [{ value: '0.25' }, { value: '0' }, { value: '0.5' }] : [];
  let val = id === 'cfg-negative' ? '0.25' : '';
  return {
    id, style: {}, dataset: {}, textContent: '', innerHTML: '', checked: false,
    options: opts,
    get value() { return val; },
    set value(v) {
      if (id === 'cfg-negative') {
        val = opts.some(o => String(o.value) === String(v)) ? String(v) : '';
      } else {
        val = String(v);
      }
    },
    classList: { add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false },
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    _emit: (ev, evtObj) => { (listeners[ev] || []).forEach(fn => fn(evtObj)); },
    appendChild: (c) => { if (id === 'cfg-negative') opts.push(c); },
    querySelector: () => makeDummyEl('q'),
    querySelectorAll: () => [],
    closest: () => null,
    setAttribute: () => {},
    getAttribute: () => null,
  };
}

function makeReq(result) {
  const req = { result, onsuccess: null, onerror: null };
  setTimeout(() => { if (req.onsuccess) req.onsuccess({ target: req }); }, 0);
  return req;
}

const mockDB = {
  objectStoreNames: { contains: (n) => Object.prototype.hasOwnProperty.call(idbStores, n) },
  createObjectStore: (n) => { if (!idbStores[n]) idbStores[n] = new Map(); return { createIndex: () => {} }; },
  transaction: (storeNames, mode) => {
    const staged = [];
    const tx = {
      oncomplete: null, onerror: null, onabort: null,
      objectStore: (name) => ({
        get: (k) => makeReq(idbStores[name].get(k)),
        put: (val, k) => {
          const key = k !== undefined ? k : (val && val.key !== undefined ? val.key : val.id);
          staged.push({ name, key, val: JSON.parse(JSON.stringify(val)) });
          return makeReq(key);
        },
        add: (val) => {
          const key = nextAttId++;
          staged.push({ name, key, val: JSON.parse(JSON.stringify({ ...val, id: key })) });
          return makeReq(key);
        },
        count: () => makeReq(idbStores[name].size),
        getAll: () => makeReq(Array.from(idbStores[name].values())),
      }),
    };
    setTimeout(() => {
      if (forceTxFail && mode === 'readwrite') {
        if (tx.onerror) tx.onerror({ target: tx });
      } else {
        staged.forEach(s => idbStores[s.name].set(s.key, s.val));
        if (tx.oncomplete) tx.oncomplete({});
      }
    }, 5);
    return tx;
  },
};

const sandbox = {
  console, TextEncoder, TextDecoder,
  Math, JSON, Date, Set, Map, Array, Object, String, Number, Boolean, RegExp, Error, Promise,
  parseInt, parseFloat, isNaN, isFinite, encodeURIComponent, decodeURIComponent,
  setTimeout, clearTimeout, setInterval, clearInterval,
  navigator: { userAgent: 'qb-ci-test' },
  location: { href: 'file:///android_asset/index.html', protocol: 'file:' },
  localStorage: {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => lsStore.set(k, String(v)),
    removeItem: (k) => lsStore.delete(k),
    clear: () => lsStore.clear(),
  },
  document: {
    getElementById: (id) => { if (!elements.has(id)) elements.set(id, makeDummyEl(id)); return elements.get(id); },
    querySelector: () => makeDummyEl('q'),
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: (tag) => makeDummyEl(tag),
    body: makeDummyEl('body'),
    documentElement: makeDummyEl('root'),
    hidden: false,
  },
  window: null,
  indexedDB: {
    open: () => {
      const req = { result: mockDB, onupgradeneeded: null, onsuccess: null, onerror: null, onblocked: null };
      setTimeout(() => { if (req.onsuccess) req.onsuccess({ target: req }); }, 0);
      return req;
    },
  },
  fetch: () => Promise.reject(new Error('offline')),
};
sandbox.window = sandbox;
sandbox.window.addEventListener = () => {};

vm.createContext(sandbox);
vm.runInContext(
  jsCode +
    `;globalThis.__E__={
      _NORMALIZE_RULES, initDB, _loadAndMigrateUserState, flushUserStateNow,
      _dirtyKeys, _memState, _idbGetAllUserState, state,
      STORAGE_KEY_PROG, STORAGE_KEY_BM, STORAGE_KEY_DAILY, STORAGE_KEY_HIST, STORAGE_KEY_EXAM_DATE,
      getStableHash, getLegacyV1Hash, extractOrderedTwistSig,
      deduplicateQuestions, applySelectedPreset, logAttemptRecord,
      summarizeEVGuesses, computeMomentumRadar
    };`,
  sandbox
);
const E = sandbox.__E__;
const $ = (id) => sandbox.document.getElementById(id);

// 4. normalize_rules.json parity with JS
for (const k of ['unicode_fracs', 'latex_tokens', 'cdot_chars']) {
  assert.equal(JSON.stringify(E._NORMALIZE_RULES[k]), JSON.stringify(rulesJson[k]), `Mismatch in _NORMALIZE_RULES.${k}`);
}
logPass('normalize_rules.json Parity', 'matches JS _NORMALIZE_RULES');

// 5. 5-store localStorage -> IDB migration + idempotency + tx.onerror recovery
const sampleProg = { abc12345: { box: 2, due: '2026-12-20', attempts: 3, correct: 2 } };
const sampleBm = { abc12345: 1 };
const sampleDaily = { '2026-12-14': { count: 10, points: 80 } };
const sampleHist = [{ date: '2026-12-14', score: 18, total: 20 }];
lsStore.set(E.STORAGE_KEY_PROG, JSON.stringify(sampleProg));
lsStore.set(E.STORAGE_KEY_BM, JSON.stringify(sampleBm));
lsStore.set(E.STORAGE_KEY_DAILY, JSON.stringify(sampleDaily));
lsStore.set(E.STORAGE_KEY_HIST, JSON.stringify(sampleHist));
lsStore.set(E.STORAGE_KEY_EXAM_DATE, '2027-01-20');

await E.initDB();
const idb1 = await E._idbGetAllUserState();
assert.equal(idb1.migrated, true);
assert.equal(idb1.examDate, '2027-01-20');
assert.equal(JSON.stringify(idb1.daily), JSON.stringify(sampleDaily));
assert.equal(JSON.stringify(idb1.history), JSON.stringify(sampleHist));

lsStore.clear();
E._memState.examDate = '';
await E._loadAndMigrateUserState();
assert.equal(E._memState.examDate, '2027-01-20');
logPass('IDB 5-Store Migration & Idempotency', 'migrated=true, survives localStorage clear');

forceTxFail = true;
E._memState.examDate = '2027-03-01';
E._dirtyKeys.add('examDate');
await E.flushUserStateNow();
assert.equal(E._dirtyKeys.has('examDate'), true, '_dirtyKeys must restore on tx.onerror');
forceTxFail = false;
await E.flushUserStateNow();
const idb2 = await E._idbGetAllUserState();
assert.equal(idb2.examDate, '2027-03-01');
logPass('Flush Failure Recovery', 'restoreDirty restores keys on tx.onerror and persists on retry');

// 6. state.negMark logging & neg=0 preservation
E.state.examMode = 'exam';
E.state.negMark = 0.5;
$('cfg-negative').value = '0.25';
E.logAttemptRecord({ question: 'q1', options: ['a', 'b', 'c', 'd'] }, false, 'guess', 4);
E.state.negMark = 0;
E.logAttemptRecord({ question: 'q2', options: ['a', 'b', 'c', 'd'] }, true, 'guess', 3);
await new Promise(r => setTimeout(r, 20));
const atts = Array.from(idbStores.attempts.values());
assert.equal(atts[0].neg, 0.5);
assert.equal(atts[1].neg, 0);
logPass('Attempt Neg Logging', 'reads state.negMark and preserves neg=0');

// 7. Preset custom neg (0.3), cfg-minutes, cfg-count
E._memState.customPresets = { du_ka: { count: 55, time_min: 42, neg: 0.3, verified: false } };
$('cfg-mode').value = 'exam';
E.applySelectedPreset('du_ka');
assert.equal($('cfg-negative').value, '0.3');
assert.equal($('cfg-minutes').value, '42');
assert.equal($('cfg-count').value, '55');
logPass('Preset Application', 'custom neg 0.3, cfg-minutes=42, cfg-count=55');

// 8. EV Audit Wilson CI + mixed neg breakEven
const ev19 = E.summarizeEVGuesses(Array.from({ length: 19 }, () => ({ conf: 'guess', ok: true, opts: 4, neg: 0.25 })));
assert.equal(ev19.ready, false);
const ev6 = E.summarizeEVGuesses(Array.from({ length: 20 }, (_, i) => ({ conf: 'guess', ok: i < 6, opts: 4, neg: 0.25 })));
assert.equal(ev6.verdict, 'uncertain');
const ev16 = E.summarizeEVGuesses(Array.from({ length: 20 }, (_, i) => ({ conf: 'guess', ok: i < 16, opts: 4, neg: 0.25 })));
assert.equal(ev16.verdict, 'positive');
const evMixed = E.summarizeEVGuesses([
  ...Array.from({ length: 10 }, () => ({ conf: 'guess', ok: true, opts: 4, neg: 0 })),
  ...Array.from({ length: 10 }, () => ({ conf: 'guess', ok: false, opts: 4, neg: 0.5 })),
]);
assert.ok(Math.abs(evMixed.breakEven - 1 / 6) < 1e-6);
logPass('EV Guessing Audit', '19 gated, 6/20 uncertain, 16/20 positive, mixed-neg exact breakEven');

// 9. Momentum Radar: untagged exclusion + flat topic + rising topic
const rawCopies = [
  { question: 'Newton 2nd law', options: ['F=ma', 'F=mv', 'F=m/a', 'F=ma^2'], correct_index: 0, varsity: 'DU', source: 'DU 18-19', topic: 'Mechanics' },
  { question: 'Newton 2nd law', options: ['F=ma', 'F=mv', 'F=m/a', 'F=ma^2'], correct_index: 0, varsity: 'DU', source: 'DU 20-21', topic: 'Mechanics' },
  { question: 'Newton 2nd law', options: ['F=ma', 'F=mv', 'F=m/a', 'F=ma^2'], correct_index: 0, varsity: 'DU', source: 'DU 24-25', topic: 'Mechanics' },
];
const deduped = E.deduplicateQuestions(rawCopies);
assert.equal(deduped.length, 1);
assert.equal(deduped[0]._examSittings.length, 3);
const untagged = Array.from({ length: 80 }, (_, i) => ({ topic: 'PracticeOnly', source: `Board 202${i % 4}`, year: 2023 }));
const momDedup = E.computeMomentumRadar([...deduped, ...untagged], 2021);
assert.equal(momDedup.totalPrior, 2);
assert.equal(momDedup.totalRecent, 1);
assert.equal(momDedup.rows.some(r => r.topic === 'PracticeOnly'), false);

const flatPool = [
  ...Array.from({ length: 50 }, (_, i) => ({ topic: i < 5 ? 'Flat' : `OP_${i}`, _examSittings: [{ varsity: `VP_${i}`, year: 2019, unit: 'A' }] })),
  ...Array.from({ length: 500 }, (_, i) => ({ topic: i < 50 ? 'Flat' : `OR_${i}`, _examSittings: [{ varsity: `VR_${i}`, year: 2023, unit: 'A' }] })),
];
const momFlat = E.computeMomentumRadar(flatPool, 2021);
const flatRow = momFlat.rows.find(r => r.topic === 'Flat');
assert.equal(flatRow.trend, 'uncertain');
assert.ok(Math.abs(flatRow.priorShare - 0.1) < 1e-6 && Math.abs(flatRow.recentShare - 0.1) < 1e-6);
logPass('Momentum Radar', '_examSittings split, 80 untagged excluded, flat 10%->10% uncertain');

// 10. Export JS hashes for Python parity check
const jsHashes = golden.map(g => ({
  name: g.name,
  ha: E.getStableHash(g.q1),
  hb: E.getStableHash(g.q2),
  ha_v1: E.getLegacyV1Hash(g.q1),
  hb_v1: E.getLegacyV1Hash(g.q2),
  sa: E.extractOrderedTwistSig(g.q1.question),
  sb: E.extractOrderedTwistSig(g.q2.question),
}));
fs.writeFileSync(path.join(ROOT, 'tests', '_js_golden_out.json'), JSON.stringify(jsHashes, null, 2), 'utf8');
logPass('Golden Hash Export', `${jsHashes.length} pairs computed`);

// 11. v4.14.5 Audit regression checks (XSS, heatmap, profile modal, local date, import validation)
const htmlSrc = fs.readFileSync(path.join(ROOT, 'app', 'src', 'main', 'assets', 'index.html'), 'utf8');
assert.ok(htmlSrc.includes("escapeHtml(String(q.type || 'mcq').toUpperCase())"), 'q.type must be escaped in renderQuestion');
assert.ok(htmlSrc.includes("escapeHtml(h.date || '')"), 'h.date must be escaped in renderHistory');
assert.ok(htmlSrc.includes('/^https?:\\/\\//i.test(p.source_url.trim())'), 'source_url must validate http/https scheme');
assert.ok(htmlSrc.includes("Number(rec.solved || rec.q || rec.count || 0)"), 'heatmap must read rec.solved');
assert.ok(htmlSrc.includes("function openProfileModal() {\n      renderProfileUI();\n      refreshGoogleAuthUI();"), 'openProfileModal must refresh Google auth UI');
assert.ok(htmlSrc.includes("if (typeof renderProfileUI === 'function') renderProfileUI();"), '_applyPersonalBackupPayload must call renderProfileUI');
assert.ok(htmlSrc.includes('const key = _localDateStr(dt);'), '7-day chart must use _localDateStr(dt)');
assert.ok(htmlSrc.includes("const ok = await _applyPersonalBackupPayload(data);") && htmlSrc.includes("finally { e.target.value = ''; }"), 'local JSON import must validate return value and reset input');
assert.ok(htmlSrc.includes("['progress', 'bookmarks', 'notes', 'daily', 'history', 'examDate', 'profileName', 'customPresets', 'syllabusYear']"), 'scheduleUserStateFlush fallback keys must include notes and profileName');
logPass('v4.14.5 Audit Regressions', 'XSS guards, heatmap rec.solved, profile sync, local date, import check');

// 12. CSS <style> brace balance & no accidental rule nesting (v4.15.4 regression guard)
{
  const styleMatch = htmlSrc.match(/<style[^>]*>([\s\S]*?)<\/style>/i);
  assert.ok(styleMatch, 'Missing <style> block in index.html');
  const css = styleMatch[1].replace(/\/\*[\s\S]*?\*\//g, '').replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g, '""');
  let depth = 0;
  let atRuleDepth = [];
  let badNests = [];
  const lines = css.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    for (let j = 0; j < line.length; j++) {
      const ch = line[j];
      if (ch === '{') {
        const before = line.slice(0, j).trim();
        const isAtRule = /^@(media|keyframes|supports|-webkit-keyframes)\b/i.test(before);
        if (depth > 0 && atRuleDepth.every(Boolean) === false) {
          badNests.push(`line ${i + 1}: ${before || line.trim()}`);
        }
        atRuleDepth.push(isAtRule);
        depth++;
      } else if (ch === '}') {
        depth--;
        assert.ok(depth >= 0, `CSS extra closing brace at style line ${i + 1}`);
        atRuleDepth.pop();
      }
    }
  }
  assert.equal(depth, 0, `CSS <style> unbalanced braces: final depth=${depth}`);
  assert.equal(badNests.length, 0, `Unexpected CSS nested blocks: ${badNests.slice(0, 3).join('; ')}`);
  logPass('CSS <style> Brace Balance', 'depth=0, 0 unexpected nested blocks');

  // 13. v4.15.6 Theme CSS regression checks
  const rawStyle = styleMatch[1];
  assert.ok(/\.quick-title\s*\{[^}]*color:\s*inherit\s*;/.test(rawStyle), '.quick-title must use color: inherit');
  assert.ok(!/\.quick-title\s*\{[^}]*color:\s*var\(--text\)/.test(rawStyle), '.quick-title must not use color: var(--text)');
  assert.ok(
    /html\[data-style="acid"\]\s*#main-nav\s*\{[^}]*padding:\s*0\s+0\s+env\(safe-area-inset-bottom\)\s+0\s*!important\s*;/.test(rawStyle),
    'Acid #main-nav must preserve env(safe-area-inset-bottom)'
  );
  assert.ok(
    !/html\[data-style="bauhaus"\]\s*\.quick-tile:nth-child\(3n\+[123]\)/.test(rawStyle),
    'Bauhaus .subj-card:nth-child(3n+...) must not include .quick-tile:nth-child(3n+...)'
  );
  assert.ok(
    !/html\[data-style="acid"\]\[data-theme="dark"\]\s*\.subj-card,\s*html\[data-style="acid"\]\[data-theme="dark"\]\s*\.quick-tile/.test(rawStyle),
    'Acid dark .subj-card border-top must not override .quick-tile'
  );
  assert.ok(
    !/html\[data-style="acid"\]\[data-theme="dark"\]\s*\.top-tab\.active,\s*html\[data-style="acid"\]\[data-theme="dark"\]\s*\.nav-btn\.active\s+\.nav-icon-wrap/.test(rawStyle),
    'Acid dark .top-tab.active must not override .nav-btn.active .nav-icon-wrap'
  );
  assert.ok(
    !/html\[data-style="comic"\]\[data-theme="dark"\]\s*\.nav-btn\.active\s+\.nav-icon-wrap/.test(rawStyle),
    'Comic dark mode must not override .nav-btn.active .nav-icon-wrap color'
  );
  assert.ok(
    /html\[data-style="bauhaus"\]\s*\.quick-tile:nth-child\(5\)\s*\.quick-sub\s*\{[^}]*color:\s*#333333\s*!important\s*;/.test(rawStyle),
    'Bauhaus tile 5 .quick-sub must use #333333'
  );
  assert.ok(
    /html\[data-style="bauhaus"\]\[data-theme="dark"\]\s*\.quick-tile:nth-child\(4\)\s*\{[^}]*border-color:\s*#F2EFE9\s*!important\s*;/.test(rawStyle),
    'Bauhaus dark tile 4 must have #F2EFE9 border-color'
  );
  assert.ok(
    /html\[data-style="comic"\]\s*\.challenge-bar\s*>\s*\*\s*\{[^}]*transform:\s*skewX\(4deg\)\s*;/.test(rawStyle),
    'Comic .challenge-bar > * must un-skew by 4deg'
  );
  logPass('v4.15.6 Theme CSS Regressions', '.quick-title inherit, Acid safe-area, specificity conflicts removed');
}

const summary = `## QB Master Node.js Test Report\n\n${reportLines.join('\n')}\n`;
fs.writeFileSync(path.join(ROOT, 'tests', 'test-report.txt'), summary, 'utf8');
if (process.env.GITHUB_STEP_SUMMARY) {
  fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary, 'utf8');
}
