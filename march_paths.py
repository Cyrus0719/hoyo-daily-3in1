"""March7th Assistant's legacy and userdata layouts. No launcher side effects."""
import os
from pathlib import Path


def install_dir(base):
    return Path(os.environ.get("HOYO_MARCH7TH_DIR") or (base / "tools" / "March7thAssistant"))


def _present(path):
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False
    except PermissionError:
        # Never treat protected data created by an elevated launch as missing.
        return True


def config_path(root):
    native = root / "userdata" / "config.yaml"
    legacy = root / "config.yaml"
    if _present(native) or _present(native.parent / "migration.json"):
        return native
    # Leave an unmigrated config in place for upstream's own first-run migration.
    if _present(legacy):
        return legacy
    if _present(native.parent) or _present(root / "m7a.exe"):
        return native
    return legacy


def log_files(root):
    """Ignore config_diag.log, crash dumps and per-task diagnostic streams."""
    files = []
    for directory in (root / "userdata" / "logs", root / "logs"):
        try:
            for path in directory.glob("*.log"):
                if path.name.lower() == "config_diag.log":
                    continue
                if path.is_file():
                    files.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    return [p for _, p in sorted(files, key=lambda pair: pair[0], reverse=True)]


def latest_log(root, console):
    logs = log_files(root)
    return logs[0] if logs else (console if console.is_file() else None)
