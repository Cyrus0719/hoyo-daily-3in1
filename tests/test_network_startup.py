"""A cold-start proxy must become ready before any game or display is touched."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import auto_daily as daily


class NetworkStartupTests(unittest.TestCase):
    def setUp(self):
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
                patch("login_helper.start_sdk_observation") as observation:
            result = daily.run_game("genshin", {"genshin": {"display": {"auto_switch_window": True}}})
        self.assertEqual(result, "network")
        network.assert_called_once()
        adapter.assert_not_called()
        display.assert_not_called()
        close.assert_not_called()
        observation.assert_not_called()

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
            adapter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
