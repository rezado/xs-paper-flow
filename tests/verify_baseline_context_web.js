/* node tests/verify_baseline_context_web.js <site> <runtime> <chromium> <http-base> */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {spawn} = require('node:child_process');

const [site, runtime, chromium, httpBase] = process.argv.slice(2);
const downloadDir = path.resolve(runtime, 'browser-downloads');
fs.mkdirSync(downloadDir, {recursive: true});
const browser = spawn(chromium, ['--headless', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
  '--no-first-run', '--remote-debugging-pipe', `--user-data-dir=${path.resolve(runtime, 'chromium-profile')}`],
  {stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe']});
let nextId = 0, buffer = '';
const pending = new Map(), errors = [];
let browserLog = '';
browser.stderr.on('data', bytes => { browserLog += bytes.toString(); });
function rejectPending(error) {
  for (const entry of pending.values()) entry.reject(error);
  pending.clear();
}
browser.on('error', rejectPending);
browser.on('exit', (code, signal) => rejectPending(new Error(`Chromium exited (${code ?? signal}): ${browserLog.slice(0, 1200)}`)));
for (const pipe of [browser.stdio[3], browser.stdio[4]]) pipe.on('error', rejectPending);
browser.stdio[4].on('data', bytes => {
  buffer += bytes.toString();
  for (let end; (end = buffer.indexOf('\0')) >= 0;) {
    const message = JSON.parse(buffer.slice(0, end)); buffer = buffer.slice(end + 1);
    if (message.id) {
      const entry = pending.get(message.id); pending.delete(message.id);
      if (message.error) entry.reject(new Error(JSON.stringify(message.error)));
      else entry.resolve(message.result);
    } else if (message.method === 'Runtime.exceptionThrown' ||
      (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') ||
      (message.method === 'Log.entryAdded' && message.params.entry.level === 'error')) errors.push(message);
  }
});
function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++nextId; pending.set(id, {resolve, reject});
    browser.stdio[3].write(JSON.stringify({id, method, params, ...(sessionId ? {sessionId} : {})}) + '\0');
  });
}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function evaluate(session, expression) {
  const result = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true}, session);
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
  return result.result.value;
}
async function waitFor(session, expression) {
  for (let i = 0; i < 160; i++) {
    if (await evaluate(session, expression)) return;
    await delay(50);
  }
  throw new Error('Timed out: ' + expression);
}
(async () => {
  await send('Browser.setDownloadBehavior', {behavior: 'allow', downloadPath: downloadDir});
  const results = [];
  const svgFiles = fs.readdirSync(path.join(site, 'report/assets')).filter(n => n.endsWith('.svg'));
  for (const base of [pathToFileURL(path.resolve(site, 'index.html')).href, httpBase + 'index.html']) {
    const {targetId} = await send('Target.createTarget', {url: 'about:blank'});
    const {sessionId: session} = await send('Target.attachToTarget', {targetId, flatten: true});
    await send('Page.enable', {}, session); await send('Runtime.enable', {}, session); await send('Log.enable', {}, session);
    await send('Page.navigate', {url: base + '#revival'}, session);
    await waitFor(session, 'window.__XS_FEATURE_READY__ || window.__XS_FEATURE_ERROR__');
    assert.equal(await evaluate(session, 'window.__XS_FEATURE_ERROR__ || null'), null);
    assert.ok(await evaluate(session, "document.querySelectorAll('#revival-candidates .revival-card').length > 0"));
    assert.ok(await evaluate(session, "document.querySelector('#revival-baseline').textContent.includes(window.__XS_FEATURE_DB__.context.revival.current_context.date)"));
    assert.ok(await evaluate(session, "document.querySelector('#revival-candidates').textContent.includes('机制状态 / UNKNOWN')"));
    assert.ok(await evaluate(session, "document.querySelector('#revival-candidates').textContent.includes('历史高敏')"));
    const originalCount = await evaluate(session, "document.querySelectorAll('.revival-card').length");
    await evaluate(session, "document.querySelector('#revival-module').value='bpu';document.querySelector('#revival-module').dispatchEvent(new Event('change'))");
    const filteredCount = await evaluate(session, "document.querySelectorAll('.revival-card').length");
    assert.ok(filteredCount > 0 && filteredCount < originalCount);
    await evaluate(session, "document.querySelector('#revival-tier').value='HIGH';document.querySelector('#revival-tier').dispatchEvent(new Event('change'))");
    assert.ok(await evaluate(session, "[...document.querySelectorAll('.revival-card')].every(v=>v.textContent.includes('HIGH'))"));
    await evaluate(session, "document.querySelector('#revival-tier').value='';document.querySelector('#revival-tier').dispatchEvent(new Event('change'))");
    await evaluate(session, "document.querySelector('#revival-candidates [data-feature]').click()");
    assert.ok(await evaluate(session, "!document.querySelector('#detail-drawer').hidden && document.querySelector('.baseline-evolution').textContent.includes('allow_prune = false')"));
    assert.ok(await evaluate(session, "document.querySelector('.baseline-evolution').textContent.includes('当前可迁移性')"));
    await evaluate(session, "document.querySelector('#close-drawer').click()");
    const filename = path.join(downloadDir, 'revival_candidates.json');
    if (fs.existsSync(filename)) fs.unlinkSync(filename);
    await evaluate(session, "document.querySelector('#revival-export').click()");
    for (let i = 0; i < 100 && !fs.existsSync(filename); i++) await delay(50);
    const exported = JSON.parse(fs.readFileSync(filename, 'utf8'));
    assert.equal(exported.candidates.length, filteredCount);
    assert.ok(exported.candidates.every(c => c.feature_concept.subsystems.includes('bpu') && c.allow_prune === false));
    const svgs = svgFiles.map(name => fs.readFileSync(path.join(site, 'report/assets', name), 'utf8'));
    assert.ok(await evaluate(session, `${JSON.stringify(svgs)}.every(s=>!new DOMParser().parseFromString(s,'image/svg+xml').querySelector('parsererror'))`));
    results.push({protocol: base.startsWith('file:') ? 'file' : 'http', candidates: originalCount,
      filtered: filteredCount, exported: exported.candidates.length, svg_documents: svgs.length});
    await send('Target.closeTarget', {targetId});
  }
  assert.equal(errors.length, 0, JSON.stringify(errors));
  process.stdout.write(JSON.stringify({status: 'ok', results, javascript_errors: errors.length}, null, 2) + '\n');
})().catch(error => { process.stderr.write(error.stack + '\n'); process.exitCode = 1; }).finally(() => browser.kill());
setTimeout(() => { process.stderr.write('Browser verification timeout\n'); browser.kill(); process.exit(1); }, 45000).unref();
