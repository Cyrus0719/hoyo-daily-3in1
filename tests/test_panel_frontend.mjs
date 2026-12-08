import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../config_center/web/app.js', import.meta.url), 'utf8');
test('network readiness is displayed separately from login and task failures', () => {
  const snippet = source.match(/  function gameBadge\(last\) \{[\s\S]*?\n  \}/)[0];
  const gameBadge = vm.runInNewContext(snippet + '\ngameBadge', {badge: (text, kind) => ({text, kind})});
  const value = gameBadge({status: 'network', ok: false});
  assert.match(value.text, /网络未就绪/);
  assert.equal(value.kind, 'warn');
});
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

const installSnippet = source.match(/  async function installTool\(key, btn\) \{[\s\S]*?\n  \}/)[0];

test('failed update request restores the button and visibly explains the error', async () => {
  const messages = [], button = {textContent: '更新到最新', disabled: false};
  const install = vm.runInNewContext(installSnippet + '\ninstallTool', {
    S: {}, postJSON: async () => {throw new Error('Synthetic connection failure');},
    toast: message => messages.push(message), fail: () => false,
    updateToolState() {}, startToolPolling() {},
  });
  await install('march7th', button);
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, '更新到最新');
  assert.match(messages.join('\n'), /Synthetic connection failure/);
});

test('a lost install response reconciles progress without submitting the update twice', async () => {
  const requests = [], polling = [], messages = [], state = {};
  const button = {textContent: '更新到最新', disabled: false};
  const install = vm.runInNewContext(installSnippet + '\ninstallTool', {
    S: state, postJSON: async path => {requests.push('POST ' + path); throw new Error('Synthetic lost response');},
    getJSON: async path => {requests.push('GET ' + path); return {state: {running: true, phase: '下载中'}, checking: false};},
    toast: message => messages.push(message), fail: () => false,
    updateToolState: value => {state.toolState = value;}, startToolPolling: value => polling.push(value),
  });
  await install('march7th', button);
  assert.deepEqual(requests, ['POST /tools/install', 'GET /tools/state']);
  assert.equal(state.toolState.running, true);
  assert.equal(button.disabled, true);
  assert.equal(polling.length, 1);
  assert.match(messages.join('\n'), /Synthetic lost response/);
});

test('tool progress polls one fast request at a time and refreshes cards once after completion', async () => {
  const match = source.match(/  function startToolPolling\(st\) \{[\s\S]*?\n  \}/);
  assert.ok(match, 'tool installation needs a shared single-flight progress watcher');
  const requests = [], messages = [], updates = [];
  const state = {page: 'tools', toolsTimer: null, updates: {tools: ['old-version']}};
  let tick, resolveRequest, rendered = 0, cleared = 0;
  const start = vm.runInNewContext(match[0] + '\nstartToolPolling', {
    S: state,
    getJSON: path => {requests.push(path); return new Promise(resolve => {resolveRequest = resolve;});},
    updateToolState: value => updates.push(value),
    toast: message => messages.push(message),
    setInterval: callback => {tick = callback; return 71;},
    clearInterval: id => {assert.equal(id, 71); cleared++;},
    render: async () => {rendered++;},
  });
  start({running: true, phase: '下载中'});
  const first = tick();
  await tick();
  assert.deepEqual(requests, ['/tools/state']);
  resolveRequest({state: {running: false, phase: '全部完成', done: ['march7th']}});
  await first;
  await tick();
  assert.equal(rendered, 1);
  assert.equal(cleared, 1);
  assert.equal(state.updates, null);
  assert.equal(state.toolsTimer, null);
  assert.match(messages.join('\n'), /完成/);
});

test('version checking polls the fast state endpoint without claiming an installation', async () => {
  const snippet = source.match(/  function startToolPolling\(st\) \{[\s\S]*?\n  \}/)[0];
  const state = {page: 'tools', toolsTimer: null, updates: {tools: []}}, messages = [];
  let tick, rendered = 0;
  const start = vm.runInNewContext(snippet + '\nstartToolPolling', {
    S: state, updateToolState() {},
    setInterval: callback => {tick = callback; return 4;}, clearInterval() {},
    getJSON: async path => {assert.equal(path, '/tools/state'); return {state: {running: false, phase: '全部完成'}, checking: false};},
    render: async () => {rendered++;}, toast: message => messages.push(message),
  });
  start({running: false, checking: true});
  await tick();
  assert.equal(rendered, 1);
  assert.match(messages.join('\n'), /版本检查/);
  assert.doesNotMatch(messages.join('\n'), /工具准备完成/);
});

test('an installation failure is immediately visible while version checking continues', async () => {
  const snippets = ['updateToolState', 'startToolPolling'].map(name => source.match(new RegExp('  function ' + name + '\\([^]*?\\n  \\}'))[0]);
  const state = {page: 'tools', toolsTimer: null}, line = {textContent: ''}, messages = [];
  let tick, renders = 0;
  const start = vm.runInNewContext(snippets.join('\n') + '\nstartToolPolling', {
    S: state, document: {querySelectorAll: () => []}, $: () => line,
    setInterval: callback => {tick = callback; return 9;}, clearInterval() {},
    getJSON: async () => ({state: {running: false, phase: '失败：Synthetic extraction failure'}, checking: true}),
    render: async () => {renders++;}, toast: message => messages.push(message),
  });
  start({running: true, checking: true});
  await tick();
  assert.match(line.textContent, /Synthetic extraction failure/);
  assert.match(messages.join('\n'), /Synthetic extraction failure/);
  assert.equal(renders, 1);
});

