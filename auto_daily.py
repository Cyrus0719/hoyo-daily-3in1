# -*- coding: utf-8 -*-
# auto_daily.py —— 米哈游三游每日自动化总控（配置驱动）
# 流程（每款游戏）：
#   1) 读取 config/daily_config.yaml 中该游戏的开关与目标列表
#   2) display_mode 快照当前屏幕模式（用户的全屏设置）
#   3) 自动切成 1920x1080 窗口化（若 auto_switch_window=true）
#   4) 启动游戏客户端 + 对应引擎（BetterGI / StarRailCopilot / OneDragon）
#   5) 引擎执行每日任务（委托、领月卡、凯瑟琳、清体力/燃料/电量…按 targets 配置）
#   6) 结束后退出游戏，并【总是】恢复用户原来的屏幕模式（异常也恢复）
# 用法：
#   python auto_daily.py                 # 按配置跑（全部启用的游戏）
#   python auto_daily.py genshin         # 只跑指定游戏
#   python auto_daily.py --dry-run       # 只打印计划，不真正执行
import sys, os, time, json, subprocess, logging
import argparse
import math
import tempfile
from pathlib import Path


def _run_hidden(cmd, **kw):
    """静默子进程：无控制台窗口（提权 pythonw 下反复闪终端的问题修复）。"""
    kw.setdefault("capture_output", True)
    if not kw.get("creationflags"):
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, **kw)

# 控制台/管道统一 UTF-8，避免中文在 cp1252 环境打印崩溃
if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr is not None and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
import game_proc   # noqa: E402  温和关闭游戏进程（先礼后兵，见 game_proc.py 顶部说明）
CONFIG = BASE / "config" / "daily_config.yaml"
LOG_DIR = BASE / "logs"
LOCK_FILE = BASE / "_auto_daily.lock"
PAUSE_FILE = LOG_DIR / "PAUSED"
GAME_KEYS = ("genshin", "starrail", "zzz")
GAME_EXES = {"genshin": "YuanShen.exe", "starrail": "StarRail.exe", "zzz": "ZenlessZoneZero.exe"}
_INSTANCE_LOCK = None


def _acquire_single_instance_lock() -> bool:
    """持有操作系统文件锁，避免同时检查 PID 再写文件的竞态。"""
    global _INSTANCE_LOCK
    from instance_lock import InstanceLock
    lock = InstanceLock(LOCK_FILE)
    if not lock.acquire():
        return False
    _INSTANCE_LOCK = lock
    return True

import yaml
import display_mode

log = logging.getLogger("auto_daily")


def setup_log():
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_DIR / "daily.log", encoding="utf-8"),
                  logging.StreamHandler()])


