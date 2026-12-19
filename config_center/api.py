# -*- coding: utf-8 -*-
"""配置中心 · HTTP 接口层（前端在 web/ 目录，纯静态，无需构建）。"""
import json
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from config_center import registry as R  # noqa: E402
from config_center import options as OPT  # noqa: E402
from config_center import guide as GUIDE  # noqa: E402
import tools_manager as tm  # noqa: E402
import march_paths  # noqa: E402
import task_sched  # noqa: E402

WEB = Path(__file__).resolve().parent / "web"
LOG_DIR = BASE / "logs"
DAILY_LOG = LOG_DIR / "daily.log"
GAMES = [("genshin", "原神"), ("starrail", "崩坏：星穹铁道"), ("zzz", "绝区零")]
GAME_KEYS = [g[0] for g in GAMES]
TOOL_LABELS = {"bettergi": ("BetterGI", "原神"), "march7th": ("三月七助手", "崩铁"),
               "onedragon": ("OneDragon", "绝区零")}
LOG_SOURCES = {
    "daily": ("总控日志", DAILY_LOG),
    "config": ("配置修改记录", LOG_DIR / "config_changes.log"),
    "zzz": ("绝区零 CLI", LOG_DIR / "zzz_cli.log"),
}

JOB = {"running": False, "mode": "", "started": "", "code": None, "msg": "", "since": 0.0}
JOB_LOCK = threading.Lock()


def instance_identity():
    return {"application": "hoyo-daily-3in1", "instance_id": hashlib.sha256(
        str(BASE.resolve()).casefold().encode("utf-8")).hexdigest()[:20]}


# --------------------------------------------------------------------------- 小工具
def _tail(path: Path, lines=200, q="", encodings=("utf-8", "gbk")):
    if not path.is_file():
        return "", "文件不存在: %s" % path.name
    size = path.stat().st_size
    block = min(size, 700_000)
    with open(path, "rb") as fh:
        fh.seek(size - block)
        raw = fh.read()
    text = None
    for enc in encodings:
        try:
            text = raw.decode(enc, errors="strict")
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    rows = text.splitlines()
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r.lower()]
    rows = rows[-lines:]
    return "\n".join(rows), ""


