# -*- coding: utf-8 -*-
"""登录兜底 —— 游戏掉登录时自动用【账号密码登录】（绝不走手机验证码）。

为什么需要：已有会话失效时游戏会要求重新登录，原因可能涉及本地或服务端；
  BetterGI / 三月七 / OneDragon 只有 OneDragon 原生支持账号密码登录，
  另外两个只能我们自己在登录界面上"看"和"点"。

做法（全部靠屏幕 OCR，不依赖任何固定坐标）：
  1) 按进程名找游戏窗口 → 截客户区
  2) 交给 ocr_helper.py（OneDragon 的 onnxocr + ppocrv6 模型）识别文字和坐标
  3) 认出是登录界面后：点「账号密码登录」→ 点账号框 → 粘贴账号 → 复核屏幕上真的出现了账号
     → 点密码框 → 粘贴密码 → 点「登录」→ 等登录界面消失
  4) 看到「手机验证码」字样立刻停手（用户明确要求只用账号密码登录）
默认不输入账号密码。显式启用后，每游戏24小时最多提交一次；失败或不确定结果触发三游共同冷却，确认成功才允许下一游戏。

账号密码只存在 config/accounts.yaml（.gitignore 已排除，绝不进仓库）。
"""
import os
import sys
import json
import time
import ctypes
import logging
import hashlib
import subprocess
import threading
import queue
import tempfile
import uuid
import re
from ctypes import wintypes as wt
from pathlib import Path

# Native shells, pythonw and pipes must all emit the same UTF-8 JSON/text.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
import win_guard  # noqa: E402
from game_network import game_env, NETWORK_MESSAGE

log = logging.getLogger("auto_daily")

BASE = Path(__file__).resolve().parent
ACCOUNTS_FILE = BASE / "config" / "accounts.yaml"
SHOT_DIR = BASE / "logs" / "login"
OCR_SCRIPT = BASE / "ocr_helper.py"
OCR_PY = BASE / "OneDragon-ref" / ".venv" / "Scripts" / "python.exe"


def _ocr_install_dir() -> Path:
    return Path(os.environ.get("HOYO_ONEDRAGON_DIR") or (BASE / "OneDragon-ref"))


def _resolve_ocr_python(root=None) -> Path:
    root = Path(root) if root is not None else _ocr_install_dir()
    candidates = [root / ".hoyo-runtime" / "python" / "python.exe"]
    candidates += [root / name / "Scripts" / "python.exe" for name in (".venv", ".env", "venv")]
    candidates += [root / ".env" / "python" / "python.exe",
                   root / ".env" / "python.exe", root / "python" / "python.exe"]
    return next((path for path in candidates if path.is_file()), candidates[0])


def _ocr_ready() -> bool:
    models = _ocr_install_dir() / "assets" / "models" / "onnx_ocr" / "ppocrv6"
    return _resolve_ocr_python().is_file() and all(
        (models / name).is_file() for name in ("det.onnx", "rec.onnx", "cls.onnx", "ppocrv6_dict.txt"))

u = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

# ---- 文案特征（简体中文界面） ------------------------------------------------
STRONG_HINTS = ("账号密码登录", "帐号密码登录", "手机验证码登录", "密码登录", "账号登录",
                "帐号登录", "请输入账号", "请输入帐号", "请输入密码",
                # 2026-11-16 补：原神的米游社登录框没有「登录」二字，
                # 占位提示是「输入手机号/邮箱」，提交按钮写的是「进入游戏」。
                "请输入手机", "输入手机号", "手机号/邮箱", "邮箱/手机号", "进入游戏")
WEAK_HINTS = ("登录", "账号", "帐号", "密码", "验证码")
# 登录框上才有的附属元素（表单填满后靠它们认人，见 is_login_screen）
_LOGIN_ACCESSORIES = ("忘记密码", "用户协议", "隐私政策", "保留登录记录", "手机短信",
                      "TapTap", "注册", "验证码")
# ★ 2026-11-16：米游社登录页常驻「手机短信 / TapTap」两个切换标签，
#   原来的 SMS_WORDS 里有裸的「短信」，于是刚点完「进入游戏」、页面还在淡出时
#   就会被判成"需要手机验证码"，白丢一次登录机会。现在只认真正的验证码提示。
SMS_WORDS = ("请输入验证码", "输入验证码", "获取验证码", "发送验证码", "验证码登录", "扫码登录")
ERR_WORDS = ("密码错误", "账号或密码", "帐号或密码", "账号不存在", "帐号不存在", "格式不正确",
             "频繁", "锁定", "失败", "错误", "过期")


# ---- 登录截图的保留策略 ------------------------------------------------------
# 2026-11-20：watch() 每 3 秒截一张探测图，一周下来 logs/login 里堆了 630 张 / 1.1GB。
# 这些只是排查用的临时证据，留最近几天就够 —— 起床跑完自己就清。
SHOT_KEEP_DAYS = 3
SHOT_KEEP_MB = 150


def _prune_shots(keep_days: float = None, keep_mb: float = None) -> int:
    """清掉过期的登录截图：先按天数，再按总大小（从最老的删起）。返回删除数量。"""
    days = SHOT_KEEP_DAYS if keep_days is None else keep_days
    limit_mb = SHOT_KEEP_MB if keep_mb is None else keep_mb
    try:
        files = []
        for p in SHOT_DIR.iterdir():
            if p.is_file() and p.suffix.lower() == ".png":
                st = p.stat()
                files.append([st.st_mtime, st.st_size, p])
    except Exception:
        return 0
    deleted = 0
    cut = time.time() - days * 86400
    keep = []
    for item in files:
        if item[0] < cut:
            try:
                item[2].unlink()
                deleted += 1
            except Exception:
                keep.append(item)
        else:
            keep.append(item)
    total = sum(i[1] for i in keep)
    if total > limit_mb * 1048576:
        keep.sort()          # 最老的先删
        for item in keep:
            if total <= limit_mb * 1048576:
                break
            try:
                item[2].unlink()
                total -= item[1]
                deleted += 1
            except Exception:
                pass
    if deleted:
        log.info("[login] 清理了 %d 张过期登录截图（保留 %g 天 / %g MB）", deleted, days, limit_mb)
    return deleted


# ---- 登录策略与持久安全状态 ----------------------------------------------------
# Password entry is opt-in. A process restart, another game or another rescue
# path must not reset the one-attempt budget or a detected risk lock.
ALLOW_PASSWORD_LOGIN = False
_CFG_FILE = BASE / "config" / "daily_config.yaml"
SAFETY_FILE = BASE / "config" / "login_safety.json"
PAUSE_FILE = BASE / "logs" / "PAUSED"
LOGIN_COOLDOWN_S = 24 * 60 * 60
_ATTEMPT_CONTEXT = threading.local()
_SDK_OBSERVERS = {}
_SDK_OBSERVERS_LOCK = threading.Lock()
_SDK_RISK_SEEN = False
_SAFETY_REASONS = {
    "risk": "检测到账号风险、登录频繁或要求修改密码，自动化已锁定；请先在官方游戏内手动处理。",
    "verification": "登录需要人工安全验证；请在官方游戏内手动处理。",
    "state-unavailable": "无法可靠读取登录安全状态，已停止自动登录；请检查本地配置文件。",
}


def _read_safety() -> dict:
    try:
        data = json.loads(SAFETY_FILE.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or type(data.get("blocked", False)) is not bool
                or (data.get("blocked") and not isinstance(data.get("reason", "risk"), str))
                or type(data.get("last_attempt", 0)) not in (int, float)
                or not 0 <= data.get("last_attempt", 0) < 10**12):
            raise ValueError("invalid safety state")
        attempts = data.get("attempts", {})
        if not isinstance(attempts, dict):
            raise ValueError("invalid attempt state")
        for entry in attempts.values():
            if (not isinstance(entry, dict) or type(entry.get("at", 0)) not in (int, float)
                    or not 0 <= entry.get("at", 0) < 10**12):
                raise ValueError("invalid attempt time")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError, TypeError):
        data = {"blocked": True, "reason": "state-unavailable"}
    # The risk marker is independent of the attempt-budget lock. A simultaneous
    # budget writer cannot erase a risk detection by saving an older JSON state.
    try:
        reason = SAFETY_FILE.with_suffix(".risk").read_text(encoding="utf-8").strip()
        data.update(blocked=True, reason=reason if reason in _SAFETY_REASONS else "risk")
    except FileNotFoundError:
        pass
    except OSError:
        data.update(blocked=True, reason="state-unavailable")
    return data