def load_config():
    # 预览也能在全新安装上运行，而且不创建/覆盖用户文件。
    path = CONFIG if CONFIG.exists() else CONFIG.with_name("daily_config.example.yaml")
    try:
        with path.open("r", encoding="utf-8-sig") as fp:
            cfg = yaml.safe_load(fp)
    except yaml.YAMLError as exc:
        # YAML 异常会附带原文，可能含账号密码；这里只报告位置。
        mark = getattr(exc, "problem_mark", None)
        where = "第 %d 行" % (mark.line + 1) if mark else "语法错误"
        raise ValueError("总控配置 YAML 无法解析（%s）" % where) from None
    if not isinstance(cfg, dict):
        raise ValueError("总控配置必须是键值对象")
    for key in ("scheduler", "games"):
        if key in cfg and not isinstance(cfg[key], dict):
            raise ValueError("%s 必须是键值对象" % key)
    scheduler = cfg.get("scheduler", {})
    if "enabled" in scheduler and not isinstance(scheduler["enabled"], bool):
        raise ValueError("scheduler.enabled 必须是 true 或 false")
    for key, default in (("timeout_minutes", 90), ("min_uptime_minutes", 6), ("boot_wait_max_minutes", 15)):
        value = scheduler.get(key, default)
        if value is None and key != "timeout_minutes":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (key == "timeout_minutes" and value == 0):
            raise ValueError("scheduler.%s 必须是有效的%s数" % (key, "正" if key == "timeout_minutes" else "非负"))
    order = scheduler.get("run_order", list(GAME_KEYS))
    if not isinstance(order, list) or any(g not in GAME_KEYS for g in order):
        raise ValueError("scheduler.run_order 只能包含 genshin、starrail、zzz")
    if len(order) != len(set(order)):
        raise ValueError("scheduler.run_order 不能重复运行同一款游戏")
    for key, game in cfg.get("games", {}).items():
        if key not in GAME_KEYS:
            raise ValueError("games 包含未知游戏")
        if not isinstance(game, dict):
            raise ValueError("games.%s 必须是键值对象" % key)
        if "enabled" in game and not isinstance(game["enabled"], bool):
            raise ValueError("games.%s.enabled 必须是 true 或 false" % key)
        targets = game.get("targets", [])
        if not isinstance(targets, list) or any(not isinstance(t, dict) for t in targets):
            raise ValueError("games.%s.targets 必须是目标对象列表" % key)
        if not isinstance(game.get("display", {}), dict):
            raise ValueError("games.%s.display 必须是键值对象" % key)
        timeout = game.get("timeout_minutes", scheduler.get("timeout_minutes", 90))
        if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("games.%s.timeout_minutes 必须是正数" % key)
    return cfg


# ---------------- 每款游戏的"引擎适配器" ----------------
# 职责：启动引擎并让它按目标执行。以子进程方式启动引擎，并监控其存活/日志，
# 直到完成或超时。具体驱动方式待源码分析后填充（不同引擎不同）。
class EngineAdapter:
    game = "?"
    engine_desc = "?"

    def __init__(self, cfg, targets):
        self.cfg = cfg
        self.targets = targets          # 已启用的目标列表 [{name, runs}]

    def start(self):
        raise NotImplementedError

    def wait(self, timeout_s):
        raise NotImplementedError

    def stop(self):
        raise NotImplementedError


# ---------------- 通用运行逻辑 ----------------
def _automation_block_reason(game_key):
    import login_helper
    return login_helper.automation_block_reason(game_key)