def _newest(pattern_dir: Path, pattern: str):
    if not pattern_dir.is_dir():
        return None
    files = sorted(pattern_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


_RUN_REASONS = {
    "ok": "自动工具报告本轮完成。",
    "failed": "自动工具未确认本轮完成，请查看总控日志。",
    "error": "本轮发生异常，请查看总控日志。",
    "blocked": "暂停或登录保护阻止了运行，请到账号与登录页查看。",
    "busy": "游戏已经在运行，本轮已跳过；退出游戏后可在下次计划运行。",
    "network": "游戏连接服务失败，已停止自动登录。请检查网络及 Windows 是否仍指向已关闭的代理，无需为任务启动代理。",
    "skip": "本轮已按游戏开关跳过。",
}
_DISPLAY_BACKUP_REASON = "显示设置备份暂时无法安全处理，自动工具未启动。"


def _run_result(status, at, reason=None):
    return {"ok": status == "ok", "status": status, "at": at,
            "reason": reason or _RUN_REASONS[status]}


def _parse_daily_log(limit=4000):
    """从总控日志里取三个游戏最近一次的结果 + 最近一次整体结束时间。"""
    try:
        rows = _tail(DAILY_LOG, limit)[0].splitlines() if DAILY_LOG.is_file() else []
    except OSError:
        rows = []
    out = {}
    details = {}
    detail_times = {}
    last_ts = ""
    for line in rows:
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", line)
        if m:
            last_ts = m.group(1)
        start = re.search(r"\[(genshin|starrail|zzz)\] (?:已切换为窗口化|GUI 进程清理:|引擎已启动)", line)
        if start:
            details.pop(start.group(1), None)
        # Only translate known messages to fixed public explanations. Never send
        # exception text (which can contain accounts or paths) to overview cards.
        if "[zzz]" in line and any(marker in line for marker in (
                "上次的显示备份尚未恢复", "显示设置无法安全备份", "显示设置暂时无法安全备份")):
            details["zzz"] = (last_ts, _DISPLAY_BACKUP_REASON)
        if "[genshin]" in line and "空月祝福" in line and "执行异常" in line:
            details["genshin"] = (last_ts, "空月祝福奖励页未能安全关闭，请在原神内确认奖励。")
        m2 = re.search(r"\[(\w+)\] 执行结束 ok=(True|False)", line)
        if m2 and m2.group(1) in GAME_KEYS:
            key = m2.group(1)
            status_match = re.search(r"执行结束 ok=(?:True|False)（(\w+)）", line)
            status = status_match.group(1) if status_match else ("ok" if m2.group(2) == "True" else "failed")
            if "游戏已经在运行" in line:
                status = "busy"
            elif not status_match and m2.group(2) == "False" and "：" in line:
                status = "blocked"
            if status not in _RUN_REASONS:
                status = "failed"
            detail = details.pop(key, None)
            # A missing terminal line from a previous crash must not lend its
            # explanation to a later run, even without last_run.json metadata.
            if detail:
                try:
                    age = (datetime.fromisoformat(last_ts) - datetime.fromisoformat(detail[0])).total_seconds()
                    if detail[0][:10] != last_ts[:10] or not 0 <= age <= 300:
                        detail = None
                except ValueError:
                    detail = None
            reason = detail[1] if detail and status == "error" else None
            if status == "network" and "本机代理尚未就绪" in line:
                reason = "旧版检测到本机代理尚未就绪，未启动游戏。新版不再等待代理。"
                detail = (last_ts, reason)
            out[key] = _run_result(status, last_ts, reason)
            detail_times[key] = detail[0] if reason else ""
    try:
        result = json.loads((LOG_DIR / "last_run.json").read_text(encoding="utf-8"))
        finished = result.get("finished_at") or ""
        started = result.get("started_at") or ""
        completed = result.get("completed_at") or {}
        if not isinstance(completed, dict):
            completed = {}
        for key, status in (result.get("results") or {}).items():
            if key in GAME_KEYS and status in _RUN_REASONS:
                previous = out.get(key) or {}
                previous_at = previous.get("at", "")
                at = completed.get(key)
                precise = (isinstance(at, str) and bool(re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", at))
                           and started <= at <= finished)
                if not precise:
                    at = finished
                if finished >= previous_at:
                    # New runs carry precise per-game times. For old records,
                    # a same-day matching terminal line is more precise than
                    # the whole-round timestamp; never reuse yesterday's detail.
                    same_run = (started <= previous_at <= finished if started else
                                bool(previous_at) and previous_at[:10] == finished[:10])
                    matching = same_run and previous.get("status") == status
                    if not precise and matching and status != "skip":
                        at = previous_at
                    reason = previous.get("reason") if matching else None
                    if started and detail_times.get(key, "") < started:
                        reason = None
                    out[key] = _run_result(status, at, reason)
        last_ts = max(last_ts, finished)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return out, last_ts


_RUN_CACHE = {"ts": 0.0, "names": []}
_RUN_NAMES = ("yuanshen.exe", "starrail.exe", "zenlesszonezero.exe",
              "bettergi.exe", "march7th assistant.exe", "march7th launcher.exe", "m7a.exe")


def _running_procs():
    """当前在跑的游戏/上游工具（5 秒缓存，失败返回空，不影响页面）。"""
    now = time.time()
    if now - _RUN_CACHE["ts"] < 5:
        return _RUN_CACHE["names"]
    names = []
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                             timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        low = out.stdout.decode("mbcs", "ignore").lower()
        for n in _RUN_NAMES:
            if n in low:
                names.append(n)
    except Exception:  # noqa: BLE001
        names = []
    _RUN_CACHE.update({"ts": now, "names": names})
    return names


def summary():
    info = task_sched.task_info()
    runs, last_ts = _parse_daily_log()
    st = tm.status()
    tools = []
    for key, (label, game) in TOOL_LABELS.items():
        tools.append({"key": key, "label": label, "game": game,
                      "installed": bool(st["installed"].get(key))})
    cfg = {}
    try:
        meta, doc, _ = R.load_doc("ours")
        cfg = doc or {}
    except Exception:  # noqa: BLE001
        pass
    sched_cfg = (cfg.get("scheduler") or {}) if isinstance(cfg, dict) else {}
    login = login_state()
    games = []
    for key, name in GAMES:
        g = ((cfg.get("games") or {}).get(key) or {}) if isinstance(cfg, dict) else {}
        run = runs.get(key)
        games.append({
            "key": key, "name": name, "enabled": bool(g.get("enabled", True)),
            "last": ({"ok": run["ok"], "at": run["at"], "status": run["status"], "reason": run["reason"]} if run else None),
            "auto_login": bool(login.get("enabled")) and g.get("auto_login", True) is True,
        })
    return {
        **instance_identity(),
        "now": time.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday": "周" + "一二三四五六日"[max(0, min(6, time.localtime().tm_wday))],
        "task": info,
        "daily_time": sched_cfg.get("daily_time", ""),
        "schedule_enabled": sched_cfg.get("enabled", False) is True,
        "run_order": sched_cfg.get("run_order", GAME_KEYS),
        "games": games,
        "tools": tools,
        "tools_state": {"running": st.get("running"), "phase": st.get("phase", ""),
                        "percent": st.get("percent", 0), "tool": st.get("tool", "")},
        "last_activity": last_ts,
        "running": _running_procs(),
        "job": dict(JOB),
        "login": login,
        "paused": (LOG_DIR / "PAUSED").is_file(),
    }


def login_state(game=""):
    """Only fixed explanations and status flags; never return stored credentials."""
    try:
        import login_helper
        return login_helper.login_status(game) if game else login_helper.login_status()
    except Exception:
        return {"enabled": False, "blocked": False, "paused": (LOG_DIR / "PAUSED").is_file(),
                "reason": "登录保护状态暂不可用，请查看总控日志", "reason_code": "state-unavailable",
                "next_attempt_at": 0}


# --------------------------------------------------------------------------- 原神一条龙
_DAYS = [("Monday", "周一"), ("Tuesday", "周二"), ("Wednesday", "周三"),
         ("Thursday", "周四"), ("Friday", "周五"), ("Saturday", "周六"), ("Sunday", "周日")]


def genshin_tasks():
    meta, doc, _ = R.load_doc("bg_daily")
    defs = doc.get("TaskDefinitions") or {}
    en = doc.get("TaskEnabledList") or {}
    order = doc.get("TaskOrder") or []
    tasks = []
    for i, guid in enumerate(order):
        tasks.append({"guid": guid, "name": defs.get(guid, guid), "index": i,
                      "enabled": bool(en.get(guid)), "path": "TaskEnabledList." + guid})
    for guid, nm in defs.items():  # 有定义但不在顺序表里的也列出来
        if guid in order:
            continue
        tasks.append({"guid": guid, "name": nm, "index": -1,
                      "enabled": bool(en.get(guid)), "path": "TaskEnabledList." + guid})
    days = []
    for key, cn in _DAYS:
        days.append({
            "key": key, "cn": cn,
            "enabled": bool(doc.get("LeyLineRun" + key, False)),
            "type": doc.get("LeyLine" + key + "Type", "") or "",
            "country": doc.get("LeyLine" + key + "Country", "") or "",
        })
    fields = [
        ("PartyName", "打本队伍名", "str"),
        ("DomainName", "默认秘境", "str"),
        ("WeeklyDomainEnabled", "打每周秘境（周本）", "bool"),
        ("DailyRewardPartyName", "领每日奖励队伍", "str"),
        ("MinResinToKeep", "至少保留原粹树脂", "int"),
        ("LeyLineRunCount", "地脉花次数", "int"),
        ("LeyLineResinExhaustionMode", "地脉花：树脂耗尽模式", "bool"),
        ("CraftingBenchCountry", "合成台所在国家", "str"),
        ("AdventurersGuildCountry", "冒险家协会国家", "str"),
        ("SereniteaPotTpType", "尘歌壶传送方式", "str"),
        ("CompletionAction", "全部完成后做什么", "str"),
    ]
    out_fields = []
    for key, label, typ in fields:
        out_fields.append({"key": key, "label": label, "type": typ,
                           "value": doc.get(key), "path": key})
    ley_cfg = {
        "LeyLineOneDragonMode": doc.get("LeyLineOneDragonMode"),
        "LeyLineOpenModeCountMin": doc.get("LeyLineOpenModeCountMin"),
    }
    return {"name": doc.get("Name", "daily"), "tasks": tasks, "days": days,
            "fields": out_fields, "ley": ley_cfg,
            "rel": "tools/BetterGI/BetterGI/User/OneDragon/daily.json"}


def genshin_save(payload):
    ops = []
    for guid, val in (payload.get("tasks") or {}).items():
        ops.append({"op": "set", "path": "TaskEnabledList." + guid, "value": bool(val)})
    for key, val in (payload.get("fields") or {}).items():
        ops.append({"op": "set", "path": key, "value": val})
    for day, val in (payload.get("days") or {}).items():
        if "enabled" in val:
            ops.append({"op": "set", "path": "LeyLineRun" + day, "value": bool(val["enabled"])})
        if "type" in val:
            ops.append({"op": "set", "path": "LeyLine" + day + "Type", "value": val["type"]})
        if "country" in val:
            ops.append({"op": "set", "path": "LeyLine" + day + "Country", "value": val["country"]})
    return R.save_ops("bg_daily", ops, note="原神一条龙任务")


# --------------------------------------------------------------------------- 下载源
def sources_get():
    return {"sources": tm.sources_info(), "note": "下载时按这个顺序自动换源，第一个失败就走下一个"}


def sources_save(payload):
    info = tm.save_sources(order=payload.get("order"), extra_mirrors=payload.get("extra_mirrors"))
    return {"ok": True, "sources": info}


def sources_probe(url=""):
    return tm.probe_sources(url=url or "", token=tm.default_token())


# --------------------------------------------------------------------------- 新人引导
_TOOL_OF_GAME = {"genshin": "bettergi", "starrail": "march7th", "zzz": "onedragon"}


def setup_state():
    """把「这台机器还差什么才能跑」一次算清，给「开始使用」页做向导。"""
    def _doc(fid):
        try:
            return R.load_doc(fid)[1] or {}
        except Exception:  # noqa: BLE001
            return {}

    ours = _doc("ours")
    games_cfg = ours.get("games") or {}
    sched = ours.get("scheduler") or {}
    m7a = _doc("m7a")
    od_acc = _doc("od_account")
    acc = _doc("accounts")
    st = tm.status()
    installed = st.get("installed") or {}
    readiness = st.get("readiness") or {}
    login = login_state()
    import first_use

    games = []
    for key, name in GAMES:
        g = games_cfg.get(key) or {}
        path = str(g.get("client_path") or "")
        if not path and key == "starrail" and m7a.get("game_path"):
            path = str(m7a.get("game_path"))
        if not path and key == "zzz" and od_acc.get("game_path"):
            path = str(od_acc.get("game_path"))
        a = acc.get(key) or {}
        tk = _TOOL_OF_GAME[key]
        try:
            first_use.validate_game_path(key, path)
            has_path = True
        except ValueError:
            has_path = False
        tool_state = readiness.get(tk) or {"ready": bool(installed.get(tk)),
                                         "state": "ready" if installed.get(tk) else "missing"}
        games.append({
            "key": key, "name": name,
            "enabled": bool(g.get("enabled", True)),
            "tool": tk, "tool_label": TOOL_LABELS[tk][0],
            "installed": bool(installed.get(tk)),
            "readiness": tool_state,
            "path": path, "has_path": has_path,
            "has_account": bool(a.get("account")) and bool(a.get("password")),
            "auto_login": bool(login.get("enabled")) and g.get("auto_login", True) is True,
        })

    required = list(dict.fromkeys(g["tool"] for g in games if g["enabled"]))
    if any(g["enabled"] and g["key"] in ("genshin", "starrail") for g in games) and "onedragon" not in required:
        required.append("onedragon")
    requirements = []
    for key in required:
        state = readiness.get(key) or {"ready": bool(installed.get(key)), "state": "ready" if installed.get(key) else "missing",
                                       "message": "工具尚未安装" if not installed.get(key) else "已安装"}
        requirements.append({"key": key, "label": TOOL_LABELS[key][0], "readiness": state})
    steps = []
    for requirement in requirements:
        if not requirement["readiness"].get("ready"):
            steps.append({"id": "install_" + requirement["key"], "page": "tools", "done": False,
                          "title": "准备 " + requirement["label"],
                          "hint": requirement["readiness"].get("message") or "安装程序并检查运行环境"})
    for gm in games:
        if not gm["enabled"]:
            continue
        if not gm["has_path"]:
            steps.append({"id": "path_" + gm["key"], "page": gm["key"], "done": False,
                          "title": "填 %s 的游戏路径" % gm["name"],
                          "hint": "在「%s」页顶部，填到 xxx.exe；程序靠它启动游戏、判断有没有开着。" % gm["name"]})
    if not sched.get("enabled", False):
        steps.append({"id": "time", "page": "schedule", "done": False,
                      "title": "定个每天自动跑的时间",
                      "hint": "到「定时与运行」页挑几点几分，保存后会自动改进 Windows 计划任务。"})
    runs, _last = _parse_daily_log()
    on_games = [g["key"] for g in games if g["enabled"]]
    ran_ok = [k for k in on_games if (runs.get(k) or {}).get("ok")]
    steps.append({"id": "first_run", "page": "schedule", "done": bool(on_games) and len(ran_ok) == len(on_games),
                  "title": "先手动跑一次，确认真的能打",
                  "hint": "到「定时与运行」页点「只跑原神」之类，单独验一个游戏，比等第二天早上快。"
                          + ("（已成功跑过：%s）" % "、".join(ran_ok) if ran_ok else "")})
    done_n = sum(1 for s in steps if s["done"])
    configured = bool(on_games) and all(g["has_path"] for g in games if g["enabled"]) and all(
        item["readiness"].get("ready") for item in requirements)
    return {"games": games, "steps": steps, "ready": configured,
            "first_run": first_use.is_first_use(BASE), "requirements": requirements,
            "tools_ready": bool(required) and all(item["readiness"].get("ready") for item in requirements),
            "schedule_enabled": sched.get("enabled", False) is True,
            "runtime_bundled": (BASE / ".runtime" / "python.exe").is_file(),
            "install_state": st,
            "done": done_n, "total": len(steps),
            "daily_time": sched.get("daily_time", ""), "now": time.strftime("%Y-%m-%d %H:%M:%S")}


def setup_finish():
    import first_use
    if not setup_state()["ready"]:
        raise ValueError("请先选好游戏、准备所需工具并填写正确的游戏路径")
    first_use.finish(BASE)
    return {"ok": True, "msg": "首次配置已保存；可以先单独试跑，再启用每日定时"}


# --------------------------------------------------------------------------- 账号
def _mask(s):
    s = str(s or "")
    if not s:
        return ""
    if len(s) <= 4:
        return "*" * len(s)
    return s[:3] + "*" * max(2, len(s) - 5) + s[-2:]


def accounts_get():
    meta, doc, _ = R.load_doc("accounts")
    _, config, _ = R.load_doc("ours")
    if not isinstance(doc, dict) or not isinstance(config, dict):
        raise ValueError("账号和总控配置必须是键值对象")
    scheduler = config.get("scheduler") or {}
    if not isinstance(scheduler, dict):
        raise ValueError("scheduler 必须是键值对象")
    configured = config.get("auto_login", scheduler.get("auto_login", False)) is True
    games = config.get("games") or {}
    if not isinstance(games, dict):
        raise ValueError("games 必须是键值对象")
    status = login_state()
    out = []
    for key, name in GAMES:
        sec = doc.get(key) or {}
        game = games.get(key) or {}
        if not isinstance(sec, dict) or not isinstance(game, dict):
            raise ValueError("%s 的账号和游戏配置必须是键值对象" % name)
        has_account, has_password = bool(sec.get("account")), bool(sec.get("password"))
        game_allowed = game.get("auto_login", True) is True
        account_allowed = sec.get("auto_login", True) is True
        game_status = login_state(key)
        needs = []
        if not has_account:
            needs.append("账号")
        if not has_password:
            needs.append("密码")
        if status.get("reason_code") == "state-unavailable":
            reason = status.get("reason") or "登录保护状态暂不可用，请查看总控日志"
        elif status.get("paused") or status.get("blocked"):
            reason = status.get("reason") or "自动登录保护已暂停，请手动处理"
        elif not (game_allowed and account_allowed):
            reason = "此游戏的自动登录已关闭"
        elif needs:
            reason = "缺少%s；填写后点击底部保存。已有登录会话仍可使用" % "和".join(needs)
        elif not status.get("configured_enabled", configured):
            reason = "账号已保存，启用上方总开关后生效"
        elif game_status.get("cooldown_active") or game_status.get("next_attempt_at", 0) > time.time():
            reason = "提交冷却中，等待下方显示的可尝试时间"
        else:
            reason = "已就绪，出现密码登录界面时自动填写并提交一次"
        out.append({"game": key, "name": name,
                    "account": _mask(sec.get("account")),
                    "has_account": has_account, "has_password": has_password,
                    "game_allowed": game_allowed, "account_allowed": account_allowed,
                    "login_reason": reason, "missing_credentials": needs,
                    "next_attempt_at": game_status.get("next_attempt_at", 0),
                    "cooldown_active": bool(game_status.get("cooldown_active"))})
    saved_at = ""
    path = meta.get("path")
    if path is not None:
        try:
            saved_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(Path(path).stat().st_mtime))
        except OSError:
            pass
    return {"games": out, "path": "config/accounts.yaml", "login": status,
            "saved_at": saved_at,
            "configured_auto_login": status.get("configured_enabled", configured)}


def set_login_policy(payload):
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("自动登录开关必须是 true 或 false")
    result = R.save_ops("ours", [{"op": "set", "path": "auto_login", "value": enabled}],
                        note="自动登录总开关")
    result.update({"configured_auto_login": enabled, "login": login_state(),
                   "msg": "自动登录已开启；现有暂停、风险锁和冷却仍然有效" if enabled else
                          "自动登录已关闭，游戏已有登录会话仍可正常使用"})
    return result


def accounts_save(payload):
    ops = []
    for key, vals in (payload or {}).items():
        if key not in GAME_KEYS:
            continue
        acc = vals.get("account")
        pwd = vals.get("password")
        if acc is not None and "*" not in str(acc):
            ops.append({"op": "set", "path": key + ".account", "value": str(acc)})
        if pwd is not None and pwd != "":
            ops.append({"op": "set", "path": key + ".password", "value": str(pwd)})
        if "auto_login" in vals:
            if not isinstance(vals["auto_login"], bool):
                raise ValueError("每游戏自动登录开关必须是 true 或 false")
            ops.append({"op": "set", "path": key + ".auto_login", "value": vals["auto_login"]})
    if not ops:
        return {"ok": True, "changed": 0}
    return R.save_ops("accounts", ops, note="账号密码")


def _fid_of_backup(name):
    """备份文件名是 <safe_id>_<时间戳>.<ext>，反推出是哪个文件。"""
    for f in R.list_files():
        safe = f["id"].replace(":", "_").replace("/", "_")
        if name.startswith(safe + "_"):
            return f["id"]
    raise ValueError("认不出这份备份属于哪个文件: %s" % name)


# --------------------------------------------------------------------------- 计划任务
def set_schedule(payload):
    hhmm = str(payload.get("daily_time") or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", hhmm):
        raise ValueError("时间格式必须是 HH:MM")
    h, m = [int(x) for x in hhmm.split(":")]
    if h > 23 or m > 59:
        raise ValueError("时间超出范围")
    ok, msg = task_sched.register_task(hhmm)
    if not ok:
        return {"ok": False, "task_synced": False, "error": msg[:200]}
    R.save_ops("ours", [{"op": "set", "path": "scheduler.daily_time", "value": hhmm},
                        {"op": "set", "path": "scheduler.enabled", "value": True}],
               note="启用每日定时")
    return {"ok": True, "task_synced": True, "msg": "已启用每日 " + hhmm + " 的 Windows 计划任务"}


# --------------------------------------------------------------------------- 运行
def run_now(payload):
    mode = str(payload.get("mode") or "all")
    if mode not in ("all", *GAME_KEYS):
        raise ValueError("未知的游戏: %s" % mode)
    import login_helper
    reason = login_helper.automation_block_reason("" if mode == "all" else mode)
    if (LOG_DIR / "PAUSED").is_file() or reason:
        return {"ok": False, "error": reason or "自动运行已暂停，请先在账号与登录页查看处理说明"}
    from app_runtime import RuntimeUnavailable, script_command
    try:
        command = script_command("auto_daily.py", [mode], base=BASE)
    except RuntimeUnavailable as error:
        return {"ok": False, "error": str(error)}
    with JOB_LOCK:
        if JOB["running"]:
            return {"ok": False, "msg": "已经有一次运行在进行中"}
        JOB.update({"running": True, "mode": mode, "code": None, "msg": "",
                    "started": time.strftime("%H:%M:%S"), "since": time.time()})
    def _worker():
        try:
            proc = subprocess.Popen(command, cwd=str(BASE),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            code = proc.wait()
            with JOB_LOCK:
                JOB.update({"running": False, "code": code,
                            "msg": "结束，退出码 %s（详见总控日志）" % code})
        except Exception as e:  # noqa: BLE001
            with JOB_LOCK:
                JOB.update({"running": False, "code": -1, "msg": "启动失败: %s" % e})

    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "msg": "已启动 %s，进度看『日志』页；权限不足时总控会请求一次管理员授权" % mode}


# --------------------------------------------------------------------------- 工具
def updates_get(force=False):
    """Read cached versions and request refresh in the background."""
    try:
        rows = tm.updates_snapshot(force=force)
        checking = tm.updates_checking()
        if not checking:
            # A quick background request can finish between the first snapshot
            # and this flag. Read its published cache before telling the UI to
            # stop polling.
            rows = tm.updates_snapshot()
            checking = tm.updates_checking()
    except Exception as e:  # noqa: BLE001
        return {"tools": [], "error": "%s: %s" % (type(e).__name__, e), "checking": False}
    out = []
    for r in rows:
        label, game = TOOL_LABELS.get(r["key"], (r["key"], ""))
        r = dict(r)
        r.update({"label": label, "game": game})
        out.append(r)
    return {"tools": out, "error": "", "checking": checking}


def tools_get():
    st = tm.status()
    update = updates_get()
    upd = {r["key"]: r for r in update.get("tools") or []}
    rows = []
    for key, meta in tm.TOOLS.items():
        label, game = TOOL_LABELS.get(key, (key, ""))
        rel = meta.get("exe") or meta.get("target") or ""
        u = upd.get(key) or {}
        rows.append({"key": key, "label": label, "game": game,
                     "installed": bool(st["installed"].get(key)),
                     "path": str(rel), "repo": meta.get("repo", ""),
                     "tag": meta.get("tag") or "最新版",
                     "version": u.get("installed") or "",
                     "latest": u.get("latest") or "",
                     "has_update": u.get("has_update"),
                     "check_error": u.get("error") or "",
                     "readiness": (st.get("readiness") or {}).get(key) or tm.readiness(key)})
    return {"tools": rows, "state": st, "checking": update.get("checking", False)}


def tools_state():
    """Progress polling never performs network or interpreter checks."""
    return {"state": tm.install_state(), "checking": tm.updates_checking()}


def app_update_open():
    import app_update
    with JOB_LOCK:
        daily_running = JOB["running"]
    _RUN_CACHE["ts"] = 0
    if (daily_running or tm.install_state().get("running") or _running_procs()
            or any(tm.tool_running(key) for key in tm.TOOLS)):
        return {"ok": False, "error": "请先退出游戏和上游工具，并等当前任务结束，再安装本项目更新；下载好的安装包会保留"}
    return app_update.open_installer()


def tools_install(payload):
    keys = payload.get("keys") if "keys" in payload else [payload.get("key")]
    if (not isinstance(keys, list) or not keys or len(keys) > len(tm.TOOLS)
            or any(not isinstance(key, str) or key not in tm.TOOLS for key in keys)):
        raise ValueError("请选择有效的上游工具")
    keys = list(dict.fromkeys(keys))
    _RUN_CACHE["ts"] = 0
    if _running_procs() or any(tm.tool_running(key) for key in keys):
        return {"ok": False, "error": "请先退出游戏和上游工具，再下载安装更新，以免覆盖正在使用的配置"}
    if not tm.start_install(keys):
        return {"ok": False, "msg": "已有下载任务在进行: %s" % tm.STATE.get("phase")}
    return {"ok": True, "msg": "已开始准备：%s；运行环境会在下载后自动检查" % "、".join(TOOL_LABELS[key][0] for key in keys)}


def tools_launch(payload):
    key = str(payload.get("key") or "")
    meta = tm.TOOLS.get(key)
    if not meta:
        raise ValueError("未知工具: %s" % key)
    state = tm.readiness(key)
    if not state["ready"]:
        return {"ok": False, "error": state["message"] + "；请先点击准备/修复工具", "readiness": state}
    exe_rel = meta.get("exe")
    if key == "onedragon":
        tool = BASE / meta["target"]
        script = tool / "src" / "zzz_od" / "gui" / "app.py"
        if not script.is_file():
            return {"ok": False, "error": "还没安装完整的 OneDragon，请先下载或更新"}
        interpreter = tm.onedragon_python(tool, windowless=True)
        if interpreter is None:
            return {"ok": False, "error": "未找到 OneDragon 运行时，请用上游安装器完成运行时安装后重试"}
        env = os.environ.copy()
        env["PYTHONPATH"] = str(tool / "src")
        subprocess.Popen([str(interpreter), str(script)], cwd=str(tool), env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"ok": True, "msg": "已启动 OneDragon"}
    exe = (BASE / exe_rel) if exe_rel else None
    if not exe or not exe.is_file():
        return {"ok": False, "msg": "还没安装（先点『下载/更新』）"}
    subprocess.Popen([str(exe)], cwd=str(exe.parent),
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return {"ok": True, "msg": "已启动 %s（它自己可能要一次 UAC）" % exe.name}


# --------------------------------------------------------------------------- 日志
def log_get(name, lines, q):
    lines = max(20, min(3000, int(lines or 200)))
    if name in LOG_SOURCES:
        title, path = LOG_SOURCES[name]
    elif name == "genshin":
        title, path = "BetterGI 今日日志", _newest(BASE / "tools" / "BetterGI" / "BetterGI" / "log",
                                                  "better-genshin-impact*.log")
    elif name == "starrail":
        title, path = "三月七最新日志", march_paths.latest_log(march_paths.install_dir(BASE), BASE / "logs/m7a_console.log")
    else:
        raise ValueError("未知日志: %s" % name)
    if path is None:
        return {"title": title, "text": "", "error": "还没有日志文件"}
    text, err = _tail(Path(path), lines, q)
    return {"title": title, "file": Path(path).name, "text": text, "error": err,
            "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(Path(path).stat().st_mtime))}


def logs_list():
    rows = []
    for key, (title, path) in LOG_SOURCES.items():
        rows.append({"key": key, "title": title, "exists": Path(path).is_file()})
    g = _newest(BASE / "tools" / "BetterGI" / "BetterGI" / "log", "better-genshin-impact*.log")
    s = march_paths.latest_log(march_paths.install_dir(BASE), BASE / "logs/m7a_console.log")
    rows.append({"key": "genshin", "title": "BetterGI 日志" + ("（" + g.name[-12:-4] + "）" if g else ""),
                 "exists": bool(g)})
    rows.append({"key": "starrail", "title": "三月七日志" + ("（" + s.name + "）" if s else ""),
                 "exists": bool(s)})
    return {"logs": rows}


# --------------------------------------------------------------------------- 程序设置（我们的）
def our_settings():
    meta, doc, _ = R.load_doc("ours")
    doc = doc or {}
    sched = doc.get("scheduler") or {}
    games = doc.get("games") or {}
    out = {
        "rel": "config/daily_config.yaml",
        "scheduler": {
            "daily_time": {"value": sched.get("daily_time", ""), "type": "str",
                           "label": "每天几点跑", "help": "HH:MM"},
            "run_order": {"value": sched.get("run_order", []), "type": "list",
                          "label": "运行顺序", "help": "依次运行"},
            "timeout_minutes": {"value": sched.get("timeout_minutes", 120), "type": "int",
                                "label": "单次总超时（分钟）", "help": ""},
            "min_uptime_minutes": {"value": sched.get("min_uptime_minutes", 10), "type": "int",
                                   "label": "开机后至少稳定（分钟）", "help": "太早跑会冷启动失败"},
            "boot_wait_max_minutes": {"value": sched.get("boot_wait_max_minutes", 20), "type": "int",
                                      "label": "最多等（分钟）", "help": ""},
        },
        "games": {},
    }
    for key, name in GAMES:
        g = games.get(key) or {}
        fields = {}
        for k, v in g.items():
            if k == "targets":
                continue
            if isinstance(v, (dict, list)):
                continue
            fields[k] = {"value": v, "type": ("bool" if isinstance(v, bool) else
                                              "int" if isinstance(v, int) else "str"),
                         "label": _our_label(key, k), "help": ""}
        targets = []
        for i, t in enumerate(g.get("targets") or []):
            if isinstance(t, dict):
                targets.append({"index": i,
                                "fields": [{"k": kk, "v": vv, "type": type(vv).__name__}
                                           for kk, vv in t.items()]})
        out["games"][key] = {"name": name, "fields": fields, "targets": targets}
    return out


_OUR_LABELS = {
    "enabled": "启用这个游戏", "name": "显示名", "region": "区服", "client_path": "游戏路径",
    "party_name": "打本队伍名", "stall_minutes": "卡死判定（分钟）", "resin_policy": "树脂策略",
    "fuel_policy": "开拓力策略", "battery_policy": "电量策略", "do_daily": "做每日",
    "claim_rewards": "领奖励", "do_commissions": "每日委托", "claim_welkin": "领月卡",
    "claim_katheryne": "凯瑟琳奖励", "mode": "客户端模式", "auto_login": "允许登录辅助（受全局保护限制）",
    "display": "窗口设置",
}


def _our_label(game, key):
    return _OUR_LABELS.get(key, key)


# --------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "HoyoConfigCenter/1.0"

    def log_message(self, fmt, *args):  # 安静点
        pass

    # ---- 基础输出
    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

    def _err(self, msg, code=400, detail=""):
        self._json({"ok": False, "error": str(msg), "detail": detail}, code)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            raise ValueError("请求内容超过 2 MB")
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("请求根节点必须是 JSON 对象")
        return value

    def _trusted_request(self):
        from urllib.parse import urlsplit
        port = self.server.server_port
        hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        host = self.headers.get("Host", "").lower()
        if host not in hosts or self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
            self._err("配置中心只接受本机同源请求", 403)
            return False
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlsplit(origin)
            if parsed.scheme != "http" or parsed.netloc.lower() != host:
                self._err("已拒绝其它网页发起的请求", 403)
                return False
        return True

    # ---- 静态
    def _static(self, rel):
        p = (WEB / rel).resolve()
        if not p.is_relative_to(WEB.resolve()) or not p.is_file():
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8",
                 ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}.get(
            p.suffix, "application/octet-stream")
        self._send(200, p.read_bytes(), ctype)  # _send 里已经带 no-store

    # ---- GET
    def do_GET(self):  # noqa: N802
        if not self._trusted_request():
            return
        path = self.path.split("?")[0]
        qs = {}
        if "?" in self.path:
            from urllib.parse import parse_qs
            qs = {k: v[0] for k, v in parse_qs(self.path.split("?", 1)[1]).items()}
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/api/"):
                return self._api_get(path, qs)
            return self._static(path.lstrip("/"))
        except KeyError as e:
            return self._err(str(e).strip("'\""), 404)
        except FileNotFoundError as e:
            return self._err("找不到文件: %s" % e, 404)
        except ValueError as e:
            return self._err(e, 400)
        except Exception as e:  # noqa: BLE001
            return self._err(e, 500, traceback.format_exc(limit=4))

    def _api_get(self, path, qs):
        if path == "/api/instance":
            return self._json(instance_identity())
        if path == "/api/summary":
            return self._json(summary())
        if path == "/api/files":
            return self._json({"files": R.list_files(force=True)})
        if path == "/api/tree":
            return self._json(R.build_tree(qs.get("fid", "")))
        if path == "/api/raw":
            return self._json(R.raw_read(qs.get("fid", "")))
        if path == "/api/backups":
            return self._json({"backups": R.list_backups(qs.get("fid") or None),
                               "files": R.list_files()})
        if path == "/api/log":
            return self._json(log_get(qs.get("name", "daily"), qs.get("lines", 200), qs.get("q", "")))
        if path == "/api/logs":
            return self._json(logs_list())
        if path == "/api/tools":
            return self._json(tools_get())
        if path == "/api/tools/state":
            return self._json(tools_state())
        if path == "/api/updates":
            return self._json(updates_get(force=qs.get("force") in ("1", "true", "yes")))
        if path in ("/api/app-update", "/api/app-update/state"):
            import app_update
            if path.endswith("/state"):
                return self._json(app_update.get_state())
            return self._json(app_update.get_status(force=qs.get("force") in ("1", "true", "yes")))
        if path == "/api/options":
            return self._json(OPT.payload())
        if path == "/api/guide":
            return self._json(GUIDE.guide_payload(force=qs.get("force") in ("1", "true", "yes")))
        if path == "/api/genshin":
            return self._json(genshin_tasks())
        if path == "/api/accounts":
            return self._json(accounts_get())
        if path == "/api/ours":
            return self._json(our_settings())
        if path == "/api/sources":
            return self._json(sources_get())
        if path == "/api/sources/probe":
            return self._json(sources_probe(url=qs.get("url") or ""))
        if path == "/api/setup":
            return self._json(setup_state())
        if path == "/api/job":
            with JOB_LOCK:
                j = dict(JOB)
            if j.get("since"):
                j["elapsed"] = int(time.time() - j["since"])
            return self._json(j)
        return self._err("未知接口: " + path, 404)

    # ---- POST
    def do_POST(self):  # noqa: N802
        if not self._trusted_request():
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return self._err("请求类型必须是 application/json", 415)
        path = self.path.split("?")[0]
        try:
            body = self._body()
        except Exception as e:  # noqa: BLE001
            return self._err("请求体不是合法 JSON: %s" % e)
        try:
            if path == "/api/save":
                fid = body.get("fid") or ""
                res = R.save_ops(fid, body.get("ops") or [], note=body.get("note") or "")
                return self._json(res)
            if path == "/api/raw":
                return self._json(R.raw_write(body.get("fid") or "", body.get("text")))
            if path == "/api/restore":
                name = body.get("name") or ""
                fid = body.get("fid") or _fid_of_backup(name)
                R.restore_backup(fid, name)
                return self._json({"ok": True, "msg": "已恢复"})
            if path == "/api/schedule":
                return self._json(set_schedule(body))
            if path == "/api/setup/browse":
                import first_use
                return self._json({"ok": True, "path": first_use.browse_game(str(body.get("game") or ""))})
            if path == "/api/setup/finish":
                return self._json(setup_finish())
            if path == "/api/run":
                return self._json(run_now(body))
            if path == "/api/tools/install":
                return self._json(tools_install(body))
            if path == "/api/tools/launch":
                return self._json(tools_launch(body))
            if path == "/api/app-update/download":
                import app_update
                return self._json(app_update.start_download())
            if path == "/api/app-update/open":
                return self._json(app_update_open())
            if path == "/api/genshin":
                return self._json(genshin_save(body))
            if path == "/api/accounts":
                return self._json(accounts_save(body))
            if path == "/api/login/policy":
                return self._json(set_login_policy(body))
            if path == "/api/sources":
                return self._json(sources_save(body))
            if path == "/api/open":
                if body.get("path"):
                    p = GUIDE.reveal(body.get("path"))
                    return self._json({"ok": True, "msg": "已打开：" + p.name})
                fid = body.get("fid") or ""
                meta = R.get(fid)
                os.startfile(str(meta["path"].parent))  # noqa: S606
                return self._json({"ok": True, "msg": "已打开所在文件夹"})
        except FileNotFoundError as e:
            return self._err("文件不存在: %s" % e, 404)
        except KeyError as e:
            return self._err("找不到配置: %s" % e, 404)
        except ValueError as e:
            return self._err(e, 400)
        except Exception as e:  # noqa: BLE001
            return self._err(e, 500, traceback.format_exc(limit=4))
        return self._err("未知接口: " + path, 404)


def pick_port(a=8900, b=8999):
    import socket
    for p in range(a, b + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return b


DEFAULT_PORT = 8900
PID_FILE = BASE / "logs" / "config_center.port"


def _is_ours(port: int) -> bool:
    """8900 上跑的是不是我们自己（重复点桌面快捷方式时不该再起一个）。"""
    import urllib.request
    try:
        local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with local.open("http://127.0.0.1:%d/api/instance" % port, timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data == instance_identity()
    except Exception:  # noqa: BLE001
        return False


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass


def main(argv=None):
    import first_use
    first_use.ensure_defaults(BASE)
    argv = list(sys.argv[1:] if argv is None else argv)
    no_browser = "--no-browser" in argv
    candidates = [DEFAULT_PORT]
    try:
        saved_port = int(PID_FILE.read_text(encoding="utf-8").strip())
        if DEFAULT_PORT <= saved_port <= 8999 and saved_port not in candidates:
            candidates.insert(0, saved_port)
    except (OSError, ValueError):
        pass
    existing = next((p for p in candidates if _is_ours(p)), None)
    if existing is not None:
        url = "http://127.0.0.1:%d/" % existing
        print("配置中心已经在运行: %s" % url)
        if not no_browser:
            _open_browser(url)
        return 0
    port = pick_port(DEFAULT_PORT, 8999)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(port), encoding="utf-8")
    except OSError:
        pass
    print("配置中心已启动: %s" % url)
    if not no_browser:
        threading.Timer(0.6, _open_browser, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            PID_FILE.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    main()
