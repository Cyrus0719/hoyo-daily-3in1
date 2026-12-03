"""Elevate the complete controller so game and input helper share integrity level.

The caller must validate its arguments, pause/risk state and login policy before
using this module, and must not hold its single-instance lock during relaunch.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import logging
from pathlib import Path
import subprocess
import sys
from app_runtime import RuntimeUnavailable, resolve_python


log = logging.getLogger("auto_daily")
FAILURE_CODE = 3
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NOASYNC = 0x00000100
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_STILL_ACTIVE = 259


class _SHELLEXECUTEINFOW(ctypes.Structure):
    # hIcon/hMonitor is a union of equally sized handles, represented by one
    # HANDLE field. Pointer-sized fields stay pointer-sized on 64-bit Windows.
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("fMask", wt.ULONG),
        ("hwnd", wt.HWND),
        ("lpVerb", wt.LPCWSTR),
        ("lpFile", wt.LPCWSTR),
        ("lpParameters", wt.LPCWSTR),
        ("lpDirectory", wt.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wt.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wt.LPCWSTR),
        ("hkeyClass", wt.HKEY),
        ("dwHotKey", wt.DWORD),
        ("hIconOrMonitor", wt.HANDLE),
        ("hProcess", wt.HANDLE),
    ]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _native_apis():
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell.ShellExecuteExW.restype = wt.BOOL
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel.WaitForSingleObject.restype = wt.DWORD
    kernel.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel.GetExitCodeProcess.restype = wt.BOOL
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.CloseHandle.restype = wt.BOOL
    return shell, kernel


def _python_for_relaunch(base=None) -> Path:
    return resolve_python(windowless=True, base=base)


def relaunch_elevated(script, args, cwd=None) -> int:
    """Ask Windows to elevate this entire Python controller and return its exit.

    This starts no games and changes no account data itself. UAC cancellation,
    a missing executable, or an unobservable child result returns code 3.
    """
    script = Path(script).resolve()
    directory = Path(cwd).resolve() if cwd is not None else script.parent
    try:
        interpreter = _python_for_relaunch(script.parent)
    except RuntimeUnavailable:
        log.error("管理员重启失败：应用运行环境不完整，请重新安装或修复")
        return FAILURE_CODE
    if not script.is_file() or not directory.is_dir() or not interpreter.is_file():
        log.error("管理员重启失败：程序、解释器或工作目录不存在")
        return FAILURE_CODE
    try:
        shell, kernel = _native_apis()
    except (AttributeError, OSError):
        log.error("当前环境无法启动 Windows 管理员控制器")
        return FAILURE_CODE

    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = str(interpreter)
    info.lpParameters = subprocess.list2cmdline([str(script), *[str(arg) for arg in args]])
    info.lpDirectory = str(directory)
    info.nShow = 0  # The UAC prompt is visible; no extra console window is opened.
    try:
        launched = shell.ShellExecuteExW(ctypes.byref(info))
    except OSError:
        launched = False
    if not launched or not info.hProcess:
        log.warning("管理员授权已取消或启动失败，本次未运行每日任务")
        if info.hProcess:
            kernel.CloseHandle(info.hProcess)
        return FAILURE_CODE

    try:
        while True:
            result = kernel.WaitForSingleObject(info.hProcess, 1000)
            if result == _WAIT_TIMEOUT:
                continue
            if result != _WAIT_OBJECT_0:
                log.error("无法确认管理员控制器的运行结果")
                return FAILURE_CODE
            code = wt.DWORD()
            if not kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code)) or code.value == _STILL_ACTIVE:
                log.error("无法读取管理员控制器的退出结果")
                return FAILURE_CODE
            return int(code.value)
    except OSError:
        log.error("等待管理员控制器时发生系统错误")
        return FAILURE_CODE
    finally:
        kernel.CloseHandle(info.hProcess)
