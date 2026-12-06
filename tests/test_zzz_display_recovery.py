"""Interrupted ZZZ display preparation must not block the next scheduled run."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

from adapters import zzz


class DisplayRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.storage = self.root / "game" / zzz.LS_SUBPATH
        self.storage.mkdir(parents=True)
        self.profiles = self.root / "profiles"
        self.stash = self.profiles / "_stash"
        self.stash.mkdir(parents=True)
        self.live = self.storage / "GENERAL_DATA.bin"
        self.account = self.storage / "USD_account.bin"
        self.account.write_bytes(b"account-file-must-not-change")
        self.cfg = {"client_path": str(self.root / "game" / "ZenlessZoneZero.exe")}
        runtime = self.root / "python.exe"
        runtime.touch()
        launcher = self.root / "launcher.py"
        launcher.touch()
        for name, value in (("BASE", self.root), ("PROFILE_DIR", self.profiles),
                            ("LAUNCHER", launcher), ("PY", runtime),
                            ("login_helper", None)):
            self.stack.enter_context(patch.object(zzz, name, value))
        self.stack.enter_context(patch.object(zzz, "_runtime_python", return_value=runtime))
        self.stack.enter_context(patch.object(zzz.game_proc, "running", return_value=False))
        self.stack.enter_context(patch.object(zzz.game_proc, "close", return_value=True))
        self.stack.enter_context(patch.object(zzz, "_kill_gui_if_running"))
        self.background = self.stack.enter_context(patch.object(zzz, "_ensure_background_mode"))
        self.stack.enter_context(patch.object(zzz.win_guard, "watch_async", return_value=Mock()))
        self.adapter = zzz.ZZZAdapter(self.cfg, [])
        self.spawn = self.stack.enter_context(patch.object(self.adapter, "_spawn"))
        self.addCleanup(self.adapter.stop)

    def profile(self, name, data):
        folder = self.profiles / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "GENERAL_DATA.bin").write_bytes(data)

    def assert_account_preserved(self):
        self.assertEqual(self.account.read_bytes(), b"account-file-must-not-change")

    def test_old_backup_does_not_block_start_or_overwrite_current_settings(self):
        self.live.write_bytes(b"newer-user-settings")
        self.profile("_stash", b"interrupted-old-settings")
        self.profile("windowed", b"automation-window-settings")
        self.adapter.start()
        self.spawn.assert_called_once()
        self.assertEqual(self.live.read_bytes(), b"automation-window-settings")
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"newer-user-settings")
        archives = list(self.profiles.glob("_recovered/*/GENERAL_DATA.bin"))
        self.assertEqual([p.read_bytes() for p in archives], [b"interrupted-old-settings"])
        self.assert_account_preserved()

    def test_old_backup_recovers_missing_settings_and_allows_start(self):
        self.profile("_stash", b"original-settings")
        self.profile("windowed", b"automation-window-settings")
        self.adapter.start()
        self.spawn.assert_called_once()
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"original-settings")
        self.assert_account_preserved()

    def test_failed_start_does_not_restore_a_backup_it_never_created(self):
        self.live.write_bytes(b"newer-user-settings")
        self.profile("_stash", b"unrelated-old-settings")
        self.background.side_effect = RuntimeError("startup failed before display preparation")
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            self.adapter.start()
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"newer-user-settings")
        self.assertEqual((self.stash / "GENERAL_DATA.bin").read_bytes(), b"unrelated-old-settings")
        self.assert_account_preserved()

    def test_repeated_cleanup_does_not_apply_old_fullscreen_profile(self):
        self.live.write_bytes(b"original-settings")
        self.profile("windowed", b"automation-window-settings")
        self.profile("fullscreen", b"obsolete-profile")
        self.adapter.start()
        self.adapter.after_kill()
        self.live.write_bytes(b"user-settings-after-cleanup")
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"user-settings-after-cleanup")
        self.assert_account_preserved()

    def test_archive_move_failure_keeps_backup_and_current_settings(self):
        self.live.write_bytes(b"newer-user-settings")
        self.profile("_stash", b"old-settings")
        with patch.object(zzz.shutil, "move", side_effect=OSError("archive unavailable")):
            with self.assertRaisesRegex(OSError, "archive unavailable"):
                self.adapter.start()
        self.adapter.after_kill()
        self.spawn.assert_not_called()
        self.assertEqual(self.live.read_bytes(), b"newer-user-settings")
        self.assertEqual((self.stash / "GENERAL_DATA.bin").read_bytes(), b"old-settings")
        self.assert_account_preserved()

    def test_engine_spawn_failure_restores_only_this_runs_backup(self):
        self.live.write_bytes(b"original-settings")
        self.profile("windowed", b"automation-window-settings")
        self.spawn.side_effect = OSError("engine launch failed")
        with self.assertRaisesRegex(OSError, "engine launch failed"):
            self.adapter.start()
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"original-settings")
        self.assertFalse((self.stash / "GENERAL_DATA.bin").exists())
        self.assert_account_preserved()

    def test_recovery_copy_failure_keeps_backup_without_partial_live_file(self):
        self.profile("_stash", b"original-settings")
        real_copy = zzz.shutil.copy2

        def interrupted_copy(source, target):
            real_copy(source, target)
            raise OSError("copy interrupted")

        with patch.object(zzz.shutil, "copy2", side_effect=interrupted_copy):
            with self.assertRaisesRegex(OSError, "copy interrupted"):
                self.adapter.start()
        self.adapter.after_kill()
        self.spawn.assert_not_called()
        self.assertFalse(self.live.exists())
        self.assertEqual(list(self.storage.glob(".*.tmp")), [])
        self.assertEqual((self.stash / "GENERAL_DATA.bin").read_bytes(), b"original-settings")
        self.assert_account_preserved()

    def test_cleanup_copy_failure_retains_original_backup_for_retry(self):
        self.live.write_bytes(b"original-settings")
        self.profile("windowed", b"automation-window-settings")
        self.profile("fullscreen", b"obsolete-profile")
        self.adapter.start()
        with patch.object(zzz.shutil, "copy2", side_effect=OSError("copy interrupted")):
            with self.assertRaisesRegex(OSError, "copy interrupted"):
                self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"automation-window-settings")
        self.assertEqual((self.stash / "GENERAL_DATA.bin").read_bytes(), b"original-settings")
        self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"original-settings")
        self.assert_account_preserved()

    def test_cleanup_publish_failure_keeps_current_and_backup_unchanged(self):
        self.live.write_bytes(b"original-settings")
        self.profile("windowed", b"automation-window-settings")
        self.adapter.start()
        with patch.object(zzz.os, "replace", side_effect=OSError("destination busy")):
            with self.assertRaisesRegex(OSError, "destination busy"):
                self.adapter.after_kill()
        self.assertEqual(self.live.read_bytes(), b"automation-window-settings")
        self.assertEqual((self.stash / "GENERAL_DATA.bin").read_bytes(), b"original-settings")
        self.assertEqual(list(self.storage.glob(".*.tmp")), [])
        self.assert_account_preserved()


if __name__ == "__main__":
    unittest.main()
