import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import io

import task_sched
import schedule_helper

FIXTURE_SID = 'S-1-5-21-100-200-300-1001'


class TaskSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / "Player's games" / "HoYo Daily"
        runtime = self.root / ".runtime"
        runtime.mkdir(parents=True)
        (runtime / "python.exe").write_bytes(b"fixture")
        (runtime / "pythonw.exe").write_bytes(b"fixture")
        (self.root / "auto_daily.py").write_text("# fixture", encoding="utf-8")
        item = patch.object(task_sched, 'BASE', self.root)
        item.start()
        self.addCleanup(item.stop)
        admin = patch.object(task_sched.elevation, 'is_admin', return_value=True)
        admin.start()
        self.addCleanup(admin.stop)
        identity = patch.object(task_sched, 'current_user_sid', return_value=FIXTURE_SID)
        identity.start()
        self.addCleanup(identity.stop)

    def test_script_path_is_quoted_and_single_quotes_escaped(self):
        result = type('Result', (), {'returncode': 0, 'stdout': 'OK', 'stderr': ''})()
        with patch.object(task_sched, '_run', return_value=result) as run:
            ok, _ = task_sched.register_task('07:30')
        self.assertTrue(ok)
        command = run.call_args.args[0][-1]
        self.assertIn("Player''s games", command)
        self.assertIn('-Argument \'"', command)
        self.assertIn('$ErrorActionPreference', command)
        self.assertIn('.runtime', command)
        self.assertIn('pythonw.exe', command)

    def test_missing_private_runtime_does_not_register_a_broken_task(self):
        for name in ('python.exe', 'pythonw.exe'):
            (self.root / '.runtime' / name).unlink()
        with patch.object(task_sched, '_run') as run:
            ok, message = task_sched.register_task('07:30')
        self.assertFalse(ok)
        self.assertIn('不完整', message)
        run.assert_not_called()

    def test_powershell_error_cannot_report_success(self):
        result = type('Result', (), {'returncode': 1, 'stdout': 'OK', 'stderr': 'access denied'})()
        with patch.object(task_sched, '_run', return_value=result):
            ok, _ = task_sched.register_task('07:30')
        self.assertFalse(ok)

    def test_rejects_invalid_time_before_spawning_process(self):
        with patch.object(task_sched, '_run') as run:
            with self.assertRaises(ValueError):
                task_sched.register_task('24:30; Write-Output bad')
        run.assert_not_called()

    def test_first_user_requests_one_elevated_helper_and_uses_its_real_result(self):
        with patch.object(task_sched.elevation, 'is_admin', return_value=False), \
                patch.object(task_sched.elevation, 'relaunch_elevated', return_value=0) as consent, \
                patch.object(task_sched, '_run') as run:
            ok, _ = task_sched.register_task('07:30')
        self.assertTrue(ok)
        consent.assert_called_once_with(self.root / 'schedule_helper.py',
                                        ['--time', '07:30', '--caller-sid', FIXTURE_SID], cwd=self.root)
        run.assert_not_called()

    def test_cancelled_consent_does_not_claim_the_task_was_enabled(self):
        with patch.object(task_sched.elevation, 'is_admin', return_value=False), \
                patch.object(task_sched.elevation, 'relaunch_elevated', return_value=3), \
                patch.object(task_sched, '_register_task_admin') as register:
            ok, message = task_sched.register_task('07:30')
        self.assertFalse(ok)
        self.assertIn('未启用', message)
        register.assert_not_called()

    def test_unknown_original_identity_does_not_request_uac_or_register(self):
        with patch.object(task_sched.elevation, 'is_admin', return_value=False), \
                patch.object(task_sched, 'current_user_sid', return_value=None), \
                patch.object(task_sched.elevation, 'relaunch_elevated') as consent, \
                patch.object(task_sched, '_register_task_admin') as register:
            ok, message = task_sched.register_task('07:30')
        self.assertFalse(ok)
        self.assertIn('无法确认', message)
        consent.assert_not_called()
        register.assert_not_called()

    def test_changed_uac_identity_has_specific_actionable_failure(self):
        with patch.object(task_sched.elevation, 'is_admin', return_value=False), \
                patch.object(task_sched.elevation, 'relaunch_elevated', return_value=4), \
                patch.object(task_sched, '_register_task_admin') as register:
            ok, message = task_sched.register_task('07:30')
        self.assertFalse(ok)
        self.assertIn('切换了 Windows 账户', message)
        self.assertIn('同一管理员账户', message)
        register.assert_not_called()


