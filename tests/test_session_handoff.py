"""Captured first-use failure shapes, with synthetic IDs and zero native input.

The live Genshin probe had a UID plus a wish-menu title, not world HUD words.
The Star Rail probe stopped at the initial photosensitivity warning. These
fixtures retain public UI structure only, never screenshots or real IDs.
"""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from adapters import bettergi
import game_proc
import login_helper as helper


class FakeClock:
    def __init__(self):
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def time(self):
        return 100000.0 + self.elapsed

    def sleep(self, seconds):
        self.elapsed += max(0, seconds)


class SessionHandoffRegressionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.clock = FakeClock()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.ocr = Mock()
        self.launch = Mock()
        self.launch.return_value.poll.return_value = 0
        fixtures = {
            "SHOT_DIR": self.root,
            "start_sdk_observation": Mock(),
            "automation_block_reason": Mock(return_value=""),
            "password_login_allowed": Mock(return_value=False),
            "_budget_status": Mock(return_value=("", 0, "")),
            "_ocr_ready": Mock(return_value=True),
            "Ocr": Mock(return_value=self.ocr),
            "_wait_usable_window": Mock(return_value=(1, (0, 0, 1920, 1080))),
            "_grab": Mock(return_value=(0, 0, 1920, 1080)),
            "_client_rect": Mock(return_value=(0, 0, 1920, 1080)),
            "_open_session_menu": Mock(return_value=False),
            "_click_window": Mock(return_value=True),
            "get_account": Mock(),
            "try_login": Mock(),
        }
        for name, value in fixtures.items():
            self.stack.enter_context(patch.object(helper, name, value))
        self.stack.enter_context(patch.object(helper.time, "monotonic", self.clock.monotonic))
        self.stack.enter_context(patch.object(helper.time, "time", self.clock.time))
        self.stack.enter_context(patch.object(helper.time, "sleep", self.clock.sleep))
        self.stack.enter_context(patch.object(helper.subprocess, "Popen"))
        self.stack.enter_context(patch.object(game_proc, "running", return_value=False))

    def test_network_error_never_turns_into_a_password_attempt_or_world_handoff(self):
        self.ocr.run.return_value = [
            {"text": "网络异常，请稍后重试", "score": 1},
            {"text": "请输入密码", "score": 1},
            {"text": "UID:111111111", "score": 1},
        ]
        helper.get_account.return_value = ("synthetic-account", "synthetic-password")
        helper.try_login.return_value = (False, "unexpected password attempt")
        with patch.object(helper, "password_login_allowed", return_value=True):
            ok, reason = helper.ensure_session("genshin", "YuanShen.exe", launch_cmd=["synthetic-game.exe"],
                                               login_wait_s=30, timeout_s=60)
        self.assertFalse(ok)
        self.assertIn("网络", reason)
        self.assertLess(self.clock.elapsed, 20)
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_authenticated_wish_menu_reaches_the_real_bettergi_launch_boundary(self):
        self.ocr.run.return_value = [
            {"text": "祈愿", "score": 0.9997, "x1": 140, "y1": 32, "x2": 194, "y2": 62},
            {"text": "祈愿1次", "score": 0.9982, "x1": 1272, "y1": 977, "x2": 1360, "y2": 1007},
            {"text": "UID:111111111", "score": 0.992, "x1": 1680, "y1": 1046, "x2": 1862, "y2": 1072},
        ]
        adapter = bettergi.BetterGIAdapter(
            {"client_path": "C:/synthetic/YuanShen.exe", "timeout_minutes": 2},
            [{"name": "synthetic-domain"}],
        )
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "kill_bettergi_if_running"), \
                patch.object(bettergi.win_guard, "watch_async", return_value=Mock()), \
                patch.object(bettergi, "_log_baseline"), \
                patch.object(bettergi, "_game_log_size", return_value=0), \
                patch.object(bettergi, "make_one_dragon_config", return_value=self.root / "synthetic.json"), \
                patch.object(bettergi, "_launch", self.launch), \
                patch.object(bettergi, "_log_has_mark", return_value=True), \
                patch.object(adapter, "_wait_exit", return_value=True):
            failure = ""
            try:
                adapter.start()
            except RuntimeError as error:
                failure = str(error)
        self.assertEqual(self.launch.call_count, 1,
                         "Authenticated menu never reached BetterGI; simulated wait %.0fs; %s"
                         % (self.clock.elapsed, failure))
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_recreated_game_window_is_rebound_instead_of_waiting_on_old_handle(self):
        splash = [{"text": "警告：游戏前详阅", "score": 0.998, "x1": 786, "y1": 405, "x2": 1130, "y2": 447}]
        world = [{"text": "UID:111111111", "score": 0.99}, {"text": "每日实训", "score": 0.99}]
        self.ocr.run.side_effect = [splash, world, world, world, world]
        old_handle_captures = 0

        def grab(hwnd, *_args, **_kwargs):
            nonlocal old_handle_captures
            if hwnd == 1:
                old_handle_captures += 1
                return (0, 0, 1920, 1080) if old_handle_captures == 1 else False
            return (0, 0, 1920, 1080)

        helper._grab.side_effect = grab
        helper._wait_usable_window.side_effect = [(1, (0, 0, 1920, 1080)), (2, (0, 0, 1920, 1080))]
        with patch.object(helper.win_guard, "find_window", return_value=(2, (1920, 1080))):
            ok, message = helper.ensure_session("starrail", "StarRail.exe", launch_cmd=["synthetic.exe"], timeout_s=30)
        self.assertTrue(ok, "New window was ignored for %.0fs: %s" % (self.clock.elapsed, message))
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_unknown_startup_screen_cannot_consume_two_hour_daily_budget(self):
        self.ocr.run.return_value = []
        ok, message = helper.ensure_session(
            "genshin", "YuanShen.exe", launch_cmd=["synthetic.exe"],
            timeout_s=7200, wait_window_s=8, login_wait_s=12)
        self.assertFalse(ok)
        self.assertLessEqual(self.clock.elapsed, 20)
        self.assertIn("20 秒启动准备", message)
        helper.subprocess.Popen.assert_called_once()
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_launch_ignores_stale_loopback_proxy_without_changing_parent(self):
        import os
        stale = "http://127.0.0.1:12345"
        with patch.dict(os.environ, {"HTTPS_PROXY": stale, "ALL_PROXY": "socks5://localhost:12345",
                                     "NO_PROXY": "internal.test", "HOYO_PROXY": stale}), \
                patch.object(helper, "_wait_usable_window", return_value=(None, None)):
            for game in ("genshin", "starrail"):
                with self.subTest(game=game):
                    helper.ensure_session(game, "synthetic.exe", launch_cmd=["synthetic.exe"], timeout_s=20)
                    env = helper.subprocess.Popen.call_args.kwargs["env"]
                    for key in ("HTTPS_PROXY", "ALL_PROXY", "HOYO_PROXY"):
                        self.assertNotIn(key, env)
                    self.assertIn("internal.test", env["NO_PROXY"])
                    self.assertIn("passport-api.mihoyo.com", env["NO_PROXY"])
                    self.assertEqual(os.environ["HTTPS_PROXY"], stale)
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_blessing_with_uid_requires_collection_before_world_handoff(self):
        uid = {"text": "UID:111111111", "score": 1}
        overlay = [{"text": "点击领取今日空月祝福奖励", "score": .99,
                    "x1": 768, "x2": 1152, "y1": 832, "y2": 864}, uid]
        self.ocr.run.side_effect = [overlay] * 4 + [[uid]] * 3
        ok, msg = helper.ensure_session("genshin", "synthetic.exe", ["synthetic.exe"], timeout_s=40)
        self.assertTrue(ok, msg)
        self.assertEqual(self.ocr.run.call_count, 7)
        helper._click_window.assert_called_once()
        self.assertEqual(helper._click_window.call_args.args, (1, 960, 848))
        helper.try_login.assert_not_called()

    def test_reward_store_and_wrong_game_are_never_clicked(self):
        promotion = [{"text": "点击领取今日空月祝福奖励", "score": .99,
                      "x1": 768, "x2": 1152, "y1": 832, "y2": 864},
                     {"text": "UID:111111111", "score": 1},
                     {"text": "立即购买", "score": 1}]
        self.ocr.run.return_value = promotion
        self.assertFalse(helper.ensure_session("genshin", "synthetic.exe", ["synthetic.exe"], timeout_s=40)[0])
        self.ocr.run.return_value = promotion[:2]
        helper.ensure_session("starrail", "synthetic.exe", ["synthetic.exe"], timeout_s=40)
        helper._click_window.assert_not_called()
        helper.try_login.assert_not_called()

    def test_explicit_network_proxy_remains_available(self):
        import os
        proxy = "http://proxy.example.test:3128"
        with patch.dict(os.environ, {"HTTPS_PROXY": proxy, "NO_PROXY": "internal.test"}, clear=True):
            env = helper.game_env()
            self.assertEqual(env["HTTPS_PROXY"], proxy)
            self.assertEqual(env["NO_PROXY"], "internal.test")

    def test_unresolved_blessing_does_not_loop_or_launch_engine(self):
        self.ocr.run.return_value = [{"text": "点击领取今日空月祝福奖励", "score": .99,
                                      "x1": 768, "x2": 1152, "y1": 832, "y2": 864},
                                     {"text": "UID:111111111", "score": 1}]
        ok, msg = helper.ensure_session("genshin", "synthetic.exe", ["synthetic.exe"], timeout_s=60)
        self.assertFalse(ok)
        self.assertIn("空月祝福", msg)
        helper._click_window.assert_called_once()
        helper.try_login.assert_not_called()

    def test_confirmed_password_form_with_an_ocr_gap_gets_one_fallback(self):
        form = [{"text": "请输入密码", "score": .99}, {"text": "进入游戏", "score": 1}]
        self.ocr.run.side_effect = [form] * 6 + [[{"text": "提示", "score": 1}]] + [form] * 6 + [
            [{"text": "UID:111111111", "score": 1}]] * 3
        helper.password_login_allowed.return_value = True
        helper.get_account.return_value = ("synthetic", "synthetic")
        helper.try_login.return_value = (True, "已确认")
        ok, msg = helper.ensure_session("starrail", "synthetic.exe", ["synthetic.exe"], timeout_s=40)
        self.assertTrue(ok, msg)
        helper.try_login.assert_called_once()
        helper.subprocess.Popen.assert_called_once()

    def test_cooldown_stops_before_opening_password_tab(self):
        self.ocr.run.return_value = [{"text": "请输入密码", "score": 1}]
        helper.password_login_allowed.return_value = True
        helper._budget_status.return_value = ("game", 999, "冷却中")
        ok, msg = helper.ensure_session("starrail", "synthetic.exe", ["synthetic.exe"], timeout_s=40)
        self.assertFalse(ok)
        self.assertEqual(msg, "冷却中")
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()

    def test_unready_login_form_is_retried_before_an_attempt_counts(self):
        # 2026-12-15: the Genshin login dialog was captured while still fading in.
        # try_login could not read the password field, but nothing had been typed
        # or submitted. That must not consume the single password attempt.
        self.ocr.run.return_value = [
            {"text": "请输入密码", "score": 0.99, "x1": 700, "y1": 450, "x2": 900, "y2": 490},
            {"text": "进入游戏", "score": 0.99, "x1": 800, "y1": 600, "x2": 1000, "y2": 640},
        ]
        helper.password_login_allowed.return_value = True
        helper.get_account.return_value = ("synthetic-account", "synthetic-password")
        helper.try_login.side_effect = [
            (False, "没找到密码输入框（画面可能不是登录界面）"),
            (False, "账号或密码错误"),
        ]
        ok, message = helper.ensure_session("genshin", "YuanShen.exe", launch_cmd=["synthetic.exe"],
                                             login_wait_s=30, timeout_s=120)
        self.assertFalse(ok)
        self.assertEqual(message, "账号或密码错误")
        self.assertEqual(helper.try_login.call_count, 2)
        self.assertGreaterEqual(self.clock.elapsed, 40)

    def test_game_closed_during_startup_exits_without_relaunching_or_typing(self):
        self.ocr.run.return_value = [{"text": "启动提示", "score": 0.99}]
        helper._grab.side_effect = [(0, 0, 1920, 1080), False]
        helper._wait_usable_window.side_effect = [(1, (0, 0, 1920, 1080)), (0, None)]
        ok, message = helper.ensure_session("starrail", "StarRail.exe", launch_cmd=["synthetic.exe"], timeout_s=7200)
        self.assertFalse(ok)
        self.assertIn("游戏已退出", message)
        self.assertLess(self.clock.elapsed, 10)
        helper.subprocess.Popen.assert_called_once()
        helper.try_login.assert_not_called()

    def test_wish_words_without_session_evidence_do_not_start_engine(self):
        self.ocr.run.return_value = [{"text": "祈愿", "score": 0.99}]
        ok, _message = helper.ensure_session(
            "genshin", "YuanShen.exe", launch_cmd=["synthetic.exe"],
            timeout_s=20, wait_window_s=10, login_wait_s=10)
        self.assertFalse(ok)
        helper.get_account.assert_not_called()
        helper.try_login.assert_not_called()


if __name__ == "__main__":
    unittest.main()
