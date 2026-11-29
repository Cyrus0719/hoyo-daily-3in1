import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../config_center/web/app.js', import.meta.url), 'utf8');
const snippet = source.match(/  function getJSON\(p\) \{[\s\S]*?\n  \}/)[0];
function helper(response) {
  return vm.runInNewContext('var API="/api";\n' + snippet + '\ngetJSON', {
    fetch: async () => response,
  });
}

test('GET errors display the server explanation instead of becoming a broken page payload', async () => {
  const getJSON = helper({ok: false, status: 404, json: async () => ({ok: false, error: 'Configuration file is missing'})});
  await assert.rejects(getJSON('/accounts'), /Configuration file is missing/);
});

test('HTTP 200 application errors are rejected too', async () => {
  const getJSON = helper({ok: true, status: 200, json: async () => ({ok: false, msg: 'Paused by login protection'})});
  await assert.rejects(getJSON('/summary'), /Paused by login protection/);
});

test('successful payloads keep their original contract', async () => {
  const payload = {games: []};
  const getJSON = helper({ok: true, status: 200, json: async () => payload});
  assert.equal(await getJSON('/accounts'), payload);
});
