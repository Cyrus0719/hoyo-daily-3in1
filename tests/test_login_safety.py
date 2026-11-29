import json
import subprocess
import sys
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import adl_guard
import login_helper


class AdlObservationTests(unittest.TestCase):
    def test_length_never_triggers_token_rewrite_or_password_login(self):
        for size in (0, 24, 200, 1304, 1900, 2200, 10000):
            values = {adl_guard.MAIN_VALUE: b'x' * size} if size else {}
            with self.subTest(size=size), patch.object(adl_guard, 'read_all', return_value=values), \
                    patch.object(adl_guard, 'write_all') as write, \
                    patch.object(adl_guard, 'delete_adl') as delete, \
                    patch.object(adl_guard, 'save_snapshot') as snapshot, \
                    patch.object(adl_guard, 'backup_current') as backup:
                result = adl_guard.check_and_repair('genshin')
                self.assertFalse(result['needs_login'])
                write.assert_not_called()
                delete.assert_not_called()
                snapshot.assert_not_called()
                backup.assert_not_called()


class LoginSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / 'login_safety.json'
        self.pause = Path(self.temp.name) / 'PAUSED'

    def test_one_submission_even_when_screen_is_unchanged(self):
        button = {'text': '进入游戏', 'x1': 0, 'x2': 100, 'y1': 0, 'y2': 40}
        with patch.object(login_helper, 'password_login_allowed', return_value=True), \
                patch.object(login_helper, '_grab', return_value=(0, 0, 100, 100)), \
                patch.object(login_helper, '_frame_sig', return_value='unchanged'), \
                patch.object(login_helper, '_find_login_button', return_value=button), \
                patch.object(login_helper, '_ocr_safe', return_value=[button]), \
                patch.object(login_helper, 'is_login_screen', return_value=True), \
                patch.object(login_helper, '_click_window', return_value=True) as click, \
                patch.object(login_helper.time, 'sleep'):
            login_helper._submit_login(1, 0, 0, [button], None, Mock(), 'test', 'genshin', tries=4)
        self.assertEqual(click.call_count, 1)

    def test_empty_ocr_never_confirms_password_entry(self):
        box = {'text': '请输入密码', 'x1': 0, 'x2': 100, 'y1': 30, 'y2': 60}
        with patch.object(login_helper, '_click', return_value=True), \
                patch.object(login_helper, '_click_window', return_value=True), \
                patch.object(login_helper, '_paste', return_value=True), \
                patch.object(login_helper, '_clear_field', return_value=True), \
                patch.object(login_helper, '_grab', return_value=(0, 0, 100, 100)), \
                patch.object(login_helper.time, 'sleep'):
            ocr = Mock()
            ocr.run.return_value = []
            ok, _ = login_helper._fill_password(1, 0, 0, box, 'not-real', ocr, 'genshin', 'test')
            self.assertFalse(ok)

    def test_account_verification_rejects_duplicate_email_and_unrelated_mask(self):
        self.assertFalse(login_helper._account_ok('user@example.comuser@example.com', 'user@example.com'))
        self.assertFalse(login_helper._account_ok('999****0000', '12345678901'))

    def test_default_is_manual_login(self):
        with patch.dict(login_helper.os.environ, {}, clear=True), \
                patch.object(login_helper, '_CFG_FILE', Path(self.temp.name) / 'missing.yaml'), \
                patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertFalse(login_helper.password_login_allowed())

    def test_cross_game_cooldown_survives_independent_calls(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertEqual(login_helper._reserve_login_attempt('genshin', 'example', now=100000), '')
            self.assertTrue(login_helper._reserve_login_attempt('starrail', 'example', now=100001))
            self.assertTrue(login_helper._reserve_login_attempt('genshin', 'other', now=100002))
            self.assertEqual(login_helper._reserve_login_attempt('zzz', 'other', now=200000), '')

    def test_risk_lock_cannot_be_enabled_by_env(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause), \
                patch.dict(login_helper.os.environ, {'HOYO_ALLOW_AUTO_LOGIN': '1'}):
            self.assertTrue(login_helper.block_password_login('risk'))
            self.assertFalse(login_helper.password_login_allowed())
            self.assertTrue(login_helper.login_status()['blocked'])
            self.assertTrue(login_helper.automation_block_reason('zzz'))
            self.assertNotIn('example', self.state.read_text(encoding='utf-8'))

    def test_budget_is_shared_by_concurrent_processes(self):
        script = (
            "import sys; from pathlib import Path; import login_helper as h; "
            "h.SAFETY_FILE=Path(sys.argv[1]); h.PAUSE_FILE=Path(sys.argv[2]); "
            "print(int(bool(h._reserve_login_attempt('genshin', 'fictional'))))"
        )
        processes = [subprocess.Popen(
            [sys.executable, '-c', script, str(self.state), str(self.pause)],
            cwd=Path(login_helper.__file__).parent,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) for _ in range(6)]
        results = []
        for process in processes:
            output, error = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, error)
            results.append(output.strip())
        self.assertEqual(results.count('0'), 1, results)
        self.assertEqual(results.count('1'), 5, results)
        self.assertNotIn('fictional', self.state.read_text(encoding='utf-8'))

    def test_risk_status_survives_a_fresh_process(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertTrue(login_helper.block_password_login('risk'))
        script = (
            "import sys; from pathlib import Path; import login_helper as h; "
            "h.SAFETY_FILE=Path(sys.argv[1]); h.PAUSE_FILE=Path(sys.argv[2]); "
            "print(int(h.login_status()['blocked']))"
        )
        process = subprocess.run([sys.executable, '-c', script, str(self.state), str(self.pause)],
                                 cwd=Path(login_helper.__file__).parent,
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.strip(), '1')

    def test_ocr_timeout_releases_the_waiting_caller(self):
        completed = threading.Event()
        process = Mock()
        process.poll.return_value = None
        process.stdout.readline.side_effect = lambda: (completed.wait(1) and '') or ''
        process.kill.side_effect = completed.set
        ocr = login_helper.Ocr()
        ocr.proc = process
        with patch.object(ocr, '_ensure', return_value=True), \
                patch.object(login_helper, 'OCR_TIMEOUT_S', 0.02):
            self.assertEqual(ocr.run('fictional.png'), [])
        process.kill.assert_called_once()
        self.assertIsNone(ocr.proc)

    def test_reset_preserves_pause_and_cooldown(self):
        self.pause.write_text('requested pause', encoding='utf-8')
        self.state.write_text(json.dumps({'blocked': True, 'reason': 'risk', 'last_attempt': 100}), encoding='utf-8')
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertEqual(login_helper._safety_cli(['reset-safety', '--manual-login-confirmed']), 0)
            status = login_helper.login_status()
            self.assertFalse(status['blocked'])
            self.assertTrue(status['paused'])
            self.assertEqual(status['next_attempt_at'], 100 + login_helper.LOGIN_COOLDOWN_S)
            self.assertTrue(self.pause.exists())

    def test_string_false_does_not_enable_login_and_password_whitespace_is_preserved(self):
        config = Path(self.temp.name) / 'config.yaml'
        config.write_text('auto_login: "false"', encoding='utf-8')
        with patch.dict(login_helper.os.environ, {}, clear=True), \
                patch.object(login_helper, '_CFG_FILE', config), \
                patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertFalse(login_helper.password_login_allowed())
        with patch.object(login_helper, 'load_accounts', return_value={
            'genshin': {'account': ' user@example.com ', 'password': ' spaces matter '}
        }):
            self.assertEqual(login_helper.get_account('genshin'), ('user@example.com', ' spaces matter '))

    def test_normal_authentication_error_does_not_permanently_lock_account(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            boxes = [{'text': '账号或密码错误', 'score': 1}]
            self.assertFalse(login_helper._handle_risk(boxes))
            self.assertTrue(login_helper._has_error(boxes))
            self.assertFalse(login_helper.login_status()['blocked'])

    def test_risk_is_persisted_even_when_another_process_owns_budget_lock(self):
        from instance_lock import InstanceLock
        lock = InstanceLock(self.state.with_suffix('.json.lock'))
        self.assertTrue(lock.acquire())
        try:
            with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                    patch.object(login_helper, 'PAUSE_FILE', self.pause):
                self.assertTrue(login_helper.block_password_login('risk'))
                self.assertTrue(login_helper.login_status()['blocked'])
                # A stale reservation finishing after the detection cannot erase it.
                login_helper._write_safety({'last_attempt': 100, 'blocked': False})
                self.assertTrue(login_helper.login_status()['blocked'])
        finally:
            lock.release()

    def test_per_game_daily_config_disable_overrides_global_opt_in(self):
        config = Path(self.temp.name) / 'config.yaml'
        config.write_text('auto_login: true\ngames:\n  genshin:\n    auto_login: false\n', encoding='utf-8')
        with patch.dict(login_helper.os.environ, {}, clear=True), \
                patch.object(login_helper, '_CFG_FILE', config), \
                patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause), \
                patch.object(login_helper, 'load_accounts', return_value={}):
            self.assertFalse(login_helper.password_login_allowed('genshin'))
            self.assertTrue(login_helper.password_login_allowed('starrail'))

    def test_yaml_error_log_does_not_include_secret_source_line(self):
        accounts = Path(self.temp.name) / 'accounts.yaml'
        accounts.write_text('password: [fictional-secret\n', encoding='utf-8')
        with patch.object(login_helper, 'ACCOUNTS_FILE', accounts), \
                self.assertLogs('auto_daily', level='WARNING') as captured:
            self.assertEqual(login_helper.load_accounts(), {})
        self.assertNotIn('fictional-secret', '\n'.join(captured.output))

    def test_risk_dialog_is_recognized_before_form_entry(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause), \
                patch.object(login_helper, '_client_rect', return_value=(0, 0, 1920, 1080)), \
                patch.object(login_helper, 'SHOT_DIR', Path(self.temp.name)), \
                patch.object(login_helper, '_grab', return_value=(0, 0, 1920, 1080)), \
                patch.object(login_helper, '_fill_account') as fill:
            ocr = Mock()
            ocr.run.return_value = [{'text': '账号存在风险，请修改密码', 'score': 1}]
            ok, message = login_helper._try_login(1, 'genshin', 'example', 'not-a-real-password', ocr)
            self.assertFalse(ok)
            fill.assert_not_called()
            self.assertTrue(login_helper.login_status()['blocked'])
            self.assertNotIn('not-a-real-password', message)


if __name__ == '__main__':
    unittest.main()
