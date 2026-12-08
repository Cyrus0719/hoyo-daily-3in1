"""Wait for a configured local proxy without changing network or game state.

A listening proxy port is only a startup prerequisite, never proof that an
account is authenticated or that the remote game service is available.
"""
from __future__ import annotations

import ipaddress
import logging
import math
import socket
import time
import urllib.request
from urllib.parse import urlsplit


_LOGIN_HOST = "passport-api.mihoyo.com"
_WAIT_MESSAGE = "本机代理尚未就绪，正在等待代理程序启动；尚未打开游戏或提交登录。"
_TIMEOUT_MESSAGE = "本机代理尚未就绪，本次未启动游戏。请先启动代理程序，或在系统设置中关闭不使用的代理。"
_CONFIG_MESSAGE = "无法安全确认本机代理设置，本次未启动游戏；请检查系统代理地址和端口。"
_STOP_MESSAGE = "检测到暂停或登录保护，已停止等待本机代理；尚未启动游戏。"
_UNKNOWN_STOP_MESSAGE = "无法确认暂停或登录保护状态，已停止本机代理预检；尚未启动游戏。"


def _stop_message(stop_reason):
    if stop_reason is None:
        return ""
    try:
        return _STOP_MESSAGE if stop_reason() else ""
    except Exception:
        # Do not echo a callback exception or its account-related details.
        return _UNKNOWN_STOP_MESSAGE


def _local_proxy():
    """Return an effective loopback HTTPS proxy, without DNS or external I/O."""
    proxies = urllib.request.getproxies()
    proxy = proxies.get("https") or proxies.get("all")
    bypass = urllib.request.proxy_bypass
    if not proxy:
        # On Windows, getproxies() uses the entire environment dictionary as
        # soon as even HTTP_PROXY or NO_PROXY exists. Neither alone overrides
        # the game's HTTPS WinINET proxy, so retain that system setting.
        registry = getattr(urllib.request, "getproxies_registry", None)
        if callable(registry):
            proxies = registry()
            proxy = proxies.get("https") or proxies.get("all")
            bypass = getattr(urllib.request, "proxy_bypass_registry", bypass)
    if not proxy or bypass(_LOGIN_HOST):
        return None
    if not isinstance(proxy, str):
        raise ValueError("invalid proxy configuration")
    parsed = urlsplit(proxy if "://" in proxy else "//" + proxy)
    host = parsed.hostname
    if not host:
        return None
    host = host.rstrip(".").lower()
    if host == "localhost":
        local = True
    else:
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = False
    if not local:
        return None
    # Access .port only after identifying a loopback host. A remote proxy is
    # deliberately outside this check and is never resolved or connected to.
    port = parsed.port
    if port is None:
        port = {"https": 443, "socks": 1080, "socks4": 1080, "socks5": 1080,
                "socks5h": 1080, "ftp": 21}.get(parsed.scheme.lower(), 80)
    if not 1 <= port <= 65535:
        raise ValueError("invalid local proxy port")
    return host, port


def wait_for_network(game, *, timeout_s=120, stop_reason=None, logger=None):
    """Wait at most two minutes for a configured loopback proxy to listen.

    Direct connections, effective proxy bypass and remote proxies return
    immediately. Only a local TCP handshake is attempted; no HTTP request,
    credentials, environment changes or proxy-program startup is performed.
    """
    try:
        if isinstance(timeout_s, bool):
            raise ValueError("invalid time budget")
        budget = float(timeout_s)
        if not math.isfinite(budget) or budget < 0:
            raise ValueError("invalid time budget")
        budget = min(budget, 120.0)
    except (TypeError, ValueError, OverflowError):
        return False, "本机代理预检时限无效，本次未启动游戏。"
    logger = logger if logger is not None else logging.getLogger(__name__)
    deadline = time.monotonic() + budget
    waiting = False
    last_report = float("-inf")
    while True:
        reason = _stop_message(stop_reason)
        if reason:
            return False, reason
        try:
            target = _local_proxy()
        except (OSError, ValueError, TypeError, AttributeError):
            logger.warning("[network] %s", _CONFIG_MESSAGE)
            return False, _CONFIG_MESSAGE
        if target is None:
            return True, "当前连接无需等待本机代理。"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning("[network] %s", _TIMEOUT_MESSAGE)
            return False, _TIMEOUT_MESSAGE
        connection = None
        try:
            connection = socket.create_connection(target, timeout=min(1.0, remaining))
        except OSError:
            waiting = True
        else:
            reason = _stop_message(stop_reason)
            if reason:
                return False, reason
            if waiting:
                logger.info("[network] 本机代理端口已就绪，可以继续启动准备。")
            return True, "本机代理端口已就绪，可以继续启动准备。"
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
        reason = _stop_message(stop_reason)
        if reason:
            return False, reason
        now = time.monotonic()
        if now - last_report >= 15:
            logger.info("[network] %s", _WAIT_MESSAGE)
            last_report = now
        remaining = deadline - now
        if remaining <= 0:
            logger.warning("[network] %s", _TIMEOUT_MESSAGE)
            return False, _TIMEOUT_MESSAGE
        time.sleep(min(2.0, remaining))
