import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../config_center/web/app.js', import.meta.url), 'utf8');
const readinessSnippet = source.match(/  function toolReadiness\(tool\) \{[\s\S]*?\n  \}/)[0];
const prepareSnippet = source.match(/  async function prepareSelectedTools\(btn\) \{[\s\S]*?\n  \}/)[0];

test('downloaded upstream entry is not shown ready when its runtime is missing', () => {
  const read = vm.runInNewContext(readinessSnippet + '\ntoolReadiness');
  assert.equal(read({installed: true, readiness: {ready: false, state: 'setup-required'}}).ready, false);
});

test('first-use preparation saves selected games then requests only missing dependencies', async () => {
  const events = [], state = {pending: new Map()}, button = {disabled: false};
  const prepare = vm.runInNewContext(prepareSnippet + '\nprepareSelectedTools', {
    S: state,
    saveAll: async () => events.push('save'),
    getJSON: async () => ({requirements: [
      {key: 'bettergi', readiness: {ready: true}},
      {key: 'onedragon', readiness: {ready: false}},
    ]}),
    postJSON: async (path, body) => {events.push({path, keys: [...body.keys]}); return {ok: true};},
    fail: () => false, toast() {}, render: async () => events.push('render'),
  });
  await prepare(button);
  assert.equal(events[0], 'save');
  assert.equal(events[1].path, '/tools/install');
  assert.deepEqual(events[1].keys, ['onedragon']);
  assert.equal(button.disabled, false);
});

test('failed first-use settings save prevents downloads and keeps the button usable', async () => {
  const state = {pending: new Map([['unsaved', {}]])}, button = {disabled: false};
  let requests = 0;
  const prepare = vm.runInNewContext(prepareSnippet + '\nprepareSelectedTools', {
    S: state, saveAll: async () => {}, toast() {},
    getJSON: async () => {requests++;}, postJSON: async () => {requests++;},
  });
  await prepare(button);
  assert.equal(requests, 0);
  assert.equal(state.pending.size, 1);
  assert.equal(button.disabled, false);
});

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

const saveSnippet = source.match(/  async function saveAll\(\) \{[\s\S]*?\n  \}/)[0];
const accountsSnippet = source.match(/  async function pageAccounts\(v\) \{[\s\S]*?\n  \}/)[0];

function accountPageFixture({failSave = false} = {}) {
  const store = {genshin: {account: 'fixture-user@example.invalid'}};
  const state = {pending: new Map(), saving: false};
  const messages = [], requests = [];
  const node = (tag, cls, text = '') => ({
    tag, className: cls, textContent: text, children: [], dataset: {}, value: '',
    classList: {add() {}},
    appendChild(child) {this.children.push(child); return child;},
    setAttribute(key, value) {this[key] = value;},
  });
  const view = node('main');
  const context = {
    S: state, Date,
    el: node,
    clear: v => {v.children = [];},
    card: (title, description) => {
      const result = node('section');
      result.appendChild(node('h2', '', title));
      result.appendChild(node('p', '', description));
      return result;
    },
    hint: text => node('p', '', text),
    badge: text => node('span', '', text),
    loginNotice() {},
    switchBox: () => ({...node('button'), onclick() {}}),
    pv: (fid, path, fallback) => state.pending.get(fid + '|' + path)?.value ?? fallback,
    setPending: (fid, path, value) => state.pending.set(fid + '|' + path, {fid, path, value}),
    updateSaveBar() {}, markSaved() {}, fidLabel: fid => fid,
    toast: message => messages.push(message),
    fail: response => response?.ok === false,
    loadOurs: async () => ({games: {}}),
    getJSON: async () => ({
      configured_auto_login: false, login: {configured_enabled: false},
      saved_at: store.genshin.password ? '2026-11-30 08:00:00' : '',
      games: [{game: 'genshin', name: '原神', account: 'fix***lid',
        has_password: !!store.genshin.password, missing_credentials: []}],
    }),
    postJSON: async (path, body) => {
      requests.push({path, body});
      if (failSave) return {ok: false, error: 'Synthetic write failure'};
      assert.equal(path, '/accounts');
      Object.assign(store.genshin, body.genshin);
      return {ok: true};
    },
  };
  const page = vm.runInNewContext(accountsSnippet + '\npageAccounts', context);
  context.render = async () => page(view);
  const save = vm.runInNewContext(saveSnippet + '\nsaveAll', context);
  const nodes = current => [current, ...current.children.flatMap(nodes)];
  const password = () => nodes(view).find(item => item.tag === 'input' && item.type === 'password');
  const visibleText = () => nodes(view).map(item => item.textContent).join('\n');
  return {store, state, messages, requests, page, view, save, password, visibleText};
}

