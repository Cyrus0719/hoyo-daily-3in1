# -*- coding: utf-8 -*-
"""
社区工具下载器：从各工具官方 GitHub Releases 一键下载并解压到标准位置。
  - bettergi   -> tools/BetterGI/BetterGI/BetterGI.exe
  - march7th   -> tools/March7thAssistant/March 7th Assistant.exe
  - onedragon  -> OneDragon-ref/（自带 runtime 的官方打包版）
支持代理、断点重下（临时文件）、进度回调。仅下载官方发布物，不修改其内容。
"""
import json, os, re, shutil, stat, subprocess, tempfile, threading, time, urllib.request, zipfile
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
DL_DIR = BASE / "downloads"

# key -> (GitHub 仓库, 资产名匹配规则, 解压目标, 说明)
TOOLS = {
    "bettergi": {
        "repo": "babalae/better-genshin-impact",
        "match": "BetterGI_v", "ext": ".7z",
        # 跟最新（0.67.0 起恢复）：BetterGI 自己也开着自动更新，这里再钉死版本就会互相打架。
        # 版本检查见 updates()，装了新版本会在配置中心「工具」页显示。
        "tag": "",
        "target": "tools/BetterGI/BetterGI",
        "preserve": ["User"],
        "exe": "tools/BetterGI/BetterGI/BetterGI.exe",
        "desc": "原神 · BetterGI（免安装 7z 包，可一键更新到最新）",
    },
    "march7th": {
        "repo": "moesnow/March7thAssistant",
        # 优先 .7z：官方 full.7z 453MB，full.zip 686MB —— 少下 230MB，还更快
        "match": "March7thAssistant_full", "ext": [".7z", ".zip"],
        "target": "tools/March7thAssistant",
        "preserve": ["config.yaml", "config", "logs"],
        "exe": "tools/March7thAssistant/March7th Assistant.exe",
        "desc": "崩铁 · March7thAssistant（完整包）",
    },
    "onedragon": {
        "repo": "OneDragon-Anything/ZenlessZoneZero-OneDragon",
        "match": "WithRuntime-Full", "ext": ".zip",
        "target": "OneDragon-ref",
        "preserve": ["config", ".env", ".venv", ".install", ".git", ".log", "logs", "plugins"],
        "exe": "",
        "desc": "绝区零 · OneDragon（自带运行时的官方打包版）",
    },
}

STATE = {"running": False, "tool": "", "phase": "", "percent": 0, "msg": "", "done": [], "log": []}
INSTALL_LOCK = threading.Lock()

# ---------------------------------------------------------------- 下载源
# 社区经验：GitHub 直连在国内时好时坏（SSL 断流 / 几 KB/s），所以这里给三条路，
# 下载时按顺序自动换源，界面里也能手动指定「只用哪一个」。
SOURCES = {
    "direct": {"name": "GitHub 直连", "kind": "direct", "note": "官方地址；国内经常被卡住或断流"},
    "ghproxy": {"name": "gh-proxy.com 国内镜像", "kind": "mirror",
                "prefix": "https://gh-proxy.com/", "note": "国内可直连，实测比直连快"},
    "local": {"name": "本机代理（127.0.0.1:7897）", "kind": "proxy",
              "proxy": "http://127.0.0.1:7897", "note": "需要你自己开着 Clash / v2ray 一类的代理"},
}
_DEFAULT_ORDER = ["direct", "ghproxy", "local"]
_SRC_FILE = BASE / "config" / "download_sources.json"


