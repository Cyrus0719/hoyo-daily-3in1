import json
import runpy
from contextlib import ExitStack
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
            with patch.object(login_helper.time, 'time', return_value=101):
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

    def test_confirmed_success_allows_next_game_but_never_same_game_again(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertEqual(login_helper._reserve_login_attempt('genshin', now=100000), '')
            token = json.loads(self.state.read_text())['attempt_id']
            self.assertTrue(login_helper._complete_login_attempt(
                'genshin', token, success=True, proof='positive-screen-confirmed'))
            self.assertTrue(login_helper._reserve_login_attempt('genshin', now=100001))
            self.assertEqual(login_helper._reserve_login_attempt('starrail', now=100002), '')
            next_token = json.loads(self.state.read_text())['attempt_id']
            self.assertTrue(login_helper._complete_login_attempt(
                'starrail', next_token, success=True, proof='positive-screen-confirmed'))
            self.assertEqual(login_helper._reserve_login_attempt('zzz', now=100003), '')

    def test_failed_or_unproven_success_retains_shared_cooldown(self):
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertEqual(login_helper._reserve_login_attempt('genshin', now=100000), '')
            token = json.loads(self.state.read_text())['attempt_id']
            self.assertFalse(login_helper._complete_login_attempt('genshin', token, success=True, proof=''))
            self.assertTrue(login_helper._reserve_login_attempt('starrail', now=100001))
            self.assertTrue(login_helper._complete_login_attempt('genshin', token, success=False))
            self.assertTrue(login_helper._reserve_login_attempt('starrail', now=100002))

    def test_old_state_is_conservative_and_stale_receipt_cannot_release_new_attempt(self):
        self.state.write_text(json.dumps({'last_attempt': 100000, 'last_game': 'genshin'}))
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertTrue(login_helper._reserve_login_attempt('starrail', now=100001))
            self.assertEqual(login_helper._reserve_login_attempt('starrail', now=200000), '')
            self.assertFalse(login_helper._complete_login_attempt(
                'starrail', 'stale-token', success=True, proof='positive-screen-confirmed'))
            self.assertTrue(login_helper._reserve_login_attempt('zzz', now=200001))

    def test_positive_session_evidence_rejects_empty_or_login_promotional_welcome(self):
        self.assertEqual(login_helper._session_evidence([]), '')
        self.assertEqual(login_helper._session_evidence([
            {'text': '欢迎回来', 'score': 1}, {'text': '请输入密码', 'score': 1}
        ]), '')
        self.assertEqual(login_helper._session_evidence([{'text': '进入游戏', 'score': 1}]), '')
        self.assertEqual(login_helper._session_evidence([{'text': 'UID:123456789', 'score': 1}]), 'uid')

    def test_incomplete_success_schema_cannot_release_shared_budget(self):
        self.state.write_text(json.dumps({'version': 2, 'last_attempt': 100000,
                                        'last_game': 'genshin', 'last_outcome': 'success'}))
        with patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertTrue(login_helper._reserve_login_attempt('genshin', now=100001))
            self.assertTrue(login_helper._reserve_login_attempt('starrail', now=100001))

    def test_wrong_prefix_or_partial_common_tail_is_not_account_confirmation(self):
        self.assertFalse(login_helper._account_ok('678901', '12345678901'))
        self.assertFalse(login_helper._account_ok('99945678901', '12345678901'))
        self.assertTrue(login_helper._account_ok('12345678901', '12345678901'))
        self.assertTrue(login_helper._account_ok('123****8901', '12345678901'))

    def test_explicit_ui_disable_overrides_legacy_environment_opt_in(self):
        config = Path(self.temp.name) / 'config.yaml'
        config.write_text('auto_login: false', encoding='utf-8')
        with patch.dict(login_helper.os.environ, {'HOYO_ALLOW_AUTO_LOGIN': '1'}), \
                patch.object(login_helper, '_CFG_FILE', config), \
                patch.object(login_helper, 'SAFETY_FILE', self.state), \
                patch.object(login_helper, 'PAUSE_FILE', self.pause):
            self.assertFalse(login_helper.password_login_allowed())
            self.assertFalse(login_helper.login_status()['configured_enabled'])

    def test_legacy_and_custom_ocr_paths_are_resolved_without_starting_processes(self):
        root = Path(self.temp.name) / 'custom-od'
        runtime = root / '.env' / 'python' / 'python.exe'
        runtime.parent.mkdir(parents=True)
        runtime.touch()
        with patch.dict(login_helper.os.environ, {'HOYO_ONEDRAGON_DIR': str(root)}):
            self.assertEqual(login_helper._resolve_ocr_python(), runtime)
            namespace = runpy.run_path(str(Path(login_helper.__file__).with_name('ocr_helper.py')))
            self.assertEqual(Path(namespace['MODELS']), root / 'assets' / 'models' / 'onnx_ocr' / 'ppocrv6')
        preferred = root / '.venv' / 'Scripts' / 'python.exe'
        preferred.parent.mkdir(parents=True)
        preferred.touch()
        self.assertEqual(login_helper._resolve_ocr_python(root), preferred)

    def test_split_uid_boxes_are_combined_only_when_adjacent(self):
        label = {'text':'UID:','score':1,'x1':0,'x2':40,'y1':0,'y2':20}
        digits = {'text':'123456789','score':1,'x1':44,'x2':140,'y1':0,'y2':20}
        self.assertEqual(login_helper._session_evidence([label,digits]), 'uid')
        digits['y1'], digits['y2'] = 80,100
        self.assertEqual(login_helper._session_evidence([label,digits]), '')

    def test_missing_optional_accounts_file_is_silent(self):
        with patch.object(login_helper, 'ACCOUNTS_FILE', Path(self.temp.name)/'missing.yaml'), \
                patch.object(login_helper.log, 'warning') as warning:
            self.assertEqual(login_helper.load_accounts(), {})
        warning.assert_not_called()

    def test_cli_overrides_legacy_cp1252_output_to_utf8(self):
        environment = dict(login_helper.os.environ, PYTHONIOENCODING='cp1252')
        result = subprocess.run([sys.executable, '-c',
            "import login_helper as h; print('自动登录状态')"],
            cwd=Path(login_helper.__file__).parent, env=environment,
            capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('自动登录状态', result.stdout.decode('utf-8'))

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


class FakeClock:
    def __init__(self):
        self.value = 0.0
    def monotonic(self):
        return self.value
    def time(self):
        return 100000 + self.value
    def sleep(self, seconds):
        self.value += max(0, seconds)


class LoginFlowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.clock = FakeClock()
        self.account_box = {'text': '请输入账号', 'score': 1, 'x1': 100, 'x2': 300, 'y1': 100, 'y2': 130}
        self.password_box = {'text': '请输入密码', 'score': 1, 'x1': 100, 'x2': 300, 'y1': 200, 'y2': 230}
        self.button = {'text': '进入游戏', 'score': 1, 'x1': 100, 'x2': 300, 'y1': 300, 'y2': 340}
        self.form = [self.account_box, self.password_box, self.button]
        self.world = [{'text': 'UID:123456789', 'score': 1}, {'text': '任务', 'score': 1}]
        self.config = self.directory / 'config.yaml'
        self.config.write_text('auto_login: true', encoding='utf-8')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        patches = {
            'SAFETY_FILE': self.directory / 'login_safety.json', 'PAUSE_FILE': self.directory / 'PAUSED',
            '_CFG_FILE': self.config, 'SHOT_DIR': self.directory / 'shots',
            '_SDK_OBSERVERS': {}, '_SDK_RISK_SEEN': False,
        }
        for key, value in patches.items():
            self.stack.enter_context(patch.object(login_helper, key, value))
        self.stack.enter_context(patch.object(login_helper, '_ocr_ready', return_value=True))
        self.stack.enter_context(patch('sdk_session.SDK_LOGS', {
            game: self.directory / (game + '.log') for game in ('genshin', 'starrail', 'zzz')
        }))
        self.stack.enter_context(patch.object(login_helper, 'load_accounts', return_value={
            key: {'account': '12345678901', 'password': 'fictional-password'} for key in ('genshin','starrail','zzz')
        }))
        self.stack.enter_context(patch.object(login_helper.time, 'monotonic', self.clock.monotonic))
        self.stack.enter_context(patch.object(login_helper.time, 'time', self.clock.time))
        self.stack.enter_context(patch.object(login_helper.time, 'sleep', self.clock.sleep))
        self.stack.enter_context(patch.object(login_helper, '_client_rect', return_value=(0,0,1920,1080)))
        self.stack.enter_context(patch.object(login_helper, '_grab', return_value=(0,0,1920,1080)))
        self.fill_account = self.stack.enter_context(patch.object(login_helper, '_fill_account', return_value=(True,self.form,self.account_box)))
        self.fill_password = self.stack.enter_context(patch.object(login_helper, '_fill_password', return_value=(True,self.form)))
        self.click = self.stack.enter_context(patch.object(login_helper, '_click_window', return_value=True))
        self.ocr = Mock()
        self.ocr.run.return_value = self.form

    def test_successful_actual_login_path_releases_next_game_only_after_three_frames(self):
        with patch.object(login_helper, '_ocr_safe', return_value=self.world):
            ok, message = login_helper.try_login(1, 'genshin', '12345678901', 'fictional-password', self.ocr, max_wait_s=30)
        self.assertTrue(ok, message)
        self.assertEqual(self.click.call_count, 1)
        self.assertEqual(login_helper._read_safety()['last_outcome'], 'success')
        self.assertTrue(login_helper._reserve_login_attempt('genshin'))
        self.assertEqual(login_helper._reserve_login_attempt('starrail'), '')

    def test_empty_intermediate_frame_breaks_consecutive_success_and_keeps_shared_cooldown(self):
        with patch.object(login_helper, '_ocr_safe', side_effect=[self.world,self.world,[],self.world,self.world]):
            ok, _ = login_helper.try_login(1, 'genshin', '12345678901', 'fictional-password', self.ocr, max_wait_s=10)
        self.assertFalse(ok)
        self.assertEqual(self.click.call_count, 1)
        self.assertEqual(login_helper._read_safety()['last_outcome'], 'failed')
        self.assertTrue(login_helper._reserve_login_attempt('starrail'))

    def test_pause_appearing_after_fill_prevents_any_submission(self):
        def pause_after_fill(*_args, **_kwargs):
            login_helper.PAUSE_FILE.write_text('explicit pause', encoding='utf-8')
            return True, self.form
        self.fill_password.side_effect = pause_after_fill
        ok, _ = login_helper.try_login(1, 'genshin', '12345678901', 'fictional-password', self.ocr, max_wait_s=30)
        self.assertFalse(ok)
        self.click.assert_not_called()
        self.assertTrue(login_helper.PAUSE_FILE.exists())

    def test_ensure_session_keeps_one_game_alive_and_waits_for_world(self):
        title = [dict(self.button), {'text': '123****8901，欢迎回来', 'score': 1}]
        self.ocr.run.side_effect = [title,title,title,self.world,self.world,self.world]
        import game_proc
        with patch.object(game_proc, 'running', return_value=False), \
                patch.object(game_proc, 'close') as close, \
                patch.object(login_helper.subprocess, 'Popen') as spawn, \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, 'try_login') as password_login:
            ok, message = login_helper.ensure_session('genshin','YuanShen.exe',launch_cmd=['fictional.exe'],timeout_s=30)
        self.assertTrue(ok, message)
        self.assertEqual(spawn.call_count, 1)
        close.assert_not_called()
        password_login.assert_not_called()
        self.assertEqual(self.click.call_count, 1)
        self.assertFalse(login_helper.SAFETY_FILE.exists())

    def test_password_disabled_still_enters_remembered_session_without_credentials(self):
        self.config.write_text('auto_login: false', encoding='utf-8')
        title = [dict(self.button), {'text': '123****8901，欢迎回来', 'score': 1}]
        self.ocr.run.side_effect = [title, title, title, self.world, self.world, self.world]
        def check_navigation(*_args, **_kwargs):
            self.assertTrue(login_helper._can_interact())
            self.assertTrue(login_helper._ATTEMPT_CONTEXT.session_navigation)
            self.assertFalse(login_helper.password_login_allowed('genshin'))
            return True
        self.click.side_effect = check_navigation
        import game_proc
        with patch.object(game_proc, 'running', return_value=True), \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, 'get_account') as account, \
                patch.object(login_helper, 'try_login') as password:
            ok, message = login_helper.ensure_session('genshin', 'YuanShen.exe', timeout_s=30)
        self.assertTrue(ok, message)
        self.assertFalse(login_helper._ATTEMPT_CONTEXT.session_navigation)
        account.assert_not_called()
        password.assert_not_called()

    def test_password_disabled_form_stops_without_loading_or_submitting_credentials(self):
        self.config.write_text('auto_login: false', encoding='utf-8')
        import game_proc
        with patch.object(game_proc, 'running', return_value=True), \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, 'get_account') as account, \
                patch.object(login_helper, 'try_login') as password:
            ok, message = login_helper.ensure_session('genshin', 'YuanShen.exe', timeout_s=30)
        self.assertFalse(ok)
        self.assertIn('手动登录', message)
        account.assert_not_called()
        password.assert_not_called()
        self.click.assert_not_called()

    def test_missing_session_reader_fails_before_launching_a_game(self):
        with patch.object(login_helper, '_ocr_ready', return_value=False), \
                patch.object(login_helper.subprocess, 'Popen') as spawn:
            ok, message = login_helper.ensure_session('genshin', 'YuanShen.exe', launch_cmd=['fictional.exe'], timeout_s=30)
        self.assertFalse(ok)
        self.assertIn('识别运行环境', message)
        spawn.assert_not_called()

    def test_sparse_authenticated_world_is_handed_over_without_changing_game_menu(self):
        sparse = [{'text':'UID:123456789','score':1}]
        self.ocr.run.side_effect = [sparse,sparse,sparse,self.world,self.world,self.world]
        import game_proc
        with patch.object(game_proc, 'running', return_value=True), \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, '_open_session_menu', return_value=True) as menu, \
                patch.object(login_helper, 'try_login') as password_login:
            ok, message = login_helper.ensure_session('genshin','YuanShen.exe',timeout_s=30)
        self.assertTrue(ok,message)
        menu.assert_not_called()
        password_login.assert_not_called()

    def test_sparse_menu_probe_requires_three_frames_after_an_empty_observation(self):
        sparse = [{'text':'UID:123456789','score':1}]
        self.ocr.run.side_effect = [sparse,sparse,[],sparse,sparse,self.world,self.world,self.world]
        import game_proc
        with patch.object(game_proc, 'running', return_value=True), \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, '_open_session_menu', return_value=True) as menu, \
                patch.object(login_helper, 'try_login') as password_login:
            ok, message = login_helper.ensure_session('genshin','YuanShen.exe',timeout_s=30)
        self.assertTrue(ok,message)
        menu.assert_not_called()
        password_login.assert_not_called()

    def test_title_only_is_not_world_and_does_not_trigger_password_submission(self):
        title = [dict(self.button), {'text': '123****8901，欢迎回来', 'score': 1}]
        self.ocr.run.return_value = title
        import game_proc
        with patch.object(game_proc, 'running', return_value=True), \
                patch.object(game_proc, 'close') as close, \
                patch.object(login_helper.subprocess, 'Popen') as spawn, \
                patch.object(login_helper, '_wait_usable_window', return_value=(1,(0,0,1920,1080))), \
                patch.object(login_helper, 'Ocr', return_value=self.ocr), \
                patch.object(login_helper, 'try_login') as password_login:
            ok, _ = login_helper.ensure_session('genshin','YuanShen.exe',timeout_s=12)
        self.assertFalse(ok)
        close.assert_not_called()
        spawn.assert_not_called()
        password_login.assert_not_called()
        self.assertLessEqual(self.click.call_count, 2)



