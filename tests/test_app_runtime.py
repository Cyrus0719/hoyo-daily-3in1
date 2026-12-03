from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import app_runtime


class AppRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="HoYo Daily ")
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def executable(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture, never executed")
        return path.resolve()

    def test_private_runtime_wins_without_system_python(self):
        python = self.executable(".runtime/python.exe")
        pythonw = self.executable(".runtime/pythonw.exe")
        self.executable(".venv/Scripts/python.exe")
        with patch.object(app_runtime.sys, "executable", str(self.root / "absent.exe")):
            self.assertEqual(app_runtime.resolve_python(base=self.root), python)
            self.assertEqual(app_runtime.resolve_python(windowless=True, base=self.root), pythonw)

    def test_source_virtual_environment_is_supported(self):
        python = self.executable(".venv/Scripts/python.exe")
        pythonw = self.executable(".venv/Scripts/pythonw.exe")
        self.assertEqual(app_runtime.resolve_python(base=self.root), python)
        self.assertEqual(app_runtime.resolve_python(windowless=True, base=self.root), pythonw)

    def test_incomplete_bundle_does_not_silently_fall_back_to_other_python(self):
        (self.root / ".runtime").mkdir()
        self.executable(".venv/Scripts/python.exe")
        with self.assertRaisesRegex(app_runtime.RuntimeUnavailable, "不完整"):
            app_runtime.resolve_python(base=self.root)

    def test_missing_runtime_has_actionable_error(self):
        with self.assertRaisesRegex(app_runtime.RuntimeUnavailable, "Windows"):
            app_runtime.resolve_python(base=self.root, allow_current=False)

    def test_script_command_keeps_arguments_separate_in_space_and_unicode_paths(self):
        python = self.executable(".runtime/python.exe")
        script = self.root / "配置中心" / "controller.py"
        script.parent.mkdir()
        script.write_text("# fixture", encoding="utf-8")
        command = app_runtime.script_command(script, ["argument with spaces", 'quoted"value'], base=self.root)
        self.assertEqual(command, [str(python), str(script.resolve()), "argument with spaces", 'quoted"value'])

    def test_missing_or_external_script_is_rejected(self):
        self.executable(".runtime/python.exe")
        for path in ("missing.py", self.root.parent / "outside.py"):
            with self.subTest(path=path), self.assertRaises(app_runtime.RuntimeUnavailable):
                app_runtime.script_command(path, base=self.root)


class InstalledPanelLaunchTests(unittest.TestCase):
    def test_first_manual_run_uses_bundled_python_without_a_registered_task(self):
        from config_center import api
        with tempfile.TemporaryDirectory(prefix='HoYo 新用户 ') as folder:
            root = Path(folder).resolve()
            (root / '.runtime').mkdir()
            (root / '.runtime/python.exe').write_bytes(b'fixture, never executed')
            (root / 'auto_daily.py').write_text('# fixture', encoding='utf-8')
            for mode in ('all', 'genshin'):
                with self.subTest(mode=mode), \
                        patch.object(api, 'BASE', root), \
                        patch.object(api, 'LOG_DIR', root / 'logs'), \
                        patch.object(api, 'JOB', {'running': False}), \
                        patch.dict('sys.modules', {'login_helper': SimpleNamespace(automation_block_reason=lambda _game: '')}), \
                        patch.object(api.threading, 'Thread') as thread, \
                        patch.object(api.subprocess, 'Popen') as spawn, \
                        patch.object(api.subprocess, 'run') as shell:
                    thread.side_effect = lambda *, target, **_kwargs: SimpleNamespace(start=target)
                    spawn.return_value.wait.return_value = 0
                    result = api.run_now({'mode': mode})
                    self.assertTrue(result['ok'])
                    command = spawn.call_args.args[0]
                    self.assertEqual(command, [str(root / '.runtime/python.exe'), str(root / 'auto_daily.py'), mode])
                    self.assertEqual(spawn.call_args.kwargs['cwd'], str(root))
                    self.assertFalse(api.JOB['running'])
                    self.assertEqual(api.JOB['code'], 0)
                    shell.assert_not_called()

    def test_incomplete_runtime_returns_error_before_claiming_a_job_started(self):
        from config_center import api
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / '.runtime').mkdir()
            (root / 'auto_daily.py').write_text('# fixture', encoding='utf-8')
            with patch.object(api, 'BASE', root), \
                    patch.object(api, 'LOG_DIR', root / 'logs'), \
                    patch.object(api, 'JOB', {'running': False}), \
                    patch.dict('sys.modules', {'login_helper': SimpleNamespace(automation_block_reason=lambda _game: '')}), \
                    patch.object(api.threading, 'Thread') as thread:
                result = api.run_now({'mode': 'all'})
                self.assertFalse(result['ok'])
                self.assertIn('不完整', result['error'])
                self.assertFalse(api.JOB['running'])
                thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
