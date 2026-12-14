# -*- coding: utf-8 -*-
# 绝区零引擎适配器 —— OneDragon（官方 CLI，前台模式）
# 关键事实（实测）：
#   1) OneDragon 必须以【管理员】运行（否则 PostMessage 被受保护的游戏窗口拒绝，错误 5）
#   2) 必须用【前台模式】background_mode: false —— 后台模式下登录页点击会失败（实测）
#   3) 计划任务 /RL HIGHEST 上下文 = 提权 → 直接 Popen 启动 CLI（无任何 UAC）
#   4) 启动前先杀游戏：让 OneDragon 自己走"打开游戏 → 进入游戏"的完整流程
#   5) 不使用任何虚拟手柄/驱动：前台模式 + 正常输入即可
import os
import sys
import json
import shutil
import time
import subprocess
import logging
import math
import re
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # 能 import 到项目根的模块
import win_guard      # noqa: E402  游戏窗口兜底（16:9 检查/纠正）
import game_proc      # noqa: E402  温和关闭游戏进程（先礼后兵，见 game_proc.py 顶部说明）
import display_mode   # noqa: E402  注册表显示设置（两套键）
from network_readiness import game_environment  # noqa: E402
from adapters.onedragon_safe_runner import LOGIN_STOP_MARK  # noqa: E402
try:
    import login_helper   # noqa: E402  把账号密码写进 OneDragon（原生账号密码登录）
except Exception as _login_err:   # noqa: BLE001  依赖缺失不该拖垮整个适配器
    login_helper = None
    logging.getLogger(__name__).warning("[login] 登录兜底不可用: %s", _login_err)

log = logging.getLogger("auto_daily")

BASE = Path(__file__).resolve().parent.parent          # 项目根目录
# 默认 <项目根>/OneDragon-ref；可用环境变量 HOYO_ONEDRAGON_DIR 覆盖
ONE_DRAGON_DIR = Path(os.environ.get("HOYO_ONEDRAGON_DIR") or (BASE / "OneDragon-ref"))
LAUNCHER = ONE_DRAGON_DIR / "src" / "zzz_od" / "application" / "zzz_application_launcher.py"
SAFE_RUNNER = Path(__file__).with_name("onedragon_safe_runner.py")
PY = ONE_DRAGON_DIR / ".venv" / "Scripts" / "python.exe"
OD_LOG = ONE_DRAGON_DIR / ".log" / "log.txt"
CLI_LOG = BASE / "logs" / "zzz_cli.log"
INSTANCE = "1"


def _runtime_python():
    """Accept current upstream venvs and older self-contained runtime bundles."""
    candidates = (ONE_DRAGON_DIR / ".hoyo-runtime" / "python" / "python.exe",
                  PY, ONE_DRAGON_DIR / ".venv" / "Scripts" / "python.exe",
                  ONE_DRAGON_DIR / ".env" / "venv" / "Scripts" / "python.exe",
                  ONE_DRAGON_DIR / ".env" / "python" / "python.exe")
    return next((p for p in candidates if p.is_file()), PY)

# 2026-11-13：绝区零的成败不能只看退出码 —— 今天 OneDragon 内部因为
#   「未获取到游戏截图 / 游戏窗口未找到」整条龙都没跑，退出码却是 0，
#   我们照样报了 ok=True（跟 BetterGI 那类假成功一个毛病）。
# 一次完整的成功运行，日志里一定有「执行成功 返回状态 全部结束」。
ZZZ_OK_MARK = "全部结束"
# 2026-11-20：今天绝区零其实完整跑完了（672.8 秒、退出码 0、07:45:55 跑到「全部结束」），
# 只因为开局检测窗口时闪过 1 次「未获取到游戏截图」就被判成失败 —— 那是 OneDragon 自己在
# 重试的抖动，不是没干活（用户反馈"其它的倒是正常"也印证了这一点）。
# 所以把"真失败"和"抖动"分开：真失败永远判负；抖动只要最终跑到「全部结束」且次数很少，只记 WARNING。
ZZZ_FATAL_PATTERNS = (
    LOGIN_STOP_MARK,
    "暂停启动",
    "未配置账号密码",          # OneDragon 的账号密码登录没配（掉登录时走不通）
    "返回状态 异常",            # 某一步真的以异常状态收尾（不是重试能盖过去的）
)
ZZZ_NO_RETRY_PATTERNS = (
    LOGIN_STOP_MARK, "未配置账号密码", "账号登录过期", "需要手动登录",
    "国服-输入账号密码", "国际服-输入账号密码", "密码错误", "账号存在风险", "验证码", "风控",
    "已拦截退出登录确认", "登录失败", "登录超时", "自动登录辅助异常", "自动登录已尝试一次",
    "网络异常", "网络连接异常", "网络连接失败", "网络错误", "网络请求超时", "网络连接超时",
)
# 抖动类：允许在跑到「全部结束」的前提下出现，但超过上限仍判负
ZZZ_FLICKER_LIMITS = {
    "未获取到游戏截图": 5,      # 游戏窗口在，但截不到图（窗口正在重建/启动中）
    "游戏窗口未找到": 5,        # 截图时窗口句柄还没建好
    "执行出错": 10,
}


