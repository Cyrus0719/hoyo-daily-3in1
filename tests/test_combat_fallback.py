import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from adapters import bettergi


# BetterGI 0.67.0 DefaultAutoFightConfig.AvatarAliasToStandardName uses
# combat_avatar.json's alias list, not the display name or the name field.
# CombatScriptParser.ParseLine validates every line; one unknown invalidates
# the complete file. This fixture includes the installed table's unknown row.
AVATARS = [
    {"name": "未知角色", "id": "99999999", "alias": ["未知"]},
    {"name": "莫娜", "id": "10000041", "alias": ["莫娜", "Mona", "穷鬼"]},
    {"name": "刻晴", "id": "10000042", "alias": ["刻晴", "Keqing"]},
    {"name": "尼可", "id": "10000131", "alias": ["尼可", "Nicole"]},
]


class CombatFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.scripts = self.root / "User" / "AutoFight"
        self.scripts.mkdir(parents=True)
        self.script = self.scripts / "自动补全.txt"
        self.catalog = self.root / "GameTask" / "AutoFight" / "Assets" / "combat_avatar.json"
        self.catalog.parent.mkdir(parents=True)
        self.catalog.write_text(json.dumps(AVATARS, ensure_ascii=False), encoding="utf-8")
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for key, value in (("BETTERGI_DIR", self.root), ("AUTOFIGHT_DIR", self.scripts),
                           ("FALLBACK_SCRIPT", self.script)):
            self.stack.enter_context(patch.object(bettergi, key, value))

    def assert_upstream_aliases_valid(self):
        aliases = {alias for row in AVATARS for alias in row["alias"]}
        names = []
        for line in self.script.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip() or line.lstrip().startswith(("//", "#")):
                continue
            name, commands = line.strip().split(" ", 1)
            self.assertIn(name, aliases, "upstream rejects the entire script at this row")
            self.assertTrue(commands)
            names.append(name)
        return names

    def test_recognized_display_alias_is_normalized_unknown_never_written(self):
        bettergi._heal_combat_script('识别到的队伍角色: "未知角色,莫娜(和谐),未发布角色,尼可"')
        self.assertEqual(self.assert_upstream_aliases_valid(), ["莫娜", "尼可"])

    def test_existing_generated_file_is_repaired_and_backed_up_before_launch(self):
        custom = "刻晴 attack(1.2), wait(2) // 保留自定义连招"
        original = (bettergi.FALLBACK_HEADER + "未知角色 " + bettergi.GENERIC_COMBAT + "\n"
                    + "莫娜(和谐) " + bettergi.GENERIC_COMBAT + "\n// 我的注释\n" + custom + "\n")
        self.script.write_text(original, encoding="utf-8")
        original_bytes = self.script.read_bytes()
        other = self.scripts / "用户策略.txt"
        other.write_bytes(b"keep-user-strategy")
        def launch(*args):
            self.assertEqual(self.assert_upstream_aliases_valid(), ["莫娜", "刻晴"])
            return Mock(poll=Mock(return_value=0))
        adapter = bettergi.BetterGIAdapter({}, [{"name": "domain"}])
        adapter._guard = Mock()
        with patch.object(bettergi, "make_one_dragon_config", return_value=self.root / "daily.json"), \
                patch.object(bettergi, "_launch", side_effect=launch), \
                patch.object(adapter, "_wait_exit", return_value=True), \
                patch.object(bettergi, "_log_has_mark", return_value=True):
            adapter._run_one_dragon({"name": "domain"}, 10, 0)
        fixed = self.script.read_text(encoding="utf-8")
        self.assertIn(custom, fixed)
        self.assertIn("// 我的注释", fixed)
        backups = list(self.scripts.glob("自动补全.txt.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original_bytes)
        self.assertEqual(other.read_bytes(), b"keep-user-strategy")

    def test_user_file_with_same_name_is_never_changed(self):
        self.script.write_bytes(b"// my own script\nKeqing attack(0.2)\n")
        old = self.script.read_bytes()
        self.assertEqual(bettergi._append_fallback(["尼可"]), [])
        self.assertEqual(self.script.read_bytes(), old)

    def test_missing_catalog_keeps_existing_script_and_never_guesses(self):
        self.catalog.unlink()
        self.script.write_text(bettergi.FALLBACK_HEADER + "刻晴 attack(0.2)\n", encoding="utf-8")
        old = self.script.read_bytes()
        self.assertEqual(bettergi._append_fallback(["尼可"]), [])
        self.assertEqual(self.script.read_bytes(), old)

    def test_repeat_heal_does_not_duplicate_or_rewrite_valid_file(self):
        bettergi._append_fallback(["莫娜(和谐)", "Mona", "未知", "未知角色"])
        self.assertEqual(self.assert_upstream_aliases_valid(), ["莫娜"])
        old = self.script.read_bytes()
        self.assertEqual(bettergi._append_fallback(["莫娜(和谐)"]), [])
        self.assertEqual(self.script.read_bytes(), old)

    def test_failed_publish_preserves_original_and_byte_exact_backup(self):
        original = (bettergi.FALLBACK_HEADER + "未知角色 " + bettergi.GENERIC_COMBAT + "\n").encode("utf-8")
        self.script.write_bytes(original)
        with patch.object(bettergi.os, "replace", side_effect=OSError("file busy")):
            self.assertEqual(bettergi._append_fallback([]), [])
        self.assertEqual(self.script.read_bytes(), original)
        backups = list(self.scripts.glob("自动补全.txt.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertEqual(list(self.scripts.glob(".hoyo-combat-*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