test('application updates require separate explicit download and installer actions', async () => {
  const match = source.match(/  async function appUpdateAction\(action, btn\) \{[\s\S]*?\n  \}/);
  assert.ok(match, 'the project updater needs explicit actions');
  const requests = [], button = {disabled: false}, messages = [];
  const state = {appUpdate: {can_download: true, can_install: false}, pending: new Map()};
  const perform = vm.runInNewContext(match[0] + '\nappUpdateAction', {
    S: state, updateAppUpdate: value => {state.appUpdate = value;}, startAppUpdatePolling() {},
    postJSON: async path => {requests.push(path); return {ok: true, msg: 'accepted'};},
    getJSON: async () => ({phase: 'ready', download_ready: true, can_download: false, can_install: true}),
    fail: response => response?.ok === false, toast: message => messages.push(message),
  });
  assert.equal(requests.length, 0);
  await perform('download', button);
  assert.deepEqual(requests, ['/app-update/download']);
  assert.equal(button.disabled, false);
  await perform('open', button);
  assert.deepEqual(requests, ['/app-update/download', '/app-update/open']);
  assert.equal(button.disabled, false);
});

test('a lost project download response follows server progress without retrying or opening the installer', async () => {
  const snippet = source.match(/  async function appUpdateAction\(action, btn\) \{[\s\S]*?\n  \}/)[0];
  const state = {pending: new Map(), appUpdate: {can_download: true, can_install: false}};
  const requests = [], polling = [];
  const action = vm.runInNewContext(snippet + '\nappUpdateAction', {
    S: state, postJSON: async path => {requests.push('POST ' + path); throw new Error('Synthetic lost response');},
    getJSON: async path => {requests.push('GET ' + path); return {phase: 'downloading', running: true, can_download: false, can_install: false};},
    updateAppUpdate: value => {state.appUpdate = value;}, startAppUpdatePolling: value => polling.push(value),
    toast() {}, fail: () => false,
  });
  await action('download', {disabled: false});
  assert.deepEqual(requests, ['POST /app-update/download', 'GET /app-update/state']);
  assert.equal(state.appUpdate.running, true);
  assert.equal(state.appUpdate.can_download, false);
  assert.equal(polling.length, 1);
});

test('project update card checks quietly and opens installer only after its install button is clicked', async () => {
  const names = ['pageAppUpdate', 'updateAppUpdate', 'appUpdateAction'];
  const snippets = names.map(name => source.match(new RegExp('  (?:async )?function ' + name + '\\([^]*?\\n  \\}'))[0]);
  const node = (tag = '', cls = '', text = '') => ({tag, className: cls, textContent: text, children: [], dataset: {},
    appendChild(child) {this.children.push(child); return child;}, setAttribute() {}});
  const view = node(), all = current => [current, ...current.children.flatMap(all)];
  const posts = [], state = {pending: new Map()}, available = {phase: 'available', current: 'v1.9.2', latest: 'v1.9.3',
    has_update: true, can_download: true, can_install: false, summary: '修复工具更新'};
  const context = {
    S: state, clear: n => {n.children = [];}, el: node, card: text => node('section', '', text), hint: text => node('p', '', text),
    extLink: (url, text) => node('a', '', text), $: selector => all(view).find(n => n.id === selector.slice(1)),
    toast() {}, fail: r => r?.ok === false, startAppUpdatePolling() {},
    getJSON: async path => path === '/app-update' ? available : {phase: 'ready', can_download: false, can_install: true, download_ready: true},
    postJSON: async path => {posts.push(path); return {ok: true};},
  };
  const page = vm.runInNewContext(snippets.join('\n') + '\npageAppUpdate', context);
  await page(view);
  assert.equal(posts.length, 0);
  assert.ok(all(view).some(n => n.textContent.includes('v1.9.2')));
  assert.ok(!all(view).some(n => n.textContent === '安装新版'));
  await all(view).find(n => n.textContent === '下载新版').onclick();
  assert.deepEqual(posts, ['/app-update/download']);
  await all(view).find(n => n.textContent === '安装新版').onclick();
  assert.deepEqual(posts, ['/app-update/download', '/app-update/open']);
});

test('unfinished page edits prevent opening the application installer', async () => {
  const snippet = source.match(/  async function appUpdateAction\(action, btn\) \{[\s\S]*?\n  \}/)[0];
  const messages = [], requests = [];
  const action = vm.runInNewContext(snippet + '\nappUpdateAction', {
    S: {appUpdate: {can_install: true}, pending: new Map([['draft', 'unsaved']])},
    postJSON: async path => requests.push(path), toast: message => messages.push(message),
  });
  await action('open', {disabled: false});
  assert.equal(requests.length, 0);
  assert.match(messages.join('\n'), /先保存/);
});

test('legacy installations describe updating the current location rather than a source checkout', () => {
  const snippet = source.match(/  function updateAppUpdate\(st\) \{[\s\S]*?\n  \}/)[0];
  const node = (tag = '', cls = '', text = '') => ({tag, className: cls, textContent: text, children: [],
    appendChild(child) {this.children.push(child); return child;}, setAttribute() {}});
  const body = node(), nodes = current => [current, ...current.children.flatMap(nodes)];
  const update = vm.runInNewContext(snippet + '\nupdateAppUpdate', {
    S: {}, $: () => body, el: node, hint: text => node('p', '', text), clear: n => {n.children = [];},
    extLink: () => node(),
  });
  update({phase: 'ready', download_ready: true, can_install: true, is_packaged: false,
    installation_kind: 'legacy', updates_in_place: true});
  const legacy = nodes(body).map(n => n.textContent).join('\n');
  assert.doesNotMatch(legacy, /源码目录/);
  assert.match(legacy, /当前安装位置/);
  update({phase: 'ready', download_ready: true, can_install: true, is_packaged: false,
    installation_kind: 'source', updates_in_place: false});
  assert.match(nodes(body).map(n => n.textContent).join('\n'), /源码目录/);
});
