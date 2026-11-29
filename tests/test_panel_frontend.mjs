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

const pendingSnippet = source.match(/  function hasPendingLoginChanges\(\) \{[\s\S]*?\n  \}/)[0];
const policySnippet = source.match(/  async function updateLoginPolicy\(configured\) \{[\s\S]*?\n  \}/)[0];
function policyHelper(pending) {
  const requests = [], messages = [];
  const state = {pending: new Map(pending.map((item, index) => [index, item]))};
  const update = vm.runInNewContext(pendingSnippet + '\n' + policySnippet + '\nupdateLoginPolicy', {
    S: state,
    postJSON: async (path, body) => {requests.push({path, body}); return {ok: true};},
    toast: (message) => messages.push(message),
  });
  return {update, requests, messages, state};
}

test('enabling with account or per-game drafts sends zero policy requests', async () => {
  for (const draft of [{fid: 'accounts', path: 'genshin.password', value: 'dummy-new-password'},
                       {fid: 'ours', path: 'games.zzz.auto_login', value: false}]) {
    const helper = policyHelper([draft]);
    assert.equal(await helper.update(false), null);
    assert.equal(helper.requests.length, 0);
    assert.match(helper.messages[0], /请先保存账号/);
    assert.equal(helper.state.pending.size, 1);
    assert.ok(!helper.messages.join('').includes('dummy-new-password'));
  }
});

test('disabling always works and preserves login drafts', async () => {
  const helper = policyHelper([{fid: 'accounts', path: 'genshin.password', value: 'dummy-new-password'}]);
  assert.equal((await helper.update(true)).ok, true);
  assert.equal(helper.requests.length, 1);
  assert.equal(helper.requests[0].path, '/login/policy');
  assert.equal(helper.requests[0].body.enabled, false);
  assert.equal(helper.state.pending.size, 1);
});

test('unrelated unsaved settings do not prevent explicit login opt-in', async () => {
  const helper = policyHelper([{fid: 'ours', path: 'games.genshin.party_name', value: 'example'}]);
  await helper.update(false);
  assert.equal(helper.requests.length, 1);
  assert.equal(helper.requests[0].body.enabled, true);
});