def _source_config():
    try:
        data = json.loads(_SRC_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    return data if isinstance(data, dict) else {}


def _read_sources():
    data = _source_config()
    extra = [str(m).strip() for m in (data.get("extra_mirrors") or []) if str(m).strip()]
    available = list(_DEFAULT_ORDER) + ["extra%d" % i for i in range(len(extra))]
    order = list(dict.fromkeys(s for s in (data.get("order") or []) if s in available))
    for s in available:
        if s not in order:
            order.append(s)
    return order, extra


def sources_info():
    """给界面的下载源列表（含顺序与额外镜像）。"""
    order, extra = _read_sources()
    rows = []
    for sid in order:
        if sid not in SOURCES:
            continue
        info = dict(SOURCES[sid])
        info["id"] = sid
        info["enabled"] = True
        rows.append(info)
    # Keep mirror IDs tied to their stored list indexes; UI order is separate.
    for i, m in enumerate(extra):
        rows.append({"id": "extra%d" % i, "name": "自定义镜像 %s" % m, "kind": "mirror",
                     "prefix": m, "note": "你自己加的镜像前缀", "enabled": True})
    return {"order": order, "extra_mirrors": extra, "sources": rows,
            "proxy_configured": any(SOURCES.get(s, {}).get("kind") == "proxy" for s in order)}


def save_sources(order=None, extra_mirrors=None, proxy=""):
    cur_order, cur_extra = _read_sources()
    if extra_mirrors is not None:
        cur_extra = [str(m).strip() for m in extra_mirrors if str(m).strip()]
    available = list(_DEFAULT_ORDER) + ["extra%d" % i for i in range(len(cur_extra))]
    cur_order = list(dict.fromkeys(s for s in (order if order is not None else cur_order) if s in available))
    for s in available:
        if s not in cur_order:
            cur_order.append(s)
    _SRC_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = {"order": cur_order, "extra_mirrors": cur_extra}
    saved_proxy = proxy or _source_config().get("proxy") or ""
    if saved_proxy:
        data["proxy"] = saved_proxy
    _SRC_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sources_info()


def _url_for(sid, url):
    """把官方 URL 换成某个源上的地址；返回 (url, proxy)。"""
    if sid in SOURCES:
        info = SOURCES[sid]
    else:
        _order, extra = _read_sources()
        try:
            idx = int(sid.replace("extra", ""))
            info = {"kind": "mirror", "prefix": extra[idx]}
        except Exception:  # noqa: BLE001
            info = {"kind": "direct"}
    if info.get("kind") == "mirror":
        return (info.get("prefix") or "") + url, ""
    if info.get("kind") == "proxy":
        return url, _source_config().get("proxy") or info.get("proxy") or ""
    return url, ""


def _log(msg):
    STATE["log"].append("%s %s" % (time.strftime("%H:%M:%S"), msg))
    STATE["log"] = STATE["log"][-200:]
    STATE["msg"] = msg


def _opener(proxy: str):
    handlers = [_SafeRedirect()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _headers(url: str, token: str = ""):
    headers = {"User-Agent": "hoyo-daily-3in1"}
    # Public release downloads need no credentials. Never forward a PAT to a mirror.
    parsed = urlsplit(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("下载地址不允许包含账号密码")
    if token and parsed.scheme == "https" and parsed.hostname == "api.github.com":
        headers["Authorization"] = "token " + token
    return headers


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("重定向地址不允许包含账号密码")
        if urlsplit(req.full_url).scheme == "https" and parsed.scheme != "https":
            raise ValueError("已拒绝将 HTTPS 下载降级为明文连接")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and not _headers(newurl, "check").get("Authorization"):
            redirected.remove_header("Authorization")
        return redirected


def _api_json(url: str, token: str = "", proxy: str = ""):
    """GitHub API 也用多源兜底：直连失败就换镜像/本机代理。"""
    order, _extra = _read_sources()
    errs = []
    for sid in order:
        u, p = _url_for(sid, url)
        try:
            req = urllib.request.Request(u, headers=_headers(u, token))
            with _opener(p or proxy).open(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            errs.append("%s：%s" % (SOURCES.get(sid, {}).get("name", sid), str(e)[:60]))
    raise RuntimeError("接口请求失败（" + "；".join(errs) + "）")


def latest_asset(repo: str, match: str, ext, proxy: str = "", token: str = "", tag: str = ""):
    """查 release（给了 tag 就查指定版本，否则查最新），返回 (名称, 下载地址, 大小)。

    ext 可以是字符串或列表：列表表示"优先顺序"（三月七的 .7z 比 .zip 小 230MB）。
    """
    api = ("https://api.github.com/repos/%s/releases/tags/%s" % (repo, tag)) if tag \
        else ("https://api.github.com/repos/%s/releases/latest" % repo)
    data = _api_json(api, token or default_token(), proxy)
    exts = [ext] if isinstance(ext, str) else list(ext)
    exts = [e.lower() for e in exts]
    best = None
    for a in data.get("assets", []):
        n = a.get("name", "")
        low = n.lower()
        if match.lower() not in low:
            continue
        for i, e in enumerate(exts):
            if low.endswith(e):
                if best is None or i < best[0]:
                    best = (i, n, a["browser_download_url"], a.get("size", 0))
                break
    if best:
        return best[1], best[2], best[3]
    raise RuntimeError("未找到匹配资产 %s*%s（仓库 %s）" % (match, "|".join(exts), repo))


def _download_one(url: str, dest: Path, proxy: str = "", token: str = ""):
    """分块下载 + 进度（支持续传：存在 .part 时从断点继续）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    headers = _headers(url, token)
    done = part.stat().st_size if part.exists() else 0
    if done:
        headers["Range"] = "bytes=%d-" % done
    req = urllib.request.Request(url, headers=headers)
    with _opener(proxy).open(req, timeout=120) as r:
        mode = "ab" if done and r.status == 206 else "wb"
        if mode == "wb":
            done = 0
        expected = int(r.headers.get("Content-Length") or 0)
        total = expected + done
        received = 0
        with open(part, mode) as f:
            while True:
                chunk = r.read(1024 * 512)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                received += len(chunk)
                if total:
                    STATE["percent"] = int(done * 100 / total)
                    STATE["phase"] = "下载中 %d%%（%.0f/%.0f MB）" % (STATE["percent"], done/1048576, total/1048576)
        if expected and received != expected:
            raise RuntimeError("下载不完整：预期 %d 字节，实际收到 %d 字节" % (expected, received))
    part.replace(dest)
    return dest


_PART = lambda dest: dest.with_suffix(dest.suffix + ".part")


def _drop_part(dest: Path):
    try:
        p = _PART(dest)
        if p.exists():
            p.unlink()
    except OSError:
        pass


def download(url: str, dest: Path, token: str = "", source: str = "", proxy: str = ""):
    """按指定源下载（不换源）。source 为空时用列表里第一个。"""
    order, _extra = _read_sources()
    sid = source or order[0]
    u, p = _url_for(sid, url)
    name = SOURCES.get(sid, {}).get("name", sid)
    _log("下载源：%s" % name)
    return _download_one(u, dest, p or proxy, token)


def download_any(url: str, dest: Path, token: str = "", order=None, proxy: str = ""):
    """按源的顺序依次尝试，谁先用谁（每个源都失败才整体失败）。"""
    order = list(order or _read_sources()[0])
    tried = []
    for sid in order:
        u, p = _url_for(sid, url)
        name = SOURCES.get(sid, {}).get("name", sid)
        _log("尝试下载源：%s" % name)
        try:
            _download_one(u, dest, p or proxy, token)
            _log("下载完成（源：%s）" % name)
            return {"source": sid, "name": name, "tried": tried}
        except Exception as e:  # noqa: BLE001
            tried.append("%s：%s" % (name, str(e)[:80]))
            _log("该源失败（%s）：%s" % (name, str(e)[:100]))
            _drop_part(dest)  # 换源不续传，避免拼出坏包
    raise RuntimeError("所有下载源都失败：" + "；".join(tried))


def probe_sources(url: str = "", token: str = "", sample_mb: int = 2):
    """测速：对每个源各取 2MB，返回速度（KB/s）。给界面「测速」按钮用。"""
    if not url:
        try:
            info = TOOLS["march7th"]
            _n, url, _s = latest_asset(info["repo"], info["match"], ".7z", "", token)
        except Exception as e:  # noqa: BLE001
            return {"error": "拿不到测速用的文件：%s" % str(e)[:100], "rows": []}
    order, extra = _read_sources()
    ids = list(order)
    rows = []
    nbytes = int(sample_mb * 1024 * 1024)
    for sid in ids:
        u, p = _url_for(sid, url)
        name = SOURCES.get(sid, {}).get("name", sid)
        t0 = time.time()
        got, err = 0, ""
        try:
            headers = _headers(u, token)
            headers["Range"] = "bytes=0-%d" % (nbytes - 1)
            with _opener(p).open(urllib.request.Request(u, headers=headers), timeout=25) as r:
                while got < nbytes:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    got += len(chunk)
        except Exception as e:  # noqa: BLE001
            err = str(e)[:120]
        dt = max(time.time() - t0, 0.001)
        rows.append({"id": sid, "name": name, "ok": bool(got) and not err,
                     "kbs": int(got / 1024 / dt), "bytes": got, "error": err})
    return {"rows": rows}


def _archive_name(name):
    normalized = str(name).replace("\\", "/")
    parts = normalized.split("/")
    if normalized.startswith("/") or any(p == ".." or ":" in p for p in parts):
        raise ValueError("安装包包含不安全路径")
    return normalized


def _is_link(path):
    attrs = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def extract(archive: Path, target: Path, preserve=(), expected=""):
    """先完整解压校验，再合并更新；保留用户数据，并备份将保留的内容。"""
    archive, target = Path(archive), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Each tool's target is its application root; only the archive wrapper is stripped.
    with tempfile.TemporaryDirectory(prefix=".%s-extract-" % target.name, dir=target.parent) as folder:
        tmp = Path(folder)
        if archive.suffix.lower() == ".zip":
            with zipfile.ZipFile(archive) as z:
                for member in z.infolist():
                    _archive_name(member.filename)
                    if stat.S_ISLNK(member.external_attr >> 16):
                        raise ValueError("安装包不允许符号链接")
                z.extractall(tmp)
        else:
            bsdtar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
            exe = str(bsdtar) if bsdtar.exists() else "tar"

            def _tar(args):
                p = subprocess.run([exe] + args, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=3600,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if p.returncode != 0:
                    raise RuntimeError("解压失败（%s）：%s" % (archive.name, (p.stderr or p.stdout or "未知错误")[:200]))
                return p.stdout or ""

            for name in _tar(["-tf", str(archive)]).splitlines():
                _archive_name(name)
            for row in _tar(["-tvf", str(archive)]).splitlines():
                if row and row[0] not in ("-", "d"):
                    raise ValueError("安装包不允许链接或特殊文件")
            _tar(["-xf", str(archive), "-C", str(tmp)])
        entries = list(tmp.iterdir())
        if not entries:
            raise RuntimeError("安装包为空，没有更新现有安装")
        src = entries[0] if len(entries) == 1 and entries[0].is_dir() else tmp
        if expected and not (src / expected).is_file():
            raise RuntimeError("安装包布局不兼容，缺少 %s；现有安装未修改" % expected)
        files = list(src.rglob("*"))
        for item in files:
            if _is_link(item):
                raise ValueError("安装包不允许链接")
            dst = target / item.relative_to(src)
            for part in [dst] + list(dst.parents):
                if part == target.parent:
                    break
                if part.exists() and _is_link(part):
                    raise ValueError("安装目录包含链接，已停止更新")
        protected = {str(x).replace("\\", "/").lower() for x in preserve}
        existing = []
        if target.exists():
            existing = [p for p in target.iterdir() if p.name.lower() in protected]
        if existing:
            backups = BASE / "config" / "backup" / "tool_updates"
            backups.mkdir(parents=True, exist_ok=True)
            backup_dir = Path(tempfile.mkdtemp(prefix=target.name + "-" + time.strftime("%Y%m%d-%H%M%S") + "-", dir=backups))
            for item in existing:
                if _is_link(item):
                    raise ValueError("用户配置包含链接，已停止更新")
                if item.is_dir():
                    if any(_is_link(p) for p in item.rglob("*")):
                        raise ValueError("用户配置包含链接，已停止更新")
                    shutil.copytree(item, backup_dir / item.name)
                else:
                    shutil.copy2(item, backup_dir / item.name)
            _log("用户配置已备份到 config/backup/tool_updates/" + backup_dir.name)
        # Finish every potentially failing copy before touching the existing install.
        for item in existing:
            dst = src / item.name
            if item.is_dir():
                shutil.copytree(item, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dst)
        rollback = None
        if target.exists():
            rollback = Path(tempfile.mkdtemp(prefix=".%s-previous-" % target.name, dir=target.parent))
            rollback.rmdir()  # reserve a unique sibling name for the atomic rename
            os.replace(target, rollback)
        try:
            os.replace(src, target)
        except OSError as install_error:
            if rollback is not None:
                try:
                    os.replace(rollback, target)
                except OSError as restore_error:
                    raise RuntimeError("更新中止；原安装保留在 %s，请恢复该目录" % rollback) from restore_error
            raise RuntimeError("更新失败，原安装已保留") from install_error
        if rollback is not None:
            # The only recursive removal is the unique sibling we just renamed ourselves.
            parent = target.parent.resolve()
            if (rollback.resolve().parent != parent or
                    not rollback.name.startswith(".%s-previous-" % target.name) or _is_link(rollback)):
                raise RuntimeError("旧版本目录校验失败，已保留该目录")
            try:
                shutil.rmtree(rollback)
            except OSError:
                _log("新版已安装；旧目录暂未清理：" + rollback.name)


def tool_running(key: str):
    root = str((BASE / TOOLS[key]["target"]).resolve()).rstrip("\\/") + os.sep
    literal = "'" + root.replace("'", "''") + "'"
    script = ("$ErrorActionPreference='Stop'; $root=" + literal + "; "
              "$running=Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
              "(($_.ExecutablePath -and $_.ExecutablePath.StartsWith($root,[System.StringComparison]::OrdinalIgnoreCase)) -or "
              "($_.CommandLine -and $_.CommandLine.IndexOf($root,[System.StringComparison]::OrdinalIgnoreCase) -ge 0)) }; "
              "if($running){'RUNNING'}else{'STOPPED'}")
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=20,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or result.stdout.strip() not in ("RUNNING", "STOPPED"):
        raise RuntimeError("无法确认工具是否退出，请先手动退出游戏和上游工具后重试")
    return result.stdout.strip() == "RUNNING"


def install_one(key: str, proxy: str = "", token: str = ""):
    info = TOOLS[key]
    if tool_running(key):
        raise RuntimeError("工具正在运行，请先退出后再更新")
    name, url, size = latest_asset(info["repo"], info["match"], info["ext"], proxy, token,
                                  tag=info.get("tag", ""))
    _log("找到 %s（%.0f MB）" % (name, size / 1048576))
    if Path(name).name != name or "/" in name or "\\" in name or ":" in name:
        raise ValueError("发布资源文件名不合法")
    archive = DL_DIR / name
    if archive.exists() and archive.stat().st_size == size:
        _log("已存在同名完整安装包，跳过下载")
    else:
        got = download_any(url, archive, token=token, proxy=proxy)
        STATE["source"] = got.get("name", "")
        _log("下载完成，使用源：%s" % got.get("name", ""))
    _log("解压中…")
    STATE["phase"] = "解压中…"
    if size and archive.stat().st_size != size:
        raise RuntimeError("下载文件大小与官方发布记录不符，已停止安装")
    expected = Path(info["exe"]).name if info.get("exe") else "src/zzz_od/gui/app.py"
    if tool_running(key):
        raise RuntimeError("工具已在下载期间启动，请退出后重试；安装包已保留")
    extract(archive, BASE / info["target"], preserve=info.get("preserve", ()), expected=expected)
    try:  # 记下这次装的是哪个 release，下次好比对（上游自己不一定写版本号）
        tag = info.get("tag") or latest_tag(info["repo"], proxy, token)
        if tag:
            (BASE / info["target"] / ".installed_version").write_text(tag + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    _log("完成：%s" % info["desc"])


def _install_claimed(keys, proxy: str = "", token: str = ""):
    STATE.update({"running": True, "done": [], "percent": 0, "phase": "准备中", "log": []})
    try:
        for k in keys:
            if k not in TOOLS:
                continue
            STATE["tool"] = k
            _log("=== 开始安装 %s ===" % TOOLS[k]["desc"])
            install_one(k, proxy, token)
            STATE["done"].append(k)
    except Exception as e:
        _log("失败：%s" % e)
        STATE["phase"] = "失败：%s" % e
    finally:
        STATE["running"] = False
        STATE["phase"] = STATE["phase"] if STATE["phase"].startswith("失败") else "全部完成"
        INSTALL_LOCK.release()


def install(keys, proxy: str = "", token: str = ""):
    if not INSTALL_LOCK.acquire(blocking=False):
        return False
    _install_claimed(keys, proxy, token)
    return True


def start_install(keys):
    if not INSTALL_LOCK.acquire(blocking=False):
        return False
    STATE["running"] = True
    try:
        threading.Thread(target=_install_claimed, args=(keys,), daemon=True).start()
    except Exception:
        STATE["running"] = False
        INSTALL_LOCK.release()
        raise
    return True


def _installed(info):
    expected = BASE / info["exe"] if info.get("exe") else BASE / info["target"] / "src" / "zzz_od" / "gui" / "app.py"
    return expected.is_file()


def status():
    return {"running": STATE["running"], "tool": STATE["tool"], "phase": STATE["phase"],
            "percent": STATE["percent"], "done": STATE["done"], "log": STATE["log"][-40:],
            "installed": {k: _installed(v) for k, v in TOOLS.items()}}

# ---------------------------------------------------------------- 版本 / 检查更新
def _read(p: Path, n: int = 200) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore").strip()[:n]
    except Exception:  # noqa: BLE001
        return ""


def installed_version(key: str) -> str:
    """读本机已装版本。读不到就返回空字符串（界面上显示「未记录」，不是 0）。"""
    info = TOOLS[key]
    base = BASE / info["target"]
    if key == "bettergi":
        # BetterGI 自己把当前版本写在这里
        try:
            cfg_path = base / "User" / "config.json"
            marker = base / ".installed_version"
            if marker.is_file() and (not cfg_path.is_file() or marker.stat().st_mtime > cfg_path.stat().st_mtime):
                return _read(marker)
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            return str((cfg.get("commonConfig") or {}).get("runForVersion") or "").strip()
        except Exception:  # noqa: BLE001
            return ""
    if key == "march7th":
        # 它的 target 是 tools/（包里带一层 March7thAssistant），所以从 exe 反推目录
        return _read(base / "assets" / "config" / "version.txt")
    # 绝区零：上游源码里 __version__ 是占位 v0.0.0，只能靠我们自己装的标记
    return _read(base / ".installed_version")


def default_token() -> str:
    """GitHub token：环境变量 GITHUB_TOKEN 优先，其次是 config/github_token.txt（已 gitignore）。
    匿名调用每小时只有 60 次，检查更新很容易撞限流。"""
    tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if tok:
        return tok
    return _read(BASE / "config" / "github_token.txt", 200)


def latest_tag(repo: str, proxy: str = "", token: str = "") -> str:
    data = _api_json("https://api.github.com/repos/%s/releases/latest" % repo,
                     token or default_token(), proxy)
    return str(data.get("tag_name") or "").strip()


_UPD = {"t": 0.0, "data": None}


def updates(proxy: str = "", token: str = "", force: bool = False, ttl: int = 1800):
    """检查三个上游工具是否有新版。缓存 30 分钟（GitHub 匿名 API 每小时 60 次）。"""
    now = time.time()
    if not force and _UPD["data"] is not None and now - _UPD["t"] < ttl:
        return _UPD["data"]
    out = []
    token = token or default_token()
    for key, info in TOOLS.items():
        cur = installed_version(key)
        item = {"key": key, "desc": info["desc"], "installed": cur, "latest": "",
                "has_update": None, "error": "", "installed_ok": _installed(info)}
        try:
            tag = latest_tag(info["repo"], proxy, token)
            item["latest"] = tag
            if tag and cur:
                item["has_update"] = _norm_ver(tag) != _norm_ver(cur)
            else:
                item["has_update"] = None      # 版本未知就别瞎说"有新版"
        except Exception as e:  # noqa: BLE001
            item["error"] = "查询失败：%s" % str(e)[:120]
        out.append(item)
    _UPD.update({"t": now, "data": out})
    return out


def _norm_ver(v: str) -> str:
    v = str(v or "").strip().lower().lstrip("v")
    return re.sub(r"[^0-9a-z.]", "", v)


def summary_line(proxy: str = "", token: str = "") -> str:
    """一行摘要，给每日运行日志用。"""
    try:
        rows = updates(proxy, token)
    except Exception as e:  # noqa: BLE001
        return "检查更新失败：%s" % str(e)[:100]
    parts = []
    for r in rows:
        name = {"bettergi": "BetterGI", "march7th": "三月七", "onedragon": "OneDragon"}.get(r["key"], r["key"])
        if r["error"]:
            parts.append("%s 查询失败" % name)
        elif r["has_update"]:
            parts.append("%s %s→%s 有新版本" % (name, r["installed"] or "?", r["latest"]))
        else:
            parts.append("%s %s" % (name, r["latest"] or r["installed"] or "?"))
    return "；".join(parts)