def run_game(game_key, games_cfg, dry_run=False):
    g = games_cfg.get(game_key)
    if g is None or not g.get("enabled", True):
        print(f"[skip] {game_key}: disabled")
        return "skip"
    targets = [t for t in g.get("targets", []) if t.get("enabled", True)]
    labels = [str(t.get("name") or t.get("mission_name") or t.get("mission_type") or "?")
              + "x" + str(t.get("runs", 0)) for t in targets]
    print(f"[plan] {game_key} ({g.get('name', game_key)}): targets={labels}")
    if dry_run:
        return "dry-run"

    disp = g.get("display", {})
    snap = None
    snap_src = "current"
    adl_watch = None
    sdk_watch = None
    adapter = None
    started = False
    result = "error"
    exe = Path(g.get("client_path") or GAME_EXES[game_key]).name
    try:
        reason = _automation_block_reason(game_key)
        if reason:
            log.error("[%s] 执行结束 ok=False：%s", game_key, reason)
            return "blocked"
        if game_proc.running(exe):
            log.error("[%s] 执行结束 ok=False：游戏已经在运行，请先退出游戏后再启动每日流程", game_key)
            return "busy"
        import network_readiness

        def network_stop_reason():
            return "paused" if PAUSE_FILE.exists() else _automation_block_reason(game_key)

        network_ready, network_message = network_readiness.wait_for_network(
            game_key, stop_reason=network_stop_reason, logger=log)
        if network_stop_reason():
            log.error("[%s] 执行结束 ok=False（blocked）：等待网络期间已暂停或触发登录保护", game_key)
            return "blocked"
        if not network_ready:
            try:
                import adl_guard
                size_label = adl_guard.main_size_label(game_key)
            except Exception:
                size_label = "无法查询"
            log.info("[登录态] [%s] 网络预检未通过时的本地记录大小：%s（不能据此判断登录是否有效）",
                     game_key, size_label)
            log.error("[%s] 执行结束 ok=False（network）：%s；本次未启动游戏或提交登录", game_key, network_message)
            return "network"
        # The user may have opened the game while its proxy was starting.
        if game_proc.running(exe):
            log.error("[%s] 执行结束 ok=False：游戏已经在运行，请先退出游戏后再启动每日流程", game_key)
            return "busy"
        adapter = build_adapter(game_key, g, targets)
        # 只读观察。密文长度既不能证明凭据有效，也不能证明它已经损坏。
        try:
            import adl_guard
            adl_guard.check_and_repair(game_key, log=log)
        except Exception as exc:
            log.warning("[%s] 登录记录只读诊断不可用：%s", game_key, type(exc).__name__)
        if disp.get("auto_switch_window", True):
            snap, snap_src = display_mode.snapshot_for_restore(game_key)
            display_mode.set_windowed(game_key, int(disp.get("auto_width", 1920)),
                                      int(disp.get("auto_height", 1080)))
            log.info("[%s] 已切换为窗口化（恢复来源=%s）", game_key, snap_src)
        try:
            import login_helper
            login_helper.start_sdk_observation(game_key)
            sdk_watch = login_helper.start_sdk_risk_watch()
            adl_watch = login_helper.start_adl_watch(game_key)
        except Exception:
            pass
        # 不做额外的预登录/收尾补登，避免一趟每日流程反复启动游戏与提交密码。
        started = True
        adapter.start()
        log.info("[%s] 引擎已启动，等待完成…", game_key)
        ok = adapter.wait(timeout_s=int(g.get("timeout_minutes", 90) * 60))
        result = "ok" if ok else "failed"
    except Exception as exc:
        log.error("[%s] 执行异常：%s", game_key, str(exc))
        result = "error"
    finally:
        if sdk_watch is not None:
            sdk_watch.stop()
            sdk_watch.join()
        if adl_watch is not None:
            try:
                adl_watch.stop()
                adl_watch.join(timeout=2)
            except Exception:
                pass
        closed = True
        if started:
            try:
                adapter.stop()
            except Exception as exc:
                log.warning("[%s] 引擎收尾失败：%s", game_key, exc)
                result = "error"
            closed = kill_game(g.get("client_path") or GAME_EXES[game_key])
            if not closed:
                log.warning("[%s] 游戏仍在运行，暂不覆盖它的显示配置", game_key)
                result = "error"
            if closed:
                try:
                    hook = getattr(adapter, "after_kill", None)
                    if callable(hook):
                        hook()
                except Exception as exc:
                    log.warning("[%s] 显示档收尾失败：%s", game_key, exc)
                    result = "error"
        if snap is not None and game_proc.running(exe):
            closed = False
            result = "error"
            log.warning("[%s] 游戏仍在运行，跳过显示恢复，请在退出游戏后手动检查显示设置", game_key)
        if snap is not None and closed:
            try:
                display_mode.restore(game_key, snap)
                log.info("[%s] 已恢复用户屏幕模式(来源=%s)", game_key, snap_src)
            except Exception as exc:
                log.error("[%s] 恢复显示配置失败：%s", game_key, exc)
                result = "error"
        if started:
            try:
                import login_helper
                login_helper.snapshot_adl("after-%s(%s)" % (game_key, result))
            except Exception:
                pass
        if sdk_watch is not None and login_helper._sdk_risk_detected(drain=True):
            result = "blocked"
    log.info("[%s] 执行结束 ok=%s（%s）", game_key, result == "ok", result)
    return result


