/* node tests/verify_feature_web.js <generated-site> <python-expectations.json> */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const [site, expectedFile] = process.argv.slice(2);
const context = vm.createContext({window: {}});
for (const file of ['data/feature_db_data.js', 'app.js']) {
  vm.runInContext(fs.readFileSync(path.join(site, file), 'utf8'), context, {filename: file});
}
const data = context.window.__XS_FEATURE_DB__;
const api = context.window.XSFeatureWeb;
assert.deepEqual(JSON.parse(JSON.stringify(data)), JSON.parse(fs.readFileSync(path.join(site, 'data/feature_db_data.json'), 'utf8')));
const results = [];
for (const test of JSON.parse(fs.readFileSync(expectedFile, 'utf8'))) {
  const result = api.similar(data, test.options);
  const actual = JSON.parse(JSON.stringify(result.features.map(v => ({id: v.feature_id, score: v.score, reasons: v.match_reasons}))));
  assert.equal(actual.length, test.expected.length, test.label);
  for (let i = 0; i < actual.length; i++) {
    assert.equal(actual[i].id, test.expected[i].id, `${test.label} rank ${i + 1}`);
    assert.ok(Math.abs(actual[i].score - test.expected[i].score) < .000002, `${test.label} score ${i + 1}`);
    const a = actual[i].reasons, e = test.expected[i].reasons;
    for (const key of ['words', 'expanded_words', 'subsystems', 'exact_files', 'same_directory_files', 'ancestor_directory_files', 'file_idf']) {
      if (e[key]) assert.deepEqual(a[key], e[key], `${test.label}: ${key}`);
    }
    if (e.performance) {
      assert.ok(Math.abs(a.performance.cosine - e.performance.cosine) < 1e-12);
      for (const key of ['overlap', 'common_positive', 'common_negative', 'opposite', 'config', 'transition_id']) assert.deepEqual(a.performance[key], e.performance[key]);
    }
  }
  results.push({label: test.label, top: result.features.slice(0, 3).map(v => ({title: v.title, score: v.score}))});
}
assert.throws(() => api.performanceInput(data, 'mcf:0,milc:0,gobmk:0'));
assert.throws(() => api.performanceInput(data, 'mcf:nan,milc:1,gobmk:2'));
assert.throws(() => api.performanceInput(data, 'mcf:1,milc:2'));
assert.throws(() => api.performanceInput(data, 'missing:1,milc:2,gobmk:3'));
const vector = api.performanceInput(data, '{"429.mcf":-13.9,"milc":23.2,"gobmk":-9.2}');
assert.equal(vector.mcf, -13.9);
assert.equal(api.tokens('VictimBtb caches queues').join(','), 'victim,btb,cache,queue');
process.stdout.write(JSON.stringify({status: 'ok', cases: results}, null, 2) + '\n');
