"""Application update checks stage verified installers without applying updates."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import app_update as update


INSTALLER = b"MZ-official-installer-fixture"


def release(version="1.10.0", installer=INSTALLER):
    tag = "v" + version
    name = "HoYoDaily-" + version + "-Setup-x64.exe"
    return {"tag_name": tag, "html_url": update.RELEASE_HOME + "/tag/" + tag,
            "draft": False, "prerelease": False, "body": "更新说明\n保留用户配置",
            "assets": [{"name": name, "state": "uploaded", "size": len(installer),
                        "digest": "sha256:" + hashlib.sha256(installer).hexdigest(),
                        "browser_download_url": "https://github.com/" + update.REPOSITORY +
                        "/releases/download/" + tag + "/" + name}]}


class ApplicationUpdateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        for name, value in (("BASE", self.base), ("_LAST_CHECK", None), ("_CHECKING", False),
                            ("_DOWNLOADING", False), ("_OPENING", False),
                            ("_RELEASE", None), ("_READY", None)):
            item = patch.object(update, name, value)
            item.start()
            self.addCleanup(item.stop)
        self.state = patch.dict(update._STATE, {"phase": "idle", "latest": "", "has_update": False,
                    "summary": "", "release_url": update.RELEASE_HOME, "progress": 0,
                    "message": "idle"}, clear=True)
        self.state.start()
        self.addCleanup(self.state.stop)

    def check(self, data=None):
        with patch.object(update, "_fetch_release", return_value=data or release()):
            update._check_worker()
        return update.get_state()

    def download(self, contents=INSTALLER):
        self.check()
        def copy(_url, target, _size, _digest):
            target.write_bytes(contents)
        with patch.object(update, "_download_file", side_effect=copy):
            update._download_worker(dict(update._RELEASE))
        return update.get_state()

    def test_numeric_stable_version_comparison_and_current_manifest(self):
        self.assertTrue(self.check()["has_update"])
        (self.base / "package-manifest.json").write_text(json.dumps({
            "product": "HoYoDaily", "platform": "windows-x64", "version": "v1.11.0"}), encoding="utf-8")
        self.assertEqual(update.installed_version(), "v1.11.0")
        self.assertFalse(self.check()["has_update"])
        self.assertEqual(update.get_state()["phase"], "up_to_date")
        for malformed in ("v1.10.0-beta", "v01.10.0", "../1.10.0", "v1.10", None):
            data = release()
            data["tag_name"] = malformed
            with self.subTest(version=malformed), self.assertRaises(ValueError):
                update._validate_release(data)

    def test_untrusted_or_incomplete_metadata_cannot_enable_installer(self):
        modifications = [lambda d: d.update(draft=True), lambda d: d.update(prerelease=True),
                         lambda d: d.update(html_url="https://example.invalid/release"),
                         lambda d: d["assets"][0].update(browser_download_url="https://example.invalid/setup.exe"),
                         lambda d: d["assets"][0].update(digest=""),
                         lambda d: d["assets"][0].update(name="../setup.exe"),
                         lambda d: d["assets"][0].update(size=True)]
        for mutate in modifications:
            data = release()
            mutate(data)
            with self.subTest(change=mutate), self.assertRaises(ValueError):
                update._validate_release(data)

    def test_check_returns_before_network_and_duplicate_check_is_not_started(self):
        with patch.object(update.threading, "Thread") as worker, patch.object(update, "_fetch_release") as network:
            state = update.get_status(force=True)
            update.get_status(force=True)
        worker.assert_called_once()
        worker.return_value.start.assert_called_once()
        network.assert_not_called()
        self.assertTrue(state["checking"])
        self.assertFalse(state["can_download"])

    def test_state_polling_is_side_effect_free_and_does_not_check_network(self):
        with patch.object(update.threading, "Thread") as worker, patch.object(update, "_fetch_release") as network:
            for _ in range(3):
                self.assertEqual(update.get_state()["phase"], "idle")
        worker.assert_not_called()
        network.assert_not_called()

    def test_failed_check_invalidates_previous_download_permission_without_echoing_exception(self):
        self.check()
        self.assertTrue(update.get_state()["can_download"])
        with patch.object(update, "_fetch_release", side_effect=RuntimeError("secret-token")):
            update._check_worker()
        result = update.get_state()
        self.assertFalse(result["can_download"])
        self.assertNotIn("secret-token", json.dumps(result))
        self.assertFalse(update.start_download()["ok"])

    def test_download_is_single_flight_and_does_not_check_during_transfer(self):
        self.check()
        with patch.object(update.threading, "Thread") as worker:
            self.assertTrue(update.start_download()["ok"])
            self.assertFalse(update.start_download()["ok"])
            update.get_status(force=True)
        worker.assert_called_once()
        self.assertEqual(update.get_state()["phase"], "downloading")

    def test_good_download_is_verified_but_never_executed_or_applied(self):
        private = self.base / "config" / "accounts.yaml"
        private.parent.mkdir()
        private.write_bytes(b"synthetic-private-account")
        with patch.object(update.subprocess, "Popen") as launch:
            result = self.download()
        self.assertEqual(result["phase"], "ready")
        self.assertTrue(result["can_install"])
        self.assertEqual(update._READY["path"].read_bytes(), INSTALLER)
        self.assertEqual(private.read_bytes(), b"synthetic-private-account")
        launch.assert_not_called()

    def test_bad_checksum_retains_existing_file_and_never_enables_install(self):
        self.check()
        target = update._installer_target(update._RELEASE["filename"])
        target.write_bytes(b"previously-downloaded-file")
        with patch.object(update, "_download_file", side_effect=lambda u, p, s, h: p.write_bytes(b"untrusted-binary")):
            update._download_worker(dict(update._RELEASE))
        self.assertEqual(target.read_bytes(), b"previously-downloaded-file")
        self.assertFalse(update.get_state()["can_install"])
        self.assertEqual(update.get_state()["phase"], "error")
        self.assertEqual(list(target.parent.glob("*.part")), [])

    def test_corrupt_first_mirror_is_skipped_and_next_source_is_verified(self):
        target = self.base / "download.part"
        bad, good = Mock(), Mock()
        bad.__enter__ = Mock(return_value=bad)
        bad.__exit__ = Mock(return_value=False)
        good.__enter__ = Mock(return_value=good)
        good.__exit__ = Mock(return_value=False)
        bad.read.side_effect = [b"x" * len(INSTALLER), b""]
        good.read.side_effect = [INSTALLER, b""]
        opener = Mock()
        opener.open.side_effect = [bad, good]
        with patch.object(update.tm, "_read_sources", return_value=(["direct", "local"], [])), \
                patch.object(update.tm, "_url_for", return_value=("https://github.com/fixture", "")), \
                patch.object(update.tm, "_opener", return_value=opener):
            update._download_file("unused", target, len(INSTALLER), hashlib.sha256(INSTALLER).hexdigest())
        self.assertEqual(target.read_bytes(), INSTALLER)
        self.assertEqual(opener.open.call_count, 2)

    def test_installer_is_rehashed_before_opening_and_tamper_blocks_execution(self):
        self.download()
        update._READY["path"].write_bytes(b"changed-after-download")
        with patch.object(update.subprocess, "Popen") as launch:
            self.assertFalse(update.open_installer()["ok"])
        launch.assert_not_called()
        self.assertFalse(update.get_state()["can_install"])

    def test_packaged_install_opens_interactive_upgrade_for_same_directory(self):
        self.download()
        with patch.object(update, "_is_packaged", return_value=True), patch.object(update.subprocess, "Popen") as launch:
            result = update.open_installer()
        self.assertTrue(result["ok"])
        command = launch.call_args.args[0]
        self.assertEqual(command, [str(update._READY["path"]), "/DIR=" + str(self.base.resolve())])
        self.assertFalse(any("silent" in arg.lower() for arg in command))
        self.assertFalse(update.get_state()["can_install"])
        self.assertFalse(update.open_installer()["ok"])

    def test_source_checkout_does_not_silently_upgrade_or_replace_its_directory(self):
        self.download()
        with patch.object(update, "_is_packaged", return_value=False), patch.object(update.subprocess, "Popen") as launch:
            result = update.open_installer()
        self.assertTrue(result["ok"])
        self.assertEqual(launch.call_args.args[0], [str(update._READY["path"])])
        self.assertIn("源码", result["msg"])

    def test_legacy_non_git_source_install_upgrades_same_directory(self):
        (self.base / "auto_daily.py").touch()
        (self.base / "config_center").mkdir()
        (self.base / "config_center" / "api.py").touch()
        account = self.base / "config" / "accounts.yaml"
        account.parent.mkdir()
        account.write_bytes(b"existing-account-settings")
        self.download()
        self.assertEqual(update.get_state()["installation_kind"], "legacy")
        self.assertTrue(update.get_state()["updates_in_place"])
        with patch.object(update.subprocess, "Popen") as launch:
            self.assertTrue(update.open_installer()["ok"])
        self.assertEqual(launch.call_args.args[0],
                         [str(update._READY["path"]), "/DIR=" + str(self.base.resolve())])
        self.assertEqual(account.read_bytes(), b"existing-account-settings")

    def test_git_worktree_file_keeps_development_checkout_separate(self):
        (self.base / ".git").write_text("gitdir: C:/some-worktree", encoding="utf-8")
        (self.base / "auto_daily.py").touch()
        (self.base / "config_center").mkdir()
        (self.base / "config_center" / "api.py").touch()
        self.assertEqual(update.get_state()["installation_kind"], "source")
        self.assertFalse(update.get_state()["updates_in_place"])
        self.download()
        with patch.object(update.subprocess, "Popen") as launch:
            self.assertTrue(update.open_installer()["ok"])
        self.assertEqual(launch.call_args.args[0], [str(update._READY["path"])])

    def test_cleanup_failure_cannot_leave_download_permanently_running(self):
        self.check()
        update._DOWNLOADING = True
        with patch.object(update, "_download_file", side_effect=OSError("download failed")), \
                patch.object(Path, "unlink", side_effect=OSError("temporary file busy")):
            update._download_worker(dict(update._RELEASE))
        self.assertFalse(update.get_state()["running"])
        self.assertFalse(update.get_state()["can_install"])
        self.assertEqual(update.get_state()["phase"], "error")

    def test_source_version_falls_back_when_manifest_is_invalid(self):
        (self.base / "package-manifest.json").write_text('{"product":"other","version":"v999.0.0"}', encoding="utf-8")
        self.assertEqual(update.installed_version(), "v" + update.VERSION)


if __name__ == "__main__":
    unittest.main()