def _cli_log_size() -> int:
    try:
        return CLI_LOG.stat().st_size
    except Exception:
        return 0


def _cli_text_after(base: int) -> str:
    """读本次运行新增的 OneDragon 日志（文件是 GBK）。"""
    try:
        with open(CLI_LOG, "rb") as fp:
            size = CLI_LOG.stat().st_size
            fp.seek(base if 0 <= base <= size else 0)
            data = fp.read()
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                return data.decode("gbk", errors="replace")
    except Exception:
        return ""


def _finish_check(base: int) -> bool:
    """退出码 0 也要看日志：有没有真失败、有没有跑到「全部结束」、抖动多不多。"""
    text = _cli_text_after(base)
    if not text.strip():
        log.error("[zzz] OneDragon 这次日志一行没写 —— 判定为启动阶段崩溃")
        return False
    fatal = {}
    for p in ZZZ_FATAL_PATTERNS:
        n = text.count(p)
        if n:
            fatal[p] = n
    flicker = {}
    for p in ZZZ_FLICKER_LIMITS:
        n = text.count(p)
        if n:
            flicker[p] = n
    if fatal:
        log.error("[zzz] OneDragon 日志有失败特征（本次没跑完）: %s", fatal)
        if flicker:
            log.error("[zzz] 期间的抖动: %s", flicker)
        return False
    if not re.search(r"执行成功\s+返回状态\s+全部结束", text):
        log.error("[zzz] OneDragon 退出码是 0，但日志里没有「%s」—— 判定没跑完", ZZZ_OK_MARK)
        if flicker:
            log.error("[zzz] 期间的抖动: %s", flicker)
        return False
    over = {p: n for p, n in flicker.items() if n > ZZZ_FLICKER_LIMITS[p]}
    if over:
        log.error("[zzz] 抖动超过上限（跑到「全部结束」但过程不干净）: %s（上限 %s）",
                  over, {p: ZZZ_FLICKER_LIMITS[p] for p in over})
        return False
    if flicker:
        log.warning("[zzz] 期间有可自愈的抖动（已跑到「全部结束」，按成功处理）: %s", flicker)
    log.info("[zzz] 日志检查通过：跑到「%s」且无失败特征", ZZZ_OK_MARK)
    return True


