"""Check and stage official application updates; applying one stays interactive.

This module never replaces application source, runtime, accounts or configuration.
Only a verified installer in this installation's downloads directory can be opened.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import urllib.request

from app_version import VERSION
import tools_manager as tm

BASE = Path(__file__).resolve().parent
REPOSITORY = "Cyrus0719/hoyo-daily-3in1"
API_URL = "https://api.github.com/repos/" + REPOSITORY + "/releases/latest"
RELEASE_HOME = "https://github.com/" + REPOSITORY + "/releases"
_VERSION = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z")
_LOCK = threading.RLock()
_CHECK_TTL = 1800
_LAST_CHECK = None
_CHECKING = False
_DOWNLOADING = False
_OPENING = False
_RELEASE = None
_READY = None
_STATE = {"phase": "idle", "latest": "", "has_update": False, "summary": "",
          "release_url": RELEASE_HOME, "progress": 0,
          "message": "可检查本项目的新版本；不会自动安装。"}


def _version(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("invalid stable release version")
    return tuple(map(int, match.groups()))


def installed_version():
    try:
        manifest = json.loads((BASE / "package-manifest.json").read_text(encoding="utf-8"))
        value = manifest.get("version")
        if manifest.get("product") == "HoYoDaily" and manifest.get("platform") == "windows-x64":
            _version(value)
            return "v" + value.removeprefix("v")
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return "v" + VERSION.removeprefix("v")


def _is_packaged():
    return all(path.is_file() and not path.is_symlink() for path in
               (BASE / "HoYoDaily.exe", BASE / ".runtime" / "python.exe"))


def _installation_kind():
    # A development checkout should retain its Git history and environment.
    # Older deployed source ZIPs are still installations with real user data;
    # upgrade them in place instead of silently creating a second empty app.
    if (BASE / ".git").exists():
        return "source"
    if _is_packaged():
        return "packaged"
    if all(path.is_file() for path in (BASE / "auto_daily.py", BASE / "config_center" / "api.py")):
        return "legacy"
    return "source"


def get_state():
    """Return fast local state; polling never performs network I/O."""
    with _LOCK:
        kind = _installation_kind()
        return {**_STATE, "current": installed_version(), "is_packaged": _is_packaged(),
                "installation_kind": kind, "updates_in_place": kind != "source",
                "checking": _CHECKING, "running": _CHECKING or _DOWNLOADING,
                "download_ready": _READY is not None,
                "can_download": bool(_RELEASE and _STATE["has_update"] and not
                                     (_CHECKING or _DOWNLOADING or _OPENING)),
                "can_install": bool(_READY and _STATE["phase"] == "ready" and not
                                    (_CHECKING or _DOWNLOADING or _OPENING))}


def get_status(force=False):
    """Schedule at most one bounded background check and return immediately."""
    global _CHECKING
    with _LOCK:
        stale = _LAST_CHECK is None or time.monotonic() - _LAST_CHECK >= _CHECK_TTL
        if (force or stale) and not (_CHECKING or _DOWNLOADING or _OPENING):
            _CHECKING = True
            _STATE.update(phase="checking", message="正在检查本项目新版本…")
            try:
                threading.Thread(target=_check_worker, daemon=True).start()
            except Exception:
                _CHECKING = False
                _STATE.update(phase="error", message="版本检查未能启动，请重试。")
        return get_state()


def _fetch_release():
    # Authoritative metadata (and therefore the expected checksum) never uses a
    # third-party mirror. The optional local proxy still verifies GitHub TLS.
    token = tm.default_token()
    proxies = [""]
    for source in tm._read_sources()[0]:
        _url, proxy = tm._url_for(source, API_URL)
        if proxy and proxy not in proxies:
            proxies.append(proxy)
    for proxy in proxies[:2]:
        try:
            request = urllib.request.Request(API_URL, headers={
                **tm._headers(API_URL, token), "Accept": "application/vnd.github+json"})
            with tm._opener(proxy).open(request, timeout=10) as response:
                body = response.read(2 * 1024 * 1024 + 1)
                if len(body) > 2 * 1024 * 1024:
                    raise ValueError("release metadata too large")
                return json.loads(body.decode("utf-8"))
        except (OSError, ValueError):
            continue
    raise RuntimeError("official release metadata unavailable")


def _validate_release(data):
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        raise ValueError("not a stable public release")
    tag = data.get("tag_name")
    number = _version(tag)
    latest = "v" + ".".join(map(str, number))
    expected_page = RELEASE_HOME + "/tag/" + tag
    if data.get("html_url") != expected_page:
        raise ValueError("untrusted release location")
    newer = number > _version(installed_version())
    release = {"version": latest, "has_update": newer, "release_url": expected_page,
               "summary": "\n".join(str(data.get("body") or "").splitlines()[:24])[:4000]}
    if not newer:
        return release
    filename = "HoYoDaily-" + latest[1:] + "-Setup-x64.exe"
    candidates = [asset for asset in (data.get("assets") or [])
                  if isinstance(asset, dict) and asset.get("name") == filename]
    if len(candidates) != 1:
        raise ValueError("official installer is not ready")
    asset = candidates[0]
    expected_url = "https://github.com/" + REPOSITORY + "/releases/download/" + tag + "/" + filename
    digest = asset.get("digest") or ""
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != expected_url
            or not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest)):
        raise ValueError("unverified installer metadata")
    size = asset.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= 1024 ** 3:
        raise ValueError("invalid installer size")
    release.update(filename=filename, url=expected_url, digest=digest[7:].lower(), size=size)
    return release


def _check_worker():
    global _CHECKING, _LAST_CHECK, _RELEASE, _READY
    try:
        release = _validate_release(_fetch_release())
        with _LOCK:
            _RELEASE = release
            if _READY and (_READY["version"] != release["version"] or
                           _READY["digest"] != release.get("digest")):
                _READY = None
            if not release["has_update"]:
                _READY = None
            phase = "ready" if _READY else ("available" if release["has_update"] else "up_to_date")
            _STATE.update(phase=phase, latest=release["version"], has_update=release["has_update"],
                          summary=release["summary"], release_url=release["release_url"],
                          message=("安装包已校验，可打开安装向导。" if _READY else
                                   "发现新版本，可下载后打开安装向导。" if release["has_update"] else
                                   "当前版本已是最新。"))
    except Exception:
        with _LOCK:
            _RELEASE = None
            _READY = None
            _STATE.update(phase="error", has_update=False,
                          message="暂时无法确认官方版本或安装包校验信息，请稍后重试；也可查看发布页。")
    finally:
        with _LOCK:
            _CHECKING = False
            _LAST_CHECK = time.monotonic()


def _installer_target(filename):
    root = BASE.resolve()
    folder = root / "downloads" / "app-updates"
    if any(path.is_symlink() for path in (root / "downloads", folder)):
        raise ValueError("unsafe application update directory")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / filename
    if not folder.resolve().is_relative_to(root) or target.is_symlink():
        raise ValueError("unsafe application update directory")
    return target


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _progress(done, total):
    with _LOCK:
        _STATE["progress"] = min(99, int(done * 100 / total)) if total else 0


def _download_file(url, destination, size, digest):
    """Use configured transports while keeping job state separate from engines."""
    for source in tm._read_sources()[0]:
        try:
            download_url, proxy = tm._url_for(source, url)
            request = urllib.request.Request(download_url, headers=tm._headers(download_url))
            started, done = time.monotonic(), 0
            with tm._opener(proxy).open(request, timeout=15) as response, destination.open("wb") as stream:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > size or time.monotonic() - started > 600:
                        raise ValueError("installer transfer limit exceeded")
                    stream.write(chunk)
                    _progress(done, size)
            if done != size:
                raise ValueError("incomplete installer transfer")
            if _sha256(destination) != digest:
                raise ValueError("installer checksum mismatch")
            return
        except (OSError, ValueError):
            continue
    raise RuntimeError("installer download unavailable")


def start_download():
    global _DOWNLOADING
    with _LOCK:
        if _CHECKING or _DOWNLOADING or _OPENING:
            return {"ok": False, "error": "已有更新操作在进行，请稍候。"}
        if not _RELEASE or not _STATE["has_update"]:
            return {"ok": False, "error": "请先检查并确认有可下载的新版本。"}
        release = dict(_RELEASE)
        _DOWNLOADING = True
        _STATE.update(phase="downloading", progress=0, message="正在下载本项目安装包…")
        try:
            threading.Thread(target=_download_worker, args=(release,), daemon=True).start()
        except Exception:
            _DOWNLOADING = False
            _STATE.update(phase="error", message="下载未能启动，请重试。")
            return {"ok": False, "error": _STATE["message"]}
        return {"ok": True, "msg": "已开始下载；校验完成后可打开安装向导。"}


def _download_worker(release):
    global _DOWNLOADING, _READY
    temporary = None
    try:
        target = _installer_target(release["filename"])
        if not target.is_file() or target.stat().st_size != release["size"] or _sha256(target) != release["digest"]:
            fd, name = tempfile.mkstemp(prefix=".hoyo-update-", suffix=".part", dir=target.parent)
            os.close(fd)
            temporary = Path(name)
            _download_file(release["url"], temporary, release["size"], release["digest"])
            if temporary.stat().st_size != release["size"] or _sha256(temporary) != release["digest"]:
                raise ValueError("installer checksum mismatch")
            os.replace(temporary, target)
        with _LOCK:
            _READY = {"path": target, "digest": release["digest"], "version": release["version"]}
            message = ("安装包校验通过。打开安装向导后确认原安装目录；配置和已下载工具会保留。"
                       if _installation_kind() != "source" else
                       "安装包校验通过。当前是开发源码目录；打开向导后需选择安装位置。")
            _STATE.update(phase="ready", progress=100, message=message)
    except Exception:
        with _LOCK:
            _READY = None
            _STATE.update(phase="error", message="下载或 SHA256 校验失败，未安装任何内容；请重试。")
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        with _LOCK:
            _DOWNLOADING = False


def open_installer():
    """Open an interactive official installer; no silent execution or app kill."""
    global _OPENING, _READY
    with _LOCK:
        if _CHECKING or _DOWNLOADING or _OPENING or not _READY or _STATE["phase"] != "ready":
            return {"ok": False, "error": "请先下载并校验安装包。"}
        _OPENING = True
        ready = dict(_READY)
    try:
        target = ready["path"]
        if target != _installer_target(target.name) or not target.is_file() or _sha256(target) != ready["digest"]:
            with _LOCK:
                _READY = None
                _STATE.update(phase="error", message="安装包在下载后发生变化，请重新下载。")
            return {"ok": False, "error": "安装包在下载后发生变化，请重新下载。"}
        if os.name != "nt":
            return {"ok": False, "error": "安装向导仅支持 Windows。"}
        command = [str(target)]
        in_place = _installation_kind() != "source"
        if in_place:
            command.append("/DIR=" + str(BASE.resolve()))
        subprocess.Popen(command, cwd=str(target.parent), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        message = ("已打开安装向导。请确认原安装目录；如提示关闭配置中心，请按向导操作。" if in_place else
                   "已打开安装向导。当前是源码运行目录，请在向导中选择安装位置；不会自动覆盖源码目录。")
        with _LOCK:
            _STATE.update(phase="opened", message=message)
        return {"ok": True, "msg": message}
    except Exception:
        return {"ok": False, "error": "无法打开安装向导，请重试或从发布页下载安装。"}
    finally:
        with _LOCK:
            _OPENING = False
