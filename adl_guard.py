# -*- coding: utf-8 -*-
r"""Read-only observations of the game's opaque MIHOYOSDK_ADL values.

Their length is diagnostic metadata, not proof that a token is valid or corrupt.
No automated caller may delete, replace, or roll these values back. In particular,
a historical ciphertext snapshot cannot safely repair an expired login session.
"""
from __future__ import annotations

import json
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None

BASE = Path(__file__).resolve().parent
SNAP_DIR = BASE / 'config' / 'adl_snapshots'
BACKUP_DIR = BASE / 'config' / 'adl_backups'
GAMES = {
    'genshin': r'Software\miHoYo\原神',
    'starrail': r'Software\miHoYo\崩坏：星穹铁道',
    'zzz': r'Software\miHoYo\绝区零',
}
GAME_CN = {'genshin': '原神', 'starrail': '崩铁', 'zzz': '绝区零'}
VALUE_PREFIX = 'MIHOYOSDK_ADL'
MAIN_VALUE = 'MIHOYOSDK_ADL_0'
READ_ONLY = True


def main_size_label(game: str) -> str:
    """Describe one registry value's stored byte count without fetching its data."""
    path = GAMES.get(game)
    if not path or winreg is None:
        return "无法查询"
    import ctypes
    from ctypes import wintypes

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_QUERY_VALUE)
    except FileNotFoundError:
        return "缺失"
    except OSError:
        return "无法查询"
    with key as handle:
        query = ctypes.WinDLL("advapi32").RegQueryValueExW
        query.argtypes = [wintypes.HKEY, wintypes.LPCWSTR, wintypes.LPDWORD,
                          wintypes.LPDWORD, wintypes.LPBYTE, wintypes.LPDWORD]
        query.restype = wintypes.LONG
        size = wintypes.DWORD()
        # lpData stays NULL. Never allocate a data buffer or retry for the value.
        status = query(int(handle), MAIN_VALUE, None, None, None, ctypes.byref(size))
    if status == 2:  # ERROR_FILE_NOT_FOUND
        return "缺失"
    return f"{size.value} 字节" if status == 0 else "无法查询"


def read_all(game: str) -> dict:
    """Read bytes only; never create or open a key for writing."""
    path = GAMES.get(game)
    if not path or winreg is None:
        return {}
    result = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
            index = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if name.startswith(VALUE_PREFIX):
                    if isinstance(value, str):
                        value = value.encode('utf-8', 'replace')
                    if isinstance(value, (bytes, bytearray)):
                        result[name] = bytes(value)
    except FileNotFoundError:
        pass
    return result


def main_size(values: dict) -> int:
    return len(values.get(MAIN_VALUE, b''))


def classify(values: dict) -> str:
    """Compatibility labels describe presence, never authentication health."""
    if MAIN_VALUE not in values:
        return 'missing'
    return 'present' if values[MAIN_VALUE] else 'empty'


def describe(game: str) -> dict:
    values = read_all(game)
    return {'game': game, 'kind': classify(values), 'size': main_size(values),
            'values': {name: len(value) for name, value in values.items()},
            'read_only': True, 'validity': 'unknown'}


def check_and_repair(game: str, dry: bool = False, log=None) -> dict:
    """Legacy entry point: observe only, regardless of dry or byte length."""
    values = read_all(game)
    kind = classify(values)
    if log is not None:
        log.info('[登录态] %s 本地记录 %d 字节（只读观察，不能据长度判断登录是否有效）',
                 GAME_CN.get(game, game), main_size(values))
    return {'game': game, 'before': kind, 'after': kind, 'size': main_size(values),
            'action': 'observed', 'snapshot': '', 'backup': '', 'needs_login': False,
            'read_only': True, 'validity': 'unknown'}


def save_snapshot(game: str, tag: str = ''):
    """Retained for old callers; no longer duplicate opaque credentials to disk."""
    return None


def backup_current(game: str, values=None):
    return None


def best_snapshot(game: str):
    return None


def write_all(game: str, values: dict):
    raise RuntimeError('登录态守护已改为只读，禁止回写历史登录凭据；请在游戏内手动登录。')


def delete_adl(game: str, values=None):
    raise RuntimeError('登录态守护已改为只读，禁止自动删除登录记录；请在游戏内手动登录。')


def _cli(argv):
    command = argv[1].lower() if len(argv) > 1 else 'status'
    game = argv[2] if len(argv) > 2 else ''
    if game and game not in GAMES:
        print('未知游戏；可选 genshin / starrail / zzz')
        return 2
    if command != 'status':
        print('登录态守护现为只读；不再提供快照恢复/删除。用法: python adl_guard.py status [game]')
        return 2
    for item in ([game] if game else GAMES):
        print(json.dumps(describe(item), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(_cli(sys.argv))
