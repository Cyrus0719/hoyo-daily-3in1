"""A layout migration must not strand accounts, task configuration or progress."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.request
import zipfile
import yaml

from adapters import starrail
from config_center import registry, api
import tools_manager as tm


class MarchLayoutTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / tm.TOOLS["march7th"]["target"]
        self.data = self.root / "userdata"
        self.data.mkdir(parents=True)
        self.config = self.data / "config.yaml"
        self.console = self.base / "logs/m7a_console.log"
        self.console.parent.mkdir()
        self.config.write_text("daily_enable: false\nuse_fuel: false\n", encoding="utf8")
        self.legacy = self.root / "config.yaml"
        self.legacy.write_text("daily_enable: true\n", encoding="utf8")
        for module, name, value in [
            (starrail, "M7A_DIR", self.root), (starrail, "M7A_CONSOLE", self.console),
            (starrail, "CONFIG_FILE", self.legacy), (registry, "M7A", self.root),
            (registry, "BASE", self.base), (registry, "BACKUP_DIR", self.base / "backup"),
            (api, "BASE", self.base), (tm, "BASE", self.base),
        ]:
            ctx = patch.object(module, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_gui_and_daily_use_same_native_file_after_migration(self):
        self.assertEqual(registry.get("m7a")["path"], self.config)
        self.assertFalse(registry.load_raw("m7a")[1]["daily_enable"])
        registry.save_ops("m7a", [{"op": "set", "path": "daily_enable", "value": True}])
        self.assertTrue(yaml.safe_load(self.config.read_bytes())["daily_enable"])
        starrail.write_config({}, [], "StarRail.exe")
        self.assertEqual(yaml.safe_load(self.config.read_bytes())["game_path"], "StarRail.exe")
        self.assertEqual(self.legacy.read_text(), "daily_enable: true\n")
        self.assertEqual(next(x for x in registry.list_files(force=True) if x["id"] == "m7a")["rel"],
                         "tools/March7thAssistant/userdata/config.yaml")

    def test_legacy_and_fresh_install_use_correct_config(self):
        self.config.unlink()
        self.data.rmdir()
        self.assertEqual(registry.get("m7a")["path"], self.legacy)
        self.legacy.unlink()
        (self.root / "m7a.exe").touch()
        example = self.root / "assets/config/config.example.yaml"
        example.parent.mkdir(parents=True)
        example.write_text("daily_enable: true\n", encoding="utf8")
        meta, doc, _ = registry.load_doc("m7a")
        self.assertEqual(meta["path"], self.config)
        self.assertTrue(doc["daily_enable"])
        self.assertFalse(self.config.exists())

    def test_panel_supports_external_march_installation(self):
        with patch.object(registry, "BASE", self.base / "other"):
            self.assertEqual(registry.build_tree("m7a")["meta"]["rel"], str(self.config))
            self.assertEqual(registry.raw_read("m7a")["rel"], str(self.config))

    def test_daily_respects_existing_switches_and_custom_power_plan(self):
        self.config.write_text("daily_enable: false\npower_enable: false\npower_plan: [[a, b, 5]]\n",
                               encoding="utf8")
        starrail.write_config({}, [{"name": "other", "runs": 2}], "StarRail.exe")
        result = yaml.safe_load(self.config.read_bytes())
        self.assertFalse(result["daily_enable"])
        self.assertFalse(result["power_enable"])
        self.assertEqual(result["power_plan"], [["a", "b", 5]])

    def test_today_progress_does_not_stall_even_if_diagnostic_log_is_newer(self):
        logs = self.data / "logs"
        logs.mkdir()
        today = logs / "2026-12-19.log"
        today.write_text("账号登录过期\n--- 完成 ---\n", encoding="utf8")
        diag = logs / "config_diag.log"
        diag.write_text("diagnostic noise\n", encoding="utf8")
        os.utime(diag, (2000000000, 2000000000))
        self.assertEqual(api.log_get("starrail", 200, "").get("file"), today.name)
        adapter = starrail.StarRailAdapter({"stall_minutes": 15}, [])
        adapter._base = starrail._log_baseline()
        adapter.proc = Mock()
        adapter.proc.poll.return_value = 0
        t = [0]
        def sleep(n):
            prev = t[0]
            t[0] += n
            for when, msg in [(600, "已结算 3 次"), (793, "进入战斗"), (990, "--- 完成 ---")]:
                if prev < when <= t[0]:
                    with today.open("a", encoding="utf8") as f:
                        f.write(msg + "\n")
        with patch.object(starrail.time, "time", side_effect=lambda: t[0]), \
                patch.object(starrail.time, "sleep", side_effect=sleep), \
                patch.object(starrail, "_pids", side_effect=lambda name: [1] if t[0] < 990 else []), \
                patch.object(adapter, "_stop_if_blocked", return_value=False), \
                patch.object(adapter, "stop") as stop:
            self.assertEqual(adapter._wait_once(1200), (True, "done"))
            stop.assert_not_called()

    def test_console_fallback_ignores_old_run_and_recognizes_current_completion(self):
        self.console.write_text("账号登录过期\n--- 完成 ---\n", encoding="utf8")
        base = starrail._log_baseline()
        self.assertFalse(starrail._log_text_after(base))
        size = starrail._log_size()
        with self.console.open("a", encoding="utf8") as stream:
            stream.write("进入战斗\n--- 完成 ---\n")
        self.assertNotEqual(starrail._log_size(), size)
        text = starrail._log_text_after(base)
        self.assertNotIn("登录过期", text)
        self.assertRegex(text, starrail.M7A_DONE_PATTERN)

    def test_full_package_update_keeps_userdata_and_backup(self):
        archive = self.base / "new.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("wrapper/March7th Assistant.exe", b"new")
            package.writestr("wrapper/userdata/config.yaml", "defaults")
        pattern = tm.TOOLS["march7th"]
        tm.extract(archive, self.root, preserve=pattern["preserve"], expected="March7th Assistant.exe")
        self.assertIn("daily_enable: false", self.config.read_text())
        self.assertTrue(list((self.base / "config/backup/tool_updates").glob("*/userdata/config.yaml")))


class DirectDownloadTests(unittest.TestCase):
    def test_direct_does_not_silently_pick_up_system_proxy(self):
        with patch.object(urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:7777"}):
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies
                                 for h in tm._opener("").handlers))

    def test_automatic_old_local_fallback_removed_without_configured_proxy(self):
        with patch.object(tm, "_source_config", return_value={"order": ["direct", "ghproxy", "local"]}):
            self.assertNotIn("local", tm._read_sources()[0])
