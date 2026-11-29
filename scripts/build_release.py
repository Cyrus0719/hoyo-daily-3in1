"""Build a source-only ZIP from Git's tracked files, never the live installation."""
import argparse
from pathlib import Path
import re
import subprocess
import zipfile


def build(version, base=None):
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?", version):
        raise ValueError("invalid release version")
    base = Path(base or Path(__file__).resolve().parents[1])
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=base).decode("utf-8").split("\0")
    dist = base / "dist"
    dist.mkdir(exist_ok=True)
    target = dist / ("hoyo-daily-3in1-" + version + ".zip")
    private = ("logs/", "downloads/", "tools/", "OneDragon-ref/", ".venv/")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(filter(None, tracked)):
            if name.startswith(private) or (name.startswith("config/") and name != "config/daily_config.example.yaml"):
                raise ValueError("private/runtime file unexpectedly tracked: " + name)
            path = base / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("release input is missing or is a symlink: " + name)
            archive.write(path, "hoyo-daily-3in1/" + name)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    print(build(parser.parse_args().version))
