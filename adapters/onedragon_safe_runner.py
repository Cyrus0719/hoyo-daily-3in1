"""Run OneDragon with shared, bounded automatic login instead of native retries.

This modifies only the child process's configuration view. Upstream source and
the user's saved account/password files are never changed, including on crash.
"""
from __future__ import annotations

import os
from functools import wraps
import runpy
import sys
from pathlib import Path


LOGIN_STOP_MARK = "[hoyo-login-stop]"


def _stop_login(operation, reason):
    # Upstream can swallow a failed step and still report overall completion.
    # The parent needs a fixed signal, never OCR contents or account details.
    print(LOGIN_STOP_MARK, flush=True)
    return operation.round_fail(reason)


def _guard_logout_dialog(handler):
    @wraps(handler)
    def guarded(self, screen):
        # The title alone is a fuzzy match. Require the matching confirmation
        # control in the same frame before overriding an ordinary entry screen.
        if (self.round_by_find_area(screen, "打开游戏", "标题-退出登录").is_success
                and self.round_by_find_area(screen, "打开游戏", "按钮-退出登录-确定").is_success):
            return _stop_login(self, "已拦截退出登录确认，请手动检查游戏")
        return handler(self, screen)
    return guarded


def disable_native_password_login(account_class, one_dragon_class):
    """Fail closed if an upstream update changes the credential interface."""
    password = getattr(account_class, "password", None)
    if not isinstance(password, property):
        raise RuntimeError("OneDragon 账号接口已变化，无法保证禁止密码登录，已停止运行")
    account_class.password = property(lambda self: "", password.fset, password.fdel)
    # Newer versions can log out before entering the game when force-login is on.
    account_class.has_login_info = property(lambda self: False)
    for name in ("current_instance_force_login", "current_instance_should_force_login"):
        old = getattr(one_dragon_class, name, None)
        if old is not None and not isinstance(old, property):
            raise RuntimeError("OneDragon 强制登录接口已变化，已停止运行")
        setattr(one_dragon_class, name, property(lambda self: False))


def guard_login_navigation(enter_game_class, helper=None, allow_auto_login=False):
    """Recognize a password prompt without clicking a login-method/account switch."""
    original = getattr(enter_game_class, "check_login_related", None)
    if not callable(original):
        raise RuntimeError("OneDragon 登录界面接口已变化，已停止运行")

    @_guard_logout_dialog
    @wraps(original)
    def check_login_related(self, screen):
        # A remembered game session may display an account-switch link alongside
        # its normal enter button. Preserve the regular session path first.
        ready = self.round_by_find_area(screen, "打开游戏", "点击进入游戏")
        if not ready.is_success:
            for area in ("国服-账号密码", "国服-账号密码-新", "按钮-登陆其他账号",
                         "国际服-密码输入区域", "B服新-登录记录", "B服新-手机号登录"):
                if self.round_by_find_area(screen, "打开游戏", area).is_success:
                    if not allow_auto_login or helper is None:
                        return _stop_login(self, "需要手动登录；未启用自动密码登录")
                    reason = helper.automation_block_reason("zzz")
                    if reason or not helper.password_login_allowed("zzz"):
                        return _stop_login(self, reason or helper.gate_msg("zzz"))
                    if getattr(self, "_hoyo_login_requested", False):
                        return _stop_login(self, "自动登录已尝试一次，不重复提交")
                    self._hoyo_login_requested = True
                    try:
                        ok, message = helper.login_once("zzz", "ZenlessZoneZero.exe",
                                                        max_wait_s=180)
                    except Exception as exc:
                        return _stop_login(self, "自动登录辅助异常（%s），已停止" % type(exc).__name__)
                    if not ok:
                        return _stop_login(self, "自动登录失败：%s" % message)
                    return self.round_wait("安全自动登录已完成，继续当前游戏会话", wait=1)
        return original(self, screen)

    enter_game_class.check_login_related = check_login_related

    # Some versions call the generic confirmation handler directly after
    # loading, without going through check_login_related first.
    original_error = getattr(enter_game_class, "match_login_error", None)
    if original_error is not None:
        if not callable(original_error):
            raise RuntimeError("OneDragon 登录异常接口已变化，已停止运行")

        enter_game_class.match_login_error = _guard_logout_dialog(original_error)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise ValueError("缺少 OneDragon 目录")
    root = Path(args.pop(0)).resolve()
    allow_auto_login = "--hoyo-auto-login" in args
    if allow_auto_login:
        args.remove("--hoyo-auto-login")
    launcher = root / "src" / "zzz_od" / "application" / "zzz_application_launcher.py"
    if not launcher.is_file():
        raise FileNotFoundError("OneDragon 启动器不存在")
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    project_root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(project_root))
    from one_dragon.base.config.game_account_config import GameAccountConfig
    from one_dragon.base.config.one_dragon_config import OneDragonConfig
    from zzz_od.operation.enter_game.enter_game import EnterGame
    helper = None
    if allow_auto_login:
        import login_helper as helper
        helper.start_sdk_observation("zzz")
        reason = helper.automation_block_reason("zzz")
        if reason:
            raise RuntimeError(reason)
    disable_native_password_login(GameAccountConfig, OneDragonConfig)
    guard_login_navigation(EnterGame, helper=helper, allow_auto_login=allow_auto_login)
    print("[hoyo-login] 优先沿用已有会话；自动登录受单次提交、冷却和风险锁保护", flush=True)
    sys.argv = [str(launcher), *args]
    runpy.run_path(str(launcher), run_name="__main__")


if __name__ == "__main__":
    main()