class NetworkOverlaySafetyTests(unittest.TestCase):
    """Network overlays must stop each shared login entry before further input."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())

        def box(text, y):
            return {'text': text, 'score': 1, 'x1': 100, 'x2': 400, 'y1': y, 'y2': y + 30}

        self.account = box('请输入账号', 100)
        self.password = box('请输入密码', 200)
        self.button = box('登录', 300)
        self.form = [self.account, self.password, self.button]
        self.overlay = [box('网络异常，请稍后重试', 30), *self.form]
        self.ocr = Mock()
        self.ocr.run.return_value = self.overlay
        self.stack.enter_context(patch.object(login_helper, 'SHOT_DIR', Path(folder)))
        self.stack.enter_context(patch.object(login_helper, 'Ocr', return_value=self.ocr))
        self.stack.enter_context(patch.object(login_helper, 'start_sdk_observation'))
        self.stack.enter_context(patch.object(login_helper, 'password_login_allowed', return_value=True))
        self.stack.enter_context(patch.object(login_helper.win_guard, 'find_window',
                                              return_value=(1, (0, 0, 1920, 1080))))
        self.stack.enter_context(patch.object(login_helper, '_client_rect', return_value=(0, 0, 1920, 1080)))
        self.stack.enter_context(patch.object(login_helper, '_grab', return_value=True))
        self.stack.enter_context(patch.object(login_helper, '_handle_risk', return_value=''))
        self.stack.enter_context(patch.object(login_helper, '_is_protocol_page', return_value=False))
        self.stack.enter_context(patch.object(login_helper, '_can_interact', return_value=True))
        self.stack.enter_context(patch.object(login_helper.time, 'sleep'))
        self.credentials = self.stack.enter_context(patch.object(login_helper, 'get_account',
            return_value=('synthetic-account', 'synthetic-password')))
        self.reserve = self.stack.enter_context(patch.object(login_helper, '_reserve_login_attempt', return_value=''))
        self.fill_account = self.stack.enter_context(patch.object(login_helper, '_fill_account',
            return_value=(False, self.overlay, self.account)))
        self.fill_password = self.stack.enter_context(patch.object(login_helper, '_fill_password',
            return_value=(False, self.overlay)))
        self.click = self.stack.enter_context(patch.object(login_helper, '_click_window', return_value=True))

    def test_login_once_network_overlay_never_loads_credentials_or_calls_password_helper(self):
        with patch.object(login_helper, 'try_login', return_value=(False, 'unexpected password path')) as password:
            ok, reason = login_helper.login_once('zzz', 'ZenlessZoneZero.exe')
        self.assertFalse(ok)
        self.assertIn('网络', reason)
        self.credentials.assert_not_called()
        password.assert_not_called()
        self.click.assert_not_called()

    def test_fresh_password_form_network_overlay_never_reserves_or_fills(self):
        ok, reason = login_helper._try_login(1, 'genshin', 'synthetic-account', 'synthetic-password', self.ocr)
        self.assertFalse(ok)
        self.assertIn('网络', reason)
        self.reserve.assert_not_called()
        self.fill_account.assert_not_called()
        self.fill_password.assert_not_called()
        self.click.assert_not_called()

    def test_network_overlay_after_switching_to_password_tab_stops_before_credentials(self):
        sms = [dict(self.account, text='输入手机号/邮箱'), dict(self.button, text='账号密码')]
        self.ocr.run.side_effect = [sms, self.overlay]
        ok, reason = login_helper._try_login(1, 'starrail', 'synthetic-account', 'synthetic-password', self.ocr)
        self.assertFalse(ok)
        self.assertIn('网络', reason)
        self.click.assert_called_once()
        self.assertEqual(self.click.call_args.kwargs['label'], '密码登录标签')
        self.reserve.assert_not_called()
        self.fill_account.assert_not_called()
        self.fill_password.assert_not_called()

    def test_submit_boundary_never_clicks_a_network_overlay(self):
        with patch.object(login_helper, '_find_login_button', return_value=self.button) as button:
            submitted = login_helper._submit_login(1, 0, 0, self.overlay, self.password,
                                                    self.ocr, 'fixture', 'genshin')
        self.assertFalse(submitted)
        button.assert_not_called()
        self.click.assert_not_called()

    def test_new_network_overlay_after_password_entry_stops_before_submit_helper(self):
        self.ocr.run.side_effect = [self.form, self.overlay]
        self.fill_account.return_value = (True, self.form, self.account)
        self.fill_password.return_value = (True, self.form)
        with patch.object(login_helper, '_submit_login', side_effect=AssertionError('network overlay reached submit')) as submit:
            ok, reason = login_helper._try_login(1, 'genshin', 'synthetic-account', 'synthetic-password', self.ocr)
        self.assertFalse(ok)
        self.assertIn('网络', reason)
        submit.assert_not_called()
        self.click.assert_not_called()


if __name__ == '__main__':
    unittest.main()
