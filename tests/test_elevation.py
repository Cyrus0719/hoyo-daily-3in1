import ctypes
from ctypes import wintypes as wt
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import elevation


class ElevationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.script = self.root / "folder with spaces" / "auto_daily.py"
        self.script.parent.mkdir()
        self.script.write_text("# fixture only", encoding="utf-8")
        self.python = self.root / "python.exe"
        self.python.write_bytes(b"fixture only")
        self.pythonw = self.root / "pythonw.exe"
        self.pythonw.write_bytes(b"fixture only")
        self.shell = SimpleNamespace(ShellExecuteExW=Mock(side_effect=self.launch))
        self.kernel = SimpleNamespace(WaitForSingleObject=Mock(side_effect=[258, 0]),
                                      GetExitCodeProcess=Mock(side_effect=self.exit_code),
                                      CloseHandle=Mock(return_value=True))
        self.seen = {}
        self.exit = 17

    def launch(self, pointer):
        info = ctypes.cast(pointer, ctypes.POINTER(elevation._SHELLEXECUTEINFOW)).contents
        self.seen = {"verb": info.lpVerb, "file": info.lpFile, "parameters": info.lpParameters,
                     "directory": info.lpDirectory, "mask": info.fMask, "size": info.cbSize,
                     "show": info.nShow}
        info.hProcess = 0x123456789  # This must survive on a 64-bit interpreter.
        return True

    def exit_code(self, handle, pointer):
        ctypes.cast(pointer, ctypes.POINTER(wt.DWORD)).contents.value = self.exit
        return True

    def run_elevated(self, args=None):
        with patch.object(elevation.sys, "executable", str(self.python)), \
                patch.object(elevation, "_native_apis", return_value=(self.shell, self.kernel)):
            return elevation.relaunch_elevated(self.script, args or [], cwd=self.script.parent)

    def test_whole_controller_is_elevated_and_real_exit_status_is_returned(self):
        args = ["starrail", "argument with spaces", 'quoted"value', "trailing\\"]
        self.assertEqual(self.run_elevated(args), 17)
        self.assertEqual(self.seen["verb"], "runas")
        self.assertEqual(self.seen["file"], str(self.pythonw.resolve()))
        self.assertEqual(self.seen["parameters"], subprocess.list2cmdline([str(self.script.resolve()), *args]))
        self.assertEqual(self.seen["directory"], str(self.script.parent.resolve()))
        self.assertEqual(self.seen["size"], ctypes.sizeof(elevation._SHELLEXECUTEINFOW))
        self.assertEqual(self.seen["show"], 0)
        self.kernel.GetExitCodeProcess.assert_called_once()
        self.kernel.CloseHandle.assert_called_once_with(0x123456789)

    def test_cancelled_uac_is_failure_without_waiting(self):
        self.shell.ShellExecuteExW.side_effect = lambda info: False
        self.assertEqual(self.run_elevated(), 3)
        self.kernel.WaitForSingleObject.assert_not_called()
        self.kernel.GetExitCodeProcess.assert_not_called()
        self.kernel.CloseHandle.assert_not_called()

    def test_successful_launch_without_process_handle_is_failure(self):
        self.shell.ShellExecuteExW.side_effect = lambda info: True
        self.assertEqual(self.run_elevated(), 3)
        self.kernel.WaitForSingleObject.assert_not_called()

    def test_wait_failure_still_closes_process_handle(self):
        self.kernel.WaitForSingleObject.side_effect = [0xFFFFFFFF]
        self.assertEqual(self.run_elevated(), 3)
        self.kernel.GetExitCodeProcess.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(0x123456789)

    def test_exit_status_read_failure_is_failure(self):
        self.kernel.GetExitCodeProcess.side_effect = lambda *args: False
        self.assertEqual(self.run_elevated(), 3)
        self.kernel.CloseHandle.assert_called_once_with(0x123456789)

    def test_active_code_after_signalled_wait_is_never_success(self):
        self.exit = 259
        self.assertEqual(self.run_elevated(), 3)

    def test_interpreter_falls_back_when_pythonw_is_unavailable(self):
        self.pythonw.unlink()
        self.exit = 0
        self.assertEqual(self.run_elevated(), 0)
        self.assertEqual(self.seen["file"], str(self.python.resolve()))

    def test_installed_runtime_is_reused_for_the_elevated_controller(self):
        runtime = self.script.parent / '.runtime'
        runtime.mkdir()
        private = runtime / 'pythonw.exe'
        private.write_bytes(b'fixture only')
        (runtime / 'python.exe').write_bytes(b'fixture only')
        self.assertEqual(self.run_elevated(), 17)
        self.assertEqual(self.seen['file'], str(private.resolve()))

    def test_damaged_private_runtime_does_not_ask_for_uac_with_other_python(self):
        (self.script.parent / '.runtime').mkdir()
        self.assertEqual(self.run_elevated(), 3)
        self.shell.ShellExecuteExW.assert_not_called()

    def test_missing_controller_does_not_ask_for_uac(self):
        self.script.unlink()
        self.assertEqual(self.run_elevated(), 3)
        self.shell.ShellExecuteExW.assert_not_called()

    def test_native_api_declarations_preserve_handle_width(self):
        shell = SimpleNamespace(ShellExecuteExW=Mock())
        kernel = SimpleNamespace(WaitForSingleObject=Mock(), GetExitCodeProcess=Mock(), CloseHandle=Mock())
        with patch.object(elevation.ctypes, "WinDLL", side_effect=[shell, kernel]):
            elevation._native_apis()
        self.assertEqual(kernel.WaitForSingleObject.argtypes, [wt.HANDLE, wt.DWORD])
        self.assertEqual(kernel.GetExitCodeProcess.argtypes, [wt.HANDLE, ctypes.POINTER(wt.DWORD)])
        self.assertEqual(kernel.CloseHandle.argtypes, [wt.HANDLE])
        self.assertEqual(ctypes.sizeof(wt.HANDLE), ctypes.sizeof(ctypes.c_void_p))


if __name__ == "__main__":
    unittest.main()
