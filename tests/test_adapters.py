import importlib
import json
import os
import tempfile
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adapters import bettergi, starrail, zzz


class BetterGIRegressionTests(unittest.TestCase):
    def setUp(self):
        # _run_one_dragon can start its watcher even when engine launch/wait are
        # mocked. Never let adapter tests discover or resize a real game window.
        self.window_guard = Mock()
        watcher = patch.object(bettergi.win_guard, "watch_async", return_value=self.window_guard)
        watcher.start()
        self.addCleanup(watcher.stop)

    def test_risk_during_engine_wait_stops_engine_without_waiting_for_exit(self):
        helper = SimpleNamespace(automation_block_reason=Mock(return_value="account risk"))
        adapter = bettergi.BetterGIAdapter({}, [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "_log_size", return_value=0), \
                patch.object(bettergi, "_run_hidden") as process_query, \
                patch.object(adapter, "stop") as stop:
            self.assertFalse(adapter._wait_exit(30))
        self.assertTrue(adapter.failed)
        process_query.assert_not_called()
        stop.assert_called_once()

    def test_passwords_disabled_still_prepares_token_session_before_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: False,
                                 ensure_session=Mock(return_value=(True, "token session ready")))
        adapter = bettergi.BetterGIAdapter({"client_path": "C:/Game/YuanShen.exe", "auto_login": False},
                                          [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "kill_bettergi_if_running"), \
                patch.object(bettergi, "kill_game_if_running") as close, \
                patch.object(bettergi, "_log_baseline"), \
                patch.object(bettergi, "_game_log_size", return_value=0), \
                patch.object(bettergi.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_run_one_dragon") as run:
            adapter.start()
        helper.ensure_session.assert_called_once()
        close.assert_not_called()
        run.assert_called_once()
        self.assertTrue(adapter._session_prepared)

    def test_passwords_disabled_and_manual_prompt_never_starts_native_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: False,
                                 ensure_session=Mock(return_value=(False, "manual login required")))
        adapter = bettergi.BetterGIAdapter({"client_path": "C:/Game/YuanShen.exe", "auto_login": False},
                                          [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "kill_bettergi_if_running"), \
                patch.object(bettergi, "kill_game_if_running") as close, \
                patch.object(bettergi.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_run_one_dragon") as run:
            with self.assertRaisesRegex(RuntimeError, "manual login required"):
                adapter.start()
        helper.ensure_session.assert_called_once()
        close.assert_not_called()
        run.assert_not_called()

    def test_unavailable_helper_cannot_fall_back_to_native_startup(self):
        adapter = bettergi.BetterGIAdapter({"client_path": "C:/Game/YuanShen.exe"}, [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", None), \
                patch.object(bettergi, "kill_bettergi_if_running") as kill, \
                patch.object(adapter, "_run_one_dragon") as run:
            with self.assertRaisesRegex(RuntimeError, "会话检查不可用"):
                adapter.start()
        kill.assert_not_called()
        run.assert_not_called()

    def test_generic_sdk_decode_diagnostics_do_not_override_completed_engine(self):
        with tempfile.TemporaryDirectory() as td:
            game_log = Path(td) / "output_log.txt"
            game_log.write_text("Decode exception has occurred.\nfailed to parse account list\n", encoding="utf-8")
            for complete, engine_failed in ((True, False), (False, False), (True, True)):
                with self.subTest(complete=complete, engine_failed=engine_failed):
                    adapter = bettergi.BetterGIAdapter({}, [{"name": "domain"}])
                    adapter._run_started_at = 0
                    adapter._game_log_base = 0
                    adapter._session_prepared = True
                    with patch.object(bettergi, "GENSHIN_GAME_LOG", game_log), \
                            patch.object(bettergi, "_report_log_failures", return_value=engine_failed), \
                            patch.object(bettergi, "_log_has_mark", return_value=complete), \
                            patch.object(bettergi, "_heal_combat_script"):
                        adapter._finish_check()
                    self.assertEqual(adapter.failed, engine_failed or not complete)

    def test_successful_automatic_login_preserves_instance_for_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 ensure_session=Mock(return_value=(True, "session ready")),
                                 watch=Mock())
        adapter = bettergi.BetterGIAdapter({"client_path": "C:/Game/YuanShen.exe", "auto_login": True},
                                           [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "kill_bettergi_if_running"), \
                patch.object(bettergi, "kill_game_if_running") as close, \
                patch.object(bettergi, "_log_baseline"), \
                patch.object(bettergi, "_game_log_size", return_value=0), \
                patch.object(bettergi.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_run_one_dragon") as run:
            adapter.start()
            helper.ensure_session.assert_called_once()
            close.assert_not_called()
            helper.watch.assert_not_called()
            run.assert_called_once()
            self.assertTrue(adapter._session_prepared)

    def test_failed_automatic_login_never_starts_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 ensure_session=Mock(return_value=(False, "risk detected")))
        adapter = bettergi.BetterGIAdapter({"client_path": "C:/Game/YuanShen.exe", "auto_login": True},
                                           [{"name": "domain"}])
        with patch.object(bettergi, "login_helper", helper), \
                patch.object(bettergi, "kill_bettergi_if_running"), \
                patch.object(bettergi, "kill_game_if_running") as close, \
                patch.object(bettergi.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_run_one_dragon") as run:
            with self.assertRaises(RuntimeError):
                adapter.start()
            close.assert_not_called()
            run.assert_not_called()

    def test_target_timeout_is_limited_by_whole_game_budget(self):
        adapter = bettergi.BetterGIAdapter({}, [{"name": "domain"}])
        adapter._deadline = 110
        with patch.object(bettergi.time, "monotonic", return_value=100), \
                patch.object(bettergi, "make_one_dragon_config", return_value=Path("daily.json")), \
                patch.object(bettergi, "_launch", return_value=SimpleNamespace(poll=lambda: 0)), \
                patch.object(bettergi, "_log_has_mark", return_value=True), \
                patch.object(adapter, "_wait_exit", return_value=True) as wait:
            adapter._run_one_dragon({"name": "domain"}, 3600, 0)
            self.assertEqual(wait.call_args.kwargs["timeout_s"], 10)
            self.assertIs(adapter._guard, self.window_guard)

    def test_expired_budget_never_launches_another_attempt(self):
        adapter = bettergi.BetterGIAdapter({}, [{"name": "domain"}])
        adapter._deadline = 99
        with patch.object(bettergi.time, "monotonic", return_value=100), \
                patch.object(bettergi, "_launch") as launch:
            adapter._run_one_dragon({"name": "domain"}, 3600, 0)
            launch.assert_not_called()
            self.assertTrue(adapter.failed)

    def test_cli_verb_and_config_are_separate_arguments(self):
        with patch.object(bettergi, "_is_admin", return_value=True), \
                patch.object(bettergi.subprocess, "Popen") as popen:
            bettergi._launch(Path("BetterGI.exe"), "startOneDragon daily", Path("."))
            self.assertEqual(popen.call_args.args[0], ["BetterGI.exe", "startOneDragon", "daily"])

    def test_truncated_log_is_read_from_beginning(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "today.log"
            log.write_bytes("账号登录过期".encode("utf-8"))
            with patch.object(bettergi, "LOG_DIR", Path(td)), \
                    patch.dict(bettergi._LOG_BASE, {"name": log.name, "size": 1000}):
                self.assertEqual(bettergi._new_log_text(), "账号登录过期")


class StarRailRegressionTests(unittest.TestCase):
    def test_risk_during_engine_wait_stops_engine_without_waiting_for_exit(self):
        helper = SimpleNamespace(automation_block_reason=Mock(return_value="account risk"))
        adapter = starrail.StarRailAdapter({}, [])
        with patch.object(starrail, "login_helper", helper), \
                patch.object(starrail, "_log_size", return_value=0), \
                patch.object(starrail, "_pids") as process_query, \
                patch.object(adapter, "_kill_engine") as stop:
            self.assertEqual(adapter._wait_once(30), (False, "blocked"))
        process_query.assert_not_called()
        stop.assert_called_once()

    def test_risk_appearing_after_failed_wait_blocks_restart_and_game_close(self):
        helper = SimpleNamespace(automation_block_reason=Mock(side_effect=["", "account risk"]))
        adapter = starrail.StarRailAdapter({}, [])
        with patch.object(starrail, "login_helper", helper), \
                patch.object(adapter, "_wait_once", return_value=(False, "early")), \
                patch.object(adapter, "_kill_engine") as stop, \
                patch.object(adapter, "_spawn") as spawn, \
                patch.object(starrail.game_proc, "close") as close:
            self.assertFalse(adapter.wait(30))
        stop.assert_called_once()
        spawn.assert_not_called()
        close.assert_not_called()

    def test_passwords_disabled_still_prepares_token_session_before_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: False,
                                 ensure_session=Mock(return_value=(True, "token session ready")))
        adapter = starrail.StarRailAdapter({"client_path": "C:/Game/StarRail.exe", "auto_login": False}, [])
        with patch.object(starrail, "login_helper", helper), \
                patch.object(Path, "exists", return_value=True), \
                patch.object(starrail, "write_config"), \
                patch.object(starrail, "_log_baseline", return_value={}), \
                patch.object(starrail, "kill_game_if_running") as close, \
                patch.object(starrail.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_spawn") as spawn:
            adapter.start()
        helper.ensure_session.assert_called_once()
        close.assert_not_called()
        spawn.assert_called_once()
        self.assertTrue(adapter._session_prepared)

    def test_passwords_disabled_and_manual_prompt_never_starts_native_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: False,
                                 ensure_session=Mock(return_value=(False, "manual login required")))
        adapter = starrail.StarRailAdapter({"client_path": "C:/Game/StarRail.exe", "auto_login": False}, [])
        with patch.object(starrail, "login_helper", helper), \
                patch.object(Path, "exists", return_value=True), \
                patch.object(starrail, "write_config"), \
                patch.object(starrail, "_log_baseline", return_value={}), \
                patch.object(starrail, "kill_game_if_running") as close, \
                patch.object(starrail.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_spawn") as spawn:
            with self.assertRaisesRegex(RuntimeError, "manual login required"):
                adapter.start()
        helper.ensure_session.assert_called_once()
        close.assert_not_called()
        spawn.assert_not_called()

    def test_unavailable_helper_cannot_fall_back_to_native_startup(self):
        adapter = starrail.StarRailAdapter({"client_path": "C:/Game/StarRail.exe"}, [])
        with patch.object(starrail, "login_helper", None), \
                patch.object(starrail, "write_config") as config, \
                patch.object(adapter, "_spawn") as spawn:
            with self.assertRaisesRegex(RuntimeError, "会话检查不可用"):
                adapter.start()
        config.assert_not_called()
        spawn.assert_not_called()

    def test_successful_automatic_login_is_not_closed_before_engine(self):
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 ensure_session=Mock(return_value=(True, "session ready")),
                                 watch=Mock())
        adapter = starrail.StarRailAdapter({"client_path": "C:/Game/StarRail.exe", "auto_login": True}, [])
        with patch.object(starrail, "login_helper", helper), \
                patch.object(Path, "exists", return_value=True), \
                patch.object(starrail, "write_config"), \
                patch.object(starrail, "_log_baseline", return_value={}), \
                patch.object(starrail, "kill_game_if_running") as close, \
                patch.object(starrail.win_guard, "watch_async", return_value=Mock()), \
                patch.object(adapter, "_spawn") as spawn:
            adapter.start()
            helper.ensure_session.assert_called_once()
            close.assert_not_called()
            helper.watch.assert_not_called()
            spawn.assert_called_once()
            self.assertTrue(adapter._session_prepared)

    def test_prepared_session_failure_cannot_trigger_restart(self):
        adapter = starrail.StarRailAdapter({}, [])
        adapter._session_prepared = True
        with patch.object(adapter, "_wait_once", return_value=(False, "early")), \
                patch.object(adapter, "_spawn") as spawn, \
                patch.object(starrail.game_proc, "close") as close:
            self.assertFalse(adapter.wait(90))
            close.assert_not_called()
            spawn.assert_not_called()

    def test_retry_uses_remaining_whole_game_budget(self):
        adapter = starrail.StarRailAdapter({}, [])
        clock = [100.0]
        budgets = []
        def wait_once(seconds):
            budgets.append(seconds)
            if len(budgets) == 1:
                clock[0] += 40
                return False, "early"
            return True, "done"
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(starrail.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(starrail.time, "sleep", side_effect=sleep), \
                patch.object(adapter, "_wait_once", side_effect=wait_once), \
                patch.object(adapter, "_kill_engine"), \
                patch.object(adapter, "_spawn"), \
                patch.object(starrail.game_proc, "close", return_value=True), \
                patch.object(starrail.game_proc, "wait_gone", return_value=True), \
                patch.object(starrail, "_log_baseline", return_value={}):
            self.assertTrue(adapter.wait(90))
            self.assertEqual(budgets, [90, 30])

    def test_log_baseline_is_a_byte_offset(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "today.log"
            old = "昨天的中文日志\n" * 8
            log.write_bytes((old + "账号登录过期\n").encode("utf-8"))
            with patch.object(starrail, "_log_files", return_value=[log]):
                self.assertEqual(starrail._log_text_after(
                    {"name": log.name, "size": len(old.encode("utf-8"))}), "账号登录过期\n")

    def check_exit(self, text, rc=0, elapsed=300):
        adapter = starrail.StarRailAdapter({}, [])
        adapter.proc = SimpleNamespace(poll=lambda: rc)
        with patch.object(starrail, "_log_text_after", return_value=text), \
                patch.object(starrail, "_scan_today_log"):
            return adapter._after_exit(time.time() - elapsed)

    def test_long_clean_exit_without_completion_is_failure(self):
        self.assertFalse(self.check_exit("正在启动\n")[0])

    def test_individual_progress_is_not_completion(self):
        self.assertFalse(self.check_exit("开拓力: 200/300\n登录游戏: 已完成\n副本任务完成\n")[0])

    def test_abnormal_exit_cannot_be_overridden_by_completion(self):
        self.assertFalse(self.check_exit("---------- 完成 ----------\n", rc=1)[0])

    def test_real_terminal_banner_is_completion(self):
        self.assertTrue(self.check_exit("---------- 完成 ----------\n")[0])

    def test_preserve_resource_and_first_run_preferences(self):
        import yaml
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.yaml"
            cfg.write_text("use_fuel: false\necho_of_war_enable: false\nauto_update: false\n", encoding="utf-8")
            with patch.object(starrail, "CONFIG_FILE", cfg):
                starrail.write_config({}, [], "StarRail.exe")
            data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
            self.assertFalse(data["use_fuel"])
            self.assertFalse(data["echo_of_war_enable"])
            self.assertFalse(data["auto_update"])

    def test_malformed_config_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.yaml"
            cfg.write_text("original: [broken", encoding="utf-8")
            with patch.object(starrail, "CONFIG_FILE", cfg):
                with self.assertRaises(ValueError):
                    starrail.write_config({}, [], "StarRail.exe")
            self.assertEqual(cfg.read_text(encoding="utf-8"), "original: [broken")

    def test_tasklist_csv_with_spaced_image_name(self):
        response = SimpleNamespace(stdout='"March7th Assistant.exe","1234","Console","1","123 K"\n', returncode=0)
        with patch.object(starrail, "_run_hidden", return_value=response):
            self.assertEqual(starrail._pids("March7th Assistant.exe"), [1234])


class ZZZRegressionTests(unittest.TestCase):
    def test_new_isolated_runtime_is_shared_by_engine_and_ocr(self):
        import login_helper
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            current = root / ".hoyo-runtime/python/python.exe"
            legacy = root / ".venv/Scripts/python.exe"
            for path in (current, legacy):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"synthetic-not-executed")
            with patch.object(zzz, "ONE_DRAGON_DIR", root), patch.object(zzz, "PY", legacy):
                self.assertEqual(zzz._runtime_python(), current)
                self.assertEqual(login_helper._resolve_ocr_python(root), current)
    def test_risk_interrupts_wait_and_cannot_retry_or_close_game(self):
        adapter = zzz.ZZZAdapter({}, [])
        adapter.proc = Mock()
        helper = SimpleNamespace(automation_block_reason=Mock(return_value="account risk"))
        with patch.object(zzz, "login_helper", helper), \
                patch.object(adapter, "_spawn") as spawn, \
                patch.object(zzz.game_proc, "close") as close:
            self.assertFalse(adapter.wait(30))
        adapter.proc.wait.assert_not_called()
        spawn.assert_not_called()
        close.assert_not_called()
    def test_legacy_embedded_python_runtime_is_found(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            embedded = root / ".env" / "python" / "python.exe"
            embedded.parent.mkdir(parents=True)
            embedded.write_bytes(b"fake")
            with patch.object(zzz, "ONE_DRAGON_DIR", root), \
                    patch.object(zzz, "PY", root / ".venv" / "Scripts" / "python.exe"):
                self.assertEqual(zzz._runtime_python(), embedded)

    def test_retry_uses_remaining_whole_game_budget(self):
        adapter = zzz.ZZZAdapter({}, [])
        adapter.proc = SimpleNamespace(poll=lambda: 0)
        adapter._t0 = time.time()
        clock = [100.0]
        budgets = []
        def wait_once(seconds):
            budgets.append(seconds)
            if len(budgets) == 1:
                clock[0] += 40
            return True
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(zzz.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(zzz.time, "sleep", side_effect=sleep), \
                patch.object(zzz.os, "environ", {}), \
                patch.object(zzz, "login_helper", SimpleNamespace(automation_block_reason=lambda game: "")), \
                patch.object(adapter, "_wait_once", side_effect=wait_once), \
                patch.object(adapter, "_spawn") as spawn, \
                patch.object(zzz, "_finish_check", side_effect=[False, True]), \
                patch.object(zzz, "_cli_text_after", return_value="未获取到游戏截图"), \
                patch.object(zzz, "_tail_od_log", return_value=""), \
                patch.object(zzz, "swap_display_profile"), \
                patch.object(zzz.game_proc, "close", return_value=True), \
                patch.object(zzz.game_proc, "wait_gone", return_value=True):
            self.assertTrue(adapter.wait(90))
            self.assertEqual(budgets, [90, 35])
            self.assertEqual(spawn.call_count, 1)

    def test_runner_executes_fake_upstream_without_exposing_saved_password(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            account_dir = root / "src" / "one_dragon" / "base" / "config"
            account_dir.mkdir(parents=True)
            (account_dir / "game_account_config.py").write_text(
                "class GameAccountConfig:\n"
                "    password = property(lambda self: 'fake-saved-secret')\n"
                "    has_login_info = property(lambda self: True)\n", encoding="utf-8")
            (account_dir / "one_dragon_config.py").write_text(
                "class OneDragonConfig:\n"
                "    current_instance_force_login = property(lambda self: True)\n"
                "    current_instance_should_force_login = property(lambda self: True)\n", encoding="utf-8")
            launcher = root / "src" / "zzz_od" / "application" / "zzz_application_launcher.py"
            launcher.parent.mkdir(parents=True)
            entry = root / "src" / "zzz_od" / "operation" / "enter_game" / "enter_game.py"
            entry.parent.mkdir(parents=True)
            entry.write_text("class EnterGame:\n    def check_login_related(self, screen):\n        return None\n", encoding="utf-8")
            launcher.write_text(
                "from one_dragon.base.config.game_account_config import GameAccountConfig\n"
                "from one_dragon.base.config.one_dragon_config import OneDragonConfig\n"
                "assert GameAccountConfig().password == ''\n"
                "assert not GameAccountConfig().has_login_info\n"
                "assert not OneDragonConfig().current_instance_force_login\n"
                "print('SESSION_ONLY_VERIFIED')\n", encoding="utf-8")
            original = (account_dir / "game_account_config.py").read_bytes()
            result = subprocess.run([sys.executable, str(zzz.SAFE_RUNNER), str(root), "-i", "1"],
                                    capture_output=True, timeout=10,
                                    env={**os.environ, "PYTHONIOENCODING": "cp1252"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"SESSION_ONLY_VERIFIED", result.stdout)
            self.assertEqual((account_dir / "game_account_config.py").read_bytes(), original)

    def test_runner_imports_shared_helper_and_resumes_fake_engine_after_login(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Exercise the real first-party modules in an isolated installation.
            # The user's real PAUSED/config files must not affect a fake engine.
            project = root / "hoyo"
            (project / "adapters").mkdir(parents=True)
            source = zzz.SAFE_RUNNER.resolve().parents[1]
            for module in ("login_helper.py", "game_network.py", "win_guard.py", "game_proc.py", "instance_lock.py", "ocr_helper.py", "sdk_session.py"):
                (project / module).write_bytes((source / module).read_bytes())
            runner = project / "adapters" / "onedragon_safe_runner.py"
            runner.write_bytes(zzz.SAFE_RUNNER.read_bytes())
            account_dir = root / "src" / "one_dragon" / "base" / "config"
            account_dir.mkdir(parents=True)
            (account_dir / "game_account_config.py").write_text(
                "class GameAccountConfig:\n"
                "    password = property(lambda self: 'fake-saved-secret')\n", encoding="utf-8")
            (account_dir / "one_dragon_config.py").write_text(
                "class OneDragonConfig:\n"
                "    current_instance_force_login = property(lambda self: True)\n", encoding="utf-8")
            entry = root / "src" / "zzz_od" / "operation" / "enter_game" / "enter_game.py"
            entry.parent.mkdir(parents=True)
            entry.write_text(
                "from types import SimpleNamespace\n"
                "class EnterGame:\n"
                "    def check_login_related(self, screen):\n"
                "        raise AssertionError('native password route was entered')\n"
                "    def round_by_find_area(self, screen, group, area):\n"
                "        return SimpleNamespace(is_success=area=='国服-账号密码-新')\n"
                "    def round_fail(self, message):\n"
                "        raise AssertionError(message)\n"
                "    def round_wait(self, message, wait):\n"
                "        return 'continue-current-engine'\n", encoding="utf-8")
            launcher = root / "src" / "zzz_od" / "application" / "zzz_application_launcher.py"
            launcher.parent.mkdir(parents=True)
            launcher.write_text(
                "import login_helper, sys\n"
                "from zzz_od.operation.enter_game.enter_game import EnterGame\n"
                "assert '--hoyo-auto-login' not in sys.argv\n"
                "login_helper.automation_block_reason=lambda game: ''\n"
                "login_helper.password_login_allowed=lambda game: True\n"
                "calls=[]\n"
                "def safe_fake_login(*args, **kwargs):\n"
                "    calls.append(args)\n"
                "    return True, 'session ready'\n"
                "login_helper.login_once=safe_fake_login\n"
                "assert EnterGame().check_login_related(None)=='continue-current-engine'\n"
                "assert len(calls)==1\n"
                "print('SHARED_LOGIN_ENGINE_CONTINUED')\n", encoding="utf-8")
            result = subprocess.run([sys.executable, str(runner), str(root),
                                     "--hoyo-auto-login", "-i", "1"], capture_output=True,
                                    timeout=15, env={**os.environ, "PYTHONIOENCODING": "cp1252"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"SHARED_LOGIN_ENGINE_CONTINUED", result.stdout)
            self.assertNotIn(b"fake-saved-secret", result.stdout + result.stderr)

    def test_password_prompt_is_detected_without_clicking_or_switching(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        calls = []
        class Enter:
            def check_login_related(self, screen):
                calls.append("original")
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area == "国服-账号密码-新")
            def round_fail(self, reason):
                return reason
        guard_login_navigation(Enter)
        self.assertIn("需要手动登录", Enter().check_login_related(None))
        self.assertEqual(calls, [])

    def test_opted_in_password_prompt_uses_shared_helper_and_continues(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 login_once=Mock(return_value=(True, "session ready")))
        class Enter:
            def check_login_related(self, screen):
                raise AssertionError("native login must not run against helper")
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area == "国服-账号密码-新")
            def round_fail(self, reason):
                return "failed:" + reason
            def round_wait(self, status, wait):
                return "continue-same-session"
        guard_login_navigation(Enter, helper=helper, allow_auto_login=True)
        op = Enter()
        self.assertEqual(op.check_login_related(None), "continue-same-session")
        self.assertIn("已尝试一次", op.check_login_related(None))
        helper.login_once.assert_called_once_with("zzz", "ZenlessZoneZero.exe", max_wait_s=180)

    def test_failed_shared_login_cannot_be_reentered_by_native_retries(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 login_once=Mock(return_value=(False, "verification required")))
        class Enter:
            def check_login_related(self, screen):
                raise AssertionError("native credential path is disabled")
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area == "国服-账号密码")
            def round_fail(self, reason):
                return reason
        guard_login_navigation(Enter, helper=helper, allow_auto_login=True)
        op = Enter()
        self.assertIn("自动登录失败", op.check_login_related(None))
        self.assertIn("已尝试一次", op.check_login_related(None))
        helper.login_once.assert_called_once()

    def test_risk_lock_blocks_child_login_before_helper_call(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        helper = SimpleNamespace(automation_block_reason=lambda game: "risk locked",
                                 password_login_allowed=lambda game: True,
                                 login_once=Mock())
        class Enter:
            def check_login_related(self, screen):
                raise AssertionError("native login is blocked")
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area == "国服-账号密码")
            def round_fail(self, reason):
                return reason
        guard_login_navigation(Enter, helper=helper, allow_auto_login=True)
        self.assertEqual(Enter().check_login_related(None), "risk locked")
        helper.login_once.assert_not_called()

    def test_logout_dialog_blocks_both_native_confirm_paths_and_login(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        helper = SimpleNamespace(automation_block_reason=lambda game: "",
                                 password_login_allowed=lambda game: True,
                                 login_once=Mock(return_value=(True, "unexpected")))
        click = Mock(return_value="clicked")
        class Enter:
            def check_login_related(self, screen):
                return click("logout-confirm")
            def match_login_error(self, screen):
                return click("generic-confirm")
            def round_wait(self, message, wait):
                return "unexpected login"
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area in screen)
            def round_fail(self, reason):
                return reason
        guard_login_navigation(Enter, helper=helper, allow_auto_login=True)
        dialog = {"标题-退出登录", "按钮-退出登录-确定"}
        for method in (Enter.check_login_related, Enter.match_login_error):
            for extra in (set(), {"点击进入游戏"}, {"国服-账号密码-新"}):
                with self.subTest(method=method.__name__, extra=extra), patch("builtins.print") as notice:
                    result = method(Enter(), dialog | extra)
                    self.assertIn("退出登录", result)
                    notice.assert_called_once_with("[hoyo-login-stop]", flush=True)
        helper.login_once.assert_not_called()
        click.assert_not_called()

    def test_remembered_session_keeps_normal_enter_path(self):
        from adapters.onedragon_safe_runner import guard_login_navigation
        class Enter:
            def check_login_related(self, screen):
                return "reuse-session"
            def match_login_error(self, screen):
                return "normal-error-route"
            def round_by_find_area(self, screen, group, area):
                return SimpleNamespace(is_success=area in screen)
        guard_login_navigation(Enter)
        normal = {"点击进入游戏", "按钮-登陆其他账号"}
        for extra in (set(), {"标题-退出登录"}, {"按钮-退出登录-确定"}):
            with self.subTest(extra=extra):
                self.assertEqual(Enter().check_login_related(normal | extra), "reuse-session")
                self.assertEqual(Enter().match_login_error(normal | extra), "normal-error-route")

    def test_password_is_hidden_only_in_child_configuration_view(self):
        from adapters.onedragon_safe_runner import disable_native_password_login

        class Accounts:
            saved_password = "saved-secret"
            password = property(lambda self: self.saved_password)
            has_login_info = property(lambda self: True)

        class Instances:
            current_instance_force_login = property(lambda self: True)
            current_instance_should_force_login = property(lambda self: True)

        disable_native_password_login(Accounts, Instances)
        self.assertEqual(Accounts().password, "")
        self.assertEqual(Accounts().saved_password, "saved-secret")
        self.assertFalse(Accounts().has_login_info)
        self.assertFalse(Instances().current_instance_force_login)
        self.assertFalse(Instances().current_instance_should_force_login)

    def test_changed_upstream_password_api_stops_safely(self):
        from adapters.onedragon_safe_runner import disable_native_password_login
        with self.assertRaises(RuntimeError):
            disable_native_password_login(type("Accounts", (), {}), type("Instances", (), {}))

    def test_only_known_display_file_is_eligible(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ("GENERAL_DATA.bin", "USD_account.bin", "AUTH_CACHE.bin", "other.bin"):
                p = Path(td) / name
                p.write_bytes(b"x")
                self.assertEqual(zzz._is_display_file(p), name == "GENERAL_DATA.bin", name)

    def test_display_stash_is_restored_without_fullscreen_profile(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            storage = root / zzz.LS_SUBPATH
            storage.mkdir(parents=True)
            original = storage / "GENERAL_DATA.bin"
            original.write_bytes(b"my-original-display-settings")
            cfg = {"client_path": str(root / "ZenlessZoneZero.exe")}
            with patch.object(zzz, "PROFILE_DIR", root / "profiles"), \
                    patch.object(zzz.game_proc, "running", return_value=False):
                self.assertTrue(zzz.stash_game_settings(cfg))
                original.write_bytes(b"automation-settings")
                self.assertTrue(zzz.restore_stashed_settings(cfg))
                self.assertEqual(original.read_bytes(), b"my-original-display-settings")

    def test_login_failure_or_missing_child_log_is_never_retried(self):
        for message in ("未配置账号密码", "自动登录失败", "自动登录辅助异常", "自动登录已尝试一次",
                        "已拦截退出登录确认", "网络异常", "网络连接异常", "网络连接失败", "网络错误",
                        "网络请求超时", "[hoyo-login-stop]", "", " \r\n"):
            adapter = zzz.ZZZAdapter({}, [])
            adapter.proc = SimpleNamespace(poll=lambda: 0)
            adapter._t0 = time.time()
            with self.subTest(message=message), \
                    patch.object(zzz.os, "environ", {}), \
                    patch.object(zzz, "login_helper", SimpleNamespace(automation_block_reason=lambda game: "")), \
                    patch.object(adapter, "_wait_once", return_value=True), \
                    patch.object(zzz, "_cli_text_after", return_value=message), \
                    patch.object(zzz, "_tail_od_log", return_value=""), \
                    patch.object(adapter, "_spawn") as spawn, \
                    patch.object(zzz, "swap_display_profile"), \
                    patch.object(zzz.time, "sleep"), \
                    patch.object(zzz.game_proc, "wait_gone"), \
                    patch.object(zzz.game_proc, "close") as close:
                self.assertFalse(adapter.wait(60))
                self.assertEqual(spawn.call_count, 0)
                close.assert_not_called()

    def test_runner_stop_overrides_generic_workflow_completion(self):
        text = "[hoyo-login-stop]\n执行成功 返回状态 全部结束"
        with patch.object(zzz, "_cli_text_after", return_value=text):
            self.assertFalse(zzz._finish_check(0))

    def test_live_game_blocks_display_swap(self):
        with patch.object(zzz.game_proc, "running", return_value=True), \
                patch.object(zzz.shutil, "copy2") as copy:
            self.assertFalse(zzz.swap_display_profile({}, "windowed"))
            copy.assert_not_called()

    def test_bare_completion_word_is_not_full_workflow_success(self):
        with patch.object(zzz, "_cli_text_after", return_value="尚未全部结束"):
            self.assertFalse(zzz._finish_check(0))

    def test_terminal_operation_success_is_accepted(self):
        with patch.object(zzz, "_cli_text_after", return_value="执行成功 返回状态 全部结束"):
            self.assertTrue(zzz._finish_check(0))


if __name__ == "__main__":
    unittest.main()