class ScheduleHelperTests(unittest.TestCase):
    def setUp(self):
        identity = patch.object(schedule_helper.task_sched, 'current_user_sid', return_value=FIXTURE_SID)
        identity.start()
        self.addCleanup(identity.stop)

    def test_helper_registers_without_requesting_another_uac(self):
        with patch.object(schedule_helper.elevation, 'is_admin', return_value=True), \
                patch.object(schedule_helper.task_sched, '_register_task_admin', return_value=(True, 'OK')) as register, \
                patch.object(schedule_helper.task_sched, 'register_task') as recursive, \
                patch.object(schedule_helper.sys, 'stdout', io.StringIO()):
            self.assertEqual(schedule_helper.main(['--time', '07:30', '--caller-sid', FIXTURE_SID]), 0)
        register.assert_called_once_with('07:30')
        recursive.assert_not_called()

    def test_helper_rejects_unelevated_or_invalid_input_without_registration(self):
        with patch.object(schedule_helper.elevation, 'is_admin', return_value=False), \
                patch.object(schedule_helper.task_sched, '_register_task_admin') as register, \
                patch.object(schedule_helper.sys, 'stderr', io.StringIO()):
            self.assertEqual(schedule_helper.main(['--time', '07:30', '--caller-sid', FIXTURE_SID]), 3)
            with self.assertRaises(SystemExit) as error:
                schedule_helper.main(['--time', '07:30;Write-Output bad', '--caller-sid', FIXTURE_SID])
            self.assertEqual(error.exception.code, 2)
        register.assert_not_called()

    def test_helper_propagates_failed_registration(self):
        with patch.object(schedule_helper.elevation, 'is_admin', return_value=True), \
                patch.object(schedule_helper.task_sched, '_register_task_admin', return_value=(False, 'access denied')), \
                patch.object(schedule_helper.sys, 'stderr', io.StringIO()):
            self.assertEqual(schedule_helper.main(['--time', '07:30', '--caller-sid', FIXTURE_SID]), 1)

    def test_different_administrator_cannot_register_for_the_wrong_interactive_user(self):
        with patch.object(schedule_helper.elevation, 'is_admin', return_value=True), \
                patch.object(schedule_helper.task_sched, 'current_user_sid', return_value='S-1-5-21-100-200-300-500'), \
                patch.object(schedule_helper.task_sched, '_register_task_admin') as register, \
                patch.object(schedule_helper.sys, 'stderr', io.StringIO()):
            self.assertEqual(schedule_helper.main(['--time', '07:30', '--caller-sid', FIXTURE_SID]), 4)
        register.assert_not_called()

    def test_unknown_elevated_identity_fails_closed(self):
        with patch.object(schedule_helper.elevation, 'is_admin', return_value=True), \
                patch.object(schedule_helper.task_sched, 'current_user_sid', return_value=None), \
                patch.object(schedule_helper.task_sched, '_register_task_admin') as register, \
                patch.object(schedule_helper.sys, 'stderr', io.StringIO()):
            self.assertEqual(schedule_helper.main(['--time', '07:30', '--caller-sid', FIXTURE_SID]), 3)
        register.assert_not_called()

    def test_invalid_identity_is_rejected_before_registration(self):
        with patch.object(schedule_helper.task_sched, '_register_task_admin') as register, \
                patch.object(schedule_helper.sys, 'stderr', io.StringIO()):
            with self.assertRaises(SystemExit):
                schedule_helper.main(['--time', '07:30', '--caller-sid', 'not-a-sid'])
        register.assert_not_called()


class CurrentIdentityTests(unittest.TestCase):
    def test_whoami_csv_uses_sid_instead_of_a_comma_containing_display_name(self):
        result = type('Result', (), {'returncode': 0, 'stdout': '"Synthetic, User","' + FIXTURE_SID + '"\r\n'})()
        with patch.object(task_sched, '_run', return_value=result) as run:
            self.assertEqual(task_sched.current_user_sid(), FIXTURE_SID)
        run.assert_called_once_with(['whoami', '/user', '/fo', 'csv', '/nh'])

    def test_failed_malformed_and_ambiguous_identity_queries_are_rejected(self):
        cases = [(1, ''), (0, '"name","not-a-sid"\n'),
                 (0, '"name","' + FIXTURE_SID + '"\n"other","' + FIXTURE_SID + '"\n'),
                 (0, '"name","' + FIXTURE_SID + '","extra"\n')]
        for code, output in cases:
            with self.subTest(code=code, output_type='synthetic'), \
                    patch.object(task_sched, '_run', return_value=type('Result', (), {'returncode': code, 'stdout': output})()):
                self.assertIsNone(task_sched.current_user_sid())
        with patch.object(task_sched, '_run', side_effect=OSError('synthetic failure')):
            self.assertIsNone(task_sched.current_user_sid())


if __name__ == '__main__':
    unittest.main()
