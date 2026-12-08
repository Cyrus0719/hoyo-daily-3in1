import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("build_windows", Path(__file__).resolve().parents[1] / "scripts/build_windows.py")
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class WindowsPackagePrivacyTests(unittest.TestCase):
    def test_tracked_runtime_or_account_data_is_rejected_instead_of_shipped(self):
        for private in ("config/accounts.yaml", "config/daily_config.yaml", "logs/PAUSED", ".runtime/site-packages/private.txt"):
            with self.subTest(private=private), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                path = root / private
                path.parent.mkdir(parents=True)
                path.write_text("synthetic-only", encoding="utf-8")
                with patch.object(package.subprocess, "check_output", return_value=(private + "\0").encode()):
                    with self.assertRaisesRegex(ValueError, "Private runtime"):
                        package.tracked_source(root)

    def test_development_files_are_excluded_but_first_use_and_runtime_helpers_are_shipped(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            names = ["app_runtime.py", "first_use.py", "schedule_helper.py", "config/daily_config.example.yaml",
                     "app_update.py", "app_version.py", "network_readiness.py",
                     "installer/HoYoDailyLauncher.cs", "tests/test_app_runtime.py", ".github/workflows/checks.yml"]
            for name in names:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("synthetic", encoding="utf-8")
            with patch.object(package.subprocess, "check_output", return_value=("\0".join(names) + "\0").encode()):
                self.assertEqual(package.tracked_source(root), names[:7])

    def test_official_archive_checksum_failure_does_not_replace_a_cached_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "python.zip"
            target.write_bytes(b"old-synthetic-cache")
            with patch.object(package.urllib.request, "urlopen", return_value=io.BytesIO(b"wrong-synthetic-download")):
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    package.fetch_verified("https://www.python.org/synthetic.zip", target, "0" * 64)
            self.assertEqual(target.read_bytes(), b"old-synthetic-cache")


if __name__ == "__main__":
    unittest.main()