def _run(cmd):
    return subprocess.run(cmd, capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _kill_gui_if_running():
    try:
        script = (
            "$ps = Get-CimInstance Win32_Process | "
            "Where-Object { $_.Name -match 'pythonw.exe|python.exe' -and $_.CommandLine -match 'zzz_od.*gui.*app.py' }; "
            "foreach ($p in $ps) { taskkill /F /PID $p.ProcessId 2>&1 | Out-Null }; "
            "Write-Output ('killed=' + (($ps | Measure-Object).Count))"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                           capture_output=True, text=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        log.info("[zzz] GUI 进程清理: %s", (r.stdout or "").strip())
    except Exception as e:
        log.warning("[zzz] GUI 清理失败: %s", e)


def _ensure_background_mode():
    try:
        import yaml
        p = ONE_DRAGON_DIR / "config" / "01" / "game.yml"
        data = {}
        if p.exists():
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                data = {k: v for k, v in data.items() if v is not None}
            except Exception as e:
                raise ValueError("OneDragon game.yml 无法解析，已保留原文件") from e
        # 【关键】保持【前台模式】：该机型上后台模式(PostMessage)会被游戏保护层拒绝，
        # 前台模式(pyautogui)才是用户昨天验证可用的方式。绝不改成 True。
        data["background_mode"] = False
        data["background_gamepad_type"] = "xbox"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        log.info("[zzz] 前台模式已确保 (config/01/game.yml background_mode=false)")
    except Exception as e:
        raise RuntimeError("OneDragon game.yml 无法安全更新，已停止运行") from e


# ---- 游戏"自己的"显示设置档切换 ----------------------------------------------
# 实测（2026-09-13）：绝区零把显示模式存在自己的加密设置里（LocalStorage），
# 启动约 8 秒后用它覆盖注册表设置。只改注册表没用：游戏先按注册表以 1920x1080 窗口起来，
# 随即自己切回 2560x1600 全屏，OneDragon 在 16:10 下识别全废（邮件/签到/刷本全失败）。
# SetWindowPos 也拉不动它（实测连拉 10 次全部无效）。
# 所以改为"换档"：跑之前换成窗口档，跑完换回全屏档 —— 你自己玩的时候还是全屏。
PROFILE_DIR = BASE / "config" / "zzz_display_profiles"
LS_SUBPATH = Path("ZenlessZoneZero_Data") / "Persistent" / "LocalStorage"

# 2026-11-13：档里除了显示设置（GENERAL_DATA.bin）还混进了 USD_*.bin —— 那是账号/UID
# 相关的本地存储。此前 swap 不分青红皂白全量 copy2 回游戏目录，等于每跑一次就把很久以前
# 的账号档盖回游戏，用户体感就是"绝区零经常让我重新登录"。现在只回写显示设置，
# 账号类文件一概不挪不写（游戏自己维护）。
_NEVER_COPY_PREFIX = ("USD_",)


def _is_display_file(p: Path) -> bool:
    """只认显示设置文件；账号/UID 相关（USD_*）永远不参与挪移和回写。"""
    return p.is_file() and p.name.upper() == "GENERAL_DATA.BIN"


def _game_localstorage(cfg: dict):
    client = (cfg or {}).get("client_path") or ""
    if not client:
        return None
    p = Path(client).parent / LS_SUBPATH
    return p if p.is_dir() else None


def _copy_display_settings(source: Path, target: Path, *, replace=True):
    """Copy completely before publishing; a failed copy must leave the backup intact."""
    temporary = target.with_name(".%s.%s.tmp" % (target.name, uuid.uuid4().hex))
    try:
        shutil.copy2(source, temporary)
        if replace:
            os.replace(temporary, target)
        elif sys.platform == "win32":
            # Windows rename refuses to replace a file created in the meantime.
            os.rename(temporary, target)
        else:
            os.link(temporary, target)
    except FileExistsError:
        if replace:
            raise
    finally:
        temporary.unlink(missing_ok=True)


def _recover_abandoned_display_backup(cfg: dict) -> bool:
    """Archive an interrupted run's backup without replacing current user settings."""
    if game_proc.running("ZenlessZoneZero.exe"):
        return False
    dst = _game_localstorage(cfg)
    stash = PROFILE_DIR / "_stash"
    if dst is None:
        return False
    files = [p for p in stash.iterdir() if _is_display_file(p)] if stash.is_dir() else []
    if not files:
        return True
    archive = PROFILE_DIR / "_recovered" / uuid.uuid4().hex
    archive.mkdir(parents=True)
    for source in files:
        target = dst / source.name
        if not target.exists():
            _copy_display_settings(source, target, replace=False)
            log.warning("[zzz] 已从历史遗留备份补回缺失的显示设置")
        # A newer file can be a user's edit or an updated game's own settings.
        # Keep it, and retain the old backup separately instead of guessing.
        shutil.move(str(source), str(archive / source.name))
    log.warning("[zzz] 已保留当前显示设置，并归档历史遗留备份: %s", archive)
    return True


def stash_game_settings(cfg: dict) -> bool:
    """把游戏自己的显示设置文件挪走（备份到 profiles/_stash）。

    游戏没有自己的设置时，会回退用注册表里的设置（=我们写的 1920x1080 窗口），
    这样就能在没有"窗口档"快照的情况下让它跑窗口模式；跑完 after_kill 会把用户的档写回去。"""
    if game_proc.running("ZenlessZoneZero.exe"):
        log.error("[zzz] 游戏仍在运行，拒绝挪动显示设置")
        return False
    dst = _game_localstorage(cfg)
    if dst is None:
        log.warning("[zzz] 找不到游戏 LocalStorage，跳过设置挪移")
        return False
    stash = PROFILE_DIR / "_stash"
    stash.mkdir(parents=True, exist_ok=True)
    if not _recover_abandoned_display_backup(cfg):
        log.error("[zzz] 暂时无法安全整理上次的显示备份，已保留原文件")
        return False
    n = 0
    for f in sorted(dst.iterdir()):
        if _is_display_file(f):
            shutil.move(str(f), str(stash / f.name))
            n += 1
    log.info("[zzz] 已把游戏显示设置挪走 %d 个文件（本次将回退用注册表的窗口化设置）", n)
    return True


def restore_stashed_settings(cfg: dict) -> bool:
    if game_proc.running("ZenlessZoneZero.exe"):
        return False
    dst = _game_localstorage(cfg)
    stash = PROFILE_DIR / "_stash"
    if dst is None or not stash.is_dir():
        return False
    files = [p for p in stash.iterdir() if _is_display_file(p)]
    if not files:
        return False
    for source in files:
        _copy_display_settings(source, dst / source.name)
        source.unlink()
    log.info("[zzz] 已恢复本次运行前的显示设置")
    return True


def swap_display_profile(cfg: dict, name: str) -> bool:
    """把游戏自己的显示设置换成 name 档（windowed / fullscreen）。必须在游戏关闭时执行。"""
    if game_proc.running("ZenlessZoneZero.exe"):
        log.error("[zzz] 游戏仍在运行，拒绝回写显示档")
        return False
    src = PROFILE_DIR / name
    if not src.is_dir():
        log.warning("[zzz] 没有 \"%s\" 显示档（%s），跳过切换", name, src)
        return False
    client = (cfg or {}).get("client_path") or ""
    if not client:
        log.warning("[zzz] 配置里没有 client_path，无法定位游戏目录，跳过显示档切换")
        return False
    dst = Path(client).parent / LS_SUBPATH
    if not dst.is_dir():
        log.warning("[zzz] 找不到游戏 LocalStorage 目录: %s", dst)
        return False
    n = 0
    for f in src.iterdir():
        if _is_display_file(f):
            shutil.copy2(f, dst / f.name)
            n += 1
    # 注册表也按这份档写（这份档是"游戏自己写出来的值"，照抄最保险）
    reg = PROFILE_DIR / ("registry_%s.json" % name)
    if reg.exists():
        try:
            display_mode.restore("zzz", json.loads(reg.read_text(encoding="utf-8")))
            log.info("[zzz] 注册表已按 \"%s\" 档写入", name)
        except Exception as e:
            log.warning("[zzz] 注册表档写入失败: %s", e)
    log.info("[zzz] 已切换为 \"%s\" 显示档（%d 个文件）", name, n)
    return n > 0


def _tail_od_log(max_bytes: int = 20000) -> str:
    try:
        if not OD_LOG.exists():
            return ""
        size = OD_LOG.stat().st_size
        with open(OD_LOG, "rb") as fp:
            if size > max_bytes:
                fp.seek(size - max_bytes)
            return fp.read().decode("utf-8", errors="ignore")
    except Exception:
        return ""


# 2026-11-09 事故补丁：OneDragon CLI 启动 2.2 秒就以 0xC000013A(STATUS_CONTROL_C_EXIT) 退出，
#   而且连 log.txt / zzz_cli.log 都没有一行输出 —— 典型的"控制台被中断/被关掉"。
#   父进程是 pythonw（没有控制台），子进程 python.exe 会自己开一个新控制台窗口；
#   开出来的黑窗口被关掉（或被别的控制台事件带上）就是这个退出码。
#   所以：给它一个不可见的独立控制台 + 独立进程组（不接收父进程的 Ctrl+C 广播）+ stdin 置空。
_NO_WINDOW_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def _in_login_loop() -> bool:
    """OneDragon 是否还卡在"点击进入游戏"循环（=游戏仍在登录页）。"""
    tail = _tail_od_log()
    lines = [l for l in tail.splitlines() if l.strip()][-8:]
    return any("点击进入游戏" in l for l in lines)



class ZZZAdapter:
    """绝区零适配器：OneDragon CLI（前台模式）自动进入游戏并跑完每日。"""

    def __init__(self, cfg, targets):
        self.cfg = cfg
        self.targets = [t for t in targets if t.get("enabled", True)]
        self.proc = None
        self._guard = None
        self._cli_log = subprocess.DEVNULL
        self._t0 = 0.0
        self._log_base = 0
        self._deadline = None
        self._allow_auto_login = False
        self._display_prepared = False

    def _command(self):
        command = [str(PY), str(SAFE_RUNNER), str(ONE_DRAGON_DIR)]
        if self._allow_auto_login:
            command.append("--hoyo-auto-login")
        return [*command, "-c", "-i", INSTANCE]

    def start(self):
        global PY
        PY = _runtime_python()
        self._deadline = time.monotonic() + float(self.cfg.get("timeout_minutes", 90)) * 60
        if not LAUNCHER.exists() or not PY.exists():
            raise FileNotFoundError("OneDragon 未就绪: %s" % ONE_DRAGON_DIR)
        if login_helper is not None:
            reason = login_helper.automation_block_reason("zzz")
            if reason:
                raise RuntimeError(reason)
            self._allow_auto_login = (self.cfg.get("auto_login", True) is True
                                      and login_helper.password_login_allowed("zzz"))
        _kill_gui_if_running()
        _ensure_background_mode()
        # 2026-11-14：不再无条件 /F 硬杀（绝区零的 USD_*.bin 就是账号本地存储，
        # 硬杀/快开快关有写坏的风险）。game_proc 只在进程存活 >= 180 秒时才允许强杀。
        if not game_proc.close("ZenlessZoneZero.exe", grace_s=30, force_after_s=180):
            raise RuntimeError("绝区零尚未退出，已停止运行以保留当前会话和设置")
        # 让游戏这次跑窗口模式：优先换成"窗口档"；没有窗口档就把它的设置挪走（回退用注册表）
        if _game_localstorage(self.cfg) is not None:
            if not stash_game_settings(self.cfg):
                raise RuntimeError("绝区零显示设置暂时无法安全备份，已保留现有设置")
            self._display_prepared = True
            swap_display_profile(self.cfg, "windowed")
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        # 可选：HOYO_PROXY / 配置里的 proxy 才注入代理（默认不设）
        proxy = (os.environ.get("HOYO_PROXY") or self.cfg.get("proxy") or "").strip()
        if proxy:
            env["HTTP_PROXY"] = proxy
            env["HTTPS_PROXY"] = proxy
        args = self._command()
        # The child runner routes a detected password prompt to the shared
        # single-attempt helper, then resumes this same engine/game instance.
        # Native passwords remain hidden to prevent upstream retry loops.
        log.info("[zzz] 启动 OneDragon CLI(提权上下文，无 UAC): %s", " ".join(args))
        try:
            log_dir = BASE / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            self._cli_log = open(log_dir / "zzz_cli.log", "ab", buffering=0)
        except Exception:
            self._cli_log = subprocess.DEVNULL
        if time.monotonic() >= self._deadline:
            raise TimeoutError("绝区零启动准备超过本款游戏的总时限")
        self._spawn(env, args)
        # 窗口兜底：整场盯着游戏窗口。实测绝区零会"先窗口化、进游戏后自己切回全屏"，
        # 所以必须一直盯（修一次就收工会漏掉后面这次切换，引擎就全线识别失败）。
        self._guard = win_guard.watch_async("zzz")
        # 前台模式下 OneDragon 自行完成"点击进入游戏"（用户实测可用，无需任何虚拟手柄）

    def _spawn(self, env, args):
        self._log_base = _cli_log_size()   # 只看本次运行新写的日志
        self.proc = subprocess.Popen(args, cwd=str(ONE_DRAGON_DIR), env=game_environment(env),
                                     stdin=subprocess.DEVNULL,
                                     stdout=self._cli_log, stderr=subprocess.STDOUT,
                                     creationflags=_NO_WINDOW_FLAGS)
        self._t0 = time.time()

    def _wait_once(self, timeout_s: int) -> bool:
        if self.proc is None:
            return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if login_helper is not None:
                reason = login_helper.automation_block_reason("zzz")
                if reason:
                    log.error("[zzz] %s", reason)
                    return False
            try:
                self.proc.wait(timeout=min(2, max(0.01, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                continue
            code = self.proc.returncode
            log.info("[zzz] OneDragon 退出 code=%s（本次耗时 %.1f 秒）", code, time.time() - self._t0)
            if code != 0:
                # 2026-09-13：CLI 以 0xC000013A 退出（识别失败后自己中止），旧代码一律当成功上报
                log.error("[zzz] OneDragon 非正常退出（code=%s），本次判定为失败", code)
                return False
            return True
        log.warning("[zzz] OneDragon 超时(%ss)，终止", timeout_s)
        return False

    def wait(self, timeout_s: int) -> bool:
        """等 OneDragon CLI 跑完，短时启动故障可重试一次，登录或网络异常不重启。

        两处坑（都实测过）：
          · 退出码不可信：今天内部因为「未获取到游戏截图」直接暂停启动，退出码却是 0；
          · 启动阶段失败（窗口还没建好就去截图）是瞬时故障，重来一趟通常就好了。"""
        if self.proc is None:
            return False
        deadline = time.monotonic() + timeout_s
        self._deadline = min(self._deadline, deadline) if self._deadline is not None else deadline
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            return False
        ok = self._wait_once(max(1, math.ceil(remaining)))
        if ok:
            ok = _finish_check(self._log_base)
        if ok:
            return True
        if login_helper is not None and login_helper.automation_block_reason("zzz"):
            return False
        # A short configured timeout can leave the first child alive. Never
        # launch another engine against the same game while it is still active.
        if self.proc.poll() is None:
            log.error("[zzz] 引擎仍在运行，停止重试并交给清理流程结束")
            return False
        elapsed = time.time() - self._t0
        text = _cli_text_after(self._log_base)
        if not text.strip():
            # A missing log also hides the child's login stop marker.
            log.error("[zzz] 无法从本次引擎日志确认登录状态，停止运行，不重启重试")
            return False
        if any(p in text for p in ZZZ_NO_RETRY_PATTERNS):
            log.error("[zzz] 登录或网络需要人工检查，停止本次运行，不重启重试")
            return False
        if elapsed >= 180:
            return False
        log.warning("[zzz] 启动后仅 %.1f 秒就收工，判定为启动阶段失败，重试一次", elapsed)
        # 重试前把游戏清干净、窗口档重新铺一遍（否则第二趟会撞上同一个坏窗口）
        if not game_proc.close("ZenlessZoneZero.exe", grace_s=30, force_after_s=180):
            log.error("[zzz] 游戏进程没退干净 → 放弃重试（不再连环快开快关游戏）")
            return False
        game_proc.wait_gone("ZenlessZoneZero.exe", 30)
        time.sleep(min(10, max(0, self._deadline - time.monotonic())))
        swap_display_profile(self.cfg, "windowed")
        time.sleep(min(5, max(0, self._deadline - time.monotonic())))
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            log.error("[zzz] 总运行时限已用完，不再启动重试")
            return False
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        proxy = (os.environ.get("HOYO_PROXY") or self.cfg.get("proxy") or "").strip()
        if proxy:
            env["HTTP_PROXY"] = proxy
            env["HTTPS_PROXY"] = proxy
        self._spawn(env, self._command())
        if not self._wait_once(max(1, math.ceil(remaining))):
            return False
        return _finish_check(self._log_base)

    def after_kill(self):
        """Restore only the backup created by this adapter's current run."""
        if not self._display_prepared:
            return
        if game_proc.running("ZenlessZoneZero.exe"):
            raise RuntimeError("绝区零仍在运行，已保留显示备份等待下次恢复")
        stash = PROFILE_DIR / "_stash"
        pending = stash.is_dir() and any(_is_display_file(p) for p in stash.iterdir())
        if pending and not restore_stashed_settings(self.cfg):
            raise RuntimeError("绝区零显示设置尚未恢复，已保留本次备份")
        self._display_prepared = False

    def stop(self):
        if self._guard is not None:
            self._guard.set()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                log.error("[zzz] 引擎停止超时")
        if self._cli_log not in (None, subprocess.DEVNULL):
            self._cli_log.close()
            self._cli_log = subprocess.DEVNULL