test('password save clears only the input and persistently confirms the saved password', async () => {
  const fixture = accountPageFixture();
  const replacement = '  00123/Synthetic!  ';
  await fixture.page(fixture.view);
  fixture.password().value = replacement;
  fixture.password().oninput();
  assert.match(fixture.visibleText(), /本次新密码尚未保存/);
  await fixture.save();
  assert.equal(fixture.store.genshin.password, replacement);
  assert.equal(fixture.password().value, '');
  assert.equal(fixture.state.pending.size, 0);
  assert.match(fixture.visibleText(), /密码已保存（输入框留空会保留）/);
  assert.match(fixture.visibleText(), /账号配置最近保存/);
  assert.match(fixture.messages.join('\n'), /原神密码已更新并保存/);
  assert.match(fixture.messages.join('\n'), /输入框已清空以保护隐私/);
  assert.ok(!fixture.visibleText().includes(replacement));
  assert.ok(!fixture.messages.join('\n').includes(replacement));
  await fixture.page(fixture.view);
  assert.equal(fixture.password().value, '');
  assert.match(fixture.visibleText(), /密码已保存（输入框留空会保留）/);
  assert.equal(fixture.requests.length, 1);
});

test('failed password save retains the new draft instead of claiming it was saved', async () => {
  const fixture = accountPageFixture({failSave: true});
  await fixture.page(fixture.view);
  fixture.password().value = 'Synthetic/new-password';
  fixture.password().oninput();
  await fixture.save();
  assert.equal(fixture.password().value, 'Synthetic/new-password');
  assert.equal(fixture.store.genshin.password, undefined);
  assert.equal(fixture.state.pending.size, 1);
  assert.match(fixture.visibleText(), /本次新密码尚未保存/);
  assert.ok(!fixture.messages.join('\n').includes('密码已更新并保存'));
});

test('overview shows each game result, time and safe failure explanation', async () => {
  const overview = source.match(/  async function pageOverview\(v\) \{[\s\S]*?\n  \}/)[0];
  const gameBadge = source.match(/  function gameBadge\(last\) \{[\s\S]*?\n  \}/)[0];
  const node = (tag = '', cls = '', text = '') => ({
    tag, className: cls, textContent: text, children: [],
    appendChild(child) {this.children.push(child); return child;},
  });
  const fixture = {
    games: [
      {key: 'genshin', name: '原神', enabled: true, last: {ok: true, status: 'ok', at: '2026-12-06 07:18:28'}},
      {key: 'starrail', name: '崩铁', enabled: true, last: {ok: true, status: 'ok', at: '2026-12-06 07:42:54'}},
      {key: 'zzz', name: '绝区零', enabled: true, last: {ok: false, status: 'error', at: '2026-12-06 07:42:55', reason: '显示设置备份未完成恢复，自动工具未启动。'}},
    ], tools: [],
  };
  const page = vm.runInNewContext(gameBadge + '\n' + overview + '\npageOverview', {
    S: {}, clear() {}, el: node, $: () => node(), loginNotice() {},
    getJSON: async () => fixture, card: text => node('section', '', text),
    badge: (text, cls) => node('span', cls, text), hint: text => node('p', '', text),
    switchBox: () => node(), buttons: () => node(), updateJobLine() {},
    loadUpdates: async () => ({tools: []}),
    setInterval: () => 1, document: {body: {contains: () => true}},
  });
  const view = node();
  await page(view);
  const nodes = current => [current, ...current.children.flatMap(nodes)];
  const all = nodes(view), text = all.map(item => item.textContent).join('\n');
  assert.equal(all.filter(item => item.textContent === '成功').length, 2);
  assert.equal(all.filter(item => item.textContent === '失败').length, 1);
  for (const game of fixture.games) assert.ok(text.includes(game.last.at));
  assert.match(text, /显示设置备份未完成恢复，自动工具未启动/);
});
