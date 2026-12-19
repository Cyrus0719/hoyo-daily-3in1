"""Only adjust the child process. No changes to Windows or to the user's proxy."""
import ipaddress
import os
from urllib.parse import urlsplit


def _local_endpoint(value):
    try:
        host = urlsplit(value if "://" in value else "//" + value).hostname or ""
        if host.rstrip(".").lower() in ("localhost", "localhost.localdomain"):
            return True
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_unspecified
    except ValueError:
        return False


def game_env():
    """Avoid inheriting a local download proxy from an old scheduler session.

    Keep explicitly configured network proxies usable on domestic networks.
    WinINET, PAC, VPNs and system routing remain under the user's control.
    """
    env = os.environ.copy()
    bypass = []
    explicit = False
    for key, value in list(env.items()):
        name = key.upper()
        if name == "NO_PROXY":
            bypass.extend(part.strip() for part in env.pop(key).split(",") if part.strip())
        elif name == "HOYO_PROXY":
            env.pop(key)
        elif name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            if _local_endpoint(value.strip()):
                env.pop(key)
            elif value.strip():
                explicit = True
    if not explicit:
        bypass.extend(("mihoyo.com", ".mihoyo.com", "passport-api.mihoyo.com", "user.mihoyo.com",
                       "yuanshen.com", ".yuanshen.com", "hoyoverse.com", ".hoyoverse.com"))
    if bypass:
        env["NO_PROXY"] = env["no_proxy"] = ",".join(dict.fromkeys(bypass))
    return env


class GameNetworkError(RuntimeError):
    """A network overlay is not a password rejection."""


NETWORK_MESSAGE = ("游戏提示网络连接异常，已停止登录处理。请检查网络及 Windows 是否仍指向已关闭的代理，没有追加密码提交。")
