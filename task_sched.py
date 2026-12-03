# -*- coding: utf-8 -*-
"""计划任务 HoYoDaily 的注册/查询（面板和自动调度器共用一份实现）。"""
import re
import csv
import io
import subprocess
from pathlib import Path
from app_runtime import RuntimeUnavailable, script_command
import elevation

BASE = Path(__file__).resolve().parent
TASK_NAME = "HoYoDaily"
BS = chr(92)


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def current_user_sid() -> str | None:
    """Read the token's stable identity; never infer it from a display name."""
    try:
        result = _run(["whoami", "/user", "/fo", "csv", "/nh"])
        if result.returncode != 0:
            return None
        rows = list(csv.reader(io.StringIO(result.stdout or "")))
    except (OSError, subprocess.SubprocessError, csv.Error):
        return None
    rows = [row for row in rows if any(value.strip() for value in row)]
    if len(rows) != 1 or len(rows[0]) != 2:
        return None
    sid = rows[0][1].strip()
    return sid if re.fullmatch(r"S-1-(?:\d+-)+\d+", sid) else None


def task_start_time() -> str:
    """任务当前的每日触发时间 HH:MM；读不到返回空串。"""
    r = _run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"])
    m = re.search(r"<StartBoundary>([^<]+)</StartBoundary>", r.stdout or "")
    if not m:
        return ""
    s = m.group(1)
    return s[11:16] if len(s) >= 16 else ""


_LABELS = {
    "next": ("Next Run Time", "下次运行时间"),
    "state": ("Status", "模式", "状态"),
    "last": ("Last Run Time", "上次运行时间"),
    "last_result": ("Last Result", "上次结果"),
    "start": ("Start Time", "开始时间"),
}


def task_info() -> dict:
    """计划任务概况。中文/英文系统的标签名都认（schtasks 的输出随语言变）。"""
    r = _run(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"])
    info = {"exists": r.returncode == 0, "time": task_start_time(),
            "next": "", "state": "", "last": "", "last_result": "", "start": ""}
    for line in (r.stdout or "").splitlines():
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if not key:
            continue
        for field, names in _LABELS.items():
            if key in names:
                info[field] = val
                break
    return info


def register_task(hhmm: str):
    """Register the daily task, asking for one UAC consent when necessary."""
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(hhmm)):
        raise ValueError("时间必须是 00:00 到 23:59 之间的 HH:MM")
    if not elevation.is_admin():
        caller_sid = current_user_sid()
        if caller_sid is None:
            return False, "无法确认当前 Windows 账户，未启用定时任务；请检查系统账户状态后重试"
        code = elevation.relaunch_elevated(BASE / "schedule_helper.py",
                                          ["--time", hhmm, "--caller-sid", caller_sid], cwd=BASE)
        if code == 0:
            return True, "已获得授权并注册每日任务"
        if code == 4:
            return False, "授权切换了 Windows 账户，无法为当前用户启用无人值守；请用同一管理员账户配置"
        return False, "管理员授权已取消或计划任务注册失败，定时任务未启用"
    return _register_task_admin(hhmm)


def _register_task_admin(hhmm: str):
    """Non-recursive registration boundary used by the elevated helper."""
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(hhmm)):
        raise ValueError("时间必须是 00:00 到 23:59 之间的 HH:MM")
    try:
        command = script_command("auto_daily.py", windowless=True, base=BASE)
    except RuntimeUnavailable as error:
        return False, str(error)
    exe, arg = (part.replace("/", BS) for part in command)
    wd = str(BASE).replace("/", BS)
    def quote(value):
        return "'" + value.replace("'", "''") + "'"
    ps = ("$ErrorActionPreference='Stop'; $a=New-ScheduledTaskAction -Execute " + quote(exe)
          + " -Argument " + quote('"' + arg + '"')
          + " -WorkingDirectory " + quote(wd) + "; "
          "$t=New-ScheduledTaskTrigger -Daily -At " + hhmm + "; "
          "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries"
          " -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 6); "
          "$p=New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Highest; "
          "Register-ScheduledTask -TaskName " + quote(TASK_NAME)
          + " -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null; Write-Output OK")
    r = _run(["powershell", "-NoProfile", "-Command", ps])
    ok = r.returncode == 0 and "OK" in (r.stdout or "").splitlines()
    return ok, ((r.stdout or "") + (r.stderr or "")).strip()[:200]
