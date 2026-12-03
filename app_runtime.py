"""Resolve this application's private Python without relying on the system PATH.

Windows distributions carry ``.runtime`` beside the source. A source checkout
may use its own ``.venv`` or the Python that is already running the application.
The presence of an incomplete private runtime is an error, never an invitation
to silently execute an unrelated Python installation.
"""
from __future__ import annotations

from pathlib import Path
import sys


BASE = Path(__file__).resolve().parent


class RuntimeUnavailable(RuntimeError):
    pass


def _in_directory(directory: Path, windowless: bool) -> Path | None:
    names = ("pythonw.exe", "python.exe") if windowless else ("python.exe",)
    return next((directory / name for name in names if (directory / name).is_file()), None)


def resolve_python(windowless: bool = False, base=None, *, allow_current: bool = True) -> Path:
    """Prefer the bundled runtime, then this checkout's virtual environment."""
    root = Path(base).resolve() if base is not None else BASE
    for directory, label in ((root / ".runtime", "应用自带运行环境"),
                             (root / ".venv" / "Scripts", "项目运行环境")):
        if directory.exists():
            executable = _in_directory(directory, windowless)
            if executable is None:
                raise RuntimeUnavailable(label + "不完整，请重新安装或修复后重试")
            return executable.resolve()
    if allow_current:
        current = Path(sys.executable).resolve()
        if current.is_file() and current.name.lower().startswith("python"):
            if windowless:
                sibling = current.with_name("pythonw.exe")
                if sibling.is_file():
                    return sibling.resolve()
            return current
    raise RuntimeUnavailable("未找到应用运行环境，请下载 Windows 安装包或免安装包")


def script_command(script, args=(), *, windowless: bool = False, base=None) -> list[str]:
    """Build an argument vector only after the application script is present."""
    root = Path(base).resolve() if base is not None else BASE
    source = Path(script)
    source = (root / source).resolve() if not source.is_absolute() else source.resolve()
    if not source.is_relative_to(root) or not source.is_file():
        raise RuntimeUnavailable("应用文件不完整，请重新安装或修复后重试")
    return [str(resolve_python(windowless=windowless, base=root)), str(source),
            *[str(arg) for arg in args]]