def _write_safety(data: dict) -> None:
    SAFETY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = SAFETY_FILE.with_suffix(".json.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, SAFETY_FILE)


def _load_login_policy():
    try:
        import yaml
        config = yaml.safe_load(_CFG_FILE.read_text(encoding="utf-8")) or {}
        return config if isinstance(config, dict) else None
    except FileNotFoundError:
        return {}
    except Exception:
        return None


def _explicit_login_opt_in() -> bool:
    config = _load_login_policy()
    if config is None:
        return False
    # An explicit UI setting always wins, including False. Environment overrides
    # are a compatibility path only when the saved setting is absent.
    if "auto_login" in config:
        return config["auto_login"] is True
    if ALLOW_PASSWORD_LOGIN:
        return True
    if os.environ.get("HOYO_ALLOW_AUTO_LOGIN", "").lower() in ("1", "true", "yes", "on"):
        return True
    scheduler = config.get("scheduler") or {}
    return isinstance(scheduler, dict) and scheduler.get("auto_login", False) is True


def start_sdk_observation(game: str, *, reset: bool = True) -> None:
    """Mark the log boundary before starting a game, including engine children."""
    from sdk_session import SDK_LOGS, SdkLogCursor
    if game not in SDK_LOGS:
        return
    with _SDK_OBSERVERS_LOCK:
        if reset or game not in _SDK_OBSERVERS:
            _SDK_OBSERVERS[game] = SdkLogCursor(SDK_LOGS[game])


def _sdk_risk_detected(*, drain: bool = False) -> bool:
    global _SDK_RISK_SEEN
    if _SDK_RISK_SEEN:
        return True
    with _SDK_OBSERVERS_LOCK:
        observers = list(_SDK_OBSERVERS.values())
    for observer in observers:
        for _ in range(64 if drain else 1):
            if observer.poll_risk():
                _SDK_RISK_SEEN = True
                block_password_login("risk")
                log.error("[login] 本次游戏 SDK 已明确返回账号安全风险（-3254），停止三游自动化；未追加密码提交")
                return True
            if not observer.pending_bytes:
                break
    return _SDK_RISK_SEEN


class SdkRiskWatch(threading.Thread):
    """Observe during blocking engine startup; UI actions also poll synchronously."""
    def __init__(self):
        super().__init__(name="sdk-risk-watch", daemon=True)
        self._stop_evt = threading.Event()

    def stop(self):
        self._stop_evt.set()

    def run(self):
        while not self._stop_evt.wait(0.5):
            if _sdk_risk_detected():
                return


def start_sdk_risk_watch():
    watcher = SdkRiskWatch()
    watcher.start()
    return watcher


def automation_block_reason(game: str = "") -> str:
    if PAUSE_FILE.exists():
        return "每日自动化已暂停；请先在配置中心查看暂停原因并手动处理。"
    if _sdk_risk_detected():
        return _SAFETY_REASONS["risk"]
    data = _read_safety()
    if data.get("blocked"):
        return _SAFETY_REASONS.get(data.get("reason"), _SAFETY_REASONS["risk"])
    return ""


def password_login_allowed(game: str = "") -> bool:
    if automation_block_reason(game) or not _explicit_login_opt_in():
        return False
    if game:
        config = _load_login_policy()
        if config is None:
            return False
        games = config.get("games") or {}
        if not isinstance(games, dict):
            return False
        settings = games.get(game) or {}
        if not isinstance(settings, dict) or settings.get("auto_login", True) is not True:
            return False
        entry = load_accounts().get(game) or {}
        if not isinstance(entry, dict) or entry.get("auto_login", True) is not True:
            return False
    return True


def _has_confirmed_receipt(data: dict) -> bool:
    if data.get("version") != 2 or data.get("last_outcome") != "success":
        return False
    game, token = data.get("last_game"), data.get("attempt_id")
    if game not in ("genshin", "starrail", "zzz") or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        return False
    entry = (data.get("attempts") or {}).get(game) or {}
    return (entry.get("attempt_id") == token and entry.get("at") == data.get("last_attempt")
            and entry.get("outcome") == "success" and entry.get("proof") == "positive-screen-confirmed")


def _budget_status(game: str = "", data=None, now=None):
    data = _read_safety() if data is None else data
    stamp = time.time() if now is None else now
    shared_until = data.get("last_attempt", 0) + LOGIN_COOLDOWN_S if data.get("last_attempt") else 0
    if shared_until > stamp and not _has_confirmed_receipt(data):
        return "shared", shared_until, "前一次密码提交失败或结果未确认，三游共同冷却24小时；不会自动重试。"
    attempts = data.get("attempts") or {}
    entry = attempts.get(game, {}) if game else {}
    until = entry.get("at", 0) + LOGIN_COOLDOWN_S if entry.get("at") else 0
    if until > stamp:
        return "game", until, "这款游戏过去24小时已尝试过一次密码登录，不会再次自动提交。"
    return "", 0, ""


def login_status(game: str = "") -> dict:
    data = _read_safety()
    blocked = bool(data.get("blocked"))
    paused = PAUSE_FILE.exists()
    configured = _explicit_login_opt_in()
    scope, next_at, budget_reason = _budget_status(game, data)
    reason = automation_block_reason(game)
    reason_code = "paused" if paused else "risk" if blocked else "ready"
    if blocked and data.get("reason") == "state-unavailable":
        reason_code = "state-unavailable"
    config = _load_login_policy() or {}
    games = config.get("games") or {}
    settings = games.get(game) or {} if isinstance(games, dict) else {}
    accounts = load_accounts() if game else {}
    account = accounts.get(game) or {}
    per_game = (not game or (isinstance(settings, dict) and settings.get("auto_login", True) is True
                            and isinstance(account, dict) and account.get("auto_login", True) is True))
    credentials = bool(isinstance(account, dict) and account.get("account") and account.get("password")) if game else None
    if not reason and not configured:
        reason_code, reason = "disabled", "自动密码登录尚未开启，可在账号页开启总开关。"
    elif not reason and not per_game:
        reason_code, reason = "game-disabled", "这款游戏的自动登录开关已关闭。"
    elif not reason and scope:
        reason_code, reason = "cooldown", budget_reason
    elif not reason and game and not credentials:
        reason_code, reason = "credentials-missing", "这款游戏尚未配置完整的账号密码。"
    effective = configured and per_game and not blocked and not paused and not scope and (credentials is not False)
    result = {"enabled": effective, "effective_enabled": effective,
              "configured_enabled": configured, "blocked": blocked, "paused": paused,
              "reason": reason, "reason_code": reason_code,
              "cooldown_active": bool(scope), "cooldown_scope": scope,
              "current_game": data.get("last_game", "") if data.get("last_game") in ("genshin", "starrail", "zzz") else "", "next_attempt_at": next_at,
              "per_game_enabled": per_game}
    if game:
        result.update(game=game, credentials_configured=credentials)
    return result


def read_login_policy() -> dict:
    return login_status()


def block_password_login(reason: str = "risk") -> bool:
    """Persist the risk even while another process owns the budget lock."""
    from instance_lock import InstanceLock
    safe_reason = reason if reason in _SAFETY_REASONS else "risk"
    temporary = None
    try:
        SAFETY_FILE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                         prefix="login_safety.risk.", suffix=".tmp",
                                         dir=SAFETY_FILE.parent) as stream:
            temporary = Path(stream.name)
            stream.write(safe_reason)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, SAFETY_FILE.with_suffix(".risk"))
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        log.error("[login] 无法保存登录风险标记；已停止本次登录")
        return False
    lock = InstanceLock(SAFETY_FILE.with_suffix(".json.lock"))
    try:
        acquired = lock.acquire()
    except OSError:
        acquired = False
    if not acquired:
        return True  # The independent marker already enforces the lock.
    try:
        data = _read_safety()
        data.update(blocked=True, reason=safe_reason, updated_at=time.time())
        _write_safety(data)
    except OSError:
        log.warning("[login] 风险标记已保存，详细状态暂无法写入")
    finally:
        lock.release()
    return True


def _reserve_login_attempt(game: str, account: str = "", now=None) -> str:
    """Reserve one game attempt; pending/failed attempts also occupy a shared budget."""
    from instance_lock import InstanceLock
    if game not in ("genshin", "starrail", "zzz"):
        return "未知游戏，已停止自动登录。"
    if automation_block_reason(game):
        return automation_block_reason(game)
    lock = InstanceLock(SAFETY_FILE.with_suffix(".json.lock"))
    try:
        acquired = lock.acquire()
    except OSError:
        acquired = False
    if not acquired:
        return "无法独占登录安全状态，已跳过本次尝试。"
    try:
        data = _read_safety()
        if data.get("blocked"):
            return _SAFETY_REASONS.get(data.get("reason"), _SAFETY_REASONS["risk"])
        stamp = time.time() if now is None else now
        scope, _until, reason = _budget_status(game, data, stamp)
        if scope:
            return reason
        token = uuid.uuid4().hex
        attempts = dict(data.get("attempts") or {})
        attempts[game] = {"at": stamp, "outcome": "pending", "attempt_id": token}
        data.update(version=2, last_attempt=stamp, last_game=game, last_outcome="pending",
                    attempt_id=token, attempts=attempts)
        _write_safety(data)
        _ATTEMPT_CONTEXT.token = token
        return ""
    except (OSError, ValueError, TypeError):
        return "无法保存登录次数，已停止本次自动登录。"
    finally:
        lock.release()


def _complete_login_attempt(game: str, token: str, success: bool, proof: str = "") -> bool:
    """Only a matching positive-screen receipt can release the shared budget."""
    from instance_lock import InstanceLock
    if success and proof != "positive-screen-confirmed":
        return False
    lock = InstanceLock(SAFETY_FILE.with_suffix(".json.lock"))
    try:
        if not lock.acquire():
            return False
        data = _read_safety()
        if (not token or data.get("attempt_id") != token or data.get("last_game") != game
                or (success and data.get("blocked"))):
            return False
        attempts = dict(data.get("attempts") or {})
        entry = dict(attempts.get(game) or {})
        if entry.get("attempt_id") != token:
            return False
        outcome = "success" if success else "failed"
        entry["outcome"] = outcome
        if success:
            entry["proof"] = proof
        attempts[game] = entry
        data.update(attempts=attempts, last_outcome=outcome)
        _write_safety(data)
        return True
    except (OSError, ValueError, TypeError):
        return False
    finally:
        lock.release()


def gate_msg(game: str = "") -> str:
    return login_status(game).get("reason") or "自动登录条件尚未满足，已停止本次输入。"


_gate_msg = gate_msg


# ---- 账号密码 ----------------------------------------------------------------
def load_accounts() -> dict:
    try:
        import yaml
        with open(ACCOUNTS_FILE, encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:  # noqa: BLE001
        log.warning("[login] 读取 %s 失败（%s），未加载账号", ACCOUNTS_FILE.name, type(e).__name__)
        return {}


def get_account(game: str):
    item = (load_accounts().get(game) or {})
    if not isinstance(item, dict) or item.get("auto_login", True) is not True:
        return None, None
    acc = str(item.get("account") or "").strip()
    pwd = str(item.get("password") or "")
    if acc and pwd:
        return acc, pwd
    return None, None


def _mask(text: str) -> str:
    text = str(text or "")
    if len(text) <= 4:
        return "*" * len(text)
    return text[:3] + "*" * (len(text) - 5) + text[-2:]


# ---- 同一款游戏只允许一个"正在登录"的执行体（2026-11-27） ----------------------
# 事故：10:44:07 与 10:44:08 两行「账号已填入」、10:44:12/13 又两行，
# 「点『进入游戏』提交登录（第 1/4 次）」也各打两遍 —— 三条链路同时往同一个
# 输入框里打字（start() 起的兜底线程、_repair_login() 新建的兜底线程、
# rescue_login() 自己），账号框最后变成 <redacted-account>，永远登不进去。
# 这里做两道闸：① 同一款游戏同一时刻只允许一个 try_login 在跑；
#             ② 每款游戏只留一个兜底线程，新建之前先把旧的停掉。
_LOGIN_LOCKS = {}
_LOGIN_LOCKS_GUARD = threading.Lock()
_WATCHERS = {}
_WATCH_LOCK = threading.Lock()


def _game_lock(game: str) -> threading.Lock:
    with _LOGIN_LOCKS_GUARD:
        lk = _LOGIN_LOCKS.get(game)
        if lk is None:
            lk = threading.Lock()
            _LOGIN_LOCKS[game] = lk
        return lk


def login_in_progress(game: str) -> bool:
    """现在有没有别的线程正在登录这款游戏。"""
    lk = _game_lock(game)
    if lk.acquire(blocking=False):
        lk.release()
        return False
    return True


def stop_watch(game: str) -> None:
    """停掉这款游戏之前挂着的登录兜底线程（新的要起来了，老的必须退场）。"""
    with _WATCH_LOCK:
        ev = _WATCHERS.pop(game, None)
    if ev is not None:
        try:
            ev.set()
            log.info("[login] 已停掉 %s 之前那个登录兜底线程（避免两个线程同时登录）", game)
        except Exception:  # noqa: BLE001
            pass


# ---- 窗口 --------------------------------------------------------------------
def _wait_usable_window(exe: str, hwnd: int = 0, timeout_s: float = 120):
    """等到一个【客户区能用】的游戏窗口，返回 (hwnd, rect)。

    2026-11-26 事故：崩铁 07:12:07 掉登录，三月七在「终止 → 重启」游戏，
    我们手里那个 hwnd 正在销毁（客户区 0×0）；try_login 只等 8 秒就报
    「窗口尺寸异常」，两次机会全丢，最后整轮空跑还被记成 ok=True。
    现在：① 等得更久；② 每一轮都重新找窗口 —— 重启之后的 hwnd 是个新的。
    """
    t_end = time.time() + max(1.0, timeout_s)
    cur = int(hwnd or 0)
    while True:
        if cur:
            rect = _client_rect(cur)
            if rect and rect[2] >= 320 and rect[3] >= 180:
                return cur, rect
        if exe:
            try:
                h2, _size = win_guard.find_window(exe)
            except Exception:   # noqa: BLE001
                h2 = 0
            if h2 and h2 != cur:
                rect = _client_rect(h2)
                if rect and rect[2] >= 320 and rect[3] >= 180:
                    return h2, rect
                cur = h2
        if time.time() >= t_end:
            return (int(hwnd or 0), None)
        time.sleep(0.5)


def _client_rect(hwnd):
    rect = wt.RECT()
    if not u.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    tl = wt.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(tl))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    return tl.x, tl.y, w, h


# 2026-11-19 实测的原文是「189*****80，欢迎进入游戏」（不是"欢迎回来"），
# 所以除了几个"欢迎…"句式，再认一条：带打码账号 + 「进入游戏」的那一行。
_WELCOME_WORDS = ("欢迎进入游戏", "欢迎回来", "歡迎回來", "欢迎回到", "欢迎登入",
                  "点击进入游戏画面")
_WELCOME_MASKED = ("*****", "＊＊＊＊＊", "****")
def _is_welcome(boxes) -> bool:
    """「189*****80，欢迎进入游戏」这种【已经登录成功】的过场页。

    2026-11-19 事故：崩铁这一页的按钮文字就是「进入游戏」，被 STRONG_HINTS 当成了登录框
    → 每 3 秒抢一次前台、跑一次 OCR、还要去填账号密码；三月七同时在截图识别，
    07:25:35 那一轮之后它就无声退出了（日志只到「窗口已切换到前台」）。"""
    for b in boxes:
        t = _txt(b)
        if any(w in t for w in _WELCOME_WORDS):
            return True
        if "进入游戏" in t and any(m in t for m in _WELCOME_MASKED):
            return True
    return False