def kill_game(client_path):
    """温和结束游戏并等它彻底退出（True = 进程已经不在）。

    2026-11-14 改：以前这里是【无条件】`taskkill /IM <exe> /F`，用在 run_game 的
    finally 里。2026-11-13 12:47 那次，BetterGI 重试时刚把原神拉起来 1 秒，就被这行
    硬杀；当晚原神要求重新登录（游戏日志 `failed to parse account list` ×20 =
    本地快速登录缓存读不出来）。所以现在一律走 game_proc.close：
    先 WM_CLOSE 让游戏自己退（它才有机会把本地缓存/账号数据写完），
    刚启动不到 180 秒的进程【绝不强杀】—— 宁可这趟不跑，也不再写坏一次账号。"""
    try:
        if not client_path:
            return True
        exe = Path(client_path).name
        if not game_proc.running(exe):
            return True
        ok = game_proc.close(exe, grace_s=45, force_after_s=180)
        if not ok:
            log.warning("[收尾] %s 没能优雅关闭，本次不硬杀（防止再次损坏本地登录缓存）；"
                        "它自己退出后会把窗口化设置写回去，后面由收尾保险再修一次", exe)
        return ok
    except Exception as e:
        log.warning("[收尾] 结束游戏失败: %s", e)
        return False


def _final_display_safety(games):
    """收尾保险：跑完后若某款游戏的屏幕设置又变回"自动化状态"，用用户档案修正。"""
    for game_key in games:
        try:
            exe = {"genshin": "YuanShen.exe", "starrail": "StarRail.exe",
                   "zzz": "ZenlessZoneZero.exe"}.get(game_key, "")
            if exe and game_proc.running(exe):
                log.warning("[%s] 游戏仍在运行，跳过收尾显示写入", game_key)
                continue
            cur = display_mode.snapshot(game_key)
            if display_mode.is_automation_state(cur, game_key):
                prof = display_mode.user_state(game_key)
                if prof:
                    display_mode.restore(game_key, prof)
                    log.warning("[%s] 收尾检查：屏幕设置仍是自动化状态，已按用户档案修正", game_key)
        except Exception as e:
            log.warning("[%s] 收尾检查失败: %s", game_key, e)


def build_adapter(game_key, g, targets):
    # 按引擎选择适配器（引擎具体驱动方式在源码分析后实现）
    if game_key == "genshin":
        from adapters.bettergi import BetterGIAdapter
        return BetterGIAdapter(g, targets)
    if game_key == "starrail":
        from adapters.starrail import StarRailAdapter
        return StarRailAdapter(g, targets)
    if game_key == "zzz":
        from adapters.zzz import ZZZAdapter
        return ZZZAdapter(g, targets)
    raise ValueError("未知游戏: " + game_key)


def _log_tool_updates():
    """后台查一次三个上游程序的版本，在日志里记一行（不拖慢主流程）。"""
    def _work():
        try:
            import tools_manager
            log.info("[更新] " + tools_manager.summary_line())
        except Exception as e:  # noqa: BLE001
            log.warning("[更新] 检查失败：%s", e)
    try:
        import threading
        threading.Thread(target=_work, name="tool-updates", daemon=True).start()
    except Exception:
        pass


def main(argv=None):
    setup_log()
    args = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_args(args)
    # 纯预览无需锁，也不写注册表、同步计划任务、联网查更新。
    if parsed.dry_run:
        return _main_inner(args)
    if PAUSE_FILE.exists():
        return _main_inner(args)
    try:
        reason = _automation_block_reason("")
    except Exception:
        reason = "无法可靠读取登录保护状态，已停止本轮运行"
    if reason:
        log.error("本轮已停止：%s", reason)
        return 3
    try:
        cfg = load_config()
    except (ValueError, OSError) as exc:
        log.error("配置无法使用：%s", exc)
        return 2
    if _needs_admin_for_login(parsed, cfg):
        import elevation
        if not elevation.is_admin():
            # 先提升整个执行体，再拿锁。低权限父进程不可占着锁等子进程。
            log.info("自动登录需要管理员权限，将请求一次 UAC；取消后本次停止")
            code = elevation.relaunch_elevated(Path(__file__).resolve(), args, cwd=BASE)
            if code == 3:
                log.warning("管理员执行已停止或未获授权，本次不会继续启动游戏")
            return code
    try:
        if not _acquire_single_instance_lock():
            log.warning("已有 auto_daily 实例在运行，本次退出")
            return 3
    except OSError:
        log.error("无法取得运行锁，已停止，避免重复运行")
        return 3
    try:
        return _main_inner(args)
    finally:
        if _INSTANCE_LOCK is not None:
            _INSTANCE_LOCK.release()


