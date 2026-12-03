"""Build a self-contained Windows x64 app from tracked source and official Python.

Run with a Windows CPython 3.13 build host. The user's computer needs neither
Python nor pip: all application dependencies are installed at build time.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

PYTHON_VERSION = "3.13.17"
PYTHON_URL = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
INNO_URL = "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe"
INNO_SHA256 = "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"
INNO_LANGUAGE_URL = "https://raw.githubusercontent.com/jrsoftware/issrc/is-6_7_4/Files/Languages/Unofficial/ChineseSimplified.isl"
INNO_LANGUAGE_SHA256 = "7d544b9bb1d142cfa11f2e5d3cc8abe2e55f8e066c5124e3772675aa236e1278"
PRIVATE = ("logs/", "downloads/", "dist/", "tools/", "OneDragon-ref/", ".venv/", ".runtime/")


def tracked_source(base: Path):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=base).decode("utf-8").split("\0")
    result = []
    for name in filter(None, names):
        source = base / name
        if name.startswith(PRIVATE) or (name.startswith("config/") and name != "config/daily_config.example.yaml"):
            raise ValueError("Private runtime file unexpectedly tracked: " + name)
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(base.resolve()):
            raise ValueError("Invalid release source: " + name)
        if name.startswith((".github/", "installer/", "scripts/", "tests/")) or name in (".gitignore", ".gitattributes"):
            continue
        result.append(name)
    return result


def fetch_verified(url: str, target: Path, expected: str):
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "HoYoDaily-build"})
    with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
        shutil.copyfileobj(response, output)
    if hashlib.sha256(temporary.read_bytes()).hexdigest() != expected:
        raise ValueError("Official download checksum mismatch: " + target.name)
    os.replace(temporary, target)
    return target


def compiler_path(explicit=None):
    if explicit:
        return Path(explicit).resolve(strict=True)
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    for path in (windows / "Microsoft.NET/Framework64/v4.0.30319/csc.exe",
                 windows / "Microsoft.NET/Framework/v4.0.30319/csc.exe"):
        if path.is_file():
            return path
    raise RuntimeError("The Windows build host needs the .NET Framework C# compiler")


def inno_path(cache: Path, *, explicit=None, install_tools=False):
    if explicit:
        return Path(explicit).resolve(strict=True)
    candidates = [Path(value) / name / "ISCC.exe" for value in
                  filter(None, (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")))
                  for name in ("Inno Setup 7", "Inno Setup 6")]
    candidates.insert(0, cache / "inno/ISCC.exe")
    located = next((p for p in candidates if p.is_file()), None)
    if located:
        return located
    if not install_tools:
        raise RuntimeError("Inno Setup compiler not found; use --iscc or --install-build-tools")
    installer = fetch_verified(INNO_URL, cache / "innosetup-6.7.4.exe", INNO_SHA256)
    destination = (cache / "inno").resolve()
    if not destination.is_relative_to(cache.resolve()):
        raise ValueError("Unexpected build-tool installation path")
    subprocess.run([str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
                    "/DIR=" + str(destination), "/TASKS=", "/NOICONS"], check=True, timeout=180)
    return (destination / "ISCC.exe").resolve(strict=True)


def build(version, base=None, output=None, *, iscc=None, csc=None, installer=True, install_tools=False,
          test_installer=False):
    if os.name != "nt" or platform.architecture()[0] != "64bit" or sys.version_info[:2] != (3, 13):
        raise RuntimeError("Build on 64-bit Windows using CPython 3.13")
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?", version):
        raise ValueError("Invalid release version")
    base = Path(base or Path(__file__).resolve().parents[1]).resolve()
    output = Path(output or base / "dist/windows").resolve()
    output.mkdir(parents=True, exist_ok=True)
    cache = output.parent / "windows-cache"
    cache.mkdir(exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="bundle-" + version + "-", dir=output))
    app = stage / "HoYoDaily"
    app.mkdir()
    source_files = tracked_source(base)
    for name in source_files:
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(base / name, target)
    runtime = app / ".runtime"
    runtime.mkdir()
    archive = fetch_verified(PYTHON_URL, cache / ("python-" + PYTHON_VERSION + "-embed-amd64.zip"), PYTHON_SHA256)
    with zipfile.ZipFile(archive) as source:
        for member in source.infolist():
            if not (runtime / member.filename).resolve().is_relative_to(runtime.resolve()):
                raise ValueError("Invalid Python archive path")
        source.extractall(runtime)
    (runtime / "python313._pth").write_text("python313.zip\n.\nLib/site-packages\n..\nimport site\n", encoding="utf-8")
    wheels = cache / "wheels"
    wheels.mkdir(exist_ok=True)
    lock = base / "installer/requirements-windows.txt"
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--wheel-dir", str(wheels), "-r", str(lock)],
                   check=True, cwd=base)
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-index", "--find-links", str(wheels),
                    "--only-binary=:all:", "--no-compile", "--target", str(runtime / "Lib/site-packages"),
                    "-r", str(lock)], check=True, cwd=base)
    launcher = app / "HoYoDaily.exe"
    subprocess.run([str(compiler_path(csc)), "/nologo", "/optimize+", "/target:winexe", "/platform:x64",
                    "/codepage:65001", "/reference:System.Windows.Forms.dll",
                    "/win32icon:" + str(base / "config_center/web/favicon.ico"),
                    "/win32manifest:" + str(base / "installer/launcher.manifest"),
                    "/out:" + str(launcher), str(base / "installer/HoYoDailyLauncher.cs")], check=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=base, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=base, text=True).strip())
    manifest = {"product": "HoYoDaily", "version": version, "platform": "windows-x64", "source_commit": commit,
                "development_build": dirty,
                "runtime": {"version": PYTHON_VERSION, "url": PYTHON_URL, "sha256": PYTHON_SHA256},
                "dependencies": [line for line in lock.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")],
                "source_files": {name: hashlib.sha256((app / name).read_bytes()).hexdigest() for name in source_files}}
    (app / "package-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Verify the private runtime before emitting a public archive or installer.
    subprocess.run([str(runtime / "python.exe"), str(base / "scripts/smoke_windows.py"), "--app", str(app)],
                   check=True, cwd=app)
    portable = output / ("HoYoDaily-" + version + "-Windows-x64-Portable.zip")
    with zipfile.ZipFile(portable, "w", zipfile.ZIP_DEFLATED) as target:
        for path in sorted(app.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                # Smoke tests can create temporary local state; only ship the
                # clean source/runtime inventory, never smoke-generated data.
                relative = path.relative_to(app)
                if relative.parts[0] in ("logs", "tools", "downloads", "OneDragon-ref"):
                    continue
                if relative.parts[0] == "config" and str(relative).replace("\\", "/") != "config/daily_config.example.yaml":
                    continue
                target.write(path, "HoYoDaily/" + relative.as_posix())
    setup = None
    if installer:
        # Build Setup from the same clean archive, excluding all smoke state.
        clean = stage / "installer-input"
        with zipfile.ZipFile(portable) as source:
            source.extractall(clean)
        compiler = inno_path(cache, explicit=iscc, install_tools=install_tools)
        language = fetch_verified(INNO_LANGUAGE_URL, cache / "ChineseSimplified.isl", INNO_LANGUAGE_SHA256)
        subprocess.run([str(compiler),
                        "/DAppVersion=" + version.removeprefix("v"), "/DBundleDir=" + str(clean / "HoYoDaily"),
                        "/DChineseMessages=" + str(language),
                        "/DOutputDir=" + str(output), str(base / "installer/HoYoDaily.iss")], check=True)
        setup = output / ("HoYoDaily-" + version.removeprefix("v") + "-Setup-x64.exe")
        if not setup.is_file():
            raise RuntimeError("Installer compiler did not produce the expected artifact")
        if test_installer:
            smoke_output = stage / "installer-smoke-output"
            smoke_output.mkdir()
            subprocess.run([str(compiler), "/DSmokeTest=1", "/DAppVersion=" + version.removeprefix("v"),
                            "/DChineseMessages=" + str(language),
                            "/DBundleDir=" + str(clean / "HoYoDaily"), "/DOutputDir=" + str(smoke_output),
                            str(base / "installer/HoYoDaily.iss")], check=True)
            test_setup = smoke_output / ("HoYoDaily-" + version.removeprefix("v") + "-Smoke-Setup-x64.exe")
            subprocess.run([sys.executable, str(base / "scripts/smoke_installer.py"),
                            "--installer", str(test_setup), "--stage", str(stage)], check=True)
    artifacts = {"portable": str(portable), "installer": str(setup) if setup else None, "stage": str(stage)}
    public = [portable] + ([setup] if setup else [])
    checksum_file = output / ("HoYoDaily-" + version + "-SHA256SUMS.txt")
    checksum_file.write_text("".join(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name + "\n"
                                     for path in public), encoding="utf-8")
    artifacts["checksums"] = str(checksum_file)
    (output / ("HoYoDaily-" + version + "-build.json")).write_text(json.dumps(artifacts, indent=2) + "\n", encoding="utf-8")
    return artifacts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--output")
    parser.add_argument("--iscc")
    parser.add_argument("--csc")
    parser.add_argument("--portable-only", action="store_true")
    parser.add_argument("--install-build-tools", action="store_true")
    parser.add_argument("--test-installer", action="store_true")
    arguments = parser.parse_args()
    print(json.dumps(build(arguments.version, output=arguments.output, iscc=arguments.iscc, csc=arguments.csc,
                           installer=not arguments.portable_only, install_tools=arguments.install_build_tools,
                           test_installer=arguments.test_installer), indent=2))
