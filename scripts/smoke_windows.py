"""Exercise a clean bundled app with its own Python, without games or tasks."""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer


def smoke(app: Path):
    app = app.resolve(strict=True)
    expected = app / ".runtime" / "python.exe"
    if Path(sys.executable).resolve() != expected.resolve():
        raise RuntimeError("Smoke test must run under the bundle's private Python")
    os.environ.pop("PYTHONHOME", None)
    os.environ.pop("PYTHONPATH", None)
    os.environ["PATH"] = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(app))
    for name in ("yaml", "py7zr", "PIL.ImageGrab", "pyautogui", "pyperclip",
                 "config_center.api", "auto_daily", "app_runtime", "first_use"):
        importlib.import_module(name)
    import app_runtime
    import first_use
    from config_center import api

    assert app_runtime.resolve_python(base=app) == expected.resolve()
    assert app_runtime.script_command("auto_daily.py", base=app)[0] == str(expected.resolve())
    assert not (app / ".venv").exists()
    assert not (app / "config" / "accounts.yaml").exists()
    assert not (app / "tools").exists()
    assert not (app / "OneDragon-ref").exists()
    assert first_use.ensure_defaults(app)
    settings = importlib.import_module("yaml").safe_load((app / "config/daily_config.yaml").read_text(encoding="utf-8"))
    assert settings["scheduler"]["enabled"] is False
    assert settings["auto_login"] is False
    assert all(not value.get("client_path") for value in settings["games"].values())
    server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        origin = "http://127.0.0.1:" + str(server.server_port)
        with opener.open(origin + "/", timeout=15) as response:
            assert b"app.js" in response.read()
        with opener.open(origin + "/api/setup", timeout=30) as response:
            setup = json.load(response)
            assert len(setup["games"]) == 3
            assert all(not item["installed"] for item in setup["games"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()
    # The PE launcher must find the same runtime with no Python in PATH.
    result = subprocess.run([str(app / "HoYoDaily.exe"), "--check-runtime"],
                            cwd=app, capture_output=True, text=True, timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("Native launcher private-runtime check failed: " + result.stderr[:500])
    print(json.dumps({"ok": True, "python": sys.version.split()[0], "system_python_required": False,
                      "native_launcher": True, "first_use_http": True, "games_started": 0}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True, type=Path)
    smoke(parser.parse_args().app)
