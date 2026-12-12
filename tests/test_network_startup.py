"""A cold-start proxy must become ready before any game or display is touched."""
import ctypes
import tempfile
import unittest
from contextlib import nullcontext
from ctypes import wintypes
from pathlib import Path
from unittest.mock import Mock, patch

import adl_guard
import auto_daily as daily


class RegistrySizeTests(unittest.TestCase):
    """Only synthetic handles and sizes, never a real registry key."""

    def setUp(self):
        self.registry = Mock(spec=["HKEY_CURRENT_USER", "KEY_QUERY_VALUE", "OpenKey"])
        self.handle = 0x100000012
        self.registry.OpenKey.return_value = nullcontext(self.handle)
        self.enterContext(patch.object(adl_guard, "winreg", self.registry))
        dll = self.enterContext(patch("ctypes.WinDLL", create=True))
        self.query = dll.return_value.RegQueryValueExW

    def test_queries_only_the_requested_values_size_without_a_data_buffer(self):
        for length in (0, 24, 1304):
            def measure(key, name, reserved, kind, data, size):
                ctypes.cast(size, wintypes.LPDWORD)[0] = length
                return 0

            with self.subTest(length=length):
                self.query.side_effect = measure
                self.assertEqual(adl_guard.main_size_label("zzz"), f"{length} 字节")
                self.assertEqual(self.query.call_args.args[:5],
                                 (self.handle, adl_guard.MAIN_VALUE, None, None, None))
        self.assertEqual(self.query.call_count, 3)
        self.assertEqual(self.query.argtypes[0], wintypes.HKEY)
        self.registry.OpenKey.assert_called_with(self.registry.HKEY_CURRENT_USER,
                                                 adl_guard.GAMES["zzz"], 0, self.registry.KEY_QUERY_VALUE)

    def test_missing_and_unreadable_are_distinct_from_zero_length(self):
        self.query.return_value = 2
        self.assertEqual(adl_guard.main_size_label("genshin"), "缺失")
        self.query.return_value = 5
        self.assertEqual(adl_guard.main_size_label("genshin"), "无法查询")
        self.registry.OpenKey.side_effect = FileNotFoundError()
        self.assertEqual(adl_guard.main_size_label("genshin"), "缺失")
        self.registry.OpenKey.side_effect = PermissionError("private")
        self.assertEqual(adl_guard.main_size_label("genshin"), "无法查询")


class NetworkStartupTests(unittest.TestCase):
    def setUp(self):
        self.measure = self.enterContext(patch("adl_guard.main_size_label", return_value="24 字节"))
        for item in (patch.object(daily.display_mode, "snapshot_for_restore", return_value=({}, "current")),
                     patch.object(daily.display_mode, "set_windowed"),
                     patch.object(daily.display_mode, "restore"),
                     patch("adl_guard.check_and_repair", return_value={}),
                     patch("login_helper.start_sdk_observation"),
                     patch("login_helper.start_sdk_risk_watch", return_value=None),
                     patch("login_helper.start_adl_watch", return_value=None),
                     patch("login_helper.snapshot_adl")):
            item.start()
            self.addCleanup(item.stop)

    def test_unready_local_proxy_never_builds_starts_or_cleans_up_a_game(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(daily, "PAUSE_FILE", Path(folder) / "PAUSED"), \
                patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch("network_readiness.wait_for_network", return_value=(False, "本机代理尚未就绪")) as network, \
                patch.object(daily, "build_adapter") as adapter, \
                patch.object(daily.display_mode, "set_windowed") as display, \
                patch.object(daily, "kill_game") as close, \
                patch("login_helper.start_sdk_observation") as observation, \
                patch("adl_guard.check_and_repair") as legacy, \
                self.assertLogs(daily.log, "INFO") as logs:
            result = daily.run_game("genshin", {"genshin": {"display": {"auto_switch_window": True}}})
        self.assertEqual(result, "network")
        self.measure.assert_called_once_with("genshin")
        self.assertIn("24 字节", "\n".join(logs.output))
        legacy.assert_not_called()
        network.assert_called_once()
        adapter.assert_not_called()
        display.assert_not_called()
        close.assert_not_called()
        observation.assert_not_called()

    def test_size_query_failure_preserves_network_result_and_redacts_details(self):
        self.measure.side_effect = RuntimeError("private text")
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(daily, "PAUSE_FILE", Path(folder) / "PAUSED"), \
                patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch("network_readiness.wait_for_network", return_value=(False, "unready")), \
                patch.object(daily, "build_adapter") as adapter, \
                self.assertLogs(daily.log, "INFO") as logs:
            self.assertEqual(daily.run_game("zzz", {"zzz": {}}), "network")
        self.measure.assert_called_once_with("zzz")
        adapter.assert_not_called()
        self.assertIn("无法查询", "\n".join(logs.output))
        self.assertNotIn("private text", "\n".join(logs.output))

    def test_proxy_wait_precedes_the_actual_adapter_start(self):
        events = []
        adapter = Mock()
        adapter.start.side_effect = lambda: events.append("start")
        adapter.wait.return_value = True

        def ready(*args, **kwargs):
            self.assertFalse(kwargs["stop_reason"]())
            events.append("network-ready")
            return True, "本机代理已就绪"

        with tempfile.TemporaryDirectory() as folder, \
                patch.object(daily, "PAUSE_FILE", Path(folder) / "PAUSED"), \
                patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", return_value=False), \
                patch("network_readiness.wait_for_network", side_effect=ready), \
                patch.object(daily, "build_adapter", return_value=adapter), \
                patch.object(daily, "kill_game", return_value=True), \
                patch("adl_guard.check_and_repair"), \
                patch("login_helper.start_sdk_observation"), \
                patch("login_helper.start_sdk_risk_watch", return_value=None), \
                patch("login_helper.start_adl_watch", return_value=None), \
                patch("login_helper.snapshot_adl"):
            self.assertEqual(daily.run_game("genshin", {"genshin": {"display": {"auto_switch_window": False}}}), "ok")
        self.assertEqual(events, ["network-ready", "start"])
        self.measure.assert_not_called()

    def test_user_opening_game_during_proxy_wait_is_left_untouched(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(daily, "PAUSE_FILE", Path(folder) / "PAUSED"), \
                patch.object(daily, "_automation_block_reason", return_value=""), \
                patch.object(daily.game_proc, "running", side_effect=[False, True]), \
                patch("network_readiness.wait_for_network", return_value=(True, "ready")), \
                patch.object(daily, "build_adapter") as adapter, \
                patch.object(daily, "kill_game") as close:
            result = daily.run_game("genshin", {"genshin": {}})
        self.assertEqual(result, "busy")
        self.measure.assert_not_called()
        adapter.assert_not_called()
        close.assert_not_called()

    def test_pause_arriving_during_network_wait_does_not_look_like_bad_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            pause = Path(folder) / "PAUSED"
            def wait(*args, **kwargs):
                pause.write_text("manual pause", encoding="utf-8")
                self.assertTrue(kwargs["stop_reason"]())
                return False, "自动流程已暂停"
            with patch.object(daily, "PAUSE_FILE", pause), \
                    patch.object(daily, "_automation_block_reason", return_value=""), \
                    patch.object(daily.game_proc, "running", return_value=False), \
                    patch("network_readiness.wait_for_network", side_effect=wait), \
                    patch.object(daily, "build_adapter") as adapter:
                result = daily.run_game("genshin", {"genshin": {}})
            self.assertEqual(result, "blocked")
            self.measure.assert_not_called()
            adapter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
