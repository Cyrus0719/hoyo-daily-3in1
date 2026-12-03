"""Register a daily task after the configuration center's one-time UAC consent.

This helper never starts the controller, games, or account login. It changes
only the Windows task and returns the actual registration result to its caller.
"""
from __future__ import annotations

import argparse
import re
import sys

import elevation
import task_sched


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--time", required=True)
    parser.add_argument("--caller-sid", required=True)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", args.time):
        parser.error("时间必须是 00:00 到 23:59 之间的 HH:MM")
    if not re.fullmatch(r"S-1-(?:\d+-)+\d+", args.caller_sid):
        parser.error("Windows 账户标识无效")
    if not elevation.is_admin():
        if sys.stderr is not None:
            print("未获得管理员授权，未注册计划任务", file=sys.stderr)
        return 3
    actual_sid = task_sched.current_user_sid()
    if actual_sid is None:
        if sys.stderr is not None:
            print("无法确认授权后的 Windows 账户，未注册计划任务", file=sys.stderr)
        return 3
    if actual_sid != args.caller_sid:
        if sys.stderr is not None:
            print("授权切换了 Windows 账户，未为其它账户注册计划任务", file=sys.stderr)
        return 4
    ok, message = task_sched._register_task_admin(args.time)
    output = sys.stdout if ok else sys.stderr
    if output is not None:
        print(message, file=output)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
