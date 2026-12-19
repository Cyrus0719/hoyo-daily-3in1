import json
import io
import sys
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import auto_daily as daily
from instance_lock import InstanceLock


class DailyTests(unittest.TestCase):
    def test_game_network_error_has_own_result_without_engine_wait(self):
        adapter = Mock()
        adapter.start.side_effect = daily.GameNetworkError("network overlay")
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch.object(daily, "build_adapter", return_value=adapter), \
                patch.object(daily, "kill_game", return_value=True), \
                patch("adl_guard.check_and_repair", return_value={}), \
                patch("login_helper.start_adl_watch", return_value=None), \
                patch("login_helper.snapshot_adl"):
            result = daily.run_game("genshin", {"genshin": {"display": {"auto_switch_window": False}}})
        self.assertEqual(result, "network")
        adapter.wait.assert_not_called()

    def setUp(self):
        for item in (patch("login_helper.start_sdk_observation"),
                     patch("login_helper.start_sdk_risk_watch", return_value=None)):
            item.start()
            self.addCleanup(item.stop)

    def test_last_game_risk_is_drained_and_watcher_is_joined_before_return(self):
        adapter, watcher = Mock(), Mock()
        adapter.wait.return_value = True
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch.object(daily, "build_adapter", return_value=adapter), \
                patch.object(daily, "kill_game", return_value=True), \
                patch("adl_guard.check_and_repair", return_value={}), \
                patch("login_helper.start_sdk_risk_watch", return_value=watcher), \
                patch("login_helper._sdk_risk_detected", return_value=True) as drain, \
                patch("login_helper.start_adl_watch", return_value=None), \
                patch("login_helper.snapshot_adl"):
            result = daily.run_game("genshin", {"genshin": {"display": {"auto_switch_window": False}}})
        self.assertEqual(result, "blocked")
        watcher.stop.assert_called_once()
        watcher.join.assert_called_once()
        drain.assert_called_with(drain=True)

    def test_first_run_loads_example_without_writing_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "daily_config.yaml"
            (Path(td) / "daily_config.example.yaml").write_text(
                "scheduler: {}\ngames: {}\n", encoding="utf-8")
            with patch.object(daily, "CONFIG", path):
                self.assertEqual(daily.load_config(), {"scheduler": {}, "games": {}})
            self.assertFalse(path.exists())

    def test_invalid_config_reports_validation_error(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "daily_config.yaml"
            path.write_text("games: []\n", encoding="utf-8")
            with patch.object(daily, "CONFIG", path):
                with self.assertRaises(ValueError):
                    daily.load_config()

    def test_dry_run_never_syncs_tasks_or_restores_display(self):
        cfg = {"scheduler": {"run_order": ["genshin"]},
               "games": {"genshin": {"enabled": True}}}
        with patch.object(daily, "load_config", return_value=cfg), \
                patch.object(daily, "_sync_task_time") as sync, \
                patch.object(daily, "_final_display_safety") as restore, \
                patch.object(daily, "PAUSE_FILE", Path("nonexistent-test-pause")), \
                patch.object(daily, "_write_results") as results:
            self.assertEqual(daily._main_inner(["--dry-run"]), 0)
            sync.assert_not_called()
            restore.assert_not_called()
            results.assert_not_called()

    def test_paused_run_does_not_even_load_config(self):
        with tempfile.TemporaryDirectory() as td:
            pause = Path(td) / "PAUSED"
            pause.write_text("manual login needed", encoding="utf-8")
            with patch.object(daily, "PAUSE_FILE", pause), \
                    patch.object(daily, "load_config") as load:
                self.assertEqual(daily._main_inner([]), 3)
                load.assert_not_called()
                self.assertTrue(pause.exists())

    def test_risk_lock_is_checked_before_consuming_flags_or_syncing_tasks(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(daily, "PAUSE_FILE", Path(td) / "PAUSED"), \
                    patch.object(daily, "_automation_block_reason", return_value="risk"), \
                    patch.object(daily, "load_config") as load, \
                    patch.object(daily, "_take_flag") as flag, \
                    patch.object(daily, "_sync_task_time") as sync:
                self.assertEqual(daily._main_inner([]), 3)
                load.assert_not_called()
                flag.assert_not_called()
                sync.assert_not_called()

    def test_failed_game_does_not_hide_next_game_or_success_exit_code(self):
        cfg = {"scheduler": {"run_order": ["genshin", "starrail"]}, "games": {}}
        with tempfile.TemporaryDirectory() as td:
            with patch.object(daily, "load_config", return_value=cfg), \
                    patch.object(daily, "PAUSE_FILE", Path(td) / "PAUSED"), \
                    patch.object(daily, "_automation_block_reason", return_value=""), \
                    patch.object(daily, "_take_flag", return_value=""), \
                    patch.object(daily, "_sync_task_time"), \
                    patch.object(daily, "_boot_guard"), \
                    patch.object(daily, "_final_display_safety"), \
                    patch.object(daily, "_log_tool_updates"), \
                    patch.object(daily, "_write_results"), \
                    patch.object(daily, "run_game", side_effect=["failed", "ok"]) as run:
                self.assertEqual(daily._main_inner([]), 1)
                self.assertEqual(run.call_count, 2)

    def test_results_record_each_game_completion_time_and_run_boundary(self):
        cfg = {"scheduler": {"run_order": ["genshin", "starrail", "zzz"]}, "games": {}}
        with tempfile.TemporaryDirectory() as td:
            with patch.object(daily, "load_config", return_value=cfg), \
                    patch.object(daily, "LOG_DIR", Path(td)), \
                    patch.object(daily, "PAUSE_FILE", Path(td) / "PAUSED"), \
                    patch.object(daily, "_automation_block_reason", return_value=""), \
                    patch.object(daily, "_take_flag", return_value=""), \
                    patch.object(daily, "_sync_task_time"), \
                    patch.object(daily, "_boot_guard"), \
                    patch.object(daily, "_log_tool_updates"), \
                    patch.object(daily, "run_game", side_effect=["ok", "ok", "error"]), \
                    patch.object(daily.time, "strftime", side_effect=[
                        "2026-12-06 07:10:01", "2026-12-06 07:18:28",
                        "2026-12-06 07:42:54", "2026-12-06 07:42:55",
                        "2026-12-06 07:42:56"]):
                self.assertEqual(daily._main_inner([]), 1)
            result = json.loads((Path(td) / "last_run.json").read_text(encoding="utf-8"))
            self.assertEqual(result["started_at"], "2026-12-06 07:10:01")
            self.assertEqual(result["finished_at"], "2026-12-06 07:42:56")
            self.assertEqual(result["completed_at"], {
                "genshin": "2026-12-06 07:18:28", "starrail": "2026-12-06 07:42:54",
                "zzz": "2026-12-06 07:42:55"})
            self.assertEqual(result["results"], {"genshin": "ok", "starrail": "ok", "zzz": "error"})

    def test_adapter_build_error_is_a_game_failure(self):
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch.object(daily, "build_adapter", side_effect=RuntimeError("bad tool")):
            self.assertEqual(daily.run_game("genshin", {"genshin": {}}), "error")

    def test_display_restore_error_does_not_escape_game_cleanup(self):
        adapter = Mock()
        adapter.wait.return_value = True
        cfg = {"genshin": {"display": {"auto_switch_window": True}}}
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch.object(daily, "build_adapter", return_value=adapter), \
                patch.object(daily.display_mode, "snapshot_for_restore", return_value=({}, "current")), \
                patch.object(daily.display_mode, "set_windowed"), \
                patch.object(daily.display_mode, "restore", side_effect=OSError("locked")), \
                patch.object(daily, "kill_game", return_value=True), \
                patch("adl_guard.check_and_repair", return_value={}), \
                patch("login_helper.start_adl_watch", return_value=None), \
                patch("login_helper.start_sdk_observation"), \
                patch("login_helper.snapshot_adl"):
            self.assertEqual(daily.run_game("genshin", cfg), "error")

    def test_already_running_game_is_left_untouched(self):
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=True), \
                patch.object(daily, "build_adapter") as build, \
                patch.object(daily.display_mode, "set_windowed") as display:
            self.assertEqual(daily.run_game("genshin", {"genshin": {}}), "busy")
            build.assert_not_called()
            display.assert_not_called()

    def test_game_reappearing_during_cleanup_blocks_display_write(self):
        adapter = Mock()
        adapter.wait.return_value = True
        with patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", side_effect=[False, True]), \
                patch.object(daily, "build_adapter", return_value=adapter), \
                patch.object(daily.display_mode, "snapshot_for_restore", return_value=({}, "current")), \
                patch.object(daily.display_mode, "set_windowed"), \
                patch.object(daily.display_mode, "restore") as restore, \
                patch.object(daily, "kill_game", return_value=True), \
                patch("adl_guard.check_and_repair", return_value={}), \
                patch("login_helper.start_adl_watch", return_value=None), \
                patch("login_helper.start_sdk_observation"), \
                patch("login_helper.snapshot_adl"):
            self.assertEqual(daily.run_game("genshin", {"genshin": {}}), "error")
            restore.assert_not_called()


class LockTests(unittest.TestCase):
    def test_exclusive_lock_and_stale_file_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "daily.lock"
            first, second = InstanceLock(path), InstanceLock(path)
            self.assertTrue(first.acquire())
            try:
                self.assertFalse(second.acquire())
            finally:
                first.release()
            self.assertTrue(second.acquire())
            second.release()
            self.assertTrue(path.exists())


class ElevationEntryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.patches = [patch.object(daily, "setup_log"),
                        patch.object(daily, "PAUSE_FILE", Path(self.folder.name) / "PAUSED"),
                        patch.object(daily, "_automation_block_reason", return_value=""),
                        patch.object(daily, "load_config", return_value={}),
                        patch.object(daily, "_needs_admin_for_login", return_value=True)]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.elevation = SimpleNamespace(is_admin=Mock(return_value=False),
                                         relaunch_elevated=Mock(return_value=7))
        self.modules = patch.dict(sys.modules, {"elevation": self.elevation})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_relaunch_precedes_lock_and_preserves_child_exit_code(self):
        with patch.object(daily, "_acquire_single_instance_lock") as lock, \
                patch.object(daily, "_main_inner") as inner:
            self.assertEqual(daily.main(["starrail"]), 7)
            lock.assert_not_called()
            inner.assert_not_called()
            self.elevation.relaunch_elevated.assert_called_once()

    def test_pause_never_requests_uac(self):
        daily.PAUSE_FILE.write_text("manual pause", encoding="utf-8")
        with patch.object(daily, "_main_inner", return_value=3):
            self.assertEqual(daily.main([]), 3)
        self.elevation.is_admin.assert_not_called()

    def test_dry_run_never_requests_uac(self):
        with patch.object(daily, "_main_inner", return_value=0):
            self.assertEqual(daily.main(["--dry-run"]), 0)
        self.elevation.is_admin.assert_not_called()

    def test_invalid_argument_never_requests_uac(self):
        with patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                daily.main(["invalid-game"])
        self.assertEqual(error.exception.code, 2)
        self.elevation.is_admin.assert_not_called()

    def test_admin_executes_without_relaunch_and_releases_lock(self):
        self.elevation.is_admin.return_value = True
        lock = Mock()
        with patch.object(daily, "_INSTANCE_LOCK", lock), \
                patch.object(daily, "_acquire_single_instance_lock", return_value=True), \
                patch.object(daily, "_main_inner", return_value=1):
            self.assertEqual(daily.main(["genshin"]), 1)
        self.elevation.relaunch_elevated.assert_not_called()
        lock.release.assert_called_once()


if __name__ == "__main__":
    unittest.main()