def _foreground(hwnd, force: bool = True) -> bool:
    """把窗口真的提到前台，并【确认】成功。

    force=False：只承认"它本来就是前台"，绝不抢焦点（给周期性探测用，
    2026-11-19 起探测不再每 3 秒顶掉用户正在用的窗口）。

    2026-11-16 事故：崩铁那趟的"登录界面截图"其实截的是桌面 —— 三月七的黑窗口和浏览器
    盖在游戏上面。SetForegroundWindow 在后台进程里会被 Windows 的前台锁静默拒绝，于是
    ImageGrab 截到的是【压在最上面的别人的窗口】。所以这里改成：① 先试 Alt 键解锁
    （keybd_event ALT 是官方认可的前台借用方式）；② 每次都用 GetForegroundWindow 复核；
    ③ 拿不到就返回 False，让调用方跳过这一轮，绝不把别的窗口当游戏画面去 OCR。"""
    try:
        if u.GetForegroundWindow() == hwnd:
            return True
        if not force:
            return False
        u.ShowWindow(hwnd, 9)          # SW_RESTORE
        time.sleep(0.15)
        # ① 先好好要一次（不按键）—— 大多数情况这就够了
        u.SetForegroundWindow(hwnd)
        u.BringWindowToTop(hwnd)
        for _ in range(4):
            time.sleep(0.12)
            if u.GetForegroundWindow() == hwnd:
                return True
        # ② 还不行才用 Alt 解锁前台锁。★ 这是【全局合成按键】，只在真要填表这一刻按一次：
        #    2026-11-19 那次它每 3 秒按一次 ALT，07:25:36 之后三月七就无声退出了 ——
        #    合成 ALT 会激活别人窗口的菜单栏，绝不能再周期性发。
        u.keybd_event(0x12, 0, 0, 0)      # ALT down
        u.keybd_event(0x12, 0, 2, 0)      # ALT up
        time.sleep(0.12)
        u.SetForegroundWindow(hwnd)
        u.BringWindowToTop(hwnd)
        for _ in range(6):
            time.sleep(0.15)
            if u.GetForegroundWindow() == hwnd:
                return True
        return False
    except Exception:
        return False


def _virtual_screen():
    """整块桌面（含多显示器）的边界，用来把截图区域裁到屏幕里。"""
    try:
        left = u.GetSystemMetrics(76)    # SM_XVIRTUALSCREEN
        top = u.GetSystemMetrics(77)     # SM_YVIRTUALSCREEN
        w = u.GetSystemMetrics(78)       # SM_CXVIRTUALSCREEN
        h = u.GetSystemMetrics(79)       # SM_CYVIRTUALSCREEN
        if w > 0 and h > 0:
            return left, top, left + w, top + h
    except Exception:  # noqa: BLE001
        pass
    return None


def _grab(hwnd, path: Path, raise_: bool = True, tries: int = 3):
    """截客户区。拿不到前台就返回 None（宁可这轮不判断，也不要截错窗口）。

    raise_=False：周期性探测【绝不抢前台】—— 用户正在别的程序里时直接跳过这一轮。
    真正要填表时才 raise_=True（那一刻必须让游戏到前台才打得了字）。

    ★ 2026-11-23：以前 ImageGrab 会把 OSError("screen grab failed") 抛到上层，
      整条兜底线程当场结束 —— 当天 09:13:51 就是这么把"等登录结果"卡死在半路的。
      现在截图失败只算"这一轮看不清"：重试 3 次，还不行就返回 None。"""
    if not _foreground(hwnd, force=raise_):
        return None
    global _CUR_HWND
    _CUR_HWND = int(hwnd or 0)
    rect = _client_rect(hwnd)
    if not rect:
        return None
    from PIL import ImageGrab
    x, y, w, h = rect
    box = (x, y, x + w, y + h)
    vs = _virtual_screen()
    if vs:
        box = (max(box[0], vs[0]), max(box[1], vs[1]),
               min(box[2], vs[2]), min(box[3], vs[3]))
    if box[2] - box[0] <= 0 or box[3] - box[1] <= 0:
        return None
    for i in range(max(1, tries)):
        try:
            img = ImageGrab.grab(bbox=box, all_screens=True)
        except Exception as e:  # noqa: BLE001
            if i + 1 >= max(1, tries):
                log.warning("[login] 截图失败（%s），这一轮先跳过", e)
                return None
            time.sleep(0.5)
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            img.save(str(path))
        except Exception as e:  # noqa: BLE001
            log.warning("[login] 保存截图失败（%s）", e)
            return None
        return path
    return None


def _ocr_safe(ocr, shot):
    """OCR 失败只当"这一轮读不出来"，绝不让异常把兜底线程带走。"""
    if ocr is None or not shot:
        return []
    try:
        return ocr.run(shot) or []
    except Exception as e:  # noqa: BLE001
        log.warning("[login] OCR 失败（%s），这一轮先跳过", e)
        return []


# 最近一次截图/操作对应的游戏窗口；_click 每次点击前用它把前台再抢回来一次
_CUR_HWND = 0


def _remaining(deadline, fallback=0):
    return max(0.0, deadline - time.monotonic()) if deadline is not None else fallback


def _can_interact() -> bool:
    deadline = getattr(_ATTEMPT_CONTEXT, "deadline", None)
    game = getattr(_ATTEMPT_CONTEXT, "game", "")
    if deadline is not None and _remaining(deadline) <= 0:
        return False
    if game and getattr(_ATTEMPT_CONTEXT, "session_navigation", False):
        return not automation_block_reason(game)
    return not game or password_login_allowed(game)


def _click(x: int, y: int):
    if not _can_interact():
        return False
    if not _CUR_HWND or not _foreground(_CUR_HWND, force=True):
        return False
    if _window_at(x, y) != int(_CUR_HWND):
        return False
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    u.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.06)
    u.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.35)
    return True


def _window_at(x: int, y: int) -> int:
    """屏幕 (x,y) 上压着的是哪个根窗口。用来确认我们点的是游戏，不是别人的窗口。"""
    try:
        u.WindowFromPoint.argtypes = [wt.POINT]
        u.WindowFromPoint.restype = ctypes.c_void_p
        u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u.GetAncestor.restype = ctypes.c_void_p
        pt = wt.POINT(int(x), int(y))
        h = u.WindowFromPoint(pt)
        if not h:
            return 0
        root = u.GetAncestor(ctypes.c_void_p(h), 2)   # GA_ROOT
        return int(root or h)
    except Exception:  # noqa: BLE001
        return 0


def _click_window(hwnd, x, y, label: str = "") -> bool:
    if not _can_interact():
        return False
    if not hwnd or not _foreground(hwnd, force=True):
        return False
    time.sleep(0.12)
    if _window_at(x, y) != int(hwnd):
        log.warning("[login] 游戏未覆盖目标位置，已取消点击")
        return False
    return bool(_click(x, y))


def _frame_sig(path) -> str:
    """一张截图的粗略指纹：用来判断"点了之后画面有没有变"。"""
    try:
        from PIL import Image
        img = Image.open(str(path)).convert("L").resize((32, 18))
        return hashlib.sha1(img.tobytes()).hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return ""


def _paste(text: str):
    """Paste only while the captured game owns the foreground, restoring clipboard."""
    import pyperclip
    import pyautogui
    if (getattr(_ATTEMPT_CONTEXT, "session_navigation", False) or not _can_interact()
            or not _CUR_HWND or int(u.GetForegroundWindow() or 0) != int(_CUR_HWND)):
        return False
    try:
        old = pyperclip.paste()
    except Exception:
        old = ""
    try:
        pyperclip.copy(text)
        time.sleep(0.15)
        if not _can_interact() or int(u.GetForegroundWindow() or 0) != int(_CUR_HWND):
            return False
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.4)
        return True
    finally:
        try:
            pyperclip.copy(old)
        except Exception:
            pass


# ---- OCR ---------------------------------------------------------------------
OCR_TIMEOUT_S = 30


