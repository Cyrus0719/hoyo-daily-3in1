'use strict';
/* HoYo 每日自动化 · 配置中心 前端（无构建，纯原生 JS） */
(function () {
  var API = '/api';

  var S = {
    page: 'overview',
    summary: null,
    files: null,
    pending: new Map(),          // key: fid|path  -> {fid,path,value}
    advFid: 'ours',
    advMode: 'form',
    logName: 'daily',
    logLines: 220,
    logQ: '',
    logTimer: null,
    jobTimer: null,
    toolsTimer: null,
    toolState: null,
    toolStarting: false,
    appUpdate: null,
    appUpdateTimer: null,
    appUpdateStarting: false,
    treeCache: {},
    gs: null,
    ours: null,
    options: null,
    updates: null,
    guide: null,
    planDraft: null,
    powerDraft: null
  };

  var NAV = [
    { sect: '概览' },
    { id: 'setup', title: '开始使用', sub: '第一次用按这里一步步来；只玩其中几个游戏也能用', ic: '①' },
    { id: 'overview', title: '总览', sub: '今天跑没跑、下次什么时候跑，一眼看全', ic: '◎' },
    { sect: '三个游戏' },
    { id: 'genshin', title: '原神', sub: 'BetterGI 一条龙：任务开关、秘境、地脉花', ic: '✦' },
    { id: 'starrail', title: '崩坏：星穹铁道', sub: '三月七助手：清体力计划、每日、周常、通知', ic: '✧' },
    { id: 'zzz', title: '绝区零', sub: 'OneDragon：体力计划、战斗、账号', ic: '❖' },
    { sect: '系统' },
    { id: 'schedule', title: '定时与运行', sub: '每天几点跑、运行顺序、立即运行一次', ic: '⏱' },
    { id: 'accounts', title: '账号与登录', sub: '登录保护状态、账号设置与手动处理指引', ic: '⌘' },
    { id: 'tools', title: '工具', sub: '下载 / 更新 / 单独启动三个上游程序', ic: '⤓' },
    { id: 'help', title: '帮助与排查', sub: '配置在哪、日志在哪、上游文档在哪：一键打开', ic: '⌕' },
    { sect: '高级' },
    { id: 'advanced', title: '全部配置', sub: '三游所有原生配置文件的完整表单与原文', ic: '⚙' },
    { id: 'logs', title: '日志', sub: '出问题先看这里', ic: '▤' },
    { id: 'backups', title: '备份与恢复', sub: '每次保存都自动备份，随时回滚', ic: '⎘' }
  ];

  var DAYS = [['Monday', '周一'], ['Tuesday', '周二'], ['Wednesday', '周三'],
    ['Thursday', '周四'], ['Friday', '周五'], ['Saturday', '周六'], ['Sunday', '周日']];
  var COUNTRIES = ['蒙德', '璃月', '稻妻', '须弥', '枫丹', '纳塔', '至冬'];
  var LEY_TYPES = ['启示之花', '藏金之花'];

  /* ------------------------------------------------------------------ 基础 */
  function $(sel, root) { return (root || document).querySelector(sel); }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
    return n;
  }

  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }

  function getJSON(p) {
    return fetch(API + p, { cache: 'no-store' }).then(async function (r) {
      var data;
      try { data = await r.json(); }
      catch (e) { throw new Error('服务器响应不是有效 JSON（HTTP ' + r.status + '），请重新打开配置中心。'); }
      if (!r.ok || (data && data.ok === false)) {
        throw new Error((data && (data.error || data.msg)) || ('请求失败：HTTP ' + r.status));
      }
      return data;
    });
  }

  function postJSON(p, body) {
    return fetch(API + p, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json(); });
  }

  var toastTimer = null;
  function toast(msg, kind) {
    var t = $('#toast');
    t.textContent = String(msg || '');
    t.className = 'toast on' + (kind ? ' ' + kind : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.className = 'toast'; }, kind === 'err' ? 8000 : 4200);
  }

  function fail(r) {
    if (r && r.ok === false) {
      toast((r.error || r.msg || '操作失败') + (r.detail ? '\n' + String(r.detail).split('\n')[0] : ''), 'err');
      return true;
    }
    return false;
  }

  function fidLabel(fid) {
    var f = (S.files || []).filter(function (x) { return x.id === fid; })[0];
    return f ? f.label : fid;
  }

  /* ------------------------------------------------------------------ 待保存状态 */
  function pv(fid, path, def) {
    var k = fid + '|' + path;
    return S.pending.has(k) ? S.pending.get(k).value : def;
  }

  function isPending(fid, path) { return S.pending.has(fid + '|' + path); }

  function setPending(fid, path, value) {
    S.pending.set(fid + '|' + path, { fid: fid, path: path, value: value });
    updateSaveBar();
  }

  function updateSaveBar() {
    var bar = $('#savebar');
    var n = S.pending.size;
    if (!n) { bar.className = 'savebar hidden'; return; }
    bar.className = 'savebar';
    var files = {};
    S.pending.forEach(function (o) { files[o.fid] = 1; });
    $('#saveText').textContent = n + ' 项未保存' + '（' + Object.keys(files).length + ' 个文件）';
  }

  function discardPending() {
    S.pending.clear();
    updateSaveBar();
    render();
    toast('已放弃未保存的修改');
  }

  async function saveAll() {
    if (!S.pending.size) return;
    if (S.saving) return;
    S.saving = true;
    try {
    var groups = {};
    S.pending.forEach(function (o) { (groups[o.fid] = groups[o.fid] || []).push(o); });
    var msgs = [], bad = false;
    var fids = Object.keys(groups);
    function acknowledge(items) {
      items.forEach(function (item) {
        var key = item.fid + '|' + item.path;
        if (S.pending.get(key) === item) S.pending.delete(key);
      });
      S.treeCache = {};
      S.ours = null;
      S.summary = null;
      updateSaveBar();
    }
    for (var i = 0; i < fids.length; i++) {
      var fid = fids[i], items = groups[fid], r;
      if (fid === 'accounts') {
        var payload = {};
        items.forEach(function (it) {
          var p = it.path.split('.');
          payload[p[0]] = payload[p[0]] || {};
          payload[p[0]][p[1]] = it.value;
        });
        r = await postJSON('/accounts', payload);
        if (fail(r)) { bad = true; continue; }
        acknowledge(items);
        var passwordGames = items.filter(function (it) { return /\.password$/.test(it.path) && it.value !== ''; });
        if (passwordGames.length) {
          var names = { genshin: '原神', starrail: '崩铁', zzz: '绝区零' };
          var titles = passwordGames.map(function (it) { return names[it.path.split('.')[0]] || it.path.split('.')[0]; });
          var newerDraft = passwordGames.some(function (it) { return S.pending.has(it.fid + '|' + it.path); });
          msgs.push(titles.join('、') + '密码已更新并保存。' + (newerDraft
            ? '保存期间新输入的修改仍待保存。'
            : '输入框已清空以保护隐私；留空会保留已保存密码。'));
        } else msgs.push('账号设置已保存');
        continue;
      }
      if (fid === 'ours') {
        var dt = items.filter(function (x) { return x.path === 'scheduler.daily_time'; })[0];
        var rest = items.filter(function (x) { return x.path !== 'scheduler.daily_time'; });
        if (dt) {
          r = await postJSON('/schedule', { daily_time: dt.value });
          if (fail(r)) bad = true; else { acknowledge([dt]); msgs.push(r.msg || '每日时间已保存'); }
        }
        if (rest.length) {
          r = await postJSON('/save', {
            fid: 'ours', note: '配置中心',
            ops: rest.map(function (x) { return { op: 'set', path: x.path, value: x.value }; })
          });
          if (fail(r)) bad = true; else { acknowledge(rest); msgs.push('总控配置已保存'); }
        }
        continue;
      }
      r = await postJSON('/save', {
        fid: fid, note: '配置中心',
        ops: items.map(function (x) { return { op: 'set', path: x.path, value: x.value }; })
      });
      if (fail(r)) { bad = true; continue; }
      acknowledge(items);
      msgs.push(fidLabel(fid) + ' 已保存' + (r.backup ? '（备份 ' + r.backup + '）' : ''));
      S.treeCache = {};
    }
    if (!bad) {
      updateSaveBar();
      S.summary = null;
      markSaved();
      await render();
      toast(msgs.join('\n'), 'ok');
    } else {
      toast('部分内容保存失败，未保存的修改还留着', 'err');
    }
    } catch (e) {
      toast('保存未完成：' + (e.message || String(e)) + '。未保存的修改已保留，请重试。', 'err');
    } finally {
      S.saving = false;
      updateSaveBar();
    }
  }

  /* ------------------------------------------------------------------ 控件 */
  var comboSeq = 0;

  /* 把 options 摊平成 [{v,l,g}]：支持字符串、{value,label}、{group,items} 三种写法 */
  function flattenOptions(list) {
    var out = [];
    (list || []).forEach(function (o) {
      if (o === null || o === undefined) return;
      if (typeof o === 'string' || typeof o === 'number') {
        out.push({ v: String(o), l: String(o), g: '' });
      } else if (o.items) {
        (o.items || []).forEach(function (it) {
          var v = (it !== null && typeof it === 'object') ? (it.value !== undefined ? it.value : it.label) : it;
          var l = (it !== null && typeof it === 'object') ? (it.label || it.value) : it;
          out.push({ v: String(v), l: String(l), g: o.group || '' });
        });
      } else {
        var vv = o.value !== undefined ? o.value : o.label;
        out.push({ v: String(vv), l: String(o.label || o.value), g: o.group || '' });
      }
    });
    return out;
  }

  function optionsSelect(opts, val, dirty, onPick) {
    var s = el('select');
    var groups = [], seen = {};
    opts.forEach(function (o) { if (o.g && !seen[o.g]) { seen[o.g] = 1; groups.push(o.g); } });
    function addOpt(parent, o) {
      var op = el('option', null, o.l);
      op.value = o.v;
      parent.appendChild(op);
    }
    if (groups.length) {
      opts.filter(function (o) { return !o.g; }).forEach(function (o) { addOpt(s, o); });
      groups.forEach(function (g) {
        var og = el('optgroup');
        og.label = g;
        opts.filter(function (o) { return o.g === g; }).forEach(function (o) { addOpt(og, o); });
        s.appendChild(og);
      });
    } else {
      opts.forEach(function (o) { addOpt(s, o); });
    }
    var cur = (val === null || val === undefined) ? '' : String(val);
    var has = opts.some(function (o) { return o.v === cur; });
    if (!has && cur) {  // 大小写/前后空格不一致（如 cpu vs CPU）也算同一个
      var low = cur.trim().toLowerCase();
      var same = opts.filter(function (o) { return o.v.trim().toLowerCase() === low; })[0];
      if (same) { cur = same.v; has = true; }
    }
    if (cur && !has) {
      var extra = el('option', null, cur + '（当前值，不在上游列表里）');
      extra.value = cur;
      s.insertBefore(extra, s.firstChild);
    }
    s.value = cur || (opts.length ? opts[0].v : '');
    if (dirty) s.classList.add('dirty');
    s.onchange = function () { onPick(s.value, s); };
    return s;
  }

  function comboInput(opts, val, dirty, onPick) {
    var id = 'dl' + (comboSeq++);
    var wrap = el('div', 'combo');
    var inp = el('input', 'w-md');
    inp.type = 'text';
    inp.value = (val === null || val === undefined) ? '' : String(val);
    inp.setAttribute('list', id);
    inp.autocomplete = 'off';
    if (dirty) inp.classList.add('dirty');
    inp.onchange = function () { onPick(inp.value, inp); };
    var dl = el('datalist');
    dl.id = id;
    opts.forEach(function (o) {
      var op = el('option');
      op.value = o.v;
      if (o.l && o.l !== o.v) op.label = o.l;
      dl.appendChild(op);
    });
    wrap.appendChild(inp);
    wrap.appendChild(dl);
    return wrap;
  }

  /* 「下拉 + 自己填」：真 <select>（点开就有全部选项，不再是假的输入框箭头），
     最后一项是「自己填一个…」，选中就切成输入框。 */
  var CUSTOM_V = '\u0001custom';
  function comboSelect(opts, val, dirty, onPick) {
    var wrap = el('div', 'combo2');
    var cur = (val === null || val === undefined) ? '' : String(val);
    function buildInput() {
      clear(wrap);
      var inp = el('input', 'w-md');
      inp.type = 'text';
      inp.value = cur;
      inp.placeholder = '直接输入（游戏里怎么写的就怎么填）';
      if (dirty) inp.classList.add('dirty');
      inp.onchange = function () { cur = inp.value; onPick(cur, inp); };
      wrap.appendChild(inp);
      var back = el('button', 'btn sm ghost', '▾ 用列表选');
      back.type = 'button';
      back.onclick = function () { cur = inp.value; buildSelect(); };
      wrap.appendChild(back);
    }
    function buildSelect() {
      clear(wrap);
      var s = optionsSelect(opts, cur, dirty, function (v, ctl) {
        if (v === CUSTOM_V) { buildInput(); return; }
        cur = v;
        onPick(v, ctl);
      });
      var op = el('option', null, '✎ 自己填一个…');
      op.value = CUSTOM_V;
      s.appendChild(op);
      s.value = cur || (opts.length ? opts[0].v : '');
      wrap.appendChild(s);
    }
    buildSelect();
    return wrap;
  }

  function control(fid, o, row) {
    var val = pv(fid, o.path, o.value);
    var dirty = isPending(fid, o.path);
    var t = o.type;

    if (o.readonly) {
      return el('span', 'badge dim', val === null || val === undefined ? 'null' : String(val));
    }

    function fire(v, ctl) {
      setPending(fid, o.path, v);
      if (ctl) ctl.classList.add('dirty');
      if (row) row.classList.add('dirty');
    }

    // 上游有明确选项的字段：给下拉/可填可选的输入框，别让人手打
    var optList = (o.ui && !o.secret) ? flattenOptions(o.options) : [];
    if (optList.length) {
      if (o.ui === 'select') {
        return optionsSelect(optList, val, dirty, fire);
      }
      return comboSelect(optList, val, dirty, fire);
    }

    var ctl;
    if (t === 'bool') {
      ctl = el('button', 'switch');
      ctl.type = 'button';
      ctl.dataset.on = val ? '1' : '0';
      if (dirty) ctl.classList.add('dirty');
      ctl.onclick = function () {
        var on = ctl.dataset.on !== '1';
        ctl.dataset.on = on ? '1' : '0';
        fire(on, ctl);
      };
      return ctl;
    }
    if (t === 'int' || t === 'float') {
      ctl = el('input', 'w-sm');
      ctl.type = 'number';
      ctl.step = t === 'float' ? 'any' : '1';
      ctl.value = val === null || val === undefined ? '' : val;
      if (dirty) ctl.classList.add('dirty');
      ctl.onchange = function () {
        var n = parseFloat(ctl.value);
        if (isNaN(n)) { ctl.classList.add('bad'); toast('请输入数字', 'err'); return; }
        ctl.classList.remove('bad');
        fire(t === 'int' ? Math.round(n) : n, ctl);
      };
      return ctl;
    }
    if (t === 'text') {
      ctl = el('textarea', 'w-lg');
      ctl.value = val === null || val === undefined ? '' : String(val);
      if (dirty) ctl.classList.add('dirty');
      ctl.onchange = function () { fire(ctl.value, ctl); };
      return ctl;
    }
    if (t === 'list') {
      ctl = el('textarea', 'w-lg');
      ctl.value = JSON.stringify(val === undefined ? [] : val, null, 2);
      ctl.title = '数组，按 JSON 格式编辑';
      if (dirty) ctl.classList.add('dirty');
      ctl.onchange = function () {
        try {
          var arr = JSON.parse(ctl.value);
          if (!Array.isArray(arr)) throw new Error('不是数组');
          ctl.classList.remove('bad');
          fire(arr, ctl);
        } catch (e) {
          ctl.classList.add('bad');
          toast('格式不对（需要 JSON 数组）：' + e.message, 'err');
        }
      };
      return ctl;
    }
    if (t === 'null') {
      ctl = el('input', 'w-md');
      ctl.type = 'text';
      ctl.placeholder = 'null（填空即为 null）';
      ctl.value = '';
      ctl.onchange = function () { fire(ctl.value === '' ? null : ctl.value, ctl); };
      return ctl;
    }
    ctl = el('input', 'w-md');
    ctl.type = o.secret ? 'password' : 'text';
    ctl.value = val === null || val === undefined ? '' : String(val);
    ctl.autocomplete = 'off';
    if (dirty) ctl.classList.add('dirty');
    ctl.onchange = function () { fire(ctl.value, ctl); };
    return ctl;
  }

  /* 闹钟式时间选择：时/分两个下拉 + 常用时间一键选（不再是原生 time 控件的丑样子） */
  function alarmPicker(val, dirty, onPick) {
    var wrap = el('div', 'alarm');
    var cur = String(val || '07:00');
    var hm = cur.split(':');
    var hh = parseInt(hm[0], 10); if (isNaN(hh)) hh = 7;
    var mm = parseInt(hm[1], 10); if (isNaN(mm)) mm = 0;

    var hs = el('select', 'alarm-h');
    for (var i = 0; i < 24; i++) {
      var o = el('option', null, (i < 10 ? '0' : '') + i);
      o.value = String(i);
      hs.appendChild(o);
    }
    hs.value = String(hh);
    var ms = el('select', 'alarm-m');
    for (var j = 0; j < 60; j++) {
      var o2 = el('option', null, (j < 10 ? '0' : '') + j);
      o2.value = String(j);
      ms.appendChild(o2);
    }
    ms.value = String(mm);
    var colon = el('span', 'alarm-colon', ':');
    var tail = el('span', 'alarm-tail', '每天');
    if (dirty) { hs.classList.add('dirty'); ms.classList.add('dirty'); }

    function emit() { onPick(pad2(hs.value) + ':' + pad2(ms.value)); }
    function pad2(x) { x = String(x); return x.length < 2 ? '0' + x : x; }
    hs.onchange = emit;
    ms.onchange = emit;
    wrap.appendChild(hs);
    wrap.appendChild(colon);
    wrap.appendChild(ms);
    wrap.appendChild(tail);

    var presets = el('div', 'chips mt8');
    [['06:00', '早起'], ['06:30', ''], ['07:00', ''], ['07:10', '现在'], ['07:30', ''],
      ['08:00', '上班'], ['12:00', '午休'], ['18:00', ''], ['22:00', '睡前']].forEach(function (p) {
      var b = el('button', 'chip' + (p[0] === cur ? ' on' : ''), p[0] + (p[1] ? ' ' + p[1] : ''));
      b.type = 'button';
      b.onclick = function () {
        var a = p[0].split(':');
        hs.value = String(parseInt(a[0], 10));
        ms.value = String(parseInt(a[1], 10));
        var chips = wrap.parentNode ? wrap.parentNode.querySelectorAll('.chip') : [];
        for (var k = 0; k < chips.length; k++) chips[k].classList.remove('on');
        b.classList.add('on');
        emit();
      };
      presets.appendChild(b);
    });
    var box = el('div');
    box.appendChild(wrap);
    box.appendChild(presets);
    return box;
  }

  /* 有序列表编辑器：上下移 + 开关。items: [{id,label,sub,enabled,onToggle?}] */
  function orderEditor(items, onMove, onToggle) {
    var wrap = el('div', 'orderlist');
    items.forEach(function (it, i) {
      var row = el('div', 'orow');
      row.dataset.search = ((it.label || '') + ' ' + (it.sub || '')).toLowerCase();
      row.appendChild(el('span', 'onum', String(i + 1)));
      var main = el('div', 'orow-main');
      main.appendChild(el('div', 'row-label', it.label || it.id));
      if (it.sub) main.appendChild(el('div', 'row-path', it.sub));
      row.appendChild(main);
      if (onToggle && it.enabled !== undefined) {
        var sw = el('button', 'switch');
        sw.type = 'button';
        sw.dataset.on = it.enabled ? '1' : '0';
        sw.onclick = function () {
          var on = sw.dataset.on !== '1';
          sw.dataset.on = on ? '1' : '0';
          sw.classList.add('dirty');
          onToggle(i, on);
        };
        row.appendChild(sw);
      }
      var btns = el('div', 'obtns');
      [['↑', -1], ['↓', 1]].forEach(function (d) {
        var b = el('button', 'btn sm ghost', d[0]);
        b.type = 'button';
        b.disabled = (d[1] < 0 && i === 0) || (d[1] > 0 && i === items.length - 1);
        b.onclick = function () { onMove(i, i + d[1]); };
        btns.appendChild(b);
      });
      row.appendChild(btns);
      wrap.appendChild(row);
    });
    return wrap;
  }

  function fieldRow(fid, o) {
    var row = el('div', 'row');
    row.dataset.search = ((o.label || '') + ' ' + (o.path || '') + ' ' + (o.help || '')).toLowerCase();
    var main = el('div', 'row-main');
    main.appendChild(el('div', 'row-label', o.label || o.path));
    if (o.help) main.appendChild(el('div', 'row-help', o.help));
    main.appendChild(el('div', 'row-path', o.path));
    row.appendChild(main);
    var ctl = el('div', 'row-ctl');
    ctl.appendChild(control(fid, o, row));
    row.appendChild(ctl);
    return row;
  }

  function selectBox(options, value, onchange) {
    var s = el('select');
    var list = options.slice();
    if (value && list.indexOf(value) < 0) list.unshift(value);
    list.forEach(function (o) {
      var op = el('option', null, o);
      op.value = o;
      s.appendChild(op);
    });
    s.value = value || list[0] || '';
    s.onchange = function () { onchange(s.value, s); };
    return s;
  }

  function switchBox(fid, path, value) {
    var v = pv(fid, path, value);
    var b = el('button', 'switch');
    b.type = 'button';
    b.dataset.on = v ? '1' : '0';
    if (isPending(fid, path)) b.classList.add('dirty');
    b.onclick = function () {
      var on = b.dataset.on !== '1';
      b.dataset.on = on ? '1' : '0';
      b.classList.add('dirty');
      setPending(fid, path, on);
    };
    return b;
  }

  function treeNodes(fid, nodes, host, depth) {
    nodes.forEach(function (n) {
      if (n.kind === 'group') {
        var d = el('details', 'grp');
        if (depth < 1) d.open = true;
        var sum = el('summary');
        sum.appendChild(el('span', null, n.label));
        sum.appendChild(el('span', 'badge dim', String(n.count != null ? n.count : n.children.length)));
        d.appendChild(sum);
        var body = el('div', 'grp-body');
        treeNodes(fid, n.children, body, depth + 1);
        d.appendChild(body);
        host.appendChild(d);
      } else {
        host.appendChild(fieldRow(fid, n));
      }
    });
  }

  function card(title, sub) {
    var c = el('div', 'card');
    if (title) c.appendChild(el('h2', null, title));
    if (sub) c.appendChild(el('p', 'sub', sub));
    return c;
  }

  function badge(text, kind) { return el('span', 'badge ' + (kind || ''), text); }

  function hint(text) { return el('div', 'hint', text); }

  /* 加载中的骨架屏，比一行「读取中…」更像成品 */
  function skeleton() {
    var wrap = el('div', 'skwrap');
    for (var i = 0; i < 3; i++) {
      var c = el('div', 'skcard');
      c.appendChild(el('div', 'sk sk-t'));
      for (var j = 0; j < 3 + i; j++) c.appendChild(el('div', 'sk sk-r'));
      wrap.appendChild(c);
    }
    return wrap;
  }

  function buttons(rows) {
    var wrap = el('div', 'btnrow');
    rows.forEach(function (r) {
      var b = el('button', 'btn' + (r.kind ? ' ' + r.kind : '') + (r.sm ? ' sm' : ''), r.text);
      b.type = 'button';
      b.onclick = r.onClick;
      wrap.appendChild(b);
    });
    return wrap;
  }

  function importantSection(fid, important, host, title) {
    if (!important || !important.length) return null;
    var c = card(title || '常用设置', '下面是最常改的几项；想改别的可以点卡片底部的『全部设置』。');
    important.forEach(function (o) { c.appendChild(fieldRow(fid, o)); });
    host.appendChild(c);
    return c;
  }

  /* ------------------------------------------------------------------ 导航与渲染 */
  function buildNav() {
    var nav = $('#nav');
    clear(nav);
    NAV.forEach(function (p) {
      if (p.sect) {
        nav.appendChild(el('div', 'sect', p.sect));
        return;
      }
      var a = el('a');
      a.dataset.page = p.id;
      a.appendChild(el('span', 'ic', p.ic));
      a.appendChild(el('span', null, p.title));
      a.onclick = function () { go(p.id); };
      nav.appendChild(a);
    });
    highlightNav();
  }

  var RUN_OF = {
    genshin: ['yuanshen.exe', 'bettergi.exe'],
    starrail: ['starrail.exe', 'march7th assistant.exe'],
    zzz: ['zenlesszonezero.exe']
  };
  var RUN_LABEL = {
    'yuanshen.exe': '原神', 'bettergi.exe': 'BetterGI',
    'starrail.exe': '崩铁', 'march7th assistant.exe': '三月七助手',
    'zenlesszonezero.exe': '绝区零'
  };

  function runningBanner(page, running) {
    var old2 = document.getElementById('runWarn');
    if (old2) old2.parentNode.removeChild(old2);
    var want = RUN_OF[page];
    if (!want || !running || !running.length) return;
    var hit = running.filter(function (n) { return want.indexOf(n) >= 0; });
    if (!hit.length) return;
    var names = hit.map(function (n) { return RUN_LABEL[n] || n; }).join('、');
    var v = $('#view');
    if (!v) return;
    var d = el('div', 'runwarn');
    d.id = 'runWarn';
    d.appendChild(el('b', null, names + ' 正在运行'));
    d.appendChild(el('span', null,
      '：上游程序退出时会把界面里的设置写回配置文件，盖掉你刚改的内容。建议先关掉它再改；' +
      '现在改也不会丢，只是可能被覆盖一次。'));
    var x = el('button', 'btn sm ghost', '知道了');
    x.type = 'button';
    x.onclick = function () { if (d.parentNode) d.parentNode.removeChild(d); };
    d.appendChild(x);
    v.insertBefore(d, v.firstChild);
  }

  function refreshFoot() {
    getJSON('/summary').then(function (s) {
      $('#footState').textContent = s.schedule_enabled ? ('每天 ' + (s.daily_time || '--:--') + ' 自动运行') : '定时尚未启用';
      if (s.task && s.task.next) $('#footState').title = '下次运行：' + s.task.next;
      runningBanner(S.page, s.running || []);
    }).catch(function () {
      $('#footState').textContent = '计划任务未就绪';
    });
    loadGuide().then(function (gd) {
      var n = $('#ghStars');
      var stars = ((gd || {}).repo || {}).stars;
      if (n) n.textContent = (stars === null || stars === undefined || stars === '') ? '' : String(stars);
    }).catch(function () {});
  }

  function highlightNav() {
    var as = document.querySelectorAll('#nav a');
    for (var i = 0; i < as.length; i++) {
      as[i].className = as[i].dataset.page === S.page ? 'on' : '';
    }
  }

  /* ------------------------------------------------------------------ 页内目录
     长页面（原神 1.3 万像素、崩铁 2.5 万像素）光靠滚是找不到东西的，
     这里把每张卡的标题抽出来做成顶栏下面一条可点的目录。 */
  function tocCards() {
    var all = document.querySelectorAll('#view .card');
    var out = [];
    for (var i = 0; i < all.length; i++) {
      if (all[i].querySelector('h2')) out.push(all[i]);
    }
    return out;
  }

  function buildTOC() {
    var toc = $('#toc');
    if (!toc) return;
    clear(toc);
    var cards = tocCards();
    if (cards.length < 2) { toc.className = 'toc hidden'; return; }
    toc.className = 'toc';
    toc.appendChild(el('span', 'toc-h', '本页 ' + cards.length + ' 块'));
    for (var i = 0; i < cards.length; i++) {
      cards[i].id = 'sec' + (i + 1);
      var t = cards[i].querySelector('h2');
      var txt = String((t && t.textContent) || ('第 ' + (i + 1) + ' 块'));
      var a = el('a', null, txt.replace(/\s+/g, ' ').trim());
      a.dataset.i = String(i);
      a.onclick = (function (idx) {
        return function () {
          var list = tocCards();
          var c = list[idx];
          if (!c) return;
          $('#view').scrollTop = Math.max(0, c.offsetTop - 8);
          tocSpy();
        };
      })(i);
      toc.appendChild(a);
    }
    tocSpy();
  }

  function tocSpy() {
    var toc = $('#toc');
    if (!toc || toc.className.indexOf('hidden') >= 0) return;
    var cards = tocCards();
    if (!cards.length) return;
    var v = $('#view');
    var line = v.scrollTop + 30;
    var best = 0;
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].offsetTop <= line) best = i;
    }
    var as = toc.querySelectorAll('a');
    for (var j = 0; j < as.length; j++) {
      as[j].className = (Number(as[j].dataset.i) === best) ? 'on' : '';
    }
  }

  /* 保存成功后顶栏留一个时间戳，避免「到底存没存」的疑问 */
  function markSaved() {
    var n = $('#savedAt');
    if (!n) return;
    var d = new Date();
    var hh = ('0' + d.getHours()).slice(-2);
    var mm = ('0' + d.getMinutes()).slice(-2);
    n.textContent = '已保存 ' + hh + ':' + mm;
    n.className = 'saved on';
    setTimeout(function () { n.className = 'saved'; }, 4000);
  }

  function pageFromHash() {
    var h = (location.hash || '').replace(/^#\/?/, '');
    for (var i = 0; i < NAV.length; i++) if (NAV[i].id === h) return h;
    return '';
  }

  function go(page) {
    document.body.classList.remove('menu-open');
    if ($('#btnMenu')) $('#btnMenu').setAttribute('aria-expanded', 'false');
    if ($('#menuShade')) $('#menuShade').hidden = true;
    S.page = page;
    if (location.hash !== '#/' + page) {
      try { history.replaceState(null, '', '#/' + page); } catch (e) { location.hash = '#/' + page; }
    }
    $('#q').value = '';
    render();
    $('#view').scrollTop = 0;
  }

  async function render() {
    var p = NAV.filter(function (x) { return x.id === S.page; })[0] || NAV[1];
    $('#pageTitle').textContent = p.title;
    $('#pageSub').textContent = p.sub;
    highlightNav();
    if (S.logTimer) { clearInterval(S.logTimer); S.logTimer = null; }
    if (S.jobTimer) { clearInterval(S.jobTimer); S.jobTimer = null; }
    if (S.toolsTimer) { clearInterval(S.toolsTimer); S.toolsTimer = null; }
    if (S.appUpdateTimer) { clearInterval(S.appUpdateTimer); S.appUpdateTimer = null; }
    var v = $('#view');
    clear(v);
    v.appendChild(skeleton());
    try {
      if (p.id === 'setup') await pageSetup(v);
      else if (p.id === 'overview') await pageOverview(v);
      else if (p.id === 'genshin') await pageGenshin(v);
      else if (p.id === 'starrail') await pageStarrail(v);
      else if (p.id === 'zzz') await pageZzz(v);
      else if (p.id === 'schedule') await pageSchedule(v);
      else if (p.id === 'accounts') await pageAccounts(v);
      else if (p.id === 'tools') await pageTools(v);
      else if (p.id === 'help') await pageHelp(v);
      else if (p.id === 'advanced') await pageAdvanced(v);
      else if (p.id === 'logs') await pageLogs(v);
      else if (p.id === 'backups') await pageBackups(v);
    } catch (e) {
      clear(v);
      var c = card('读取失败');
      c.appendChild(el('div', 'hint', String(e && e.message ? e.message : e)));
      v.appendChild(c);
    }
    applySearch();
    buildTOC();
    refreshFoot();
  }

  async function loadOurs() {
    if (!S.ours) S.ours = await getJSON('/ours');
    return S.ours;
  }

  async function loadOptions() {
    if (!S.options) {
      try { S.options = await getJSON('/options'); } catch (e) { S.options = {}; }
    }
    return S.options;
  }

  function groupBlock(fid, n, open) {
    var d = el('details', 'grp');
    d.open = !!open;
    var sum = el('summary');
    sum.appendChild(el('span', null, n.label || n.name));
    sum.appendChild(el('span', 'badge dim', String(n.count != null ? n.count : (n.children || []).length)));
    d.appendChild(sum);
    var body = el('div', 'grp-body');
    (n.children || []).forEach(function (c) {
      if (c.kind === 'group') body.appendChild(groupBlock(fid, c, false));
      else body.appendChild(fieldRow(fid, c));
    });
    d.appendChild(body);
    return d;
  }

  async function loadUpdates(force) {
    if (!force && S.updates) return S.updates;
    try {
      S.updates = await getJSON('/updates' + (force ? '?force=1' : ''));
    } catch (e) {
      S.updates = { tools: [], error: String(e) };
    }
    return S.updates;
  }

  function findNode(nodes, name) {
    var list = nodes || [];
    for (var i = 0; i < list.length; i++) {
      var n = list[i];
      if (n.name === name) return n;
      if (n.children) {
        var r = findNode(n.children, name);
        if (r) return r;
      }
    }
    return null;
  }

  function walkFields(nodes, out) {
    var list = nodes || [];
    out = out || [];
    list.forEach(function (n) {
      if (n.kind === 'group') walkFields(n.children, out);
      else if (n.kind === 'field') out.push(n);
    });
    return out;
  }

  async function loadTree(fid) {
    if (!S.treeCache[fid]) S.treeCache[fid] = await getJSON('/tree?fid=' + encodeURIComponent(fid));
    return S.treeCache[fid];
  }

  /* ------------------------------------------------------------------ 开始使用 */
  function toolReadiness(tool) {
    return tool.readiness || { ready: !!tool.installed, state: tool.installed ? 'ready' : 'missing',
      message: tool.installed ? '可以使用' : '尚未安装' };
  }

  async function prepareSelectedTools(btn) {
    btn.disabled = true;
    try {
      await saveAll();
      if (S.pending.size) { toast('有设置未保存成功，请先处理提示再安装', 'err'); return; }
      var setup = await getJSON('/setup');
      var needed = (setup.requirements || []).filter(function (x) { return !x.readiness.ready; })
        .map(function (x) { return x.key; });
      if (!needed.length) {
        toast((setup.requirements || []).length ? '所需工具已经就绪' : '请先选择至少一个游戏', 'ok');
        return;
      }
      var result = await postJSON('/tools/install', { keys: needed });
      if (fail(result)) return;
      toast(result.msg || '开始准备所需工具，可以在这里查看进度', 'ok');
      await render();
    } catch (error) { toast(String(error.message || error), 'err'); }
    finally { btn.disabled = false; }
  }

  async function pageSetup(v) {
    clear(v);
    var st = await getJSON('/setup');
    $('#footState').textContent = st.schedule_enabled ? ('每天 ' + st.daily_time + ' 自动运行') : '首次配置 · 定时未启用';
    var head = el('section', 'setup-hero');
    head.appendChild(el('div', 'setup-eyebrow', 'HOYO DAILY / FIRST STEPS'));
    head.appendChild(el('h2', '', st.first_run ? '从这里开始，把每日交给日程。' : '检查配置，随时调整你的每日。'));
    head.appendChild(el('p', '', '选游戏、装工具、完成一次设置。应用会准备运行环境，你无需安装 Python 或输入命令。'));
    var route = el('div', 'setup-route');
    ['01 选择游戏', '02 准备工具', '03 登录与日程'].forEach(function (text) {
      route.appendChild(el('span', '', text));
    });
    head.appendChild(route);
    v.appendChild(head);

    var gc = card('01 · 我玩哪些游戏', '关掉的游戏不会自动运行。选择和路径会一起保存，不会开启自动密码登录。');
    var grid = el('div', 'grid g3');
    st.games.forEach(function (game) {
      var box = el('div', 'setup-game');
      var row = el('div', 'row');
      row.appendChild(el('div', 'row-label', game.name));
      row.appendChild(switchBox('ours', 'games.' + game.key + '.enabled', game.enabled));
      box.appendChild(row);
      var label = el('label', 'hint mt8', '游戏本体程序');
      var control = el('div', 'setup-path');
      var input = el('input');
      input.type = 'text';
      input.value = pv('ours', 'games.' + game.key + '.client_path', game.path || '');
      input.placeholder = '选择已经安装的游戏';
      input.setAttribute('aria-label', game.name + '游戏路径');
      input.oninput = function () { setPending('ours', 'games.' + game.key + '.client_path', input.value); };
      var browse = el('button', 'btn sm', '浏览…');
      browse.type = 'button';
      browse.onclick = async function () {
        browse.disabled = true;
        try {
          var selected = await postJSON('/setup/browse', { game: game.key });
          if (fail(selected) || !selected.path) return;
          input.value = selected.path;
          setPending('ours', 'games.' + game.key + '.client_path', selected.path);
        } catch (error) { toast(String(error.message || error), 'err'); }
        finally { browse.disabled = false; }
      };
      control.appendChild(input);
      control.appendChild(browse);
      box.appendChild(label);
      box.appendChild(control);
      box.appendChild(el('div', 'hint mt8', game.has_path ? '已找到游戏程序' : '请选择游戏本体，不是启动器'));
      grid.appendChild(box);
    });
    gc.appendChild(grid);
    gc.appendChild(buttons([{ text: '保存游戏选择与路径', kind: 'primary', onClick: saveAll }]));
    v.appendChild(gc);

    var tools = card('02 · 准备所需工具', '从上游官方发布包下载安装，并检查运行环境和识别模型。首次下载较大，完成前可以留在此页查看进度。');
    (st.requirements || []).forEach(function (item) {
      var row = el('div', 'grow-row');
      var main = el('div', 'grow-main');
      main.appendChild(el('div', 'grow-title', item.label));
      main.appendChild(el('div', 'grow-help', item.readiness.message || '等待检查'));
      (item.readiness.warnings || []).forEach(function (text) { main.appendChild(el('div', 'grow-help', text)); });
      row.appendChild(main);
      row.appendChild(badge(item.readiness.ready ? '已就绪' : '待准备', item.readiness.ready ? 'ok' : 'warn'));
      tools.appendChild(row);
    });
    tools.appendChild(hint('原神和星铁的会话识别也会用到一条龙识别组件，应用会一起准备；不需要开启绝区零任务。'));
    var actions = el('div', 'btnrow mt12');
    var prepare = el('button', 'btn primary', '保存选择并准备所需工具');
    prepare.type = 'button';
    prepare.disabled = !!st.install_state.running;
    prepare.onclick = function () { prepareSelectedTools(prepare); };
    actions.appendChild(prepare);
    var refresh = el('button', 'btn ghost', '重新检查');
    refresh.type = 'button';
    refresh.onclick = function () { render(); };
    actions.appendChild(refresh);
    tools.appendChild(actions);
    var state = el('div', 'hint mt12');
    state.id = 'toolState';
    state.setAttribute('aria-live', 'polite');
    tools.appendChild(state);
    v.appendChild(tools);
    updateToolState(st.install_state);
    startToolPolling(st.install_state);

    var finish = card('03 · 登录一次，再安排日程', '先在官方游戏里完成首次登录和安全验证，然后在上游工具里选好队伍与每日任务。');
    st.games.filter(function (game) { return game.enabled; }).forEach(function (game) {
      var row = el('div', 'grow-row');
      var main = el('div', 'grow-main');
      main.appendChild(el('div', 'grow-title', game.name));
      main.appendChild(el('div', 'grow-help', game.has_path ? '游戏路径已保存；先完成官方登录和上游初始化' : '先在上面选择并保存游戏路径'));
      row.appendChild(main);
      var launch = el('button', 'btn sm', '打开 ' + game.tool_label);
      launch.type = 'button';
      launch.disabled = !toolReadiness(game).ready;
      launch.onclick = function () { launchTool(game.tool); };
      row.appendChild(launch);
      finish.appendChild(row);
    });
    finish.appendChild(hint(st.schedule_enabled ? '每日定时已启用：' + st.daily_time : '每日定时尚未启用。安装和保存路径不会自动启动游戏。'));
    finish.appendChild(buttons([
      { text: '去试跑与设置定时', kind: 'primary', onClick: function () { go('schedule'); } },
      { text: '完成引导，稍后试跑', onClick: async function () {
        await saveAll();
        if (S.pending.size) return;
        var result = await postJSON('/setup/finish', {});
        if (fail(result)) return;
        toast(result.msg, 'ok'); go('overview');
      } }
    ]));
    v.appendChild(finish);
  }

  /* ------------------------------------------------------------------ 总览 */
  function gameBadge(last) {
    if (!last) return badge('还没跑过', 'dim');
    if (last.status === 'blocked') return badge('已阻止运行', 'warn');
    if (last.status === 'busy') return badge('游戏已打开，本轮跳过', 'warn');
    if (last.status === 'network') return badge('网络未就绪', 'warn');
    if (last.status === 'skip') return badge('已跳过', 'dim');
    return badge(last.ok ? '成功' : '失败', last.ok ? 'ok' : 'err');
  }

  function loginNotice(v, data) {
    var state = data.login || {};
    if (!data.paused && !state.paused && !state.blocked) return;
    var c = card(state.blocked ? '登录保护已锁定' : '自动运行已暂停');
    c.appendChild(hint(state.reason || '暂停状态会阻止计划任务和立即运行。请先手动确认账号可以正常登录。'));
    c.appendChild(hint('请使用游戏官方界面处理密码、验证码或安全验证。修改账号密码或开关不会自动解除暂停与风险锁。'));
    if (S.page !== 'accounts') c.appendChild(buttons([
      { text: '查看账号与登录', onClick: function () { go('accounts'); } }
    ]));
    v.appendChild(c);
  }

  async function pageOverview(v) {
    clear(v);
    var s = await getJSON('/summary');
    S.summary = s;
    loginNotice(v, s);
    $('#footState').textContent = s.schedule_enabled ? ('每天 ' + (s.daily_time || '--:--') + ' 自动运行') : '定时尚未启用';

    var st = card('运行状态');
    var stats = el('div', 'stats');
    function stat(k, val, note) {
      var b = el('div', 'stat');
      b.appendChild(el('div', 'k', k));
      b.appendChild(el('div', 'v', val));
      if (note) b.appendChild(el('div', 'n', note));
      stats.appendChild(b);
    }
    stat('每天运行时间', s.daily_time || '--:--', s.weekday + ' · 计划任务');
    stat('下次运行', s.task && s.task.next ? s.task.next : '（读不到）', s.task && s.task.exists ? '任务已注册' : '任务未注册');
    stat('最近一次活动', s.last_activity || '（无记录）', '来自总控日志');
    stat('当前时间', (s.now || '').slice(11), s.now ? s.now.slice(0, 10) : '');
    st.appendChild(stats);
    var jr = el('div', 'hint mt8');
    jr.id = 'jobLine';
    st.appendChild(jr);
    v.appendChild(st);

    var gc = card('三个游戏', '上次结果来自总控日志里的『执行结束』记录。开关只控制每天自动运行时跑不跑它。');
    var g3 = el('div', 'grid g3');
    s.games.forEach(function (g) {
      var box = el('div', 'stat');
      var h = el('div', 'row');
      h.appendChild(el('div', 'row-label', g.name));
      var sw = switchBox('ours', 'games.' + g.key + '.enabled', g.enabled);
      h.appendChild(sw);
      box.appendChild(h);
      var line = el('div', 'mt8');
      line.appendChild(gameBadge(g.last));
      if (g.last && g.last.at) line.appendChild(el('span', 'hint', '  ' + g.last.at));
      box.appendChild(line);
      if (g.last && g.last.reason) box.appendChild(hint(g.last.reason));
      g3.appendChild(box);
    });
    gc.appendChild(g3);
    v.appendChild(gc);

    var rc = card('立即运行', '整轮跑需要管理员权限（会用计划任务启动，不弹 UAC）。单独跑某个游戏会直接开进程，第一次可能要过一次 UAC。');
    rc.appendChild(buttons([
      { text: '▶ 跑完整一轮', kind: 'primary', onClick: function () { runIt('all', this); } },
      { text: '只跑原神', onClick: function () { runIt('genshin', this); } },
      { text: '只跑崩铁', onClick: function () { runIt('starrail', this); } },
      { text: '只跑绝区零', onClick: function () { runIt('zzz', this); } }
    ]));
    v.appendChild(rc);

    var tc = card('工具', '三个上游程序是否已安装、有没有新版。缺的可以到『工具』页一键下载/更新。');
    var chips = el('div', 'chips');
    s.tools.forEach(function (t) {
      chips.appendChild(badge(t.label + '：' + (t.installed ? '已安装' : '未安装'),
        t.installed ? 'ok' : 'warn'));
    });
    tc.appendChild(chips);
    var upLine = el('div', 'hint mt8');
    upLine.textContent = '正在检查上游版本…';
    tc.appendChild(upLine);
    v.appendChild(tc);
    loadUpdates(false).then(function (u) {
      if (!document.body.contains(upLine)) return;
      var rows = (u && u.tools) || [];
      if (!rows.length) {
        upLine.textContent = '版本检查失败' + (u && u.error ? '：' + u.error : '');
        return;
      }
      clear(upLine);
      upLine.appendChild(el('span', 'hint', '已装 / 最新：'));
      rows.forEach(function (r) {
        var txt = ' ' + r.label + ' ' + (r.installed || '未记录') + (r.latest ? ' → ' + r.latest : '');
        upLine.appendChild(badge(txt, r.has_update === true ? 'warn' : 'dim'));
      });
      if (rows.some(function (r) { return r.has_update === true; })) {
        upLine.appendChild(el('span', 'hint', '（有新版，去『工具』页更新）'));
      }
    });

    updateJobLine(s.job);
    S.jobTimer = setInterval(async function () {
      try {
        var j = await getJSON('/job');
        updateJobLine(j);
      } catch (e) { /* 忽略 */ }
    }, 3000);
  }

  function updateJobLine(j) {
    var line = $('#jobLine');
    if (!line) return;
    if (!j) { line.textContent = ''; return; }
    if (j.running) {
      line.textContent = '正在运行：' + (j.mode === 'all' ? '完整一轮' : j.mode) +
        '，开始于 ' + (j.started || '') + '（' + (j.elapsed || 0) + ' 秒）';
    } else if (j.msg) {
      line.textContent = '上次手动运行：' + (j.msg || '') + (j.started ? '（' + j.started + ' 开始）' : '');
    } else {
      line.textContent = '';
    }
  }

  async function runIt(mode, btn) {
    var old = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '启动中…'; }
    var r = await postJSON('/run', { mode: mode });
    if (btn) { btn.disabled = false; btn.textContent = old; }
    if (fail(r)) return;
    toast(r.msg || '已启动', 'ok');
    if (S.page === 'overview') {
      try { updateJobLine(await getJSON('/job')); } catch (e) { /* 忽略 */ }
    }
  }

  /* ------------------------------------------------------------------ 原神 */
  async function pageGenshin(v) {
    clear(v);
    var g = await getJSON('/genshin');
    S.gs = g;
    var ours = await loadOurs();
    var opt = (await loadOptions()) || {};
    var gs = opt.genshin || {};
    var COUNTRIES = (gs.countries && gs.countries.length) ? gs.countries
      : ['蒙德', '璃月', '稻妻', '须弥', '枫丹', '纳塔', '挪德卡莱', '至冬'];
    var LEY_TYPES = (gs.leyline_types && gs.leyline_types.length) ? gs.leyline_types : ['启示之花', '藏金之花'];

    // 一条龙 daily.json 的全部字段（带下拉选项），按名字索引
    var bt = await loadTree('bg_daily');
    var dailyFields = walkFields(bt.tree);
    var byName = {};
    dailyFields.forEach(function (n) { byName[n.name] = n; });
    function withNode(f) {
      var o = { path: f.key, label: f.label, type: f.type, value: f.value };
      var n = byName[f.key];
      if (n) {
        if (n.ui) o.ui = n.ui;
        if (n.options) o.options = n.options;
        if (n.opt_note) o.opt_note = n.opt_note;
        if (n.help) o.help = n.help;
      }
      return o;
    }

    // 一条龙任务：顺序（TaskOrder）+ 开关（TaskEnabledList），两样都能改
    var taskByGuid = {};
    g.tasks.forEach(function (t) { taskByGuid[t.guid] = t; });
    var orderGuids = g.tasks.filter(function (t) { return t.index >= 0; })
      .sort(function (a, b) { return a.index - b.index; })
      .map(function (t) { return t.guid; });
    g.tasks.forEach(function (t) { if (orderGuids.indexOf(t.guid) < 0) orderGuids.push(t.guid); });

    var tc = card('一条龙任务：先打哪个、打不打',
      '↑ ↓ 调顺序（对应 daily.json 的 TaskOrder），右边的开关是打不打（TaskEnabledList）。' +
      '关着的任务在一条龙里就是「跳过」。');
    var taskHolder = el('div');
    function curEnabled(guid) {
      var t = taskByGuid[guid] || {};
      if (isPending('bg_daily', 'TaskEnabledList.' + guid)) {
        return !!pv('bg_daily', 'TaskEnabledList.' + guid, t.enabled);
      }
      return !!t.enabled;
    }
    function rebuildTasks() {
      clear(taskHolder);
      taskHolder.appendChild(orderEditor(orderGuids.map(function (guid) {
        var t = taskByGuid[guid] || { name: guid };
        return { id: guid, label: t.name, sub: 'TaskEnabledList.' + guid, enabled: curEnabled(guid) };
      }), function (from, to) {
        if (to < 0 || to >= orderGuids.length) return;
        var mv = orderGuids.splice(from, 1)[0];
        orderGuids.splice(to, 0, mv);
        setPending('bg_daily', 'TaskOrder', orderGuids.slice());
        rebuildTasks();
      }, function (i, on) {
        var guid = orderGuids[i];
        setPending('bg_daily', 'TaskEnabledList.' + guid, on);
        rebuildTasks();
      }));
    }
    rebuildTasks();
    tc.appendChild(taskHolder);
    tc.appendChild(hint('BetterGI 界面里也能改这两样，界面里的设置优先级更高（我们只在保存时按你的选择写一次）。'));
    v.appendChild(tc);

    var want = { PartyName: 1, DomainName: 1, DailyRewardPartyName: 1 };
    var dMeta = gs.domain_meta || {};
    var dc = card('秘境与队伍', '秘境名是下拉（点开就有全部 74 个，按圣遗物/天赋/武器/一次性/周本分组，后面跟着国家区域）；' +
      '列表里没有的可以选「自己填一个…」。队伍名同理。');
    var detail = el('div', 'detail');
    function showDomain(name) {
      var d = dMeta[name];
      clear(detail);
      if (!d) {
        detail.textContent = name ? ('「' + name + '」查不到资料：可能是一次性秘境、名字抄错，或者上游数据里没有这个点。') : '';
        detail.className = 'detail warn';
        return;
      }
      detail.className = 'detail';
      detail.appendChild(el('span', 'dname', name));
      detail.appendChild(el('span', 'dtype', d.type_cn || d.type || ''));
      detail.appendChild(el('span', 'drule', d.rule || ''));
      if (d.country) detail.appendChild(el('span', 'dloc', d.country + (d.areas && d.areas.length ? ' · ' + d.areas.join('、') : '')));
    }
    g.fields.filter(function (f) { return want[f.key]; }).forEach(function (f) {
      var r = fieldRow('bg_daily', withNode(f));
      dc.appendChild(r);
      if (f.key === 'DomainName') {
        // 现在是真下拉（select），不是输入框了
        var box = r.querySelector('select, input');
        if (box) {
          box.addEventListener('change', function () { showDomain(box.value); });
          box.addEventListener('input', function () { showDomain(box.value); });
        }
        dc.appendChild(detail);
        showDomain(pv('bg_daily', 'DomainName', f.value));
      }
    });
    dc.appendChild(hint('队伍名要和游戏里队伍的名字完全一致；留空就用界面里当前选中的队伍。' +
      '原神官方没有把秘境掉落写进任何本地数据，所以这里只给类型和开放规则，不编套装名。'));
    v.appendChild(dc);

    // 每周秘境：daily.json 里 {Monday..Sunday}DomainName / {Day}PartyName（BetterGI 一条龙的「每周秘境」）
    var wc = card('每周秘境（周一到周日分别指定）',
      '打开「打每周秘境」后，一条龙按当天是周几去打对应秘境；某天选「（不打）」= 那天不打秘境。' +
      '这就是 BetterGI 一条龙里的『每周秘境』，周一到周日各自一套秘境 + 队伍。');
    var wf = g.fields.filter(function (x) { return x.key === 'WeeklyDomainEnabled'; })[0];
    if (wf) {
      var wfo = withNode({ key: 'WeeklyDomainEnabled', label: wf.label, type: wf.type, value: wf.value });
      wfo.help = '打开=按下面周一到周日分别打；关掉=只用上面那个默认秘境。';
      wc.appendChild(fieldRow('bg_daily', wfo));
    }
    var DOMAIN_OPTS = flattenOptions(gs.domains || []);
    if (!DOMAIN_OPTS.length) {
      DOMAIN_OPTS = (gs.domain_names || []).map(function (x) { return { v: x, l: x, g: '' }; });
    }
    var wday = el('table', 'tb');
    var whr = el('tr');
    ['周几', '秘境', '队伍'].forEach(function (h) { whr.appendChild(el('th', null, h)); });
    wday.appendChild(whr);
    g.days.forEach(function (d) {
      var trw = el('tr');
      trw.appendChild(el('td', null, d.cn));
      var tdKey = el('td');
      var curD = pv('bg_daily', d.key + 'DomainName', (byName[d.key + 'DomainName'] || {}).value || '');
      var list = DOMAIN_OPTS.slice();
      if (curD && !list.some(function (x) { return x.v === curD; })) {
        list.unshift({ v: curD, l: curD + '（当前值，不在上游列表里）', g: '' });
      }
      tdKey.appendChild(optionsSelect([{ v: '', l: '（不打）', g: '' }].concat(list), curD, false, function (val, ctl) {
        ctl.classList.add('dirty');
        setPending('bg_daily', d.key + 'DomainName', val);
      }));
      trw.appendChild(tdKey);
      var tdTeam = el('td');
      var teams = (gs.teams || []).map(function (x) { return { v: x, l: x, g: '' }; });
      var tk = pv('bg_daily', d.key + 'PartyName', (byName[d.key + 'PartyName'] || {}).value || '');
      if (teams.length) {
        tdTeam.appendChild(comboSelect(teams, tk, false, function (val, ctl) {
          ctl.classList.add('dirty');
          setPending('bg_daily', d.key + 'PartyName', val);
        }));
      } else {
        var tinp = el('input', 'w-md');
        tinp.type = 'text';
        tinp.value = tk;
        tinp.onchange = function () { tinp.classList.add('dirty'); setPending('bg_daily', d.key + 'PartyName', tinp.value); };
        tdTeam.appendChild(tinp);
      }
      trw.appendChild(tdTeam);
      wday.appendChild(trw);
    });
    wc.appendChild(wday);
    wc.appendChild(hint('队伍名留空=用游戏里当前选中的队伍；秘境名必须是游戏里显示的全名，下拉里选最保险。' +
      '周本/圣遗物/天赋的开放规则在「全部配置 → 一条龙·每日任务」里能改。'));
    v.appendChild(wc);

    var lc = card('地脉花', '每天按周几决定跑不跑、跑哪种、去哪个国家。周一~周日分别设置。');
    var LEY_HELP = {
      LeyLineResinExhaustionMode: '打开=一直刷到没树脂；关掉=只刷上面写死的次数（推荐，树脂耗尽模式会在地图里 OCR 树脂图标而不稳）',
      LeyLineOneDragonMode: '打开=地脉花按一条龙方式跑（不再单独领奖、不买树脂）',
      LeyLineOpenModeCountMin: '打开=只按最小次数判断'
    };
    ['LeyLineRunCount', 'LeyLineResinExhaustionMode', 'LeyLineOneDragonMode', 'LeyLineOpenModeCountMin'].forEach(function (k) {
      var f = g.fields.filter(function (x) { return x.key === k; })[0];
      if (!f) return;
      var o = withNode({ key: k, label: f.label, type: f.type, value: f.value });
      if (LEY_HELP[k]) o.help = LEY_HELP[k];
      lc.appendChild(fieldRow('bg_daily', o));
    });
    var tb = el('table', 'tb');
    var thr = el('tr');
    ['周几', '跑不跑', '花', '国家'].forEach(function (h) { thr.appendChild(el('th', null, h)); });
    tb.appendChild(thr);
    g.days.forEach(function (d) {
      var tr = el('tr');
      tr.appendChild(el('td', null, d.cn));
      var td1 = el('td', 'c');
      td1.appendChild(switchBox('bg_daily', 'LeyLineRun' + d.key, d.enabled));
      tr.appendChild(td1);
      var td2 = el('td');
      var tp = pv('bg_daily', 'LeyLine' + d.key + 'Type', d.type);
      td2.appendChild(optionsSelect(LEY_TYPES.map(function (x) { return { v: x, l: x, g: '' }; }), tp, false, function (val, ctl) {
        ctl.classList.add('dirty');
        setPending('bg_daily', 'LeyLine' + d.key + 'Type', val);
      }));
      tr.appendChild(td2);
      var td3 = el('td');
      var cp = pv('bg_daily', 'LeyLine' + d.key + 'Country', d.country);
      td3.appendChild(optionsSelect(COUNTRIES.map(function (x) { return { v: x, l: x, g: '' }; }), cp, false, function (val, ctl) {
        ctl.classList.add('dirty');
        setPending('bg_daily', 'LeyLine' + d.key + 'Country', val);
      }));
      tr.appendChild(td3);
      tb.appendChild(tr);
    });
    lc.appendChild(tb);
    lc.appendChild(hint('『至冬』地脉花需要 BetterGI 0.66.0 以上；寻路失败会记 WARNING，不判整轮失败。'));
    v.appendChild(lc);

    var used = { PartyName: 1, DomainName: 1, WeeklyDomainEnabled: 1, DailyRewardPartyName: 1 };
    var bossKeys = [];
    dailyFields.forEach(function (n) {
      if (/^AutoBoss/.test(n.name) && !used[n.name]) bossKeys.push(n.name);
    });
    if (bossKeys.length) {
      var bc = card('自动首领讨伐', 'daily.json 里 AutoBoss* 这一组。首领名、策略、队伍都给的是下拉，次数/复活次数是数字。');
      bossKeys.forEach(function (nm) { bc.appendChild(fieldRow('bg_daily', byName[nm])); });
      v.appendChild(bc);
    }

    var restFields = dailyFields.filter(function (n) {
      if (used[n.name]) return false;
      if (/^AutoBoss/.test(n.name)) return false;
      if (/^LeyLine/.test(n.name)) return false;
      if (/^TaskEnabledList|^TaskOrder$|^NextTaskId$/.test(n.name)) return false;
      return true;
    });
    if (restFields.length) {
      var oc = card('其它一条龙设置', 'daily.json 里剩下的字段，默认折叠。');
      var og = el('details', 'grp');
      og.open = false;
      var ogSum = el('summary');
      ogSum.appendChild(el('span', null, '展开 ' + restFields.length + ' 项'));
      og.appendChild(ogSum);
      var ogBody = el('div', 'grp-body');
      restFields.forEach(function (n) { ogBody.appendChild(fieldRow('bg_daily', n)); });
      og.appendChild(ogBody);
      oc.appendChild(og);
      v.appendChild(oc);
    }

    // BetterGI 程序自己的配置（User/config.json）
    var mt = await loadTree('bg_main');
    var HOT = /幽境|首领|秘境|地脉|战斗|启动|采集|钓鱼/;
    var hotNodes = [];
    var restNodes = [];
    (mt.tree || []).forEach(function (n) {
      if (n.kind === 'group' && HOT.test(n.label || '')) hotNodes.push(n);
      else restNodes.push(n);
    });
    if (hotNodes.length) {
      var hc = card('幽境危战 / 首领讨伐 / 战斗细节', '这些是 BetterGI 程序自己的设置（User/config.json），改完下次一条龙就用新值。');
      hotNodes.forEach(function (n) { hc.appendChild(groupBlock('bg_main', n, true)); });
      v.appendChild(hc);
    }
    if (restNodes.length) {
      var rc2 = card('其它 BetterGI 程序设置', '其余分组默认折叠，点标题展开。');
      restNodes.forEach(function (n) {
        rc2.appendChild(n.kind === 'group' ? groupBlock('bg_main', n, false) : fieldRow('bg_main', n));
      });
      v.appendChild(rc2);
    }

    v.appendChild(oursCard(ours, 'genshin', '我们自己的规则', '这里的 targets 决定『打哪个秘境、哪些天打』。'));
    await guideStrip(v, 'genshin');
  }


  function oursCard(ours, key, title, sub) {
    var g = (ours.games || {})[key] || {};
    var c = card(title || '我们的设置', sub);
    Object.keys(g.fields || {}).forEach(function (k) {
      var f = g.fields[k];
      c.appendChild(fieldRow('ours', { path: 'games.' + key + '.' + k, label: f.label, type: f.type, value: f.value }));
    });
    if ((g.targets || []).length) {
      var tb = el('table', 'tb mt8');
      var thr = el('tr');
      ['目标', '细节'].forEach(function (h) { thr.appendChild(el('th', null, h)); });
      tb.appendChild(thr);
      g.targets.forEach(function (t) {
        var tr = el('tr');
        var name = (t.fields.filter(function (x) { return x.k === 'name'; })[0] || {}).v || '';
        tr.appendChild(el('td', null, name));
        var det = t.fields.filter(function (x) { return x.k !== 'name'; })
          .map(function (x) { return x.k + '=' + JSON.stringify(x.v); }).join('  ');
        tr.appendChild(el('td', null, det));
        tb.appendChild(tr);
      });
      c.appendChild(tb);
      c.appendChild(hint('这些明细在『全部配置 → 总控配置』里可以直接改。'));
    }
    if (!Object.keys(g.fields || {}).length && !(g.targets || []).length) {
      c.appendChild(hint('这个游戏在我们的配置里没有单独字段。'));
    }
    return c;
  }

  /* ------------------------------------------------------------------ 崩铁 */
  async function pageStarrail(v) {
    clear(v);
    var t = await loadTree('m7a');
    var opt = (await loadOptions()) || {};
    var insMap = ((opt.starrail || {}).instance_names) || {};
    importantSection('m7a', t.important, v, '常用设置');

    if (insMap && Object.keys(insMap).length) {
      var ppNode = findNode(t.tree, 'power_plan');
      var base = isPending('m7a', 'power_plan') ? pv('m7a', 'power_plan', [])
        : ((ppNode && Array.isArray(ppNode.value)) ? ppNode.value : []);
      var ppRows = base.map(function (r) {
        return Array.isArray(r) ? [String(r[0] || ''), String(r[1] || ''), Number(r[2] || 0)] : ['', '', 0];
      });
      var types = Object.keys(insMap);
      function namesOf(type) {
        var m = insMap[type] || {};
        return Object.keys(m).filter(function (k) { return m[k] !== '跳过'; });
      }
      function commitPP() {
        setPending('m7a', 'power_plan', ppRows.map(function (r) { return [r[0], r[1], Number(r[2]) || 0]; }));
      }
      var pc = card('清体力计划', '按顺序刷这几项。副本类型、副本名都是下拉，次数是数字；改完点保存（整表替换，不会错位）。');
      var holder = el('div');
      function rebuildPP() {
        clear(holder);
        var tb = el('table', 'tb');
        var thr = el('tr');
        ['类型', '副本', '次数', ''].forEach(function (h) { thr.appendChild(el('th', null, h)); });
        tb.appendChild(thr);
        ppRows.forEach(function (r, i) {
          var ns = namesOf(r[0]);
          if (r[1] && ns.indexOf(r[1]) < 0) ns = [r[1]].concat(ns);
          var tr = el('tr');
          var td1 = el('td');
          td1.appendChild(optionsSelect(types.map(function (x) { return { v: x, l: x, g: '' }; }), r[0], false, function (val) {
            ppRows[i][0] = val;
            var n2 = namesOf(val);
            ppRows[i][1] = n2.length ? n2[0] : '';
            commitPP(); rebuildPP();
          }));
          tr.appendChild(td1);
          var td2 = el('td');
          td2.appendChild(optionsSelect(ns.map(function (x) { return { v: x, l: x, g: '' }; }), r[1], false, function (val) {
            ppRows[i][1] = val; commitPP();
          }));
          tr.appendChild(td2);
          var td3 = el('td');
          var num = el('input', 'w-sm');
          num.type = 'number';
          num.min = '0';
          num.value = String(r[2]);
          num.onchange = function () { ppRows[i][2] = Number(num.value) || 0; commitPP(); };
          td3.appendChild(num);
          tr.appendChild(td3);
          var td4 = el('td');
          var del = el('button', 'btn sm danger', '删除');
          del.type = 'button';
          del.onclick = function () { ppRows.splice(i, 1); commitPP(); rebuildPP(); };
          td4.appendChild(del);
          tr.appendChild(td4);
          tb.appendChild(tr);

          // 这一条刷什么、什么时候开——直接从三月七自己的 instance_drops.json 读
          var stInfo = opt.starrail || {};
          var drops = ((stInfo.drops || {})[r[0]] || {})[r[1]] || [];
          var rule = (stInfo.instance_rules || {})[r[0]] || '';
          var det = el('tr', 'detailrow');
          var td = el('td');
          td.colSpan = 4;
          var line = el('div', 'detail');
          if (drops.length) {
            line.appendChild(el('span', 'dname', '掉落'));
            line.appendChild(el('span', 'drule', drops.join('、')));
          }
          if (rule) line.appendChild(el('span', 'dtype', rule));
          if (!drops.length && !rule) line.appendChild(el('span', 'drule', '（这个副本上游没写掉落表）'));
          td.appendChild(line);
          det.appendChild(td);
          tb.appendChild(det);
        });
        holder.appendChild(tb);
        holder.appendChild(buttons([
          {
            text: '+ 加一条', sm: true, onClick: function () {
              var t0 = types[0] || '';
              var n0 = namesOf(t0);
              ppRows.push([t0, n0.length ? n0[0] : '', 1]);
              commitPP(); rebuildPP();
            }
          },
          {
            text: '看原始 YAML', sm: true, onClick: function () {
              S.advFid = 'm7a'; S.advMode = 'raw'; go('advanced');
            }
          }
        ]));
        holder.appendChild(hint('存的是 [[副本类型, 副本名, 次数], …]。三月七助手按这个顺序刷；次数填 0 通常表示刷到没体力。'));
      }
      rebuildPP();
      pc.appendChild(holder);
      v.appendChild(pc);
    }
    // 崩铁：按上游 config.yaml 的功能前缀分组，每个功能一张卡（开关 + 全部细节），不再手写白名单
    var advFields = walkFields(t.tree);
    var byFieldName = {};
    advFields.forEach(function (n) { byFieldName[n.name] = n; });
    var feats = (opt.starrail || {}).features || [];
    var covered = {};
    if (feats.length) {
      var advCard = card('每个功能的详细设置', '按三月七自己的功能分组排的：每张卡是一个功能，开关决定跑不跑，' +
        '点开就是这一项的全部设置（模拟宇宙、货币战争、差分宇宙、历战余响、忘却之庭、虚构叙事、末日幻影…都在）。');
      feats.forEach(function (f) {
        var nodes = (f.keys || []).map(function (k) { return byFieldName[k]; }).filter(Boolean);
        if (!nodes.length) return;
        nodes.forEach(function (n) { covered[n.name] = 1; });
        var on = nodes.some(function (n) {
          return n.type === 'bool' && n.value && /(^|_)enable$/.test(n.name);
        });
        var d = el('details', 'grp');
        if (on) d.setAttribute('open', 'open');
        var sum = el('summary');
        sum.appendChild(el('span', null, f.name));
        sum.appendChild(el('span', 'badge ' + (on ? 'ok' : 'dim'), on ? '已启用' : '未启用'));
        sum.appendChild(el('span', 'badge dim', String(nodes.length) + ' 项'));
        d.appendChild(sum);
        var bd = el('div', 'grp-body');
        if (f.desc) bd.appendChild(hint(f.desc));
        nodes.forEach(function (n) { bd.appendChild(fieldRow('m7a', n)); });
        d.appendChild(bd);
        advCard.appendChild(d);
      });
      v.appendChild(advCard);
    }

    var leftNodes = advFields.filter(function (n) { return !covered[n.name]; });
    if (leftNodes.length) {
      var cc = card('其它设置', '不属于上面任何一个功能的零散项（' + leftNodes.length + ' 项），默认折叠。');
      cc.appendChild(buttons([
        { text: '去『全部配置』页编辑原文', sm: true, onClick: function () { S.advFid = 'm7a'; S.advMode = 'raw'; go('advanced'); } }
      ]));
      var lbody = el('div', 'mt8');
      treeNodes('m7a', leftNodes, lbody, 1);
      cc.appendChild(lbody);
      v.appendChild(cc);
    }
    v.appendChild(oursCard(await loadOurs(), 'starrail', '我们自己的规则'));
    await guideStrip(v, 'starrail');
  }

  /* 绝区零体力计划：一条条编辑，副本名按「大类 → 类型 → 副本」级联筛选，下面带奖励提示 */
  function zzzPlanEditor(fid, listNode, opt) {
    var comp = (opt.zzz && opt.zzz.compendium) || {};
    var tabs = Object.keys(comp).filter(function (k) { return (comp[k] || []).length; });
    var levels = ((opt.zzz && opt.zzz.levels) || []).slice();
    var battles = ((opt.zzz && opt.zzz.auto_battle_configs) || []).slice();
    function catsOf(tab) {
      return (comp[tab] || []).map(function (c) { return c.name; });
    }
    function catObj(tab, cat) {
      return (comp[tab] || []).filter(function (x) { return x.name === cat; })[0];
    }
    function typesOf(tab, cat) {
      var c = catObj(tab, cat);
      return c ? (c.mission_types || []) : [];
    }
    function missionsOf(tab, cat, tname) {
      var t = typesOf(tab, cat).filter(function (x) { return x.name === tname; })[0];
      return t ? (t.missions || []) : [];
    }
    var items = (listNode.children || []).map(function (ch) {
      var o = {};
      (ch.children || []).forEach(function (f) { if (f.kind === 'field') o[f.name] = f.value; });
      return o;
    });
    var wrap = el('div');
    function commit() {
      setPending(fid, 'plan_list', items.map(function (x) {
        var y = {};
        Object.keys(x).forEach(function (k) { y[k] = x[k]; });
        return y;
      }));
    }
    function newId() {
      var s = 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx';
      return s.replace(/[xy]/g, function (c) {
        var r = Math.random() * 16 | 0;
        return (c === 'x' ? r : ((r & 3) | 8)).toString(16);
      });
    }
    function rowWrap(label, helpText) {
      var row = el('div', 'row');
      var main = el('div', 'row-main');
      main.appendChild(el('div', 'row-label', label));
      if (helpText) main.appendChild(el('div', 'row-help', helpText));
      row.appendChild(main);
      var ctl = el('div', 'row-ctl');
      row.appendChild(ctl);
      return { row: row, ctl: ctl };
    }
    function numInput(value, onChange) {
      var inp = el('input', 'w-md');
      inp.type = 'number';
      inp.min = '0';
      inp.value = value === undefined || value === null ? '' : String(value);
      inp.onchange = function () { onChange(Number(inp.value) || 0, inp); };
      return inp;
    }
    function rebuild() {
      clear(wrap);
      if (!items.length) {
        wrap.appendChild(hint('一条计划都没有：跑起来只做「恶名狩猎/双倍」这类固定次数的，剩下的体力不会被花掉。'));
      }
      items.forEach(function (it, i) {
        var box = el('div', 'planbox');
        var hd = el('div', 'planhd');
        hd.appendChild(el('span', 'onum', String(i + 1)));
        hd.appendChild(el('span', 'planname', it.mission_name || '新计划'));
        var rm = el('button', 'btn sm danger', '删除');
        rm.type = 'button';
        rm.onclick = function () { items.splice(i, 1); commit(); rebuild(); };
        hd.appendChild(rm);
        box.appendChild(hd);

        var r1 = rowWrap('副本大类', '来自 OneDragon 自己的副本清单，大类决定下面能选哪些类型');
        r1.ctl.appendChild(selectBox(catsOf(it.tab_name).length ? catsOf(it.tab_name) : [it.category_name || ''], it.category_name, function (v) {
          it.category_name = v;
          var ts = typesOf(it.tab_name, v);
          it.mission_type_name = ts.length ? ts[0].name : it.mission_type_name;
          var ms = missionsOf(it.tab_name, it.category_name, it.mission_type_name);
          it.mission_name = ms.length ? ms[0].value : it.mission_name;
          commit(); rebuild();
        }));
        box.appendChild(r1.row);

        var tNames = typesOf(it.tab_name, it.category_name).map(function (x) { return x.name; });
        var r2 = rowWrap('副本类型', '只列这个大类下真的有的类型');
        r2.ctl.appendChild(selectBox(tNames.length ? tNames : [it.mission_type_name || ''], it.mission_type_name, function (v) {
          it.mission_type_name = v;
          var ms = missionsOf(it.tab_name, it.category_name, v);
          it.mission_name = ms.length ? ms[0].value : it.mission_name;
          commit(); rebuild();
        }));
        box.appendChild(r2.row);

        var ms = missionsOf(it.tab_name, it.category_name, it.mission_type_name);
        var vals = ms.map(function (m) { return m.value; });
        var r3 = rowWrap('副本名称', '');
        r3.ctl.appendChild(selectBox(vals.length ? vals : [it.mission_name || ''], it.mission_name, function (v) {
          it.mission_name = v; commit(); rebuild();
        }));
        box.appendChild(r3.row);

        var picked = ms.filter(function (m) { return m.value === it.mission_name; })[0];
        var det = el('div', 'detail');
        det.appendChild(el('span', 'dname', it.mission_name || '（未选）'));
        det.appendChild(el('span', 'dtype', (it.category_name || '?') + ' · ' + (it.mission_type_name || '?')));
        if (picked && picked.label && picked.label !== it.mission_name) {
          var mm = String(picked.label).match(/（([^（）]+)）\s*$/);
          det.appendChild(el('span', 'drule', mm ? ('给：' + mm[1]) : ('说明：' + picked.label)));
        } else {
          det.appendChild(el('span', 'drule', '上游没写这项给什么'));
        }
        det.appendChild(el('span', 'dloc', '计划 ' + (it.plan_times || 0) + ' 次 · 已完成 ' + (it.run_times || 0)));
        box.appendChild(det);

        var r4 = rowWrap('难度', '默认等级就是游戏里默认那档');
        r4.ctl.appendChild(selectBox(levels.length ? levels : [it.level || '默认等级'], it.level, function (v) {
          it.level = v; commit();
        }));
        box.appendChild(r4.row);

        var r5 = rowWrap('计划次数', '每天最多打几次');
        r5.ctl.appendChild(numInput(it.plan_times, function (v) { it.plan_times = v; commit(); }));
        box.appendChild(r5.row);

        var r6 = rowWrap('自动战斗配置', '来自 OneDragon 的 config/auto_battle');
        r6.ctl.appendChild(selectBox(battles.length ? battles : [it.auto_battle_config || ''], it.auto_battle_config, function (v) {
          it.auto_battle_config = v; commit();
        }));
        box.appendChild(r6.row);

        var r7 = rowWrap('队伍序号', '预设队伍从 1 开始');
        r7.ctl.appendChild(numInput(it.predefined_team_idx, function (v) { it.predefined_team_idx = v; commit(); }));
        box.appendChild(r7.row);

        wrap.appendChild(box);
      });
      var add = el('button', 'btn sm', '+ 加一条');
      add.type = 'button';
      add.onclick = function () {
        var tab = tabs[0] || '训练';
        var cat = catsOf(tab)[0] || '';
        var ty = typesOf(tab, cat)[0];
        var ms2 = ty ? (ty.missions || []) : [];
        items.push({
          tab_name: tab, category_name: cat,
          mission_type_name: ty ? ty.name : '',
          mission_name: ms2.length ? ms2[0].value : '',
          level: levels[0] || '默认等级',
          auto_battle_config: battles[0] || '全配队通用',
          run_times: 0, plan_times: 1, card_num: '默认数量',
          predefined_team_idx: 3, notorious_hunt_buff_num: 1, plan_id: newId()
        });
        commit(); rebuild();
      };
      wrap.appendChild(add);
    }
    rebuild();
    return wrap;
  }

  /* ------------------------------------------------------------------ 绝区零 */
  async function pageZzz(v) {
    clear(v);
    var acc = await loadTree('od_account');
    var game = await loadTree('od_game');
    var charge = await loadTree('od_charge');
    var ours = await loadOurs();
    var opt = (await loadOptions()) || {};

    var c1 = card('账号与登录', '填了账号密码，掉登录时 OneDragon 会自己登进来。密码明文保存在本机 config 里，不会进仓库。');
    acc.important.forEach(function (o) { c1.appendChild(fieldRow('od_account', o)); });
    v.appendChild(c1);

    var c2 = card('游戏与窗口', '后台模式必须关闭（绝区零窗口受保护，后台模式会读不到画面）。');
    game.important.forEach(function (o) { c2.appendChild(fieldRow('od_game', o)); });
    v.appendChild(c2);

    var grpTree = null;
    try { grpTree = await loadTree('od_group'); } catch (e) { grpTree = null; }
    var appListNode = grpTree ? findNode(grpTree.tree, 'app_list') : null;
    if (appListNode && (appListNode.children || []).length) {
      var appsMap = (opt.zzz && opt.zzz.apps) || {};
      var gc = card('一条龙要跑哪些功能、按什么顺序', '这就是 OneDragon 一条龙的完整应用清单：' +
        '↑ ↓ 调执行顺序，右边开关决定跑不跑。全表替换保存，不会错位。');
      var appsArr = [];
      (appListNode.children || []).forEach(function (child) {
        var idNode = findNode([child], 'app_id');
        var enNode = findNode([child], 'enabled');
        appsArr.push({ app_id: idNode ? String(idNode.value) : '', enabled: enNode ? !!enNode.value : false });
      });
      var appHolder = el('div');
      function commitApps() { setPending('od_group', 'app_list', appsArr.slice()); }
      function rebuildApps() {
        clear(appHolder);
        appHolder.appendChild(orderEditor(appsArr.map(function (a) {
          return { id: a.app_id, label: appsMap[a.app_id] || a.app_id, sub: 'app_id: ' + a.app_id, enabled: a.enabled };
        }), function (from, to) {
          if (to < 0 || to >= appsArr.length) return;
          var mv = appsArr.splice(from, 1)[0];
          appsArr.splice(to, 0, mv);
          commitApps(); rebuildApps();
        }, function (i, on) {
          appsArr[i].enabled = on;
          commitApps(); rebuildApps();
        }));
      }
      rebuildApps();
      gc.appendChild(appHolder);
      gc.appendChild(hint('没列在这里的应用（例如卦象集录、刮刮卡）在『全部配置 → 一条龙总开关』里。'));
      v.appendChild(gc);
    }

    var c3 = card('清电量计划', '这是绝区零真正执行的体力计划（不是我们 config 里的 zzz targets）。' +
      '副本名按「大类 → 类型 → 副本」三级筛选，选完下面会写这一项能给什么。');
    charge.important.forEach(function (o) { c3.appendChild(fieldRow('od_charge', o)); });
    var planNode = findNode(charge.tree, 'plan_list');
    if (planNode && (planNode.children || []).length !== undefined) {
      c3.appendChild(zzzPlanEditor('od_charge', planNode, opt));
    }
    var d = el('details', 'grp mt8');
    var sum = el('summary');
    sum.appendChild(el('span', null, '原始字段（plan_list 之外的东西，以及每条的完整键值）'));
    d.appendChild(sum);
    var body = el('div', 'grp-body');
    treeNodes('od_charge', charge.tree, body, 1);
    d.appendChild(body);
    c3.appendChild(d);
    v.appendChild(c3);

    // 每项功能的详细设置：OneDragon 每个 app 都有自己的 yml（config/01/one_dragon/<app_id>.yml）
    var appCfg = (opt.zzz && opt.zzz.app_configs) || {};
    var appNames2 = (opt.zzz && opt.zzz.app_labels) || {};
    var appNames3 = (opt.zzz && opt.zzz.apps) || {};
    var cfgIds = Object.keys(appCfg);
    if (cfgIds.length) {
      var dcard = card('每项功能的详细设置', 'OneDragon 每个功能都有自己的配置（config/01/one_dragon/<功能>.yml）。' +
        '上面那张卡只决定这项功能跑不跑，这里改它内部的全部设置。');
      for (var ci = 0; ci < cfgIds.length; ci++) {
        var aid = cfgIds[ci];
        if (aid === 'charge_plan') continue;
        var tcfg;
        try { tcfg = await loadTree(appCfg[aid]); } catch (e) { continue; }
        var dcfg = el('details', 'grp');
        var scfg = el('summary');
        scfg.appendChild(el('span', null, appNames2[aid] || appNames3[aid] || aid));
        scfg.appendChild(el('span', 'badge dim', aid));
        dcfg.appendChild(scfg);
        var bcfg = el('div', 'grp-body');
        treeNodes(appCfg[aid], tcfg.tree, bcfg, 1);
        dcfg.appendChild(bcfg);
        dcard.appendChild(dcfg);
      }
      dcard.appendChild(hint('保存时会做语法自检并自动备份（config/backup/），改坏了能在『备份与恢复』里退回。' +
        '体力计划（charge_plan）已经在上面那张卡里按副本一条条编辑了，这里不重复。'));
      v.appendChild(dcard);
    }

    var c4 = card('其它配置');
    c4.appendChild(buttons([
      { text: '通知设置', sm: true, onClick: function () { S.advFid = 'od_notify'; S.advMode = 'form'; go('advanced'); } },
      { text: '实例列表', sm: true, onClick: function () { S.advFid = 'od_instance'; S.advMode = 'form'; go('advanced'); } }
    ]));
    v.appendChild(c4);

    var o = oursCard(ours, 'zzz', '我们自己的设置', '注意：这里的 targets 对绝区零不生效，真正生效的是上面的清电量计划。');
    v.appendChild(o);
    await guideStrip(v, 'zzz');
  }

  /* ------------------------------------------------------------------ 定时与运行 */
  async function pageSchedule(v) {
    clear(v);
    var s = await getJSON('/summary');
    S.summary = s;
    loginNotice(v, s);
    var ours = await loadOurs();
    var sc = ours.scheduler || {};

    var c1 = card('每天几点跑', '像上闹钟一样挑时和分（下面还有几个常用时间一点就好）。保存后会同时改 Windows 计划任务；' +
      '没有管理员权限时会先存配置，下次运行程序自己再同步一次。');
    var row = el('div', 'row');
    var main = el('div', 'row-main');
    main.appendChild(el('div', 'row-label', '每日运行时间'));
    main.appendChild(el('div', 'row-help', '建议比平时起床时间早，跑完你正好用电脑'));
    main.appendChild(el('div', 'row-path', 'scheduler.daily_time'));
    row.appendChild(main);
    var ctl = el('div', 'row-ctl');
    ctl.appendChild(alarmPicker(pv('ours', 'scheduler.daily_time', s.daily_time || '07:10'),
      isPending('ours', 'scheduler.daily_time'), function (hhmm) {
        setPending('ours', 'scheduler.daily_time', hhmm);
        cur.textContent = '保存后计划任务会改成：每天 ' + hhmm;
      }));
    row.appendChild(ctl);
    c1.appendChild(row);
    var cur = el('div', 'hint mt8');
    cur.textContent = '当前计划任务：' + (s.task && s.task.exists
      ? ((s.task.time || '?') + '，下次 ' + (s.task.next || '?'))
      : '还没注册');
    c1.appendChild(cur);
    v.appendChild(c1);

    var c2 = card('运行顺序', '用 ↑ ↓ 调顺序：排在前面的先跑。三个游戏是串行跑的，前一个跑完才轮到下一个，' +
      '所以顺序决定了「万一前面卡住，后面还能不能赶上」。');
    var GNAMES = { genshin: '原神', starrail: '崩坏：星穹铁道', zzz: '绝区零' };
    var curOrder = (isPending('ours', 'scheduler.run_order') ? pv('ours', 'scheduler.run_order', [])
      : (sc.run_order && sc.run_order.value) || ['genshin', 'starrail', 'zzz']).slice();
    ['genshin', 'starrail', 'zzz'].forEach(function (k) { if (curOrder.indexOf(k) < 0) curOrder.push(k); });
    var orderHolder = el('div');
    function rebuildOrder() {
      clear(orderHolder);
      orderHolder.appendChild(orderEditor(curOrder.map(function (k) {
        return { id: k, label: GNAMES[k] || k, sub: k, enabled: undefined };
      }), function (from, to) {
        if (to < 0 || to >= curOrder.length) return;
        var mv = curOrder.splice(from, 1)[0];
        curOrder.splice(to, 0, mv);
        setPending('ours', 'scheduler.run_order', curOrder.slice());
        rebuildOrder();
      }, null));
    }
    rebuildOrder();
    c2.appendChild(orderHolder);
    v.appendChild(c2);

    var c2b = card('超时与开机等待');
    Object.keys(sc).forEach(function (k) {
      if (k === 'daily_time' || k === 'run_order') return;
      var f = sc[k];
      c2b.appendChild(fieldRow('ours', { path: 'scheduler.' + k, label: f.label, type: f.type, value: f.value, help: f.help }));
    });
    v.appendChild(c2b);

    var c3 = card('立即运行', '整轮用计划任务启动（无 UAC）；单独跑某个游戏会直接开进程。');
    c3.appendChild(buttons([
      { text: '▶ 跑完整一轮', kind: 'primary', onClick: function () { runIt('all', this); } },
      { text: '只跑原神', onClick: function () { runIt('genshin', this); } },
      { text: '只跑崩铁', onClick: function () { runIt('starrail', this); } },
      { text: '只跑绝区零', onClick: function () { runIt('zzz', this); } }
    ]));
    var jl = el('div', 'hint mt8');
    jl.id = 'jobLine';
    c3.appendChild(jl);
    v.appendChild(c3);
    updateJobLine(s.job);
    S.jobTimer = setInterval(async function () {
      try { updateJobLine(await getJSON('/job')); } catch (e) { /* 忽略 */ }
    }, 3000);

    var c4 = card('说明');
    c4.appendChild(hint('· 开机后如果不到设定时间，程序自己会等；如果刚开机（运行时间不足 min_uptime_minutes），会先等系统稳定再跑。\n' +
      '· 一轮跑完会自动关游戏、把屏幕模式恢复成你自己玩的设置。\n' +
      '· 想看每次跑的详细过程，去『日志』页。'));
    v.appendChild(c4);
  }

  /* ------------------------------------------------------------------ 账号 */
  function hasPendingLoginChanges() {
    var pending = false;
    S.pending.forEach(function (item) {
      if (item.fid === 'accounts' || (item.fid === 'ours' && /^games\.[^.]+\.auto_login$/.test(item.path))) {
        pending = true;
      }
    });
    return pending;
  }

  async function updateLoginPolicy(configured) {
    if (!configured && hasPendingLoginChanges()) {
      toast('请先保存账号/密码和每游戏开关，再开启自动登录。', 'err');
      return null;
    }
    return postJSON('/login/policy', { enabled: !configured });
  }

  async function pageAccounts(v) {
    clear(v);
    var a = await getJSON('/accounts');
    var ours = await loadOurs();
    loginNotice(v, a);
    var status = a.login || {};
    var configured = a.configured_auto_login === true;
    var lc = card('自动登录', '启用后，游戏停在密码登录界面时会自动填写已保存的账号密码，并校验登录结果。');
    var policyRow = el('div', 'row');
    var policyMain = el('div', 'row-main');
    policyMain.appendChild(el('div', 'row-label', '启用自动登录'));
    policyMain.appendChild(el('div', 'row-help', '此开关立即保存，下次每日流程启动时生效；不会单独接管已手动打开的游戏，也不会立即提交密码。三款游戏可以在下方分别允许或关闭。'));
    policyRow.appendChild(policyMain);
    var policyControl = el('div', 'row-ctl');
    var policySwitch = el('button', 'switch');
    policySwitch.type = 'button';
    policySwitch.dataset.on = configured ? '1' : '0';
    policySwitch.setAttribute('aria-label', '启用自动登录');
    policySwitch.setAttribute('role', 'switch');
    policySwitch.setAttribute('aria-checked', String(configured));
    policySwitch.onclick = async function () {
      policySwitch.disabled = true;
      try {
        var result = await updateLoginPolicy(configured);
        if (!result || fail(result)) return;
        S.pending.delete('ours|auto_login');
        S.ours = null;
        S.summary = null;
        S.treeCache = {};
        updateSaveBar();
        toast(result.msg || '自动登录设置已保存', 'ok');
        await render();
      } catch (e) {
        toast('自动登录开关保存失败：' + (e.message || String(e)), 'err');
      } finally {
        policySwitch.disabled = false;
      }
    };
    policyControl.appendChild(policySwitch);
    policyControl.appendChild(badge(configured ? '总开关已开启' : '总开关已关闭', configured ? 'ok' : 'dim'));
    policyRow.appendChild(policyControl);
    lc.appendChild(policyRow);
    if (status.reason) lc.appendChild(hint('当前状态：' + status.reason));
    else lc.appendChild(hint(configured ? '已开启。请在下方补齐需要自动登录的游戏账号，并点击底部保存。' : '自动登录已关闭，游戏已有登录会话仍可正常使用。'));
    if (status.next_attempt_at > Date.now() / 1000) {
      lc.appendChild(hint('共享冷却结束：' + new Date(status.next_attempt_at * 1000).toLocaleString()));
    }
    lc.appendChild(hint('每款游戏 24 小时最多提交一次；失败或结果不确定时，三游共享冷却。验证码、密码错误和风险提示会停止自动登录，普通保存和切换开关不会解除保护。'));
    lc.appendChild(hint('本项目只观察本地登录记录，不按长度判断是否有效，也不自动删除或恢复旧登录凭据。'));
    v.appendChild(lc);
    var c1 = card('账号与密码', '填写账号后点击底部保存。只有总开关和本游戏允许开关均开启，且账号密码完整时，才会尝试自动登录。' +
      '密码明文保存在本机 config/accounts.yaml（已加进 .gitignore，不会进 GitHub）。');
    if (a.saved_at) c1.appendChild(hint('账号配置最近保存：' + a.saved_at));
    var tb = el('table', 'tb');
    var thr = el('tr');
    ['游戏', '账号', '密码', '允许自动登录', '每天自动跑'].forEach(function (h) {
      thr.appendChild(el('th', null, h));
    });
    tb.appendChild(thr);
    a.games.forEach(function (g) {
      var tr = el('tr');
      tr.appendChild(el('td', null, g.name));
      var td1 = el('td');
      var acc = el('input', 'w-md');
      acc.type = 'text';
      acc.placeholder = g.account || '（未填）';
      acc.autocomplete = 'off';
      acc.value = pv('accounts', g.game + '.account', '');
      acc.oninput = function () {
        if (!acc.value) {
          S.pending.delete('accounts|' + g.game + '.account');
          updateSaveBar();
          return;
        }
        acc.classList.add('dirty');
        setPending('accounts', g.game + '.account', acc.value);
      };
      td1.appendChild(acc);
      tr.appendChild(td1);
      var td2 = el('td');
      var pwd = el('input', 'w-md');
      pwd.type = 'password';
      pwd.placeholder = g.has_password ? '已保存（留空=不改）' : '未保存';
      pwd.setAttribute('aria-label', g.name + '新密码（留空保留已保存密码）');
      pwd.autocomplete = 'new-password';
      pwd.value = pv('accounts', g.game + '.password', '');
      var passwordSaved = badge(g.has_password ? '密码已保存（输入框留空会保留）' : '尚未保存密码', g.has_password ? 'ok' : 'dim');
      var passwordDraft = el('div', 'hint mt8', pwd.value ? '本次新密码尚未保存' : '');
      pwd.oninput = function () {
        if (!pwd.value) {
          S.pending.delete('accounts|' + g.game + '.password');
          passwordDraft.textContent = '';
          updateSaveBar();
          return;
        }
        pwd.classList.add('dirty');
        passwordDraft.textContent = '本次新密码尚未保存';
        setPending('accounts', g.game + '.password', pwd.value);
      };
      td2.appendChild(pwd);
      var passwordState = el('div', 'mt8');
      passwordState.appendChild(passwordSaved);
      td2.appendChild(passwordState);
      td2.appendChild(passwordDraft);
      tr.appendChild(td2);
      var td3 = el('td', 'c');
      var gf = ((ours.games || {})[g.game] || {}).fields || {};
      var gamePath = 'games.' + g.game + '.auto_login';
      var accountPath = g.game + '.auto_login';
      var al = pv('ours', gamePath, g.game_allowed !== false) && pv('accounts', accountPath, g.account_allowed !== false);
      var gameSwitch = switchBox('ours', gamePath, al);
      gameSwitch.setAttribute('aria-label', g.name + '允许自动登录');
      var originalClick = gameSwitch.onclick;
      gameSwitch.onclick = function () {
        originalClick();
        setPending('accounts', accountPath, gameSwitch.dataset.on === '1');
      };
      td3.appendChild(gameSwitch);
      tr.appendChild(td3);
      var td4 = el('td', 'c');
      var en = gf.enabled ? gf.enabled.value : true;
      td4.appendChild(switchBox('ours', 'games.' + g.game + '.enabled', en));
      tr.appendChild(td4);
      tb.appendChild(tr);
      var statusRow = el('tr');
      var statusCell = el('td');
      statusCell.colSpan = 5;
      var message = g.name + '：' + (g.login_reason || '请先保存账号与开关设置');
      if ((g.missing_credentials || []).length && message.indexOf('缺少') < 0) {
        message += '；本游戏尚缺' + g.missing_credentials.join('和');
      }
      if (g.next_attempt_at > Date.now() / 1000) {
        message += '；可再次尝试：' + new Date(g.next_attempt_at * 1000).toLocaleString();
      }
      statusCell.appendChild(el('div', 'hint', message));
      statusRow.appendChild(statusCell);
      tb.appendChild(statusRow);
    });
    c1.appendChild(tb);
    c1.appendChild(hint('留空不会改动已保存的账号密码。每游戏开关和账号修改通过底部保存；上方总开关立即保存。关闭总开关后仍能配置账号，已保存的登录会话也可继续使用。'));
    v.appendChild(c1);

    var c2 = card('怎么算『登录界面』');
    c2.appendChild(hint('启用辅助后，程序先截图并用 OCR 确认登录界面；识别不清、窗口被遮挡或焦点不对时停止操作。\n' +
      '出现验证码、密码错误或账号风险提示后停止提交；请用游戏官方界面完成处理，不要反复尝试旧密码。\n' +
      '排查日志和截图可能含个人信息，分享前请先遮盖。'));
    v.appendChild(c2);
  }

  /* ------------------------------------------------------------------ 工具 */
  async function pageTools(v) {
    clear(v);
    await pageAppUpdate(v);
    var src = null;
    try { src = await getJSON('/sources'); } catch (e) { src = null; }
    var t = await getJSON('/tools');
    var checking = !!t.checking;
    var up = {};
    try {
      var u = await loadUpdates(false);
      checking = checking || !!u.checking;
      ((u && u.tools) || []).forEach(function (r) { up[r.key] = r; });
    } catch (e) { /* 忽略 */ }
    var c = card('三个上游程序', '从官方 GitHub Release 下载（只用官方发布包，不复制别人的代码）。' +
      '更新前会备份用户配置。下载完成后会重新检查本地版本。');
    var upBar = el('div', 'btnrow');
    upBar.appendChild(el('button', 'btn sm', '检查更新'));
    upBar.lastChild.type = 'button';
    upBar.lastChild.dataset.toolAction = 'check';
    upBar.lastChild.onclick = async function () {
      var self = this;
      self.disabled = true;
      self.textContent = '检查中…';
      var r = await loadUpdates(true);
      self.disabled = false;
      self.textContent = '检查更新';
      if (r && r.error) toast('检查失败：' + r.error, 'err');
      else toast(r.checking ? '正在检查版本，可以继续使用配置中心' : '已刷新版本', 'ok');
      render();
    };
    if (S.updates && S.updates.error) upBar.appendChild(el('span', 'hint', '　检查失败：' + S.updates.error));
    c.appendChild(upBar);
    var g3 = el('div', 'grid g3 mt12');
    t.tools.forEach(function (x) {
      var readiness = toolReadiness(x);
      var box = el('div', 'stat');
      box.appendChild(el('div', 'k', x.game + ' · ' + x.label));
      var ur = x.latest || x.check_error
        ? {installed: x.version, latest: x.latest, has_update: x.has_update, error: x.check_error}
        : (up[x.key] || {});
      var line = el('div', 'mt8');
      line.appendChild(badge(readiness.ready ? '已就绪' : (x.installed ? '待完成环境' : '未安装'), readiness.ready ? 'ok' : 'warn'));
      if (ur.has_update === true) line.appendChild(badge(' 有新版 ' + (ur.latest || ''), 'warn'));
      else if (ur.has_update === false) line.appendChild(badge(' 已是最新', 'dim'));
      else if (ur.error) line.appendChild(badge(' 版本查不到', 'dim'));
      box.appendChild(line);
      var vline = el('div', 'hint mt8');
      vline.textContent = '已装 ' + (ur.installed || x.version || '未记录') +
        ' · 最新 ' + (ur.latest || x.latest || '—');
      box.appendChild(vline);
      if (readiness.message) box.appendChild(el('div', 'hint mt8', readiness.message));
      (readiness.warnings || []).forEach(function (text) { box.appendChild(el('div', 'hint mt8', text)); });
      box.appendChild(el('div', 'n mono', x.path));
      var b = el('div', 'btnrow mt8');
      var ib = el('button', 'btn sm', !readiness.ready && x.installed ? '修复运行环境' : (x.installed ? (ur.has_update ? '更新到最新' : '重新下载') : '下载安装'));
      ib.type = 'button';
      ib.dataset.toolAction = 'install';
      ib.onclick = function () { installTool(x.key, ib); };
      b.appendChild(ib);
      var lb = el('button', 'btn sm ghost', '单独启动');
      lb.type = 'button';
      lb.dataset.toolAction = 'launch';
      lb.dataset.toolReady = readiness.ready ? 'true' : 'false';
      lb.disabled = !readiness.ready;
      lb.onclick = function () { launchTool(x.key); };
      b.appendChild(lb);
      box.appendChild(b);
      g3.appendChild(box);
    });
    c.appendChild(g3);
    var st = el('div', 'hint mt12');
    st.id = 'toolState';
    c.appendChild(st);
    v.appendChild(c);
    updateToolState(t.state);

    // ---- 下载源（三月七那种 450MB 的包，直连经常被卡死，得能换源）
    if (src && src.sources) {
      var info = src.sources;
      var sd = (info && info.sources) ? info
        : { order: (info && info.order) || [], sources: [], extra_mirrors: (info && info.extra_mirrors) || [] };
      var sc = card('下载源', '按顺序尝试，连接失败后自动换源。直连不会使用系统代理，下载源设置只影响更新。');
      var order = sd.order.slice();
      var srcHolder = el('div');
      var speed = {};
      function rebuildSrc() {
        clear(srcHolder);
        srcHolder.appendChild(orderEditor(order.map(function (id) {
          var row = (sd.sources || []).filter(function (x) { return x.id === id; })[0] || { id: id, name: id };
          var sp = speed[id];
          return {
            id: id, label: row.name,
            sub: (row.note || '') + (sp ? '　测速：' + (sp.ok ? sp.kbs + ' KB/s' : '失败 ' + (sp.error || '')) : ''),
            enabled: undefined
          };
        }), function (from, to) {
          if (to < 0 || to >= order.length) return;
          var mv = order.splice(from, 1)[0];
          order.splice(to, 0, mv);
          saveSrc();
          rebuildSrc();
        }, null));
      }
      function saveSrc() {
        postJSON('/sources', { order: order, extra_mirrors: extraList }).then(function (r) {
          if (fail(r)) return;
          toast('下载源顺序已保存', 'ok');
        });
      }
      var extraList = (sd.sources || []).filter(function (x) {
        return String(x.id).indexOf('extra') === 0;
      }).map(function (x) { return x.prefix; });
      rebuildSrc();
      sc.appendChild(srcHolder);

      var bar = el('div', 'btnrow mt8');
      var probeB = el('button', 'btn sm', '测速（各取 2MB）');
      probeB.type = 'button';
      probeB.onclick = function () {
        probeB.disabled = true;
        probeB.textContent = '测速中…';
        getJSON('/sources/probe').then(function (r) {
          probeB.disabled = false;
          probeB.textContent = '测速（各取 2MB）';
          if (r && r.error) { toast(r.error, 'err'); return; }
          (r.rows || []).forEach(function (x) { speed[x.id] = x; });
          rebuildSrc();
          var best = (r.rows || []).filter(function (x) { return x.ok; })
            .sort(function (a, b) { return b.kbs - a.kbs; })[0];
          toast(best ? ('最快：' + best.name + '（' + best.kbs + ' KB/s）') : '所有源都连不上，检查网络', best ? 'ok' : 'err');
        }).catch(function (e) {
          probeB.disabled = false;
          probeB.textContent = '测速（各取 2MB）';
          toast('测速失败：' + e, 'err');
        });
      };
      bar.appendChild(probeB);
      sc.appendChild(bar);

      var ex = el('div', 'row mt8');
      var exm = el('div', 'row-main');
      exm.appendChild(el('div', 'row-label', '自定义镜像前缀（可选，逗号分隔）'));
      exm.appendChild(el('div', 'row-help', '格式像 https://某个镜像.com/ ，程序会把它拼在官方地址前面。'));
      ex.appendChild(exm);
      var exc = el('div', 'row-ctl');
      var exi = el('input', 'w-lg');
      exi.type = 'text';
      exi.value = extraList.join(', ');
      exi.placeholder = 'https://gh-proxy.com/';
      exc.appendChild(exi);
      ex.appendChild(exc);
      sc.appendChild(ex);
      var exb = el('div', 'btnrow');
      var exSave = el('button', 'btn sm ghost', '保存镜像');
      exSave.type = 'button';
      exSave.onclick = function () {
        extraList = exi.value.split(',').map(function (s) { return s.trim(); }).filter(function (s) { return s; });
        saveSrc();
      };
      exb.appendChild(exSave);
      sc.appendChild(exb);
      sc.appendChild(hint('下载慢时可先测速，再把可用的下载源移到第一位。三月七更新会保留 userdata 中的配置、日志和工作流。'));
      v.appendChild(sc);
    }

    startToolPolling(Object.assign({}, t.state, {checking: checking}));
  }

  function updateToolState(st) {
    if (!st) return;
    S.toolState = st;
    document.querySelectorAll('[data-tool-action]').forEach(function (button) {
      button.disabled = !!st.running || !!S.toolStarting || button.dataset.toolReady === 'false' ||
        (button.dataset.toolAction === 'check' && !!st.checking);
    });
    var line = $('#toolState');
    if (!line) return;
    if (st.running) {
      line.textContent = '正在处理：' + (st.tool || '') + ' ' + (st.phase || '') +
        (st.percent ? '（' + st.percent + '%）' : '');
    } else if (String(st.phase || '').indexOf('失败') === 0) {
      line.textContent = st.phase + (st.checking ? '；版本检查仍在继续。' : '');
    } else if (st.checking) {
      line.textContent = '正在检查上游版本，可以继续使用其他页面…';
    } else {
      line.textContent = st.phase ? ('上次：' + st.phase) : '';
    }
  }

  function startToolPolling(st) {
    updateToolState(st);
    if (!st || (!st.running && !st.checking) || S.toolsTimer) return;
    var busy = false;
    var installing = !!st.running;
    var timer = setInterval(async function () {
      if (busy || S.toolsTimer !== timer) return;
      busy = true;
      try {
        var result = await getJSON('/tools/state');
        if (S.toolsTimer !== timer) return;
        var current = Object.assign({}, result.state, {checking: !!result.checking});
        var installFinished = installing && !current.running;
        installing = !!current.running;
        updateToolState(current);
        if (installFinished) {
          S.updates = null;
          var failed = String(current.phase || '').indexOf('失败') === 0;
          toast(failed ? current.phase : '工具准备完成，版本和运行环境已刷新', failed ? 'err' : 'ok');
          if (S.page === 'tools' || S.page === 'setup') {
            clearInterval(timer);
            S.toolsTimer = null;
            await render();
            return;
          }
        }
        if (!current.running && !current.checking) {
          clearInterval(timer);
          S.toolsTimer = null;
          S.updates = null;
          if (!installFinished) toast('上游版本检查已完成', 'ok');
          if (S.page === 'tools' || S.page === 'setup') await render();
        }
      } catch (error) {
        if (S.toolsTimer === timer) {
          var line = $('#toolState');
          if (line) line.textContent = '暂时读取不到下载进度，正在重试；请勿重复点击更新。';
        }
      } finally { busy = false; }
    }, 1500);
    S.toolsTimer = timer;
  }

  async function installTool(key, btn) {
    if (S.toolStarting || (S.toolState && S.toolState.running)) {
      toast('已有工具正在准备，请等待完成后再操作', 'warn');
      return;
    }
    var old = btn.textContent;
    S.toolStarting = true;
    btn.disabled = true;
    btn.textContent = '开始…';
    updateToolState(S.toolState || {running: false});
    try {
      var r = await postJSON('/tools/install', { key: key });
      if (fail(r)) return;
      toast(r.msg || '已开始下载', 'ok');
      startToolPolling({running: true, tool: key, phase: '准备中', percent: 0});
    } catch (error) {
      toast('未能确认更新请求：' + String(error.message || error), 'err');
      try {
        var observed = await getJSON('/tools/state');
        var actual = Object.assign({}, observed.state, {checking: !!observed.checking});
        updateToolState(actual);
        startToolPolling(actual);
      } catch (stateError) { /* Keep the original error visible and allow a later retry. */ }
    } finally {
      S.toolStarting = false;
      btn.textContent = old;
      btn.disabled = !!(S.toolState && S.toolState.running);
      updateToolState(S.toolState || {running: false});
    }
  }

  async function launchTool(key) {
    var r = await postJSON('/tools/launch', { key: key });
    if (fail(r)) return;
    toast(r.msg || '已启动', 'ok');
  }

  async function pageAppUpdate(v) {
    var section = card('本项目更新', '更新 HoYoDaily 配置中心和每日调度程序。下载完成后，由你点击安装并完成安装向导。');
    var body = el('div');
    body.id = 'appUpdateCard';
    body.setAttribute('aria-live', 'polite');
    body.appendChild(hint('正在读取本项目版本…'));
    section.appendChild(body);
    v.appendChild(section);
    try {
      var state = await getJSON('/app-update');
      updateAppUpdate(state);
      startAppUpdatePolling(state);
    } catch (error) {
      updateAppUpdate({phase: 'error', message: '读取更新失败：' + String(error.message || error)});
    }
  }

  function updateAppUpdate(st) {
    S.appUpdate = st;
    var body = $('#appUpdateCard');
    if (!body || !st) return;
    clear(body);
    body.appendChild(el('div', 'hint', '当前 ' + (st.current || '未记录') + ' · 最新 ' + (st.latest || (st.checking ? '检查中' : '暂不可用'))));
    var message = st.message || (st.checking ? '正在检查新版…' : (st.has_update ? '有新版可以下载' : ''));
    var status = el('div', 'hint mt8', message);
    status.id = 'appUpdateMessage';
    body.appendChild(status);
    if (st.summary && st.has_update) body.appendChild(el('div', 'hint mt8', String(st.summary).slice(0, 1000)));
    if (st.running && st.phase === 'downloading') {
      var progress = el('progress', 'mt8');
      progress.max = 100;
      progress.value = Math.max(0, Math.min(100, Number(st.progress) || 0));
      progress.setAttribute('aria-label', '本项目新版下载进度');
      body.appendChild(progress);
    }
    var row = el('div', 'btnrow mt8');
    var busy = !!st.checking || !!st.running || !!S.appUpdateStarting;
    var check = el('button', 'btn sm ghost', st.checking ? '检查中…' : '检查本项目更新');
    check.type = 'button';
    check.disabled = busy;
    check.onclick = async function () {
      check.disabled = true;
      try {
        var state = await getJSON('/app-update?force=1');
        updateAppUpdate(state);
        startAppUpdatePolling(state);
      } catch (error) { toast('检查更新失败：' + String(error.message || error), 'err'); }
      finally { check.disabled = false; }
    };
    row.appendChild(check);
    var download = el('button', 'btn sm', st.phase === 'downloading' ? '正在下载安装包…' : '下载新版');
    download.type = 'button';
    download.disabled = busy || !st.can_download;
    download.onclick = function () { return appUpdateAction('download', download); };
    row.appendChild(download);
    if (st.download_ready || st.can_install) {
      var install = el('button', 'btn sm primary', '安装新版');
      install.type = 'button';
      install.disabled = busy || !st.can_install;
      install.onclick = function () { return appUpdateAction('open', install); };
      row.appendChild(install);
    }
    row.appendChild(extLink('https://github.com/Cyrus0719/hoyo-daily-3in1/releases/latest', '查看发布说明'));
    body.appendChild(row);
    if (st.download_ready && st.installation_kind === 'source') {
      body.appendChild(hint('当前从源码目录运行；安装向导中可以选择安装位置。'));
    } else if (st.download_ready && st.updates_in_place) {
      body.appendChild(hint('安装向导将使用当前安装位置，保留账号与任务配置。'));
    }
  }

  function startAppUpdatePolling(st) {
    if (!st || (!st.checking && !st.running) || S.appUpdateTimer) return;
    var busy = false;
    var timer = setInterval(async function () {
      if (busy || S.appUpdateTimer !== timer) return;
      busy = true;
      try {
        var current = await getJSON('/app-update/state');
        if (S.appUpdateTimer !== timer) return;
        updateAppUpdate(current);
        if (!current.checking && !current.running) {
          clearInterval(timer);
          S.appUpdateTimer = null;
        }
      } catch (error) {
        if (S.appUpdateTimer === timer) {
          var message = $('#appUpdateMessage');
          if (message) message.textContent = '暂时读取不到本项目更新进度，正在重试。';
        }
      }
      finally { busy = false; }
    }, 1500);
    S.appUpdateTimer = timer;
  }

  async function appUpdateAction(action, btn) {
    if (S.appUpdateStarting) return;
    if (action === 'open' && S.pending.size) {
      toast('请先保存页面中的修改，再打开安装向导', 'warn');
      return;
    }
    if (!S.appUpdate || !(action === 'download' ? S.appUpdate.can_download : S.appUpdate.can_install)) return;
    S.appUpdateStarting = true;
    btn.disabled = true;
    try {
      var result = await postJSON('/app-update/' + action, {});
      if (fail(result)) return;
      toast(result.msg || (action === 'download' ? '开始下载新版' : '已打开安装向导'), 'ok');
      var pending = Object.assign({}, S.appUpdate, {phase: action === 'download' ? 'downloading' : 'opened',
        checking: false, running: action === 'download', can_download: false, can_install: false,
        message: result.msg || ''});
      updateAppUpdate(pending);
      startAppUpdatePolling(pending);
      var current = await getJSON('/app-update/state');
      updateAppUpdate(current);
      startAppUpdatePolling(current);
    } catch (error) {
      toast('未能确认更新操作：' + String(error.message || error), 'err');
      try {
        var actual = await getJSON('/app-update/state');
        updateAppUpdate(actual);
        startAppUpdatePolling(actual);
      } catch (stateError) { /* Keep the original error visible and allow a later retry. */ }
    }
    finally {
      S.appUpdateStarting = false;
      btn.disabled = false;
      if (S.appUpdate) updateAppUpdate(S.appUpdate);
    }
  }

  /* ------------------------------------------------------------------ 全部配置 */
  /* ------------------------------------------------------------------ 帮助与排查 */
  var GH_HOME = 'https://github.com/Cyrus0719/hoyo-daily-3in1';

  async function loadGuide(force) {
    if (!S.guide || force) {
      try { S.guide = await getJSON('/guide' + (force ? '?force=1' : '')); }
      catch (e) { S.guide = { groups: [], troubles: [], repo: {}, base: '' }; }
    }
    return S.guide;
  }

  function extLink(url, text, kind) {
    var a = el('a', 'gbtn' + (kind ? ' ' + kind : ''), text || url);
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener';
    a.title = url;
    return a;
  }

  function openPath(p) {
    var gd = S.guide || {};
    var abs = p;
    if (p && !/^[A-Za-z]:/.test(p) && p.charAt(0) !== '/') abs = (gd.base || '') + '/' + p;
    postJSON('/open', { path: abs }).then(function (r) {
      if (!fail(r)) toast(r.msg || '已打开');
    }).catch(function (e) { toast('打开失败: ' + e.message, 'err'); });
  }

  function fmtSize(n) {
    n = Number(n) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  }

  function pathRow(row) {
    var d = el('div', 'grow-row');
    var main = el('div', 'grow-main');
    var t = el('div', 'grow-title');
    t.appendChild(el('span', null, row.label));
    if (!row.exists) t.appendChild(badge('还没生成', 'dim'));
    else if (row.kind === 'dir') t.appendChild(badge('目录', 'ok'));
    else t.appendChild(badge('文件', 'ok'));
    main.appendChild(t);
    var line = el('div', 'grow-path');
    line.appendChild(el('code', null, row.rel || row.path));
    var meta = [];
    if (row.mtime) meta.push(row.mtime);
    if (row.size !== undefined && row.size !== null) {
      meta.push(row.kind === 'dir' ? (row.size + ' 个文件') : fmtSize(row.size));
    }
    if (meta.length) line.appendChild(el('span', 'grow-meta', meta.join(' · ')));
    main.appendChild(line);
    if (row.hint) main.appendChild(el('div', 'grow-help', row.hint));
    d.appendChild(main);
    var btn = el('button', 'btn sm ghost', '打开');
    btn.type = 'button';
    if (!row.exists) btn.disabled = true;
    btn.onclick = function () { openPath(row.path); };
    d.appendChild(btn);
    return d;
  }

  function linkChips(links, title) {
    var wrap = el('div', 'gchips');
    if (title) wrap.appendChild(el('span', 'ghead', title));
    (links || []).forEach(function (l) { wrap.appendChild(extLink(l.url, l.label)); });
    return wrap;
  }

  function guideCard(g) {
    var c = card(g.title, g.sub);
    (g.paths || []).forEach(function (r) { c.appendChild(pathRow(r)); });
    if ((g.links || []).length) c.appendChild(linkChips(g.links, '上游文档与反馈入口'));
    return c;
  }

  async function guideStrip(v, key) {
    var gd = await loadGuide();
    var g = (gd.groups || []).filter(function (x) { return x.key === key; })[0];
    if (!g) return;
    var d = el('details', 'grp gstrip');
    var sum = el('summary');
    sum.appendChild(el('span', null, '文件在哪、日志在哪（点开就能一键打开）'));
    sum.appendChild(el('span', 'badge dim', String((g.paths || []).length) + ' 个路径'));
    d.appendChild(sum);
    var bd = el('div', 'grp-body');
    (g.paths || []).forEach(function (r) { bd.appendChild(pathRow(r)); });
    if ((g.links || []).length) bd.appendChild(linkChips(g.links, '上游文档'));
    bd.appendChild(buttons([{ text: '看完整的『帮助与排查』', sm: true, onClick: function () { go('help'); } }]));
    d.appendChild(bd);
    v.appendChild(d);
  }

  function stepRow(num, title, desc, btns) {
    var d = el('div', 'grow-row');
    var main = el('div', 'grow-main');
    var t = el('div', 'grow-title');
    t.appendChild(el('span', 'stepnum', num));
    t.appendChild(el('span', null, title));
    main.appendChild(t);
    if (desc) main.appendChild(el('div', 'grow-help', desc));
    d.appendChild(main);
    if (btns && btns.length) d.appendChild(buttons(btns));
    return d;
  }

  function repoCard(repo) {
    var c = card('关于本项目', '全部代码开源在 GitHub。觉得有用就点个 Star —— 它能让更多人搜到这个项目，也让作者知道有人在用。');
    var d = el('div', 'grow-row');
    var main = el('div', 'grow-main');
    var t = el('div', 'grow-title');
    t.appendChild(el('span', null, 'Cyrus0719 / hoyo-daily-3in1'));
    if (repo.stars !== null && repo.stars !== undefined) t.appendChild(badge('★ ' + repo.stars, 'acc'));
    if (repo.forks !== null && repo.forks !== undefined) t.appendChild(badge(repo.forks + ' fork', 'dim'));
    if (repo.issues !== null && repo.issues !== undefined) t.appendChild(badge(repo.issues + ' 个未关闭 issue', 'dim'));
    if (repo.release) t.appendChild(badge('最新 ' + repo.release, 'ok'));
    main.appendChild(t);
    main.appendChild(el('div', 'grow-help', repo.error
      ? ('读取 GitHub 信息失败（网络问题）：' + repo.error)
      : ('最近推送 ' + String(repo.pushed_at || '').replace('T', ' ').slice(0, 16))));
    d.appendChild(main);
    c.appendChild(d);
    var chips = el('div', 'gchips');
    var star = extLink(GH_HOME, '⭐ 去点 Star', 'star');
    star.onclick = function () { toast('打开后点右上角 ⭐ Star 就行，谢谢！'); };
    chips.appendChild(star);
    chips.appendChild(extLink(GH_HOME + '/issues', '报问题 / 提需求'));
    chips.appendChild(extLink(GH_HOME + '/releases', '下载最新版'));
    chips.appendChild(extLink(GH_HOME + '/stargazers', '看看谁收藏了'));
    c.appendChild(chips);
    c.appendChild(hint('提 issue 时把 logs/daily.log 里『执行结束』前后三十行贴上来，比截图有用得多；' +
      '如果是某个游戏自己的问题，再附上对应工具日志的那一段。'));
    return c;
  }

  async function pageHelp(v) {
    clear(v);
    var gd = await loadGuide();
    var repo = gd.repo || {};

    var c0 = card('遇到问题先做这三步', '顺序别跳：先确认今天到底跑没跑，再看对应工具日志里那句失败特征，最后才去上游搜 issue。');
    c0.appendChild(stepRow('1', '看总控日志', '每次运行一行『执行结束 ok=True/False』；失败原因、树脂消耗、开机判断都写在这儿。', [
      { text: '打开总控日志', kind: 'primary', sm: true, onClick: function () { S.logName = 'daily'; go('logs'); } },
      { text: '打开 logs 文件夹', sm: true, onClick: function () { openPath('logs'); } }
    ]));
    c0.appendChild(stepRow('2', '看对应游戏的日志',
      '原神在 tools/BetterGI/BetterGI/log，崩铁在 tools/March7thAssistant/logs，绝区零在 OneDragon-ref/.log —— 下面每张卡都能一键打开。', []));
    c0.appendChild(stepRow('3', '去上游搜 issue / 看 FAQ',
      '很多问题上游早有人踩过；提 issue 时把日志里那段贴上去，比截图有用。', [
        { text: '跳到『常见问题速查』', sm: true, onClick: function () { var n = $('#helpTrouble'); if (n) n.scrollIntoView({ block: 'start' }); } }
      ]));
    v.appendChild(c0);

    (gd.groups || []).forEach(function (g) { v.appendChild(guideCard(g)); });

    var tc = card('常见问题速查', '按症状找：左边是你看到的现象，展开是原因和该看哪个文件。');
    tc.id = 'helpTrouble';
    (gd.troubles || []).forEach(function (t) {
      var d = el('details', 'grp');
      var sum = el('summary');
      sum.appendChild(el('span', null, t.title));
      d.appendChild(sum);
      var bd = el('div', 'grp-body');
      if (t.why) bd.appendChild(hint(t.why));
      (t.items || []).forEach(function (it) {
        if (it.url) { bd.appendChild(linkChips([it])); return; }
        if (it.page) {
          bd.appendChild(buttons([{ text: it.label, sm: true, onClick: function () { go(it.page); } }]));
          return;
        }
        bd.appendChild(pathRow(it));
      });
      d.appendChild(bd);
      tc.appendChild(d);
    });
    v.appendChild(tc);

    v.appendChild(repoCard(repo));
  }

  async function pageAdvanced(v) {
    clear(v);
    if (!S.files) {
      var f = await getJSON('/files');
      S.files = f.files || [];
    }
    var split = el('div', 'split');

    var left = card('配置文件');
    var list = el('div', 'filelist');
    var lastGroup = '';
    S.files.forEach(function (f) {
      if (f.group !== lastGroup) {
        list.appendChild(el('div', 'sect', f.group || '其它'));
        lastGroup = f.group;
      }
      var item = el('div', 'fileitem');
      item.dataset.fid = f.id;
      item.appendChild(el('span', 'nm', f.label));
      item.appendChild(el('span', 'tag', f.fmt));
      if (!f.exists) item.appendChild(badge('缺', 'err'));
      if (f.id === S.advFid) item.className = 'fileitem on';
      item.onclick = function () {
        S.advFid = f.id;
        pageAdvanced($('#view'));
      };
      list.appendChild(item);
    });
    left.appendChild(list);
    split.appendChild(left);

    var right = el('div');
    var meta = S.files.filter(function (x) { return x.id === S.advFid; })[0];
    var head = card(meta ? meta.label : S.advFid,
      meta ? (meta.rel + (meta.note ? ' · ' + meta.note : '')) : '');
    var tabs = el('div', 'tabs');
    [['form', '表单'], ['raw', '原文']].forEach(function (x) {
      var b = el('button', null, x[1]);
      b.type = 'button';
      if (S.advMode === x[0]) b.className = 'on';
      b.onclick = function () { S.advMode = x[0]; pageAdvanced($('#view')); };
      tabs.appendChild(b);
    });
    head.appendChild(tabs);
    head.appendChild(buttons([
      {
        text: '打开所在文件夹', sm: true, onClick: async function () {
          var r = await postJSON('/open', { fid: S.advFid });
          if (!fail(r)) toast('已打开');
        }
      }
    ]));
    right.appendChild(head);

    if (S.advMode === 'form') {
      var body = card('设置项');
      body.appendChild(el('div', 'hint', '读取中…'));
      right.appendChild(body);
      split.appendChild(right);
      v.appendChild(split);
      try {
        var t = await loadTree(S.advFid);
        clear(body);
        if (t.important && t.important.length) {
          body.appendChild(el('h2', null, '常用'));
          t.important.forEach(function (o) { body.appendChild(fieldRow(S.advFid, o)); });
          body.appendChild(el('div', 'hint mt12', '———————— 全部设置 ————————'));
        }
        var wrap = el('div');
        treeNodes(S.advFid, t.tree, wrap, 1);
        body.appendChild(wrap);
        applySearch();
      } catch (e) {
        clear(body);
        body.appendChild(el('div', 'hint', '读取失败：' + (e && e.message ? e.message : e)));
      }
      return;
    }

    var rawc = card('原文编辑', '改完点下面的『保存原文』。保存前会先做语法校验，不合法不会写盘。');
    rawc.appendChild(el('div', 'hint', '读取中…'));
    right.appendChild(rawc);
    split.appendChild(right);
    v.appendChild(split);
    var raw = await getJSON('/raw?fid=' + encodeURIComponent(S.advFid));
    clear(rawc);
    var ta = el('textarea', 'raw');
    ta.value = raw.text || '';
    rawc.appendChild(ta);
    rawc.appendChild(buttons([{
      text: '保存原文', kind: 'primary', onClick: async function () {
        var r = await postJSON('/raw', { fid: S.advFid, text: ta.value });
        if (fail(r)) return;
        S.treeCache = {};
        toast('已保存原文' + (r.backup ? '（备份 ' + r.backup + '）' : ''), 'ok');
        await render();
      }
    }]));
    rawc.appendChild(hint(raw.rel || ''));
  }

  /* ------------------------------------------------------------------ 日志 */
  async function pageLogs(v) {
    clear(v);
    var l = await getJSON('/logs');
    var c1 = card('日志来源');
    var chips = el('div', 'chips');
    l.logs.forEach(function (x) {
      var b = el('button', 'chip' + (S.logName === x.key ? ' on' : ''), x.title);
      b.type = 'button';
      b.title = x.exists ? '有日志' : '还没有日志文件';
      b.onclick = function () { S.logName = x.key; pageLogs($('#view')); };
      chips.appendChild(b);
    });
    c1.appendChild(chips);
    v.appendChild(c1);

    var c2 = card('内容');
    var bar = el('div', 'btnrow');
    var linesIn = el('input', 'w-sm');
    linesIn.type = 'number';
    linesIn.value = S.logLines;
    linesIn.title = '显示最后多少行';
    linesIn.onchange = function () {
      var n = parseInt(linesIn.value, 10);
      S.logLines = isNaN(n) ? 220 : Math.max(20, Math.min(3000, n));
      loadLog(body);
    };
    bar.appendChild(el('span', 'hint', '行数'));
    bar.appendChild(linesIn);
    var qIn = el('input', 'w-md');
    qIn.type = 'text';
    qIn.placeholder = '过滤关键字，例如 执行结束 / 失败 / 树脂';
    qIn.value = S.logQ;
    qIn.onchange = function () { S.logQ = qIn.value.trim(); loadLog(body); };
    bar.appendChild(qIn);
    bar.appendChild(buttons([
      { text: '↻ 刷新', sm: true, onClick: function () { loadLog(body); } },
      {
        text: '每 5 秒自动刷新', sm: true, onClick: function (ev) {
          var b = ev.target;
          if (S.logTimer) {
            clearInterval(S.logTimer);
            S.logTimer = null;
            b.textContent = '每 5 秒自动刷新';
            b.classList.remove('primary');
          } else {
            S.logTimer = setInterval(function () { loadLog(body); }, 5000);
            b.textContent = '停止自动刷新';
            b.classList.add('primary');
          }
        }
      }
    ]));
    c2.appendChild(bar);
    var info = el('div', 'hint mt8');
    info.id = 'logInfo';
    c2.appendChild(info);
    var body = el('pre', 'log');
    body.textContent = '读取中…';
    c2.appendChild(body);
    v.appendChild(c2);
    await loadLog(body);
  }

  async function loadLog(pre) {
    if (!pre) return;
    var url = '/log?name=' + encodeURIComponent(S.logName) + '&lines=' + S.logLines +
      '&q=' + encodeURIComponent(S.logQ);
    try {
      var r = await getJSON(url);
      var info = document.getElementById('logInfo');
      if (info) {
        info.textContent = (r.file ? r.file + ' · ' : '') + (r.mtime ? '最后修改 ' + r.mtime : '') +
          (r.error ? ' · ' + r.error : '');
      }
      pre.textContent = r.text || '（空）';
      pre.scrollTop = pre.scrollHeight;
    } catch (e) {
      pre.textContent = '读取失败：' + e;
    }
  }

  /* ------------------------------------------------------------------ 备份 */
  async function pageBackups(v) {
    clear(v);
    var b = await getJSON('/backups');
    if (!S.files) {
      var f = await getJSON('/files');
      S.files = f.files || [];
    }
    var c = card('自动备份', '每次保存前都会把原文件备份到 config/backup/，每个文件保留最近 30 份。');
    var tb = el('table', 'tb');
    var thr = el('tr');
    ['时间', '文件', '所属配置', '大小', ''].forEach(function (h) { thr.appendChild(el('th', null, h)); });
    tb.appendChild(thr);
    if (!b.backups.length) {
      var tr0 = el('tr');
      var td0 = el('td');
      td0.colSpan = 5;
      td0.appendChild(hint('还没有备份。'));
      tr0.appendChild(td0);
      tb.appendChild(tr0);
    }
    var bySafe = {};
    S.files.forEach(function (f) { bySafe[String(f.id).replace(/[:/]/g, '_')] = f.label || f.id; });
    b.backups.forEach(function (x) {
      var own = '';
      for (var k in bySafe) { if (x.name.indexOf(k + '_') === 0) { own = bySafe[k]; break; } }
      var tr = el('tr');
      tr.appendChild(el('td', null, x.mtime));
      tr.appendChild(el('td', null, x.name));
      tr.appendChild(el('td', null, own || '—'));
      tr.appendChild(el('td', null, (x.size / 1024).toFixed(0) + ' KB'));
      var td = el('td');
      var btn = el('button', 'btn sm danger', '恢复');
      btn.type = 'button';
      btn.onclick = async function () {
        if (!confirm('恢复到这份备份？\n\n配置：' + (own || x.name) + '\n备份：' + x.name +
          '\n\n覆盖前会先把当前内容另存一份备份，改坏了还能再恢复回来。')) return;
        var r = await postJSON('/restore', { name: x.name });
        if (fail(r)) return;
        S.treeCache = {};
        toast('已恢复：' + x.name, 'ok');
        render();
      };
      td.appendChild(btn);
      tr.appendChild(td);
      tb.appendChild(tr);
    });
    c.appendChild(tb);
    v.appendChild(c);
  }

  /* ------------------------------------------------------------------ 搜索 */
  function applySearch() {
    var q = ($('#q').value || '').trim().toLowerCase();
    var rows = document.querySelectorAll('#view .row');
    for (var i = 0; i < rows.length; i++) {
      var hay = rows[i].dataset.search || '';
      rows[i].classList.toggle('hidden', !!q && hay.indexOf(q) < 0);
    }
    if (q) {
      var dets = document.querySelectorAll('#view details.grp');
      for (var j = 0; j < dets.length; j++) dets[j].open = true;
    }
  }

  /* ------------------------------------------------------------------ 启动 */
  var BOOT_PAGE = pageFromHash();

  async function boot() {
    buildNav();
    function setMenu(open) {
      document.body.classList.toggle('menu-open', open);
      $('#btnMenu').setAttribute('aria-expanded', String(open));
      $('#menuShade').hidden = !open;
    }
    $('#btnMenu').onclick = function () { setMenu(!document.body.classList.contains('menu-open')); };
    $('#btnCloseMenu').onclick = function () { setMenu(false); };
    $('#menuShade').onclick = function () { setMenu(false); };
    if (BOOT_PAGE) S.page = BOOT_PAGE;
    window.addEventListener('hashchange', function () {
      var p = pageFromHash();
      if (p && p !== S.page) go(p);
    });
    $('#q').addEventListener('input', applySearch);
    $('#view').addEventListener('scroll', tocSpy);
    $('#btnReload').onclick = function () {
      if (S.pending.size && !confirm('有 ' + S.pending.size + ' 项未保存，刷新会丢掉，继续？')) return;
      S.pending.clear();
      updateSaveBar();
      S.treeCache = {};
      S.files = null;
      S.ours = null;
      render();
    };
    var star = $('#btnStar');
    if (star) star.onclick = function () { toast('打开后点页面右上角 ⭐ Star 就能收藏，谢啦！'); };
    var th = $('#btnTheme');
    if (th) th.onclick = function () {
      var light = document.documentElement.className.indexOf('light') >= 0;
      document.documentElement.className = light ? '' : 'light';
      try { localStorage.setItem('cc-theme', light ? 'dark' : 'light'); } catch (e) {}
      toast(light ? '已切换到深色' : '已切换到浅色');
    };
    $('#btnSave').onclick = saveAll;
    $('#btnDiscard').onclick = function () {
      if (S.pending.size && !confirm('放弃 ' + S.pending.size + ' 项未保存的修改？')) return;
      discardPending();
    };
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === 's') {
        e.preventDefault();
        saveAll();
      }
      if (e.key === '/' && document.activeElement && document.activeElement.tagName === 'BODY') {
        e.preventDefault();
        $('#q').focus();
      }
    });
    window.addEventListener('beforeunload', function (e) {
      if (S.pending.size) {
        e.preventDefault();
        e.returnValue = '';
      }
    });
    if (!BOOT_PAGE) {
      try { var setup = await getJSON('/setup'); if (setup.first_run) S.page = 'setup'; }
      catch (error) { /* render() presents the normal connection error. */ }
    }
    render();
  }

  boot();
})();
