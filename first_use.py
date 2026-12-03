"""First-use defaults and a native game-file chooser; never start a game."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import os
from pathlib import Path

import yaml


GAME_FILES = {
    "genshin": ("YuanShen.exe", "GenshinImpact.exe"),
    "starrail": ("StarRail.exe",),
    "zzz": ("ZenlessZoneZero.exe",),
}


def ensure_defaults(base: Path) -> bool:
    """Create only missing first-use files; preserve every existing setting."""
    base = Path(base)
    target = base / "config" / "daily_config.yaml"
    if target.exists():
        return False
    example = target.with_name("daily_config.example.yaml")
    settings = yaml.safe_load(example.read_text(encoding="utf-8")) or {}
    settings["auto_login"] = False
    settings.setdefault("scheduler", {})["enabled"] = False
    for game in (settings.get("games") or {}).values():
        game["client_path"] = ""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            yaml.safe_dump(settings, stream, allow_unicode=True, sort_keys=False)
    except FileExistsError:
        return False
    marker = target.with_name("setup_state.json")
    try:
        with marker.open("x", encoding="utf-8") as stream:
            json.dump({"completed": False}, stream)
    except FileExistsError:
        pass
    return True


def is_first_use(base: Path) -> bool:
    root = Path(base) / "config"
    if not (root / "daily_config.yaml").is_file():
        return True
    try:
        return json.loads((root / "setup_state.json").read_text(encoding="utf-8")).get("completed") is not True
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError):
        return True


def finish(base: Path) -> None:
    target = Path(base) / "config" / "setup_state.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text('{"completed": true}\n', encoding="utf-8")
    os.replace(temporary, target)


def validate_game_path(game: str, value: str) -> Path:
    if game not in GAME_FILES:
        raise ValueError("未知游戏")
    path = Path(str(value).strip().strip('"')).expanduser()
    if path.name.lower() not in {name.lower() for name in GAME_FILES[game]}:
        raise ValueError("请选择游戏本体程序：" + " / ".join(GAME_FILES[game]))
    if not path.is_file():
        raise ValueError("游戏程序不存在，请重新选择")
    return path.resolve()


class _OpenFileName(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wt.DWORD), ("hwndOwner", wt.HWND), ("hInstance", wt.HINSTANCE),
        ("lpstrFilter", wt.LPCWSTR), ("lpstrCustomFilter", wt.LPWSTR),
        ("nMaxCustFilter", wt.DWORD), ("nFilterIndex", wt.DWORD),
        ("lpstrFile", wt.LPWSTR), ("nMaxFile", wt.DWORD),
        ("lpstrFileTitle", wt.LPWSTR), ("nMaxFileTitle", wt.DWORD),
        ("lpstrInitialDir", wt.LPCWSTR), ("lpstrTitle", wt.LPCWSTR),
        ("Flags", wt.DWORD), ("nFileOffset", wt.WORD), ("nFileExtension", wt.WORD),
        ("lpstrDefExt", wt.LPCWSTR), ("lCustData", ctypes.c_ssize_t),
        ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wt.LPCWSTR),
        ("pvReserved", ctypes.c_void_p), ("dwReserved", wt.DWORD), ("FlagsEx", wt.DWORD),
    ]


def browse_game(game: str) -> str:
    """Shown only after the user clicks Browse; cancel leaves the draft intact."""
    if game not in GAME_FILES:
        raise ValueError("未知游戏")
    dialog = ctypes.WinDLL("comdlg32", use_last_error=True)
    dialog.GetOpenFileNameW.argtypes = [ctypes.POINTER(_OpenFileName)]
    dialog.GetOpenFileNameW.restype = wt.BOOL
    buffer = ctypes.create_unicode_buffer(32768)
    options = _OpenFileName()
    options.lStructSize = ctypes.sizeof(options)
    options.lpstrFilter = "游戏程序\0" + ";".join(GAME_FILES[game]) + "\0所有程序\0*.exe\0\0"
    options.lpstrFile = ctypes.cast(buffer, wt.LPWSTR)
    options.nMaxFile = len(buffer)
    options.lpstrTitle = "选择游戏本体（" + " / ".join(GAME_FILES[game]) + "）"
    options.Flags = 0x00080000 | 0x00001000 | 0x00000800 | 0x00000008 | 0x02000000
    if not dialog.GetOpenFileNameW(ctypes.byref(options)):
        dialog.CommDlgExtendedError.restype = wt.DWORD
        if dialog.CommDlgExtendedError():
            raise OSError("无法打开文件选择窗口，请直接填写游戏路径")
        return ""
    return str(validate_game_path(game, buffer.value))
