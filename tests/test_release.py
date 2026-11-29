from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.build_release import build


class ReleaseTests(unittest.TestCase):
    def test_only_tracked_source_is_packaged(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app.py").write_text("print('example')\n", encoding="utf-8")
            (root / "config").mkdir()
            (root / "config" / "accounts.yaml").write_text("password: private\n", encoding="utf-8")
            with patch("scripts.build_release.subprocess.check_output", return_value=b"app.py\0"):
                result = build("v1.8.0", root)
            with zipfile.ZipFile(result) as archive:
                self.assertEqual(archive.namelist(), ["hoyo-daily-3in1/app.py"])

    def test_accidentally_tracked_runtime_data_prevents_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("config/accounts.yaml", "logs/login.png", "tools/app.exe"):
                with self.subTest(name=name):
                    with patch("scripts.build_release.subprocess.check_output", return_value=(name + "\0").encode()):
                        with self.assertRaises(ValueError):
                            build("v1.8.0", root)


if __name__ == "__main__":
    unittest.main()