class Ocr:
    """常驻 ocr_helper 子进程（模型只加载一次，约 1~2 秒/次）。"""

    def __init__(self, deadline=None):
        self.proc = None
        self.deadline = deadline
        self._lock = threading.Lock()

    def _ensure(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        runtime = _resolve_ocr_python()
        if not runtime.exists():
            log.warning("[login] 找不到 OCR 解释器: %s", runtime)
            return False
        try:
            environment = os.environ.copy()
            environment["HOYO_ONEDRAGON_DIR"] = str(_ocr_install_dir())
            environment["PYTHONIOENCODING"] = "utf-8"
            self.proc = subprocess.Popen(
                [str(runtime), str(OCR_SCRIPT)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
                cwd=str(BASE), env=environment,
            )
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("[login] 启动 OCR 失败: %s", e)
            self.proc = None
            return False

    def run(self, img_path) -> list:
        with self._lock:
            if not self._ensure():
                return []
            process = self.proc
            response = queue.Queue(maxsize=1)

            def exchange():
                try:
                    process.stdin.write(json.dumps({"img": str(img_path)}) + "\n")
                    process.stdin.flush()
                    response.put(process.stdout.readline())
                except Exception:
                    response.put("")

            threading.Thread(target=exchange, name="login-ocr-read", daemon=True).start()
            try:
                timeout = min(OCR_TIMEOUT_S, _remaining(self.deadline, OCR_TIMEOUT_S))
                line = response.get(timeout=timeout)
                data = json.loads(line) if line.strip() else {}
            except (queue.Empty, ValueError, TypeError):
                log.warning("[login] OCR 超时或输出无效，已停止本轮识别")
                self.close()
                return []
            if not isinstance(data, dict) or not data.get("ok"):
                return []
            boxes = data.get("boxes") or []
            return boxes if isinstance(boxes, list) else []

    def close(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
        except Exception:
            pass
        self.proc = None


# ---- 文字匹配 ----------------------------------------------------------------
def _txt(box) -> str:
    return str(box.get("text") or "").replace(" ", "")


def _pick(boxes, include_any, exclude_any=(), min_score=0.5):
    out = []
    for b in boxes:
        if b.get("score", 0) < min_score:
            continue
        t = _txt(b)
        if not t:
            continue
        if include_any and not any(k in t for k in include_any):
            continue
        if exclude_any and any(k in t for k in exclude_any):
            continue
        out.append(b)
    return out


def _center(box):
    return (box["x1"] + box["x2"]) // 2, (box["y1"] + box["y2"]) // 2


def is_login_screen(boxes) -> bool:
    # Real form fields take priority over a promotional welcome string.
    if _pick(boxes, ("请输入密码", "输入密码", "请输入账号", "请输入帐号", "输入手机号", "手机号/邮箱", "邮箱/手机号"), min_score=0.3):
        return True
    # ★ 2026-11-19：「欢迎回来 / 进入游戏」是【登录成功之后】的过场页，不是登录框。
    #   崩铁这一页的按钮文字跟登录框的提交按钮一模一样，认错了就会一直去填表。
    if _is_welcome(boxes):
        return False
    strong = _pick(boxes, STRONG_HINTS)
    if strong:
        # ★ 2026-11-23：只凭一个「进入游戏」不能再算登录框 —— 登录成功后的过场页
        #   （"已进入游戏"之类）也会命中这个词。要求至少两条不同的登录特征，
        #   或者命中「输入手机号 / 输入密码 / 验证码」这类输入框占位文字。
        texts = [_txt(b) for b in strong]
        if len(set(texts)) >= 2:
            return True
        joined = " ".join(texts) + " " + " ".join(_txt(b) for b in boxes)
        if any(k in joined for k in ("输入", "手机号", "邮箱", "密码", "验证码")):
            return True
        # 表单填满之后占位文字就没了（账号是一串数字、密码是圆点），只剩「进入游戏」
        # + 这些附属元素。它们只出现在登录框上，据此保住"这是登录框"的判断。
        return any(k in joined for k in _LOGIN_ACCESSORIES)
    weak = {_txt(b) for b in _pick(boxes, WEAK_HINTS)}
    return len(weak) >= 2 and any("登录" in t for t in weak)


def _find_password_tab(boxes):
    """「账号密码登录 / 密码登录 / 账号登录」这种切换入口。"""
    # ★ 2026-11-17：崩铁的登录框默认停在【手机验证码】页，底部那个切换标签在 OCR 里
    #   就四个字「账号密码」（后面没有「登录」二字，截图 y=752 x=852 实测 score=1.00）。
    #   原来只认「账号密码登录」，于是永远匹配不到 → 报「没找到密码输入框」→ 掉登录后
    #   一次都没成功过。现在把短形式也认上。
    cands = _pick(boxes, ("账号密码登录", "帐号密码登录", "账号密码", "帐号密码",
                          "密码登录", "账号登录", "帐号登录"),
                  exclude_any=("请输入", "忘记", "验证码", "用户协议"))
    if not cands:
        return None
    cands.sort(key=lambda b: (b["y1"], b["x1"]))
    return cands[0]


_ACC_WORDS = ("请输入账号", "请输入帐号", "请输入手机", "请输入邮箱", "输入手机号",
              "手机号/邮箱", "邮箱/手机号", "手机号", "邮箱", "账号", "帐号")


def _find_account_field(boxes, pwd_box=None):
    """找账号输入框。

    2026-11-16 修：米游社登录框的占位提示是浅灰的「输入手机号/邮箱」，
    OCR 置信度常常只有 0.3~0.5，原来卡在 min_score=0.5 上，于是永远"没读到账号框"，
    走固定行高兜底又把点击位置算偏了一行，最后判定"账号没输进去"。
    现在放宽到 0.3，并且只在密码框【上方】挑（同一个对话框里账号框必在密码框上面）。"""
    cands = _pick(boxes, _ACC_WORDS,
                  exclude_any=("密码", "登录", "验证码", "忘记", "注册", "切换", "扫码",
                               "用户协议", "隐私政策"),
                  min_score=0.3)
    if pwd_box is not None:
        above = [b for b in cands if b["y2"] <= pwd_box["y1"] + 12]
        if above:
            cands = above
    if not cands:
        return None
    if pwd_box is not None:
        # 离密码框最近的那一行才是账号框
        cands.sort(key=lambda b: (abs(b["y2"] - pwd_box["y1"]), b["y1"]))
    else:
        cands.sort(key=lambda b: (b["y1"], b["x1"]))
    return cands[0]


def _guess_account_row(boxes, pwd_box):
    """推断账号框：取密码框正上方、最近的那一行文字；都没有才按实测间距推算。

    实测（原神 1920x1080 登录框）：账号框中心到密码框中心约 3 个字高，
    原来写的 1.7 个字高会把点点击落在两个框中间。"""
    h = max(20, pwd_box["y2"] - pwd_box["y1"])
    up = [b for b in boxes
          if b["y2"] <= pwd_box["y1"] + 6
          and (pwd_box["y1"] - b["y2"]) <= 3.4 * h
          and b["x2"] > pwd_box["x1"] - h and b["x1"] < pwd_box["x2"] + h]
    if up:
        return dict(min(up, key=lambda x: pwd_box["y1"] - x["y2"]))
    box = dict(pwd_box)
    box["y1"] = pwd_box["y1"] - int(h * 2.9)
    box["y2"] = pwd_box["y2"] - int(h * 2.9)
    return box


def _find_password_field(boxes):
    cands = _pick(boxes, ("请输入密码", "密码"),
                  exclude_any=("登录", "忘记", "验证码", "账号", "帐号", "注册", "修改", "重置", "找回"))
    if not cands:
        return None
    cands.sort(key=lambda b: (b["y1"], b["x1"]))
    return cands[0]


def _find_login_button(boxes, password_box=None):
    # 原神的提交按钮写的是「进入游戏」；崩铁/绝区零是「登录」/「登入」
    cands = _pick(boxes, ("进入游戏", "立即登录", "登录", "登入"),
                  exclude_any=("忘记", "验证码", "账号密码", "帐号密码", "密码登录", "账号登录",
                               "帐号登录", "注册", "切换", "其他", "退出",
                               "手机短信", "手机", "TapTap", "用户协议", "隐私政策", "扫码"))
    # 「进入游戏」优先（米游社登录框上同时有「手机短信/TapTap」，只有那一个宽按钮）
    cands.sort(key=lambda b: 0 if "进入游戏" in _txt(b) else 1)
    if not cands:
        return None
    # 按钮通常比标签更宽；再按离密码框近的优先
    def score(b):
        w = b["x2"] - b["x1"]
        h = max(1, b["y2"] - b["y1"])
        wide = 1 if w >= 2 * h else 0
        dist = 0
        if password_box is not None:
            _, cy = _center(b)
            _, py = _center(password_box)
            dist = abs(cy - py)
        # 「进入游戏」是米游社登录框里唯一的宽按钮，排最前
        is_enter = 0 if "进入游戏" in _txt(b) else 1
        return (is_enter, -wide, dist, b["y1"])
    cands.sort(key=score)
    return cands[0]


def _has_sms_prompt(boxes) -> bool:
    return bool(_pick(boxes, SMS_WORDS, exclude_any=("账号密码登录", "密码登录")))


RISK_WORDS = ("账号存在风险", "帐号存在风险", "账号风险", "帐号风险", "安全风险",
              "修改密码", "重置密码", "操作频繁", "尝试次数过多", "登录过于频繁",
              "账号被锁", "帐号被锁", "账号已锁", "帐号已锁", "异常登录")


def _risk_reason(boxes) -> str:
    text = "".join(_txt(box) for box in (boxes or [])).replace(" ", "")
    return "risk" if any(word in text for word in RISK_WORDS) else ""


def _handle_risk(boxes) -> str:
    reason = _risk_reason(boxes)
    if reason:
        block_password_login(reason)
        return _SAFETY_REASONS[reason]
    return ""


def _has_uid(boxes) -> bool:
    for box in boxes:
        if box.get("score", 0) >= 0.5 and re.search(r"\bUID[:：]?\d{6,}", _txt(box), flags=re.I):
            return True
    # OCR may split the label and the number; only combine adjacent boxes on
    # the same row, never an arbitrary account number elsewhere on screen.
    for label in boxes:
        if label.get("score", 0) < 0.5 or _txt(label).upper() not in ("UID", "UID:", "UID："):
            continue
        if not all(key in label for key in ("x1", "x2", "y1", "y2")):
            continue
        height = max(1, label["y2"] - label["y1"])
        for value in boxes:
            if (value.get("score", 0) >= 0.5 and re.fullmatch(r"\d{6,12}", _txt(value))
                    and all(key in value for key in ("x1", "x2", "y1", "y2"))
                    and _overlaps(label, value, pad=3)
                    and 0 <= value["x1"] - label["x2"] <= height * 3):
                return True
    return False


def _session_evidence(boxes) -> str:
    if not boxes:
        return ""
    texts = [_txt(box) for box in boxes if isinstance(box, dict) and box.get("score", 0) >= 0.5]
    joined = " ".join(texts)
    if (not texts or _risk_reason(boxes) or _has_error(boxes)
            or any(word in joined for word in ("请输入", "输入密码", "忘记密码", "账号密码", "帐号密码",
                                               "验证码", "用户协议", "隐私政策"))):
        return ""
    if _has_uid(boxes):
        return "uid"
    if any(word in joined for word in ("冒险等阶", "开拓等级", "绳网等级", "派蒙", "星际和平指南", "快捷手册")):
        return "world-hud"
    exact_entry = any(text in ("点击进入", "点击进入游戏", "点击任意位置", "点击任意位置继续", "开始游戏")
                      for text in texts)
    welcome = any(word in joined for word in _WELCOME_WORDS)
    masked_account = bool(re.search(r"\d{2,}[*＊]{3,}\d{2,}", joined))
    if welcome and (masked_account or exact_entry):
        return "welcome"
    if exact_entry:
        return "enter-game"
    return ""


def _blessing_visible(boxes):
    return "空月祝福" in "".join(_txt(b) for b in boxes if b.get("score", 0) >= .5)


def _blessing_button(boxes):
    # A UID is also visible behind the reward. Never click a purchase, renewal,
    # unlabelled background, or a login/verification dialog.
    if (not _has_uid(boxes) or is_login_screen(boxes) or _has_error(boxes) or _risk_reason(boxes)
            or _pick(boxes, ("购买", "续费", "支付", "充值", "验证码", "协议", "确认购买"))):
        return None
    return next((b for b in boxes if b.get("score", 0) >= .8
                 and _txt(b) in ("点击领取今日空月祝福奖励", "点击领取今日空月祝福")
                 and all(k in b for k in ("x1", "x2", "y1", "y2"))), None)


def _session_click(hwnd, button, game, deadline, label):
    rect = _client_rect(hwnd)
    if not rect or automation_block_reason(game) or _remaining(deadline) <= 0:
        return False
    x, y = _center(button)
    if not (0 <= x < rect[2] and 0 <= y < rect[3]):
        return False
    _ATTEMPT_CONTEXT.game, _ATTEMPT_CONTEXT.deadline = game, deadline
    _ATTEMPT_CONTEXT.session_navigation = True
    try:
        return _click_window(hwnd, rect[0] + x, rect[1] + y, label=label)
    finally:
        _ATTEMPT_CONTEXT.session_navigation = False
        _ATTEMPT_CONTEXT.game, _ATTEMPT_CONTEXT.deadline = "", None


def _world_evidence(boxes, game: str) -> bool:
    """Evidence the task engine can take over an authenticated game or menu."""
    evidence = _session_evidence(boxes)
    if not evidence or (game == "genshin" and _blessing_visible(boxes)):
        return False
    texts = [_txt(box) for box in boxes if isinstance(box, dict) and box.get("score", 0) >= 0.5]
    joined = " ".join(texts)
    if _is_welcome(boxes) or any(text in ("进入游戏", "点击进入", "点击进入游戏", "点击任意位置", "点击任意位置继续", "开始游戏") for text in texts):
        return False
    # UID is also visible inside authenticated menus such as Wish. The engines
    # already navigate those menus themselves. Requiring main-HUD vocabulary
    # here prevented their launch even though login had completed successfully.
    if evidence == "uid":
        return True
    hints = {
        "genshin": ("派蒙", "冒险等阶", "冒险等级", "任务", "背包", "角色", "元素视野", "队伍配置"),
        "starrail": ("开拓等级", "每日实训", "开拓力", "星际和平指南", "任务", "跃迁", "队伍"),
        "zzz": ("绳网等级", "快捷手册", "电量", "录像店", "街区", "代理人", "委托"),
    }.get(game, ())
    hits = sum(word in joined for word in hints)
    return hits >= 1 and evidence == "uid" or hits >= 2


def _open_session_menu(hwnd, game: str, deadline) -> bool:
    """One ESC may reveal a sparse world's menu; never confirm a quit dialog."""
    if automation_block_reason(game) or _remaining(deadline) <= 0:
        return False
    if not _foreground(hwnd, force=True):
        return False
    if automation_block_reason(game) or int(u.GetForegroundWindow() or 0) != int(hwnd):
        return False
    import pyautogui
    pyautogui.press("esc")
    return True


def _entry_button(boxes):
    if not _session_evidence(boxes):
        return None
    for box in boxes:
        if _txt(box) in ("进入游戏", "点击进入", "点击进入游戏", "点击任意位置", "点击任意位置继续", "开始游戏"):
            return box
    return None


def _network_error(boxes) -> str:
    if _pick(boxes, ("网络异常", "网络连接异常", "网络连接失败", "网络错误", "网络请求超时")):
        return NETWORK_MESSAGE
    return ""


def _has_error(boxes) -> str:
    # Never persist OCR text: it may contain an account number or form contents.
    network = _network_error(boxes)
    if network:
        return network
    if _pick(boxes, ERR_WORDS):
        return "登录出现错误，请在游戏内手动检查账号、密码或网络。"
    return ""


# ---- 主流程 ------------------------------------------------------------------
def _overlaps(a, b, pad: int = 6) -> bool:
    return not (a["y2"] + pad < b["y1"] or a["y1"] - pad > b["y2"])


def _find_typed(boxes, field_box, needle: str, pad: int = 6):
    """在指定输入框的纵向范围里找刚输入的内容。"""
    if not needle:
        return None
    needle = needle.replace(" ", "")
    for b in boxes:
        t = _txt(b)
        if needle in t and _overlaps(b, field_box, pad=pad):
            return b
    return None


def _digits_box(boxes, field_box, need: int = 4, pad: int = 6):
    for b in boxes:
        t = _txt(b)
        if sum(ch.isdigit() for ch in t) >= need and _overlaps(b, field_box, pad=pad):
            return b
    return None



def _placeholder_in(boxes, field_box, words):
    for b in boxes:
        t = _txt(b)
        if _overlaps(b, field_box) and any(w in t for w in words):
            return b
    return None


def _clear_field(ox: int, oy: int, box):
    """点进某个框、全选删除（清理落错框的内容）。"""
    import pyautogui
    cx, cy = _center(box)
    if not _click(ox + cx, oy + cy):
        return False
    time.sleep(0.25)
    pyautogui.hotkey("ctrl", "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    time.sleep(0.25)
    return True


def _account_ok(got: str, account: str) -> bool:
    got = str(got or "").replace(" ", "").casefold()
    account = str(account or "").replace(" ", "").casefold()
    if got == account and account:
        return True
    if "@" in account:
        return False
    digits = "".join(char for char in got if char.isdigit())
    expected = "".join(char for char in account if char.isdigit())
    if not expected:
        return False
    if "*" in got or "＊" in got:
        import re
        pattern = re.escape(got).replace(r"\*", ".").replace("＊", ".")
        return bool(re.fullmatch(pattern, account)) and len(digits) >= 4
    return False


def _fill_account(hwnd, ox, oy, acc_box, account, ocr, game, tag, attempts: int = 3):
    """填账号并复核。返回 (ok, boxes, acc_box)。

    2026-11-16 修：复核原来用 pad=6 的严格重叠。账号框如果是"推断"出来的（没有占位文字
    可读），点进去其实是对的，但输入后的数字行与推断框差了 30~40 px，于是被判"没输进去"，
    还把已经填好的内容清掉重来三次。现在：① 容差放宽到 40px；② 只清"明显跑到别的行"的内容；
    ③ 第二次改用逐字输入（有些框不吃 Ctrl+V）。"""
    needle = account[-6:]
    boxes = []
    import pyautogui
    for i in range(1, attempts + 1):
        cx, cy = _center(acc_box)
        if not _click_window(hwnd, ox + cx, oy + cy, label="账号输入框"):
            return False, boxes, acc_box
        time.sleep(0.4)
        # ★ 2026-11-27：每次填之前【先清空】。以前只在"数字明显跑到别的行"时才清，
        #   结果两个线程各输一遍留下的 <redacted-account> 被当成"填好了"，
        #   谁都没有去纠正它。
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.1)
        pyautogui.press("delete")
        time.sleep(0.15)
        if i == 1:
            if not _paste(account):
                return False, boxes, acc_box
        else:
            if int(u.GetForegroundWindow() or 0) != int(hwnd):
                return False, boxes, acc_box
            pyautogui.write(account, interval=0.03)
        time.sleep(1.1)
        shot = SHOT_DIR / ("%s_%s_acc%d.png" % (game, tag, i))
        if not _grab(hwnd, shot):
            continue
        boxes = ocr.run(shot)
        hit = (_find_typed(boxes, acc_box, needle, pad=40)
               or _digits_box(boxes, acc_box, 4, pad=40))
        if hit is not None:
            got = _txt(hit).replace(" ", "")
            if _account_ok(got, account):
                return True, boxes, acc_box
            log.warning("[login] 账号框内容未通过复核，已停止使用该内容")
            _clear_field(ox, oy, hit)
            time.sleep(0.3)
            continue
        # 数字跑到明显别的行（离账号框 40px 以上）才清，避免把填对的内容删掉
        for b in _pick(boxes, (needle,), min_score=0.25):
            if not _overlaps(b, acc_box, pad=40):
                log.warning("[login] 账号落到别的输入框了，清掉重来")
                _clear_field(ox, oy, b)
                break
    return False, boxes, acc_box


def _fill_password(hwnd, ox, oy, pwd_box, password, ocr, game, tag, attempts: int = 1):
    """A missing/empty OCR result is not evidence that password entry succeeded."""
    cx, cy = _center(pwd_box)
    if not _click_window(hwnd, ox + cx, oy + cy, label="密码输入框"):
        return False, []
    if not _clear_field(ox, oy, pwd_box):
        return False, []
    if not _paste(password):
        return False, []
    time.sleep(1.0)
    shot = SHOT_DIR / ("%s_%s_pwd.png" % (game, tag))
    if not _grab(hwnd, shot):
        return False, []
    boxes = ocr.run(shot)
    if not boxes or _handle_risk(boxes):
        return False, boxes or []
    return bool(is_login_screen(boxes)
                and _placeholder_in(boxes, pwd_box, ("请输入密码",)) is None), boxes


def _gold_count(shot, box, h: int) -> int:
    """数一下协议行左侧那个圆里有多少"金色"像素。

    已勾选 = 金色实心圆 + 白勾（截图实测），未勾选 = 浅灰空心圈。
    所以"点完是不是真的勾上了"可以直接用颜色判定，不靠猜。"""
    try:
        from PIL import Image
        im = Image.open(str(shot)).convert("RGB")
    except Exception:
        return -1
    # ★ 2026-11-20：原来框取到 x1 右侧 2.2 个字高，正好把《用户协议》那条橙色链接
    #   也算进来；协议页（白底正文）在那块区域也能凑够 20 个"金色"像素 → 误判"已经勾上了"。
    #   现在只数圆圈左右一小块：已勾 213、未勾 0、协议页 9（阈值 20 能分开）。
    cy = (box["y1"] + box["y2"]) // 2
    x1 = max(0, box["x1"] - int(1.2 * h))
    x2 = min(im.width, box["x1"] + int(1.3 * h))
    y1 = max(0, cy - int(0.6 * h))
    y2 = min(im.height, cy + int(0.6 * h))
    n = 0
    for y in range(y1, y2):
        for x in range(x1, x2):
            r, g, b = im.getpixel((x, y))
            if r >= 185 and 115 <= g <= 220 and b <= 135:
                n += 1
    return n


# ---- 协议页：点了《用户协议》链接会全屏打开一个网页 ----------------------
# ★ 2026-11-20 事故：勾选协议时先点了【文字中心】，那是《用户协议》超链接 ——
#   一点就全屏打开协议网页，游戏卡在这一页两分钟，我们又把"登录框看不见了"
#   当成"登录成功"。协议页本身没有登录框，必须能识别、能退出来。
_PROTO_WORDS = ("用户协议", "隐私政策", "服务协议", "条款", "协议", "生效", "更新日期")


def _is_protocol_page(boxes, width: int = 0) -> bool:
    """认「用户协议/隐私政策」那种全屏网页。"""
    if not boxes:
        return False
    if _pick(boxes, ("进入游戏", "验证码", "输入密码", "请输入密码", "忘记密码"), min_score=0.4):
        return False
    if is_login_screen(boxes):
        return False
    joined = "".join(_txt(b) for b in boxes)
    if len(joined) < 80:
        return False
    hits = sum(1 for k in _PROTO_WORDS if k in joined)
    if hits < 2:
        return False
    if width:
        wide = [b for b in boxes if (b["x2"] - b["x1"]) > 0.5 * width]
        return len(wide) >= 3
    return len(boxes) >= 6


def _close_protocol(hwnd, ox: int, oy: int, ocr=None, uniq: str = "") -> bool:
    """把协议页退掉：先按 ESC（游戏自己提示"按ESC后重试"），不行再点左上角的 ✕。"""
    import pyautogui  # noqa: PLC0415

    rect = _client_rect(hwnd) or (0, 0, 0, 0)
    w = rect[2]
    h = rect[3]
    for attempt in (1, 2):
        if not _foreground(hwnd, force=True):
            return False
        pyautogui.press("esc")
        time.sleep(1.0)
        shot = SHOT_DIR / ("%s_%s_proto_esc%d.png" % ("login", uniq, attempt))
        if not _grab(hwnd, shot):
            return False
        if ocr is None:
            return True
        boxes = ocr.run(shot)
        if not _is_protocol_page(boxes, w):
            log.info("[login] 协议页已用 ESC 退出")
            return True
        if w and h:
            x = ox + int(w * 0.035)
            y = oy + int(h * 0.030)
            log.info("[login] ESC 没退出协议页，改点左上角关闭（%d,%d）", x, y)
            _click(x, y)
            time.sleep(1.0)
            shot2 = SHOT_DIR / ("%s_%s_protox%d.png" % ("login", uniq, attempt))
            if _grab(hwnd, shot2):
                if not _is_protocol_page(ocr.run(shot2), w):
                    log.info("[login] 协议页已关闭")
                    return True
    log.warning("[login] 协议页关不掉（已存截图 %s）", SHOT_DIR)
    return False


# 圆圈中心相对"文字框左边 x1"的偏移（单位：字高）。
# 2026-11-20 用真实截图量过：崩铁 x1=682 圆圈中心 696（0.56h），原神 x1=684 圆圈中心 695（0.55h）。
# 全部候选都 < +1.0h：离《用户协议》链接（≥1.5h）还有距离，再怎么错也点不到链接上。
_AGREE_X_STEPS = (0.55, 0.35, 0.75, 0.15, -0.15)


def _tick_agreement(hwnd, ox: int, oy: int, boxes, shot, uniq: str = "", ocr=None):
    """勾选『同意《用户协议》和《隐私政策》』，并回头验证真的勾上了。

    ★ 2026-11-20：只点文字左边那个圆圈，【绝不点文字】—— 文字是超链接。
      点完立刻用金色像素复核；万一还是点开了，识别到协议页就退出来再继续。"""
    agree = _pick(boxes, ("同意",), exclude_any=("已同意", "不同意"), min_score=0.25)
    if not agree:
        log.warning("[login] 没找到『同意《用户协议》』那一行，跳过勾选")
        return False
    box = agree[0]
    h = max(12, box["y2"] - box["y1"])
    cy = (box["y1"] + box["y2"]) // 2
    if _gold_count(shot, box, h) >= 20:
        log.info("[login] 『%s』已经勾上了", _txt(box)[:18])
        return True
    rect = _client_rect(hwnd) or (0, 0, 0, 0)
    w = rect[2]
    deadline = time.time() + 12
    for i, k in enumerate(_AGREE_X_STEPS):
        if time.time() > deadline:
            break
        tx = box["x1"] + int(k * h)
        log.info("[login] 勾选『%s』（点圆圈第 %d 次，屏幕 %d,%d，不点文字）",
                 _txt(box)[:18], i + 1, ox + tx, oy + cy)
        _click(ox + tx, oy + cy)
        time.sleep(0.6)
        shot2 = SHOT_DIR / ("%s_agree%s_%d.png" % ("login", uniq, i + 1))
        if not _grab(hwnd, shot2):
            continue
        if _gold_count(shot2, box, h) >= 20:
            log.info("[login] 协议已勾上")
            return True
        if ocr is not None and _is_protocol_page(ocr.run(shot2), w):
            log.warning("[login] 点到协议链接、页面被点开了 → 退出协议页再继续")
            if _close_protocol(hwnd, ox, oy, ocr, uniq):
                continue
            return False
    log.warning("[login] 协议勾选状态未确认，停止提交")
    return False


def _submit_login(hwnd, ox, oy, boxes, pwd_field, ocr, tag, game: str,
                  account: str = "", tries: int = 1, refill=None) -> bool:
    """Submit at most once. An unchanged frame never authorizes another request."""
    if not password_login_allowed(game) or _handle_risk(boxes) or _network_error(boxes):
        return False
    button = _find_login_button(boxes, pwd_field)
    if button is None:
        log.warning("[login] 没有可确认的登录按钮，已停止（不使用回车兜底）")
        return False
    cx, cy = _center(button)
    if not password_login_allowed(game) or not _can_interact():
        return False
    log.info("[login] 提交一次登录（结果不确定也不会重试）")
    return bool(_click_window(hwnd, ox + cx, oy + cy, label="登录"))


def _try_login(hwnd, game: str, account: str, password: str, ocr: "Ocr",
               shot_tag: str = "", max_wait_s: int = 150,
               exe: str = "", window_wait_s: float = 120, deadline=None):
    """在已经确认是登录界面的窗口上，走一遍账号密码登录。返回 (ok, message)。

    每一步都回读屏幕确认，任何一步对不上就停手：宁可不登录，也不乱输密码。

    ※ 不要直接调它，用下面的 try_login（带"同款游戏串行"的锁）。
    """
    deadline = deadline if deadline is not None else time.monotonic() + max_wait_s
    if _remaining(deadline) <= 0:
        return False, "自动登录总时限已用完"
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    tag = shot_tag or time.strftime("%Y%m%d-%H%M%S")
    rect = _client_rect(hwnd)
    if not rect:
        # 游戏刚起来 / 正在被引擎重启时客户区会一直是 0×0。
        # 2026-11-23：只等 8 秒就放弃了；2026-11-26：三月七正在「终止 → 重启」，
        # 我们手里那个 hwnd 已经销毁、新的还没建好 —— 两次尝试全废，整轮空跑。
        # 现在等得更久，而且每一轮都【重新找窗口】（重启后的 hwnd 是新的）。
        hwnd2, rect = _wait_usable_window(exe, hwnd, timeout_s=min(window_wait_s, _remaining(deadline)))
        if hwnd2:
            hwnd = hwnd2
    if not rect:
        return False, "窗口尺寸异常（等了 %d 秒也没有可用的客户区）" % int(window_wait_s)
    ox, oy = rect[0], rect[1]

    def screen(box):
        x, y = _center(box)
        return ox + x, oy + y

    width = rect[2]          # rect = (x, y, 宽, 高)

    shot = SHOT_DIR / ("%s_%s_0.png" % (game, tag))
    if not _grab(hwnd, shot):
        return False, "截不到窗口"
    boxes = ocr.run(shot)
    if not boxes:
        return False, "OCR 没读出文字"
    risk = _handle_risk(boxes)
    if risk:
        return False, risk
    network = _network_error(boxes)
    if network:
        return False, network

    # 0) 上一轮要是不小心把协议页点开了，先退出来，别在协议页上乱点
    if _is_protocol_page(boxes, width):
        log.warning("[login] 画面停在协议页，先关掉它")
        if _close_protocol(hwnd, ox, oy, ocr, tag):
            _grab(hwnd, shot)
            boxes = ocr.run(shot) or boxes

    if not is_login_screen(boxes):
        return False, "画面不是可确认的登录表单，已停止自动输入"

    # 1) 验证码登录页 → 先切到「账号密码登录」
    pwd_field = _find_password_field(boxes)
    if pwd_field is None:
        tab = _find_password_tab(boxes)
        if tab is not None:
            log.info("[login] 点「%s」切到账号密码登录", _txt(tab))
            if not _click_window(hwnd, *screen(tab), label="密码登录标签"):
                return False, "游戏未在前台，已停止自动输入"
            time.sleep(1.5)
            shot = SHOT_DIR / ("%s_%s_1.png" % (game, tag))
            _grab(hwnd, shot)
            boxes = ocr.run(shot)
            pwd_field = _find_password_field(boxes)
    risk = _handle_risk(boxes)
    if risk:
        return False, risk
    network = _network_error(boxes)
    if network:
        return False, network
    if pwd_field is None:
        return False, "没找到密码输入框（画面可能不是登录界面）"

    # 2) 账号框（找不到就按密码框的相对位置推断）
    acc_field = _find_account_field(boxes, pwd_field)
    if acc_field is None:
        acc_field = _guess_account_row(boxes, pwd_field)
        log.info("[login] 没读到账号框，按密码框上方最近一行推断位置")

    if acc_field is None or _overlaps(acc_field, pwd_field):
        return False, "账号输入框位置不明确，已停止自动输入"
    if not password_login_allowed(game) or _remaining(deadline) <= 0:
        return False, gate_msg(game)
    reason = _reserve_login_attempt(game, account)
    if reason:
        return False, reason
    ok, boxes, acc_field = _fill_account(hwnd, ox, oy, acc_field, account, ocr, game, tag)
    if not ok:
        return False, "账号没输进去（复核失败，不输入密码）"
    log.info("[login] 账号已填入: %s", _mask(account))

    # 3) 密码框
    pwd_field = _find_password_field(boxes) or pwd_field
    ok, boxes = _fill_password(hwnd, ox, oy, pwd_field, password, ocr, game, tag)
    if not ok:
        return False, "密码没输进去（复核失败，不点登录）"

    # 3.5) 米游社登录框要先勾『同意《用户协议》』，否则「进入游戏」点了没反应
    shot_ag = SHOT_DIR / ("%s_%s_agree.png" % (game, tag))
    if _grab(hwnd, shot_ag):
        boxes_ag = ocr.run(shot_ag)
        if boxes_ag:
            boxes = boxes_ag
        agreement = _pick(boxes, ("同意",), exclude_any=("已同意", "不同意"), min_score=0.25)
        if agreement and not _tick_agreement(hwnd, ox, oy, boxes, shot_ag, uniq=tag, ocr=ocr):
            return False, "用户协议勾选状态未确认，已停止（不提交密码）"
    else:
        log.warning("[login] 截不到窗口，跳过协议勾选")

    # Exactly one submission. The process-wide budget was persisted before entry.
    if _handle_risk(boxes):
        return False, gate_msg(game)
    network = _network_error(boxes)
    if network:
        return False, network
    if not _submit_login(hwnd, ox, oy, boxes, pwd_field, ocr, tag, game, account=account):
        return False, "未能确认登录按钮已点击，已停止；请手动处理（不重试）"

    # 5) 等结果 —— 登录框消失 ≠ 登录成功（可能只是协议页顶在最前面）
    #    ★ 2026-11-20 实测：07:25:31 提交时画面正停在协议页，07:25:40 就"看不见登录框了"，
    #      于是被判成"登录成功"，游戏在协议页上干等了两分钟。现在要求：
    #      连续两次都不是登录框、也不是协议页，才算成功。
    clean = 0
    grab_fail = 0
    while time.monotonic() < deadline:
        if automation_block_reason(game) or not _explicit_login_opt_in():
            return False, gate_msg(game)
        time.sleep(min(2.0, _remaining(deadline)))
        shot = SHOT_DIR / ("%s_%s_wait.png" % (game, tag))
        if not _grab(hwnd, shot):
            clean = 0
            # 以前这里直接 return "等待过程中窗口消失"；现在截不到只是"看不清"，
            # 连续 6 次（约 18 秒）都截不到才放弃。
            grab_fail += 1
            if grab_fail >= 6:
                return False, "连续 %d 次截不到窗口（窗口没了 / 分辨率变了）" % grab_fail
            continue
        grab_fail = 0
        boxes_w = _ocr_safe(ocr, shot)
        if not boxes_w:
            clean = 0
            continue
        if _is_protocol_page(boxes_w, width):
            log.warning("[login] 提交后又冒出协议页 → 先关掉它再继续等")
            _close_protocol(hwnd, ox, oy, ocr, tag)
            clean = 0
            continue
        risk = _handle_risk(boxes_w)
        if risk:
            return False, risk
        if _has_sms_prompt(boxes_w):
            return False, "需要手机验证码（按要求不做），请手动登录一次"
        err = _has_error(boxes_w)
        if err:
            return False, "登录失败: %s" % err
        if is_login_screen(boxes_w):
            clean = 0
            continue
        if not _session_evidence(boxes_w):
            clean = 0
            continue
        clean += 1
        if clean >= 3:
            _ATTEMPT_CONTEXT.proof = "positive-screen-confirmed"
            return True, "登录已确认（连续三次看到明确的游戏会话画面），继续每日任务"
    return False, "等了 %d 秒登录界面还在" % max_wait_s


def try_login(hwnd, game: str, account: str, password: str, ocr: "Ocr",
              shot_tag: str = "", max_wait_s: int = 150,
              exe: str = "", window_wait_s: float = 120, deadline=None):
    if not password_login_allowed(game):
        return False, gate_msg(game)
    lock = _game_lock(game)
    if not lock.acquire(blocking=False):
        return False, "已有另一个线程在登录，跳过"
    phase_end = time.monotonic() + max_wait_s
    deadline = min(deadline, phase_end) if deadline is not None else phase_end
    prior_ocr_deadline = getattr(ocr, "deadline", None)
    ocr.deadline = deadline
    _ATTEMPT_CONTEXT.token = ""
    _ATTEMPT_CONTEXT.proof = ""
    _ATTEMPT_CONTEXT.game = game
    _ATTEMPT_CONTEXT.deadline = deadline
    ok, message = False, "自动登录未完成，已停止本次尝试"
    try:
        ok, message = _try_login(hwnd, game, account, password, ocr, shot_tag=shot_tag,
                                 max_wait_s=max_wait_s, exe=exe, window_wait_s=window_wait_s,
                                 deadline=deadline)
        if ok and getattr(_ATTEMPT_CONTEXT, "proof", "") != "positive-screen-confirmed":
            ok, message = False, "登录结果缺少连续正向画面确认，已保留冷却且停止运行"
        return ok, message
    finally:
        token = getattr(_ATTEMPT_CONTEXT, "token", "")
        if token:
            # An exception, timeout or an unproven True result keeps the shared
            # budget occupied. Failed state writes are conservative as well.
            _complete_login_attempt(game, token, success=bool(ok),
                                    proof=getattr(_ATTEMPT_CONTEXT, "proof", ""))
        _ATTEMPT_CONTEXT.token = ""
        _ATTEMPT_CONTEXT.proof = ""
        _ATTEMPT_CONTEXT.game = ""
        _ATTEMPT_CONTEXT.deadline = None
        ocr.deadline = prior_ocr_deadline
        lock.release()


def login_once(game: str, exe: str, tag: str = "", max_wait_s: int = 150):
    """Use the current game window once; never open or close a game here."""
    start_sdk_observation(game, reset=False)
    if not password_login_allowed(game):
        return False, gate_msg(game)
    deadline = time.monotonic() + max_wait_s
    hwnd, _size = win_guard.find_window(exe)
    if not hwnd:
        return False, "没有可用的游戏窗口"
    ocr = Ocr(deadline=deadline)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        shot = SHOT_DIR / ("%s_%s_probe.png" % (game, tag or time.strftime("%Y%m%d-%H%M%S")))
        if not _grab(hwnd, shot):
            return False, "截不到游戏窗口"
        boxes = ocr.run(shot)
        risk = _handle_risk(boxes)
        if risk:
            return False, risk
        network = _network_error(boxes)
        if network:
            return False, network
        if not is_login_screen(boxes):
            return False, "当前画面不是明确的登录表单；未输入或提交密码"
        account, password = get_account(game)
        if not account:
            return False, "尚未配置这款游戏的完整账号密码"
        return try_login(hwnd, game, account, password, ocr, shot_tag=tag,
                         max_wait_s=max_wait_s, exe=exe,
                         window_wait_s=min(120, _remaining(deadline)), deadline=deadline)
    finally:
        ocr.close()


def _login_form_not_ready(message: str) -> bool:
    """try_login 的失败是否只是画面还没渲染好（没有输入/提交过密码）。"""
    return any(marker in (message or "") for marker in (
        "没找到密码输入框", "画面不是可确认的登录表单", "OCR 没读出文字", "截不到窗口"))


def ensure_session(game: str, exe: str, launch_cmd=None, cwd=None,
                   wait_window_s: int = 240, login_wait_s: int = 180, timeout_s=None):
    """Launch at most once, keep that game alive, and hand its confirmed session on.

    Existing token login gets priority and consumes no password budget. There is
    no game close/relaunch, registry repair or separate after-run login here.
    """
    start_sdk_observation(game, reset=False)
    if automation_block_reason(game):
        return False, automation_block_reason(game)
    if not _ocr_ready():
        return False, "缺少会话识别运行环境或模型；请在工具中心安装/修复一条龙，或设置 HOYO_ONEDRAGON_DIR 指向完整安装"
    total = float(timeout_s) if timeout_s is not None else wait_window_s + login_wait_s
    if total <= 0:
        return False, "本款游戏总时限已用完"
    preparation_budget = min(total, max(0.0, float(wait_window_s)) + max(0.0, float(login_wait_s)))
    if preparation_budget <= 0:
        return False, "游戏启动准备时限已用完"
    started_at = time.monotonic()
    deadline = started_at + preparation_budget
    import game_proc
    if not game_proc.running(exe):
        command = list(launch_cmd or [])
        if not command:
            return False, "没有游戏启动命令"
        if automation_block_reason(game):
            return False, automation_block_reason(game)
        try:
            subprocess.Popen(command, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL, env=game_env(),
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            return False, "游戏启动失败（%s）" % type(error).__name__
    hwnd, _rect = _wait_usable_window(exe, timeout_s=min(wait_window_s, _remaining(deadline)))
    if not hwnd:
        return False, "未在时限内获得可用游戏窗口"
    ocr = Ocr(deadline=deadline)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    clean = 0
    world_clean = 0
    login_since = None
    last_form = None
    blessing_since = None
    blessing_frames = 0
    blessing_clicked = False
    login_tried = False
    entry_clicks = 0
    last_entry_click = -100.0
    last_progress = -100.0
    log.info("[session] %s 已获得游戏窗口；启动准备最多 %.0f 秒，识别已登录画面后启动自动工具",
             game, preparation_budget)
    try:
        while _remaining(deadline) > 0:
            if automation_block_reason(game):
                return False, automation_block_reason(game)
            shot = SHOT_DIR / ("%s_session_probe.png" % game)
            if not _grab(hwnd, shot):
                clean = world_clean = 0
                blessing_frames = 0
                # Unity can replace its initial warning/splash window. A stale
                # HWND must never hold the whole daily run at the first frame.
                replacement, rect = _wait_usable_window(exe, timeout_s=min(2, _remaining(deadline)))
                if replacement and rect:
                    if replacement != hwnd:
                        log.info("[session] %s 游戏窗口已更换，重新绑定后继续检查", game)
                        login_since = last_form = None
                    hwnd = replacement
                elif not game_proc.running(exe):
                    if sdk_needs_password(game):
                        return False, "游戏已退出，SDK 日志中有登录页记录，未确认登录结果。没有重新拉起游戏或追加登录"
                    return False, "游戏已退出，已结束启动准备；没有重新拉起游戏或追加登录"
                if time.monotonic() - last_progress >= 15:
                    last_progress = time.monotonic()
                    log.info("[session] %s 暂未取得有效游戏画面，正在重新查找窗口；启动准备剩余 %.0f 秒",
                             game, _remaining(deadline))
                time.sleep(min(1.0, _remaining(deadline)))
                continue
            boxes = ocr.run(shot)
            risk = _handle_risk(boxes)
            if risk:
                return False, risk
            network = _network_error(boxes)
            if network:
                return False, network
            if game == "genshin" and _blessing_visible(boxes):
                clean = world_clean = 0
                login_since = last_form = None
                if blessing_since is None:
                    blessing_since = time.monotonic()
                button = _blessing_button(boxes)
                blessing_frames = blessing_frames + 1 if button else 0
                if not blessing_clicked and blessing_frames >= 2:
                    if not _session_click(hwnd, button, game, deadline, "领取今日空月祝福"):
                        return False, "未能安全点击空月祝福奖励，请检查游戏前台窗口"
                    blessing_clicked = True
                    log.info("[session] 已点击今日空月祝福领取提示，等待奖励画面退出")
                if time.monotonic() - blessing_since >= 30:
                    return False, "空月祝福页面未消失，已停止接管，请在游戏中确认奖励"
                time.sleep(min(2, _remaining(deadline)))
                continue
            blessing_frames = 0
            world_clean = world_clean + 1 if _world_evidence(boxes, game) else 0
            if world_clean >= 3:
                log.info("[session] %s 已连续确认现有登录会话，交给自动工具继续处理游戏与菜单", game)
                return True, "已连续三次确认可接管的已登录画面；保持同一游戏进程并启动自动工具"
            clean = clean + 1 if _session_evidence(boxes) else 0
            button = _entry_button(boxes)
            if clean >= 3 and button is not None and entry_clicks < 2 and time.monotonic() - last_entry_click >= 10:
                # This is a confirmed authenticated title page, not a password
                # form. These two bounded game-entry clicks never resubmit it.
                if _session_click(hwnd, button, game, deadline, "进入游戏主界面"):
                    entry_clicks += 1
                    last_entry_click = time.monotonic()
                    clean = 0
            if is_login_screen(boxes):
                now = time.monotonic()
                if last_form is None or now - last_form > 8:
                    login_since = now
                last_form = now
                if now - login_since >= 20:
                    if not password_login_allowed(game):
                        return False, "已有登录未能恢复；未启用自动密码登录，请在官方游戏内手动登录一次"
                    if login_tried:
                        return False, "登录表单再次出现，已停止（不会追加密码提交）"
                    scope, _until, cooldown = _budget_status(game)
                    if scope:
                        return False, cooldown
                    account, password = get_account(game)
                    if not account:
                        return False, "尚未配置这款游戏的完整账号密码"
                    ok, message = try_login(hwnd, game, account, password, ocr,
                                            max_wait_s=min(login_wait_s, _remaining(deadline)), exe=exe,
                                            window_wait_s=min(120, _remaining(deadline)), deadline=deadline)
                    if ok:
                        login_tried = True
                        login_since = last_form = None
                        clean = 0
                    elif _login_form_not_ready(message) and _remaining(deadline) > 5:
                        # 2026-12-15：登录弹窗还在淡入/网页样式没加载完，OCR 读不到
                        # 密码框。此时没有输入或提交任何东西，等下一帧再试，不要立刻判死。
                        log.warning("[login] %s 登录界面还没渲染好（%s），继续等待画面加载…", game, message)
                        login_since = last_form = time.monotonic()
                    else:
                        login_tried = True
                        return False, message
            elif clean or _has_error(boxes) or (last_form is not None and time.monotonic() - last_form > 8):
                # A single OCR miss must not indefinitely postpone the fallback.
                # An authenticated screen or a real error invalidates it immediately.
                login_since = last_form = None
            if time.monotonic() - last_progress >= 15:
                last_progress = time.monotonic()
                state = "等待已有会话进入游戏" if clean else ("等待登录界面处理" if login_since is not None else "等待启动提示或画面识别")
                log.info("[session] %s %s；启动准备已用 %.0f 秒，剩余 %.0f 秒",
                         game, state, time.monotonic() - started_at, _remaining(deadline))
            time.sleep(min(2.0, _remaining(deadline)))
        return False, "未在 %.0f 秒启动准备时限内确认可接管的登录画面；请检查游戏窗口/启动提示。没有重新启动或追加密码提交" % preparation_budget
    finally:
        ocr.close()


def watch(exe: str, game: str, stop_event: threading.Event = None,
          timeout_s: int = 900, interval_s: int = 3) -> threading.Event:
    """后台盯登录界面：在显式启用时最多尝试一次，提交预算跨进程持久保存。

    2026-11-16：间隔从 10 秒降到 3 秒 —— 三月七从"游戏到前台"到判"账号登录过期"
    只有约 16 秒，10 秒一轮根本抢不到登录窗口。

    ★ 2026-11-29：自动密码登录全局禁用后，这个线程不再进循环（不会开 OCR、
      不会截图、不会抢前台），只在掉登录时记一条日志提醒人工处理。"""
    done = threading.Event()      # 闸关着时直接返回这个"立刻结束"的事件
    if not password_login_allowed(game):
        log.info("[login] %s：%s", game, _gate_msg(game))
        done.set()
        return done
    if stop_event is None:
        stop_event = threading.Event()
    # ★ 2026-11-27：每款游戏只留一个兜底线程。_repair_login 会重新 watch，
    #   老线程如果还活着，两个线程就会同时往同一个输入框里打字。
    stop_watch(game)
    with _WATCH_LOCK:
        _WATCHERS[game] = stop_event

    def _loop():
        _prune_shots()
        ocr = Ocr()
        tried = 0
        max_try = 1
        win_fail = 0                  # 连续多少轮"游戏正在重启、窗口还没建好"（不算一次尝试）
        t_begin = time.time()
        deadline = time.time() + timeout_s
        adl_was = _adl_ok(game)      # 上一轮「记住的账号」还在不在
        n_skip = 0                    # 连续多少轮因为"窗口不在前台"看不了一眼
        t_skip_msg = 0.0
        force = False                 # 拿不到前台时，这一轮允许抢一次
        try:
            while time.time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    return
                if tried >= max_try:
                    time.sleep(interval_s)
                    continue
                hwnd, size = win_guard.find_window(exe)
                if not hwnd:
                    time.sleep(interval_s)
                    continue
                # ★ 2026-11-24：以前这条线程在"游戏窗口不在前台"时一声不响地跳过，
                #   原神 11-24 12:02 掉登录时它整场没吭一声，等于失明。现在：
                #   ① 注册表里的记录一没了就说明"这一刻正在掉登录"，立刻值得抢一次前台去干活；
                #   ② 别的跳过也至少每分钟留一句话，日志里能看出它活着。
                now_ok = _adl_ok(game)
                if not now_ok and adl_was:
                    log.warning("[login] %s 的本地登录记录变短；需要结合游戏实际画面判断登录状态", game)
                    force = True
                adl_was = now_ok
                tag = time.strftime("%Y%m%d-%H%M%S")
                shot = SHOT_DIR / ("%s_%s_probe.png" % (game, tag))
                grabbed = _grab(hwnd, shot, raise_=False)
                if not grabbed and force:
                    grabbed = _grab(hwnd, shot, raise_=True)
                    force = False
                if not grabbed:
                    # 不是前台（游戏窗口被别的窗口盖着 / 用户在干别的）—— 这轮跳过，
                    # 绝不抢焦点、也不 OCR 别人的画面
                    n_skip += 1
                    if time.time() - t_skip_msg > 60:
                        t_skip_msg = time.time()
                        log.info("[login] %s 游戏窗口不在前台（已跳过 %d 轮），等它到前台再看",
                                 game, n_skip)
                    time.sleep(interval_s)
                    continue
                n_skip = 0
                boxes = _ocr_safe(ocr, shot)
                if _handle_risk(boxes):
                    return
                if not password_login_allowed(game):
                    return
                if is_login_screen(boxes):
                    # ★ 2026-11-20：登录框刚冒出来时【先别动手】。
                    #   游戏可能正在拿"记住的账号"自动登录；我们一上来就点「账号密码」
                    #   切换登录方式，等于把这次自动登录打断 —— 当天 07:25:15 我们点了
                    #   那个标签，07:25:18 注册表里的账号就被清成 24 字节空值。
                    #   所以先等它一下：等得起就等 20 秒，账号本来就已经空了的只等 6 秒。
                    grace = 20
                    log.warning("[login] %s 掉登录了（记住的账号 %d 字节），先等 %d 秒看它自己能不能登进去",
                                game, _adl_len(game), grace)
                    t_wait = time.time()
                    auto = False
                    while time.time() - t_wait < grace:
                        time.sleep(2)
                        if stop_event is not None and stop_event.is_set():
                            return
                        shot_g = SHOT_DIR / ("%s_%s_grace.png" % (game, tag))
                        if not _grab(hwnd, shot_g, raise_=False):
                            continue
                        observed = _ocr_safe(ocr, shot_g)
                        if _session_evidence(observed):
                            auto = True
                            break
                    if auto:
                        log.info("[login] %s 登录框自己消失了（游戏自己登进去了），不动手", game)
                        continue
                    account, password = get_account(game)
                    if not account:
                        log.warning("[login] %s 需要登录，但 config/accounts.yaml 没配账号密码", game)
                        tried = max_try
                        continue
                    log.warning("[login] %s 掉登录了，自动用账号密码登录（账号 %s）", game, _mask(account))
                    tried += 1
                    try:
                        ok, msg = try_login(hwnd, game, account, password, ocr, shot_tag=tag,
                                            exe=exe, window_wait_s=180)
                    except Exception as e:  # noqa: BLE001
                        ok, msg = False, "登录辅助异常（%s），已停止" % type(e).__name__
                    skip = (("窗口尺寸异常" in (msg or ""))
                            or ("已有另一个线程在登录" in (msg or "")))
                    if not ok and skip:
                        # 2026-11-26：三月七在「终止 → 重启」游戏，我们手里那个 hwnd 正在销毁，
                        # 新窗口还没建好 —— 这不是"登录失败"，是"还没轮到我们"。
                        # 不能算掉一次机会（当天 2 次机会就这么丢的），等它重启完再看。
                        win_fail += 1
                        tried -= 1
                        log.warning("[login] %s 这一轮没法动手（%s，第 %d 次），等下一轮",
                                    game, msg, win_fail)
                        if win_fail >= 5:
                            log.warning("[login] %s 连续 %d 轮都没有可用的游戏窗口，放弃这一趟", game, win_fail)
                            done.set()
                            return
                        time.sleep(5)
                        continue
                    if ok:
                        log.warning("[login] %s %s", game, msg)
                        done.set()
                        return
                    log.error("[login] %s 自动登录失败(第 %d 次): %s（截图在 %s）", game, tried, msg, SHOT_DIR)
                    if tried >= max_try:
                        done.set()
                        return
                    time.sleep(5)
                    continue
                # 登录界面只会在启动后最初几分钟出现：前 5 分钟每 3 秒看一次（抢时间），
                # 之后退到 12 秒一次，别拿 OCR 一直占 CPU。
                if time.time() - t_begin < 300:
                    time.sleep(interval_s)
                else:
                    time.sleep(max(interval_s, 12))
        except Exception as e:  # noqa: BLE001
            log.warning("[login] %s 登录兜底线程异常结束: %s", game, e)
        finally:
            done.set()
            ocr.close()
            with _WATCH_LOCK:
                if _WATCHERS.get(game) is stop_event:
                    _WATCHERS.pop(game, None)

    t = threading.Thread(target=_loop, name="login-watch-%s" % game, daemon=True)
    t.start()
    return done


# ---- 登录态指纹：抓"到底是谁把记住的账号弄没了" --------------------------
# 三款游戏的「记住我」都存在 HKCU\Software\miHoYo\<游戏> 的 MIHOYOSDK_ADL* 值里
# （base64 密文）。指纹只用于定位变化时刻，不能证明写入者、内容有效性或失效原因。
ADL_GAMES = {"genshin": "原神", "starrail": "崩坏：星穹铁道", "zzz": "绝区零"}
ADL_LOG = Path(__file__).resolve().parent / "logs" / "adl_state.log"


def _adl_map() -> dict:
    """{ 'genshin.dl_0': '1304:ff77e0cf44', ... } —— 固定顺序，便于两两对比。"""
    import winreg  # noqa: PLC0415

    out = {}
    for key, cn in sorted(ADL_GAMES.items()):
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\miHoYo\\" + cn)
        except OSError:
            out[key + ".dl_0"] = "missing"
            out[key + ".d_cn"] = "missing"
            continue
        n = winreg.QueryInfoKey(k)[1]
        vals = {}
        for i in range(n):
            try:
                name, val, _ = winreg.EnumValue(k, i)
            except OSError:
                break
            if isinstance(val, bytes) and name.startswith("MIHOYOSDK_ADL"):
                vals[name.split("_h")[0]] = val
        winreg.CloseKey(k)
        for short in ("MIHOYOSDK_ADL_0", "MIHOYOSDK_ADL_PROD_CN"):
            v = vals.get(short)
            tag = short[-4:].lower()
            if v is None:
                out["%s.%s" % (key, tag)] = "none"
            else:
                out["%s.%s" % (key, tag)] = "%d:%s" % (len(v), hashlib.sha1(v).hexdigest()[:10])
    return out


_ADL_SENTINEL_LEN = 100   # ≤100 字节 = "没有记住的账号"的空值哨兵（实测 24 字节）


def _adl_len(game: str) -> int:
    """某个游戏当前"记住的账号"有多少字节（-1 = 没有这个值）。"""
    v = _adl_map().get("%s.dl_0" % game, "none")
    if v in ("none", "missing"):
        return -1
    try:
        return int(v.split(":")[0])
    except ValueError:
        return -1


def _login_grace(game: str) -> int:
    """看到登录框后先等几秒再动手。

    账号还在（>100 字节）→ 等 20 秒，给它自己用记住的账号登进去的机会；
    账号已经被清成空值 → 只等 6 秒，别白白拖着三月七。"""
    return 20 if _adl_len(game) > _ADL_SENTINEL_LEN else 6


# 共享设备元数据（HKCU\Software\miHoYoSDK），不等同于 SDK 的加密密钥。
# 它们的变化或不变都不能单独证明三个游戏会话为何失效。
_SDK_KEY = "Software\\miHoYoSDK"
_SDK_VALS = ("MIHOYOSDK_DEVICE_ID", "MIHOYOSDK_SEED_ID")


def _sdk_fp() -> str:
    try:
        import winreg  # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SDK_KEY) as k:
            parts = []
            for name in _SDK_VALS:
                try:
                    val, _typ = winreg.QueryValueEx(k, name)
                except OSError:
                    parts.append("%s=none" % name.replace("MIHOYOSDK_", "").lower())
                    continue
                raw = str(val).encode("utf-8", "replace")
                parts.append("%s=%d:%s" % (name.replace("MIHOYOSDK_", "").lower(),
                                           len(raw), hashlib.sha1(raw).hexdigest()[:8]))
            return "sdk." + " ".join(parts)
    except OSError:
        return "sdk.missing"


def adl_fingerprint() -> str:
    """三个游戏记住的账号数据的指纹（不落原文，只落长度+哈希）+ 共享设备钥匙的指纹。"""
    m = _adl_map()
    return " ".join("%s=%s" % (k, m[k]) for k in m) + " | " + _sdk_fp()


def snapshot_adl(tag: str) -> None:
    """把当前的登录态指纹追加写进 logs/adl_state.log（一行一次，便于对比）。"""
    try:
        fp = adl_fingerprint()
        ADL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ADL_LOG, "a", encoding="utf-8") as fp_out:
            fp_out.write("%s\t%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), tag, fp))
    except Exception as e:  # noqa: BLE001
        log.warning("[login] 记录登录态指纹失败: %s", e)


class AdlWatch(threading.Thread):
    """运行期间盯着登录态数据：一变就记一行（分清是哪一款、从多少字节变成多少字节）。

    2026-11-17 就是靠前后指纹才发现「预登录把崩铁的 1304 字节清成 24 字节」的。
    常驻这个线程后，下次再掉登录，日志里会直接写明是哪一秒、哪一款被动过。
    """

    def __init__(self, game: str = "", interval_s: int = 10):
        super().__init__(name="adl-watch", daemon=True)
        self.game = game
        self.interval_s = interval_s
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        try:
            last = _adl_map()
        except Exception:   # noqa: BLE001
            return
        while not self._stop_evt.wait(self.interval_s):
            try:
                cur = _adl_map()
            except Exception:   # noqa: BLE001
                continue
            if cur == last:
                continue
            diff = ["%s %s → %s" % (k, last.get(k, "?"), cur.get(k, "?"))
                    for k in cur if cur.get(k) != last.get(k)]
            log.warning("[login] ⚠ 登录态数据在运行中发生变化：%s", "；".join(diff))
            snapshot_adl("changed-%s" % (self.game or "run"))
            last = cur


def start_adl_watch(game: str = "", interval_s: int = 10):
    """启动登录态监视线程；失败返回 None（不影响主流程）。"""
    try:
        w = AdlWatch(game, interval_s)
        w.start()
        return w
    except Exception as e:   # noqa: BLE001
        log.warning("[login] 登录态监视线程没起来（不影响主流程）: %s", e)
        return None


# ---- 上游"登录已过期"的提前判断 + 预登录 ------------------------------------
LOCALLOW = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "LocalLow"

# 游戏本体的 SDK 日志：成功自动登录会写 "into LoginByToken."，
# 掉登录时会写 "into AccountPlatPhoneLoginJobber."（= 弹账号密码登录页）。
SDK_LOGS = {
    "starrail": LOCALLOW / "miHoYo" / "崩坏：星穹铁道" / "logs" / "MiHoYoSDK.log",
    "genshin": LOCALLOW / "miHoYo" / "原神" / "logs" / "NativeSDK.log",
}


def sdk_needs_password(game: str) -> bool:
    """读游戏自己的 SDK 日志，判断"下一次启动会不会弹登录页"。

    只看最后 4MB：成功登录的关键行是 `into LoginByToken.`，
    要输密码的关键行是 `into AccountPlatPhoneLoginJobber.`；
    谁在最后面，谁代表当前状态。读不到日志时返回 False（不折腾）。"""
    path = SDK_LOGS.get(game)
    if path is None:
        return False
    try:
        size = path.stat().st_size
        with open(path, "rb") as fp:
            fp.seek(max(0, size - 4_000_000))
            text = fp.read().decode("utf-8", "ignore")
    except Exception:
        return False
    tok = text.rfind("into LoginByToken")
    # 两个游戏用的类名不一样：崩铁是 PhoneLoginJobber，原神是 AccountLoginJobber。
    pwd = max(text.rfind("into AccountPlatPhoneLoginJobber"),
              text.rfind("into AccountPlatAccountLoginJobber"))
    if pwd < 0:
        return False
    return pwd > tok


def _adl_ok(game: str) -> bool:
    """Only a size observation for polling cadence; never proves token validity."""
    return _adl_len(game) > _ADL_SENTINEL_LEN


def rescue_login(game: str, exe: str, launch_cmd=None, cwd=None,
                 wait_window_s: int = 240, login_wait_s: int = 240,
                 verify_s: int = 90, close_after: bool = True):
    """Legacy API: do not relaunch a game or infer login success from registry size."""
    return False, gate_msg(game) + " 自动重启抢救已停用；登录记录长度不能证明登录成功。"


# 兼容旧名字（2026-11-16 的"预登录"就是它，已按上面的方式重写）
preflight_login = rescue_login


# ---- 绝区零：OneDragon 原生账号密码登录 ---------------------------------------
def ensure_zzz_account(one_dragon_dir: Path, instance: str = "1") -> bool:
    """把绝区零的账号密码写进 OneDragon 的 game_account.yml（原生「国服-账号密码登录」）。"""
    if not password_login_allowed("zzz"):
        return False
    account, password = get_account("zzz")
    if not account:
        return False
    # 目录名是两位零填充的实例号（OneDragon 的 YamlConfig：'%02d' % instance_idx），
    # 写成 config/1 它根本不读 —— 实测只有 config/01/game_account.yml 生效。
    try:
        ins_dir = "%02d" % int(str(instance).strip())
    except Exception:   # noqa: BLE001
        ins_dir = str(instance).strip()
    path = Path(one_dragon_dir) / "config" / ins_dir / "game_account.yml"
    try:
        import yaml
        data = {}
        if path.exists():
            with open(path, encoding="utf-8") as fp:
                data = yaml.safe_load(fp) or {}
        if not isinstance(data, dict):
            data = {}
        changed = False
        for key, val in (("account", account), ("password", password)):
            if data.get(key) != val:
                data[key] = val
                changed = True
        if data.get("game_region") in (None, ""):
            data["game_region"] = "cn"
            changed = True
        if changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fp:
                yaml.safe_dump(data, fp, allow_unicode=True, sort_keys=False)
            log.info("[login] 已把绝区零账号写进 OneDragon: %s", path)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("[login] 写 OneDragon 账号配置失败（%s）", type(e).__name__)
        return False



def _safety_cli(argv):
    if argv == ["status"] or not argv:
        print(json.dumps(login_status(), ensure_ascii=False))
        return 0
    if argv == ["reset-safety", "--manual-login-confirmed"]:
        from instance_lock import InstanceLock
        lock = InstanceLock(SAFETY_FILE.with_suffix(".json.lock"))
        if not lock.acquire():
            print("登录安全状态正被使用，请稍后再试。")
            return 1
        try:
            # Explicit manual recovery clears only the risk lock; keep the
            # cooldown and an independent PAUSED request intact.
            data = _read_safety()
            data.pop("reason", None)
            data["blocked"] = False
            data["updated_at"] = time.time()
            _write_safety(data)
            SAFETY_FILE.with_suffix(".risk").unlink(missing_ok=True)
            print("已清除登录风险锁；密码登录仍默认关闭，运行暂停状态保持原样。")
            return 0
        finally:
            lock.release()
    print("用法: python login_helper.py status | reset-safety --manual-login-confirmed")
    return 2


if __name__ == "__main__":
    sys.exit(_safety_cli(sys.argv[1:]))
