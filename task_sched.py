# -*- coding: utf-8 -*-
"""计划任务 HoYoDaily 的注册/查询（面板和自动调度器共用一份实现）。"""
import re
import subprocess
from pathlib import Path

BASE = Path(__file__).resolve().parent
TASK_NAME = "HoYoDaily"
BS = chr(92)


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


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
    """注册/覆盖计划任务（每天 hhmm 触发，最高权限、无 UAC）。需要管理员，返回 (ok, msg)。"""
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(hhmm)):
        raise ValueError("时间必须是 00:00 到 23:59 之间的 HH:MM")
    exe = str(BASE / ".venv" / "Scripts" / "pythonw.exe").replace("/", BS)
    arg = str(BASE / "auto_daily.py").replace("/", BS)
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
