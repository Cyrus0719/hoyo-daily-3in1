"""Update progress and version cards must reflect the completed installation."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

import tools_manager as tm


class UpdateFlowTests(unittest.TestCase):
    def test_uncached_page_returns_local_rows_before_background_version_check(self):
        worker = Mock()
        with patch.dict(tm._UPD, {"t": 0, "data": None}), \
                patch.object(tm, "_UPD_LOCK", threading.Lock(), create=True), \
                patch.object(tm.threading, "Thread", return_value=worker) as thread, \
                patch.object(tm, "installed_version", return_value="0.67.0"), \
                patch.object(tm, "_installed", return_value=True), \
                patch.object(tm, "latest_tag") as network, \
                patch.object(tm, "readiness") as runtime:
            rows = tm.updates_snapshot()
            self.assertEqual(len(rows), len(tm.TOOLS))
            self.assertTrue(all(row["installed"] == "0.67.0" for row in rows))
            self.assertTrue(tm.updates_checking())
            tm.updates_snapshot(force=True)
            thread.assert_called_once()
            worker.start.assert_called_once()
            network.assert_not_called()
            runtime.assert_not_called()

    def test_background_check_finishes_and_subsequent_reads_use_completed_cache(self):
        entered, release = threading.Event(), threading.Event()

        def remote(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test wait expired")
            return "0.67.0"

        with patch.dict(tm._UPD, {"t": 0, "data": None}), \
                patch.object(tm, "_UPD_LOCK", threading.Lock()), \
                patch.object(tm, "installed_version", return_value="0.67.0"), \
                patch.object(tm, "_installed", return_value=True), \
                patch.object(tm, "latest_tag", side_effect=remote) as network:
            try:
                rows = tm.updates_snapshot()
                self.assertTrue(entered.wait(1))
                self.assertTrue(all(row["latest"] == "" for row in rows))
                tm.updates_snapshot(force=True)
                self.assertEqual(network.call_count, 1)
            finally:
                release.set()
                self.assertTrue(tm._UPD_LOCK.acquire(timeout=3))
                tm._UPD_LOCK.release()
            self.assertFalse(tm.updates_checking())
            rows = tm.updates_snapshot()
            self.assertTrue(all(row["latest"] == "0.67.0" for row in rows))
            self.assertTrue(all(row["has_update"] is False for row in rows))
            self.assertEqual(network.call_count, len(tm.TOOLS))

    def test_successful_install_refreshes_local_cached_version_without_network(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tool = root / tm.TOOLS["bettergi"]["target"]
            (tool / "User").mkdir(parents=True)
            (tool / "BetterGI.exe").write_bytes(b"old-engine")
            (tool / "User/config.json").write_text(json.dumps({
                "commonConfig": {"runForVersion": "0.66.0"}}), encoding="utf-8")
            archive = root / "release.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("wrapper/BetterGI.exe", b"new-engine")
            cached = [{"key": "bettergi", "installed": "0.66.0", "latest": "0.67.0",
                       "has_update": True, "installed_ok": True, "error": ""}]
            with patch.object(tm, "BASE", root), patch.object(tm, "DL_DIR", root), \
                    patch.object(tm, "tool_running", return_value=False), \
                    patch.object(tm, "latest_asset", return_value=(archive.name,
                        "https://github.com/babalae/better-genshin-impact/releases/download/0.67.0/release.zip", archive.stat().st_size)), \
                    patch.object(tm, "latest_tag", return_value="0.67.0") as network, \
                    patch.dict(tm._UPD, {"t": time.time(), "data": cached}):
                tm.install_one("bettergi")
                network.reset_mock()
                reported = tm.updates()[0]
                self.assertEqual(tm.installed_version("bettergi"), "0.67.0")
                self.assertEqual(reported["installed"], "0.67.0")
                self.assertFalse(reported["has_update"])
                network.assert_not_called()
            self.assertEqual(cached[0]["installed"], "0.66.0", "callers must receive detached rows")

    def test_installed_marker_uses_downloaded_release_instead_of_new_latest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "release.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("wrapper/BetterGI.exe", b"release-one-engine")
            url = "https://github.com/babalae/better-genshin-impact/releases/download/v1.0.0/release.zip"
            with patch.object(tm, "BASE", root), patch.object(tm, "DL_DIR", root), \
                    patch.object(tm, "tool_running", return_value=False), \
                    patch.object(tm, "latest_asset", return_value=(archive.name, url, archive.stat().st_size)), \
                    patch.object(tm, "latest_tag", return_value="v2.0.0") as next_release:
                tm.install_one("bettergi")
            marker = root / tm.TOOLS["bettergi"]["target"] / ".installed_version"
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), "v1.0.0")
            next_release.assert_not_called()

    def test_pinned_release_mismatch_is_rejected_before_download_or_publish(self):
        info = {**tm.TOOLS["bettergi"], "tag": "v1.0.0"}
        url = "https://github.com/babalae/better-genshin-impact/releases/download/v2.0.0/release.zip"
        with patch.dict(tm.TOOLS, {"bettergi": info}), \
                patch.object(tm, "tool_running", return_value=False), \
                patch.object(tm, "latest_asset", return_value=("release.zip", url, 100)), \
                patch.object(tm, "download_any") as download, patch.object(tm, "extract") as publish:
            with self.assertRaisesRegex(RuntimeError, "固定版本|指定版本"):
                tm.install_one("bettergi")
            download.assert_not_called()
            publish.assert_not_called()

    def test_marker_never_borrows_a_tag_from_another_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / "release.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("wrapper/BetterGI.exe", b"synthetic-engine")
            url = "https://github.com/different/repository/releases/download/v9.0.0/release.zip"
            with patch.object(tm, "BASE", root), patch.object(tm, "DL_DIR", root), \
                    patch.object(tm, "tool_running", return_value=False), \
                    patch.object(tm, "latest_asset", return_value=(archive.name, url, archive.stat().st_size)), \
                    patch.object(tm, "latest_tag", return_value="v9.0.0") as network:
                tm.install_one("bettergi")
            self.assertFalse((root / tm.TOOLS["bettergi"]["target"] / ".installed_version").exists())
            network.assert_not_called()

    def test_progress_snapshot_is_fast_detached_and_never_probes_runtime_or_network(self):
        with patch.dict(tm.STATE, {"running": True, "tool": "bettergi", "phase": "下载中",
                "percent": 42, "done": [], "log": ["safe progress"]}), \
                patch.object(tm, "readiness") as probe, \
                patch.object(tm, "updates") as network:
            state = tm.install_state()
            self.assertEqual(state["percent"], 42)
            self.assertEqual(state["phase"], "下载中")
            state["done"].append("fake")
            state["log"].append("fake")
            self.assertEqual(tm.STATE["done"], [])
            self.assertEqual(tm.STATE["log"], ["safe progress"])
            probe.assert_not_called()
            network.assert_not_called()

    def test_async_claim_clears_prior_completed_progress_before_worker_can_start(self):
        thread = Mock()
        with patch.dict(tm.STATE, {"running": False, "tool": "onedragon", "phase": "全部完成",
                "percent": 100, "done": ["onedragon"], "log": ["old"], "msg": "old"}), \
                patch.object(tm, "INSTALL_LOCK", threading.Lock()), \
                patch.object(tm.threading, "Thread", return_value=thread):
            self.assertTrue(tm.start_install(["bettergi"]))
            state = tm.install_state()
            self.assertTrue(state["running"])
            self.assertEqual(state["phase"], "准备中")
            self.assertEqual(state["tool"], "bettergi")
            self.assertEqual(state["percent"], 0)
            self.assertEqual(state["done"], [])
            self.assertEqual(state["log"], [])
            thread.start.assert_called_once()

    def test_background_install_start_failure_releases_claim_and_reports_failure(self):
        thread = Mock()
        thread.start.side_effect = RuntimeError("cannot start worker")
        with patch.dict(tm.STATE), patch.object(tm, "INSTALL_LOCK", threading.Lock()), \
                patch.object(tm.threading, "Thread", return_value=thread):
            with self.assertRaisesRegex(RuntimeError, "cannot start worker"):
                tm.start_install(["bettergi"])
            state = tm.install_state()
            self.assertFalse(state["running"])
            self.assertIn("失败", state["phase"])
            self.assertTrue(tm.INSTALL_LOCK.acquire(blocking=False))
            tm.INSTALL_LOCK.release()

    def test_concurrent_uncached_checks_do_not_duplicate_network_work(self):
        entered, release = threading.Event(), threading.Event()
        errors = []

        def remote(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test wait expired")
            return "0.67.0"

        def check():
            try:
                tm.updates(force=True)
            except Exception as exc:
                errors.append(exc)

        with patch.dict(tm._UPD, {"t": 0, "data": None}), \
                patch.object(tm, "installed_version", return_value="0.67.0"), \
                patch.object(tm, "_installed", return_value=True), \
                patch.object(tm, "latest_tag", side_effect=remote) as network:
            worker = threading.Thread(target=check)
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                with self.assertRaisesRegex(RuntimeError, "检查.*进行|正在检查"):
                    tm.updates(force=True)
            finally:
                release.set()
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertFalse(errors)
            self.assertEqual(network.call_count, len(tm.TOOLS))


if __name__ == "__main__":
    unittest.main()
