"""Run OneDragon with existing game sessions and no native password submission.

This modifies only the child process's configuration view. Upstream source and
the user's saved account/password files are never changed, including on crash.
"""
from __future__ import annotations

import os
from functools import wraps
import runpy
import sys
from pathlib import Path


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


def guard_login_navigation(enter_game_class):
    """Recognize a password prompt without clicking a login-method/account switch."""
    original = getattr(enter_game_class, "check_login_related", None)
    if not callable(original):
        raise RuntimeError("OneDragon 登录界面接口已变化，已停止运行")

    @wraps(original)
    def check_login_related(self, screen):
        # A remembered game session may display an account-switch link alongside
        # its normal enter button. Preserve the regular session path first.
        ready = self.round_by_find_area(screen, "打开游戏", "点击进入游戏")
        if not ready.is_success:
            for area in ("国服-账号密码", "国服-账号密码-新", "按钮-登陆其他账号",
                         "国际服-密码输入区域", "B服新-登录记录", "B服新-手机号登录"):
                if self.round_by_find_area(screen, "打开游戏", area).is_success:
                    return self.round_fail("需要手动登录；已停止自动切换账号和密码登录")
        return original(self, screen)

    enter_game_class.check_login_related = check_login_related


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise ValueError("缺少 OneDragon 目录")
    root = Path(args.pop(0)).resolve()
    launcher = root / "src" / "zzz_od" / "application" / "zzz_application_launcher.py"
    if not launcher.is_file():
        raise FileNotFoundError("OneDragon 启动器不存在")
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    from one_dragon.base.config.game_account_config import GameAccountConfig
    from one_dragon.base.config.one_dragon_config import OneDragonConfig
    from zzz_od.operation.enter_game.enter_game import EnterGame
    disable_native_password_login(GameAccountConfig, OneDragonConfig)
    guard_login_navigation(EnterGame)
    print("[hoyo-session-only] 使用已有游戏会话；失效时请手动登录，不自动提交密码", flush=True)
    sys.argv = [str(launcher), *args]
    runpy.run_path(str(launcher), run_name="__main__")


if __name__ == "__main__":
    main()