def _needs_admin_for_login(args, cfg):
    scheduler = cfg.get("scheduler", {})
    if not args.game and not scheduler.get("enabled", True):
        return False
    games = [args.game] if args.game and args.game != "all" else scheduler.get("run_order", list(GAME_KEYS))
    configured = cfg.get("games", {})
    return any(key in configured and configured[key].get("enabled", True)
               for key in games)


def _sync_task_time(sched: dict) -> None:
    """把计划任务触发时间对齐到配置里的 scheduler.daily_time（提权运行时才能真正改）。"""
    want = str(sched.get("daily_time", "") or "").strip()
    if len(want) != 5 or want[2] != ":":
        return
    try:
        import task_sched
        cur = task_sched.task_start_time()
        if cur == want:
            log.info("计划任务时间已是最新: 每天 %s", want)
            return
        ok, msg = task_sched.register_task(want)
        if ok:
            log.info("计划任务时间已对齐: %s -> %s", cur or "?", want)
        else:
            log.warning("计划任务时间对齐失败（需要管理员权限）: %s", msg)
    except Exception as e:
        log.warning("计划任务时间对齐异常: %s", e)


def _uptime_minutes() -> float:
    """开机到现在多少分钟（GetTickCount64，毫秒，不需要额外依赖）。"""
    try:
        import ctypes
        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_ulonglong
        return tick() / 60000.0
    except Exception:
        return 9999.0


def _boot_guard(sched: dict) -> None:
    """开机太早不要跑：2026-11-09 就是 07:00:43 开机、07:10 计划任务就触发，
    第一次启动原神花了 6 分钟才到登录页 → BetterGI 等不到主界面、自己把游戏杀掉重开
    → 一条龙被取消、树脂 0 消耗（日志里还没有任何旧失败特征，于是报成了 ok=True）。
    开机不满 min_uptime_minutes 就先等一会儿，让开机那一波磁盘/网络 IO 忙完再进游戏。"""
    need = sched.get("min_uptime_minutes", 6)
    cap = sched.get("boot_wait_max_minutes", 15)
    # 注意别用 or：0 是合法值（= 不等待）
    need = 6.0 if need is None else float(need)
    cap = 15.0 if cap is None else float(cap)
    up = _uptime_minutes()
    if need <= 0 or up >= need:
        log.info("开机已 %.1f 分钟（要求 ≥ %.0f 分钟），直接开始", up, need)
        return
    wait_s = max(0, min((need - up) * 60.0, cap * 60.0))
    log.warning("开机只有 %.1f 分钟（要求 ≥ %.0f 分钟）：先等 %.0f 秒，"
                "避免游戏冷启动太慢、把引擎拖到超时", up, need, wait_s)
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait_s:
        if PAUSE_FILE.exists():
            log.warning("等待期间收到暂停请求")
            return
        time.sleep(min(15.0, max(0, wait_s - (time.monotonic() - t0))))
        log.info("等待开机稳定中… 已等 %.0f 秒（开机 %.1f 分钟）", time.monotonic() - t0, _uptime_minutes())
    log.info("开机稳定等待结束（开机 %.1f 分钟），开始跑游戏", _uptime_minutes())


def _take_flag(name):
    path = LOG_DIR / name
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    path.unlink()
    return text


def _stop_engines():
    # 游戏只发送正常退出请求，紧急停止也不强杀正在写账号数据的游戏。
    for exe in ("BetterGI.exe", "March7th Assistant.exe", "March7thAssistant.exe",
                "OneDragon.exe", "YuanShen.exe", "StarRail.exe", "ZenlessZoneZero.exe"):
        try:
            if game_proc.running(exe):
                ok = game_proc.close(exe, grace_s=8, force_after_s=float("inf"))
                log.warning("紧急收工：%s %s", exe, "已关闭" if ok else "仍在运行，需要手动关闭")
        except Exception as exc:
            log.warning("紧急收工失败：%s：%s", exe, exc)


