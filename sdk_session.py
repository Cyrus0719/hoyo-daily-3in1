"""Read only newly emitted SDK risk notifications; never persist log contents.

Old SDK errors are deliberately skipped when observation begins. A notification
is evidence of a server rejection, not evidence that local ciphertext is corrupt.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import threading


_ROOT = Path(os.environ.get("USERPROFILE", "")) / "AppData" / "LocalLow" / "miHoYo"
SDK_LOGS = {
    "genshin": _ROOT / "原神" / "logs" / "NativeSDK.log",
    "starrail": _ROOT / "崩坏：星穹铁道" / "logs" / "MiHoYoSDK.log",
    "zzz": _ROOT / "绝区零" / "logs" / "NativeSDK.log",
}
# Native clients use a mixed-case product tag, while some logs use a level.
# End the header at its first closing bracket so quoted messages stay inert.
_RISK = re.compile(
    rb"^(?:\[(?:MiHoYoSDK|[A-Z]+):[^\]\r\n]{1,512}\][ \t]*)?"
    rb"SendNotification info is:login_flow_server_response_error,\s*"
    rb"error code is:\s*(-?\d+)\s*,"
)


class SdkLogCursor:
    """A bounded, rotation-aware cursor starting at the existing file's end."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._identity = None
        self._offset = 0
        self._anchor = b""
        self._partial = b""
        self.pending_bytes = 0
        try:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                self._identity = (stat.st_dev, stat.st_ino)
                self._offset = stat.st_size
                stream.seek(max(0, self._offset - 64))
                self._anchor = stream.read(self._offset - stream.tell())
        except OSError:
            pass

    def poll_risk(self) -> bool:
        """Return only a known risk verdict, never a body, account or token."""
        with self._lock:
            try:
                with self.path.open("rb") as stream:
                    stat = os.fstat(stream.fileno())
                    identity = (stat.st_dev, stat.st_ino)
                    reset = identity != self._identity or stat.st_size < self._offset
                    if not reset and self._anchor:
                        stream.seek(self._offset - len(self._anchor))
                        reset = stream.read(len(self._anchor)) != self._anchor
                    if reset:
                        self._offset, self._partial = 0, b""
                    self._identity = identity
                    stream.seek(self._offset)
                    chunk = stream.read(1024 * 1024)
                    self._offset = stream.tell()
                    self.pending_bytes = max(0, stat.st_size - self._offset)
                    stream.seek(max(0, self._offset - 64))
                    self._anchor = stream.read(self._offset - stream.tell())
            except OSError:
                return False  # Screen-based checks remain available.
            lines = (self._partial + chunk).split(b"\n")
            # Preserve the beginning of an unfinished line, not its tail:
            # truncating to a tail can turn text embedded inside a long request
            # into a new notification header on the next poll.
            self._partial = lines.pop()[:4096]
            for line in lines:
                match = _RISK.search(line)
                if match and match.group(1) == b"-3254":
                    return True
            return False
