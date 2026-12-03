import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import first_use
from config_center import api


class FirstUseTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "config").mkdir()

    def test_fresh_configuration_does_not_enable_passwords_or_scheduled_runs(self):
        import yaml
        example = self.root / "config/daily_config.example.yaml"
        example.write_text('auto_login: true\nscheduler: {enabled: true}\ngames:\n  genshin: {client_path: "D:/owner-only.exe"}\n', encoding="utf-8")
        self.assertTrue(first_use.ensure_defaults(self.root))
        settings = yaml.safe_load((self.root / "config/daily_config.yaml").read_text(encoding="utf-8"))
        self.assertIs(settings["auto_login"], False)
        self.assertIs(settings["scheduler"]["enabled"], False)
        self.assertEqual(settings["games"]["genshin"]["client_path"], "")
        self.assertTrue(first_use.is_first_use(self.root))
        self.assertFalse((self.root / "config/accounts.yaml").exists())

    def test_existing_configuration_and_pause_are_never_replaced(self):
        config = self.root / "config/daily_config.yaml"
        config.write_bytes(b"keep-current-user-settings")
        (self.root / "logs").mkdir()
        pause = self.root / "logs/PAUSED"
        pause.write_bytes(b"keep-user-pause")
        self.assertFalse(first_use.ensure_defaults(self.root))
        self.assertEqual(config.read_bytes(), b"keep-current-user-settings")
        self.assertEqual(pause.read_bytes(), b"keep-user-pause")

    def test_game_picker_validates_game_binary_and_preserves_unicode_paths(self):
        directory = self.root / "我的 游戏"
        directory.mkdir()
        game = directory / "YuanShen.exe"
        game.write_bytes(b"synthetic-exe-not-executed")
        self.assertEqual(first_use.validate_game_path("genshin", str(game)), game.resolve())
        with self.assertRaises(ValueError):
            first_use.validate_game_path("starrail", str(game))
        with self.assertRaises(ValueError):
            first_use.browse_game("unknown")

    def test_finish_only_marks_onboarding_and_never_registers_or_starts(self):
        with patch.object(api, "BASE", self.root), patch.object(api, "setup_state", return_value={"ready": False}):
            with self.assertRaises(ValueError):
                api.setup_finish()
        self.assertFalse((self.root / "config/setup_state.json").exists())
        with patch.object(api, "BASE", self.root), patch.object(api, "setup_state", return_value={"ready": True}), \
                patch.object(api.task_sched, "register_task") as register, patch.object(api.subprocess, "Popen") as spawn:
            self.assertTrue(api.setup_finish()["ok"])
        register.assert_not_called()
        spawn.assert_not_called()

    def test_failed_schedule_authorization_does_not_save_a_false_enabled_state(self):
        with patch.object(api.task_sched, "register_task", return_value=(False, "authorization cancelled")), \
                patch.object(api.R, "save_ops") as save:
            result = api.set_schedule({"daily_time": "07:10"})
        self.assertFalse(result["ok"])
        save.assert_not_called()

    def test_successful_schedule_authorization_enables_saved_schedule(self):
        with patch.object(api.task_sched, "register_task", return_value=(True, "OK")), \
                patch.object(api.R, "save_ops") as save:
            result = api.set_schedule({"daily_time": "07:10"})
        self.assertTrue(result["ok"])
        self.assertIn({"op": "set", "path": "scheduler.enabled", "value": True}, save.call_args.args[1])

    def test_genshin_only_still_requires_the_shared_recognition_environment(self):
        game = self.root / "YuanShen.exe"
        game.write_bytes(b"fixture-not-executed")
        docs = {"ours": {"games": {"genshin": {"enabled": True, "client_path": str(game)},
                                    "starrail": {"enabled": False}, "zzz": {"enabled": False}}}}
        status = {"installed": {"bettergi": True, "onedragon": True}, "readiness": {
            "bettergi": {"ready": True, "state": "ready"},
            "onedragon": {"ready": False, "state": "setup-required", "message": "missing runtime"}}}
        with patch.object(api, "BASE", self.root), \
                patch.object(api.R, "load_doc", side_effect=lambda fid: ({}, docs.get(fid, {}), "")), \
                patch.object(api.tm, "status", return_value=status), patch.object(api, "login_state", return_value={}), \
                patch.object(api, "_parse_daily_log", return_value=({}, "")):
            setup = api.setup_state()
        self.assertEqual([item["key"] for item in setup["requirements"]], ["bettergi", "onedragon"])
        self.assertFalse(setup["ready"])
        self.assertFalse(setup["tools_ready"])

    def test_a_panel_from_another_installation_is_not_reused(self):
        with patch.object(api, "BASE", self.root / "old"):
            old = api.instance_identity()
        response = Mock()
        response.__enter__ = Mock(return_value=io.BytesIO(json.dumps(old).encode()))
        response.__exit__ = Mock(return_value=False)
        with patch.object(api, "BASE", self.root / "new"), patch("urllib.request.urlopen", return_value=response):
            self.assertFalse(api._is_ours(8900))


if __name__ == "__main__":
    unittest.main()