def _write_results(results, *, started_at=None, completed_at=None):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    data = {"finished_at": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}
    if started_at is not None:
        data["started_at"] = started_at
    if completed_at is not None:
        data["completed_at"] = completed_at
    fd, name = tempfile.mkstemp(dir=LOG_DIR, prefix="last_run-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(name, LOG_DIR / "last_run.json")
    finally:
        Path(name).unlink(missing_ok=True)


def _parse_args(argv):
    parser = argparse.ArgumentParser(description="三游每日自动化；首次登录与风控需要手动处理")
    parser.add_argument("game", nargs="?", choices=(*GAME_KEYS, "all"))
    parser.add_argument("--dry-run", "-n", action="store_true", help="只预览计划，不修改任务与游戏设置")
    return parser.parse_args(argv)


def _main_inner(argv=None):
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if not args.dry_run:
        if PAUSE_FILE.exists():
            log.warning("已暂停：%s 存在；请完成手动登录后自行解除暂停", PAUSE_FILE)
            return 3
        try:
            reason = _automation_block_reason("")
        except Exception:
            reason = "无法可靠读取登录保护状态，已停止本轮运行"
        if reason:
            log.error("本轮已停止：%s", reason)
            return 3
        try:
            if _take_flag("STOP_ENGINE"):
                _stop_engines()
                return 0
        except OSError as exc:
            log.error("读取运行指令失败：%s", exc)
            return 3
    try:
        cfg = load_config()
    except (ValueError, OSError) as exc:
        log.error("配置无法使用：%s", exc)
        return 2
    sched = cfg.get("scheduler", {})
    games = [args.game] if args.game and args.game != "all" else sched.get("run_order", list(GAME_KEYS))
    games_cfg = cfg.get("games", {})
    if not args.dry_run:
        if not args.game and not sched.get("enabled", True):
            log.info("定时运行已关闭，本次跳过")
            return 0
        if not args.game:
            try:
                once = _take_flag("ONCE_GAMES")
            except OSError as exc:
                log.error("读取一次性运行指令失败：%s", exc)
                return 3
            if once:
                picked = list(dict.fromkeys(g.strip() for g in once.replace("，", ",").split(",") if g.strip()))
                if not picked or any(g not in GAME_KEYS for g in picked):
                    log.error("ONCE_GAMES 包含未知游戏，已停止")
                    return 2
                games = picked
        _sync_task_time(sched)
        if not args.game:
            _boot_guard(sched)
        try:
            reason = _automation_block_reason("")
        except Exception:
            reason = "无法可靠读取登录保护状态，已停止本轮运行"
        if reason:
            log.error("等待后检测到暂停/风险：%s", reason)
            return 3
        _log_tool_updates()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    results = {}
    completed_at = {}
    for game_key in games:
        # 在两款游戏之间重新检查，运行中新增暂停标记会阻止下一款启动。
        if not args.dry_run and PAUSE_FILE.exists():
            results[game_key] = "blocked"
            completed_at[game_key] = time.strftime("%Y-%m-%d %H:%M:%S")
            continue
        game_cfg = dict(games_cfg.get(game_key, {}))
        if game_key in games_cfg:
            game_cfg.setdefault("timeout_minutes", sched.get("timeout_minutes", 90))
        config = dict(games_cfg)
        if game_key in games_cfg:
            config[game_key] = game_cfg
        results[game_key] = run_game(game_key, config, dry_run=args.dry_run)
        completed_at[game_key] = time.strftime("%Y-%m-%d %H:%M:%S")
    if not args.dry_run:
        _write_results(results, started_at=started_at, completed_at=completed_at)
    print("==== 结果 ====")
    for key, value in results.items():
        print(f"  {key}: {value}")
    return 1 if any(value not in ("ok", "skip", "dry-run") for value in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
