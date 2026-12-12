from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.build_release import build


class ReleaseTests(unittest.TestCase):
    def test_public_markdown_has_no_plain_mobile_numbers(self):
        root = Path(__file__).resolve().parents[1]
        mobile = re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")
        found = []
        for path in [root / "README.md", *(root / "docs").rglob("*.md")]:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if mobile.search(line):
                    found.append((str(path.relative_to(root)), number))
        # Report locations only. Never echo a private string in CI.
        self.assertEqual(found, [])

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
