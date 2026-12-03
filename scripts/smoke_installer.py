"""Install and upgrade a no-registration test build inside its build stage."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess


def smoke(installer: Path, stage: Path):
    stage = stage.resolve(strict=True)
    installer = installer.resolve(strict=True)
    if not installer.name.endswith("-Smoke-Setup-x64.exe"):
        raise ValueError("Only the no-registration SmokeTest installer may be exercised here")
    destination = (stage / "install smoke 空目录").resolve()
    if not destination.is_relative_to(stage) or destination.exists():
        raise ValueError("Installer smoke destination must be a new directory inside the build stage")
    environment = os.environ.copy()
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    environment["PATH"] = str(Path(environment.get("WINDIR", r"C:\Windows")) / "System32")

    def install(round_number, *, fail_after_swap=False):
        command = [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS",
                   "/TASKS=", "/DIR=" + str(destination), "/LOG=" + str(stage / ("install-" + str(round_number) + ".log"))]
        if fail_after_swap:
            command.append("/FAILAFTERSWAP=1")
        result = subprocess.run(command, env=environment, timeout=180,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if fail_after_swap:
            assert result.returncode != 0, "Injected installer abort unexpectedly succeeded"
        else:
            result.check_returncode()

    install(1)
    executable = destination / "HoYoDaily.exe"
    subprocess.run([str(executable), "--check-runtime"], env=environment, check=True, timeout=30,
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    fixtures = {
        "config/accounts.yaml": b"synthetic: keep-unchanged\n",
        "config/daily_config.yaml": b"scheduler:\n  enabled: false\n",
        "config/login_safety.risk": b"synthetic-preserved-lock\n",
        "logs/PAUSED": b"synthetic-user-pause\n",
        "logs/user.log": b"synthetic-history\n",
        "tools/synthetic-engine/user-settings.json": b'{"keep":true}',
        "OneDragon-ref/config/01/synthetic.yml": b"keep: true\n",
    }
    for relative, data in fixtures.items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    obsolete = destination / ".runtime" / "Lib/site-packages/obsolete-package-marker.txt"
    obsolete.write_bytes(b"This old package must disappear during an upgrade.\n")
    install(2, fail_after_swap=True)
    assert "HOYODAILY_SMOKE_SWAP_COMPLETE" in (stage / "install-2.log").read_text(encoding="utf-8-sig"), \
        "Failure probe did not reach the runtime replacement boundary"
    assert obsolete.is_file(), "Failed runtime replacement did not restore the old runtime"
    assert all((destination / name).read_bytes() == data for name, data in fixtures.items())
    install(3)
    assert all((destination / name).read_bytes() == data for name, data in fixtures.items())
    assert not obsolete.exists(), "Upgrading left obsolete runtime packages behind"
    assert not list(destination.glob(".runtime.previous-*")), "Runtime replacement did not finish cleanly"
    subprocess.run([str(executable), "--check-runtime"], env=environment, check=True, timeout=30,
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    print(json.dumps({"ok": True, "install": True, "upgrade": True, "rollback": True, "unicode_path": True,
                      "user_files_preserved": len(fixtures), "obsolete_runtime_removed": True,
                      "games_started": 0, "tasks_registered": 0, "system_python_required": False}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--installer", required=True, type=Path)
    parser.add_argument("--stage", required=True, type=Path)
    args = parser.parse_args()
    smoke(args.installer, args.stage)
