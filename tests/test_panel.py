import tempfile
import http.client
import json
import threading
import types
import unittest
import yaml
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from config_center import registry as registry
from config_center import api


class ConfigPrivacyTests(unittest.TestCase):
    def test_password_replacement_keeps_literal_text_after_numeric_yaml_value(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            config = base / 'accounts.yaml'
            config.write_text('genshin:\n  account: 12345678901\n  password: 1234\n', encoding='utf-8')
            entries = [registry._entry('accounts', 'Accounts', config, 'yaml', 'all', special='accounts')]
            with patch.object(registry, '_BUILTIN', entries), patch.object(registry, '_discover', return_value=[]), \
                    patch.object(registry, 'BASE', base), patch.object(registry, 'BACKUP_DIR', base / 'backup'):
                api.accounts_save({'genshin': {'password': 'Synthetic/Password!42'}})
            saved = yaml.safe_load(config.read_text(encoding='utf-8'))
            self.assertEqual(saved['genshin']['password'], 'Synthetic/Password!42')

    def test_account_and_password_keep_leading_zeros_and_symbols_after_old_yaml_scalars(self):
        cases = ((old, replacement) for old in ('1234', 'false', '1.25')
                 for replacement in ('0088/Ab*!:中', '  00123/Synthetic!  ', '00001234'))
        for old, replacement in cases:
            with self.subTest(old_type=old, replacement_type='literal-string'), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                config = base / 'accounts.yaml'
                config.write_text('genshin:\n  account: 12345678901\n  password: ' + old + '\n', encoding='utf-8')
                entries = [registry._entry('accounts', 'Accounts', config, 'yaml', 'all', special='accounts')]
                with patch.object(registry, '_BUILTIN', entries), patch.object(registry, '_discover', return_value=[]), \
                        patch.object(registry, 'BASE', base), patch.object(registry, 'BACKUP_DIR', base / 'backup'):
                    api.accounts_save({'genshin': {'account': '00123456789', 'password': replacement}})
                saved = yaml.safe_load(config.read_text(encoding='utf-8'))
                self.assertEqual(saved['genshin']['account'], '00123456789')
                self.assertEqual(saved['genshin']['password'], replacement)

    def test_global_toggle_reflects_legacy_environment_opt_in(self):
        docs = {'ours': {'scheduler': {}, 'games': {}}, 'accounts': {}}
        def load(fid): return {}, docs[fid], ''
        state = {'enabled': True, 'configured_enabled': True, 'blocked': False,
                 'paused': False, 'reason': '', 'next_attempt_at': 0}
        with patch.object(api.R, 'load_doc', side_effect=load), patch.object(api, 'login_state', return_value=state):
            response = api.accounts_get()
        self.assertIs(response['configured_auto_login'], True)

    def test_global_login_toggle_preserves_pause_risk_and_other_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            config = base / 'config'
            logs = base / 'logs'
            config.mkdir()
            logs.mkdir()
            path = config / 'daily_config.yaml'
            path.write_text('auto_login: false\nscheduler:\n  daily_time: "07:30"\ngames:\n  genshin:\n    enabled: true\n', encoding='utf-8')
            pause, risk = logs / 'PAUSED', config / 'login_safety.json'
            pause.write_bytes(b'keep manual pause')
            risk.write_bytes(b'{"blocked":true,"reason":"risk","last_attempt":123}')
            entries = [registry._entry('ours', 'Settings', path, 'yaml', 'all')]
            state = {'enabled': False, 'blocked': True, 'paused': True, 'reason': 'Manual action required'}
            with patch.object(registry, '_BUILTIN', entries), patch.object(registry, '_discover', return_value=[]), \
                    patch.object(registry, 'BASE', base), patch.object(registry, 'BACKUP_DIR', config / 'backup'), \
                    patch.object(api, 'login_state', return_value=state), patch.object(api.subprocess, 'Popen') as start:
                result = api.set_login_policy({'enabled': True})
                saved = yaml.safe_load(path.read_text(encoding='utf-8'))
                self.assertIs(saved['auto_login'], True)
                self.assertEqual(saved['scheduler']['daily_time'], '07:30')
                self.assertIs(saved['games']['genshin']['enabled'], True)
                self.assertTrue(result['login']['blocked'])
                self.assertTrue(result['login']['paused'])
                api.set_login_policy({'enabled': False})
                self.assertIs(yaml.safe_load(path.read_text(encoding='utf-8'))['auto_login'], False)
                start.assert_not_called()
            self.assertEqual(pause.read_bytes(), b'keep manual pause')
            self.assertEqual(risk.read_bytes(), b'{"blocked":true,"reason":"risk","last_attempt":123}')

    def test_global_login_toggle_rejects_truthy_strings_and_numbers(self):
        with patch.object(api.R, 'save_ops') as save:
            for value in ('true', 1, None):
                with self.assertRaises(ValueError):
                    api.set_login_policy({'enabled': value})
        save.assert_not_called()

    def test_account_status_distinguishes_missing_account_and_password(self):
        docs = {'ours': {'auto_login': True, 'games': {}},
                'accounts': {'genshin': {'account': '12345678901', 'password': 'dummy-password'},
                             'starrail': {'account': '22345678901'}, 'zzz': {'password': 'another-dummy'}}}
        def load(fid): return {}, docs[fid], ''
        state = {'enabled': True, 'configured_enabled': True, 'blocked': False, 'paused': False,
                 'reason': '', 'next_attempt_at': 0}
        with patch.object(api.R, 'load_doc', side_effect=load), patch.object(api, 'login_state', return_value=state):
            response = api.accounts_get()
        by_game = {g['game']: g for g in response['games']}
        self.assertEqual(by_game['genshin']['missing_credentials'], [])
        self.assertEqual(by_game['starrail']['missing_credentials'], ['密码'])
        self.assertEqual(by_game['zzz']['missing_credentials'], ['账号'])
        self.assertIn('已就绪', by_game['genshin']['login_reason'])
        self.assertNotIn('dummy-password', json.dumps(response))
        self.assertNotIn('12345678901', json.dumps(response))

    def test_per_game_account_permission_is_saved_as_boolean(self):
        with patch.object(api.R, 'save_ops', return_value={'ok': True}) as save:
            api.accounts_save({'genshin': {'auto_login': True}})
        self.assertEqual(save.call_args.args[1], [{'op': 'set', 'path': 'genshin.auto_login', 'value': True}])

    def test_fresh_install_api_contract_needs_no_password_or_config_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            config = base / 'config'
            config.mkdir()
            (config / 'daily_config.example.yaml').write_text('auto_login: false\nscheduler:\n  daily_time: "07:30"\ngames: {}\n', encoding='utf-8')
            entries = [registry._entry('ours', 'Settings', config / 'daily_config.yaml', 'yaml', 'all', create_ok=True),
                       registry._entry('accounts', 'Accounts', config / 'accounts.yaml', 'yaml', 'all', create_ok=True)]
            state = {'enabled': False, 'blocked': False, 'paused': False, 'reason': '', 'next_attempt_at': 0}
            installed = {'installed': {'bettergi': False, 'march7th': False, 'onedragon': False}}
            with patch.object(registry, '_BUILTIN', entries), patch.object(registry, '_discover', return_value=[]), \
                    patch.object(api, 'LOG_DIR', base / 'logs'), patch.object(api, 'DAILY_LOG', base / 'logs' / 'daily.log'), \
                    patch.object(api, 'login_state', return_value=state), patch.object(api.tm, 'status', return_value=installed), \
                    patch.object(api, '_running_procs', return_value=[]), patch.object(api.task_sched, 'task_info', return_value={}):
                account = api.accounts_get()
                summary = api.summary()
                setup = api.setup_state()
            self.assertEqual(len(account['games']), 3)
            self.assertFalse(any(g['has_password'] for g in account['games']))
            self.assertEqual(summary['daily_time'], '07:30')
            self.assertFalse(any(g['auto_login'] for g in summary['games']))
            self.assertFalse(any(step['id'].startswith('account_') for step in setup['steps']))
            self.assertFalse((config / 'daily_config.yaml').exists())
            self.assertFalse((config / 'accounts.yaml').exists())

    def test_summary_uses_latest_blocked_result_instead_of_old_success(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text('2026-11-28 08:00:00 [genshin] 执行结束 ok=True\n', encoding='utf-8')
            (logs / 'last_run.json').write_text(json.dumps({'finished_at': '2026-11-29 08:00:00', 'results': {'genshin': 'blocked'}}), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertEqual(runs['genshin']['status'], 'blocked')
            self.assertFalse(runs['genshin']['ok'])

    def test_run_results_keep_each_game_time_and_safe_startup_failure_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text(
                '2026-12-06 07:18:28 INFO [genshin] 执行结束 ok=True（ok）\n'
                '2026-12-06 07:42:54 INFO [starrail] 执行结束 ok=True（ok）\n'
                '2026-12-06 07:42:55 ERROR [zzz] 执行异常：绝区零显示设置无法安全备份，请先恢复上次的显示备份 SyntheticSecret\n'
                '2026-12-06 07:42:55 INFO [zzz] 执行结束 ok=False（error）\n', encoding='utf-8')
            data = {'started_at': '2026-12-06 07:10:01', 'finished_at': '2026-12-06 07:42:55',
                    'results': {'genshin': 'ok', 'starrail': 'ok', 'zzz': 'error'},
                    'completed_at': {'genshin': '2026-12-06 07:18:28', 'starrail': '2026-12-06 07:42:54',
                                     'zzz': '2026-12-06 07:42:55'}}
            (logs / 'last_run.json').write_text(json.dumps(data), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertEqual(runs['genshin']['at'], '2026-12-06 07:18:28')
            self.assertEqual(runs['starrail']['at'], '2026-12-06 07:42:54')
            self.assertIn('显示设置备份', runs['zzz']['reason'])
            self.assertIn('未启动', runs['zzz']['reason'])
            self.assertNotIn('SyntheticSecret', json.dumps(runs))

    def test_network_unavailable_is_distinct_from_credentials_or_generic_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text('2026-12-08 07:12:00 ERROR [genshin] 执行结束 ok=False（network）：本机代理尚未就绪\n', encoding='utf-8')
            (logs / 'last_run.json').write_text(json.dumps({
                'started_at': '2026-12-08 07:10:00', 'finished_at': '2026-12-08 07:12:00',
                'completed_at': {'genshin': '2026-12-08 07:12:00'}, 'results': {'genshin': 'network'}}), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertEqual(runs['genshin']['status'], 'network')
            self.assertFalse(runs['genshin']['ok'])
            self.assertIn('代理尚未就绪', runs['genshin']['reason'])
            self.assertIn('未启动游戏', runs['genshin']['reason'])

    def test_busy_result_and_unlogged_blocked_game_have_explicit_explanations(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text('2026-12-06 07:10:01 ERROR [genshin] 执行结束 ok=False：游戏已经在运行，请先退出游戏后再启动每日流程\n', encoding='utf-8')
            (logs / 'last_run.json').write_text(json.dumps({
                'started_at': '2026-12-06 07:10:00', 'finished_at': '2026-12-06 07:10:02',
                'results': {'genshin': 'busy', 'zzz': 'blocked'},
                'completed_at': {'genshin': '2026-12-06 07:10:01', 'zzz': '2026-12-06 07:10:02'}}), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertEqual(runs['genshin']['status'], 'busy')
            self.assertIn('已经在运行', runs['genshin']['reason'])
            self.assertIn('保护', runs['zzz']['reason'])

    def test_prior_run_failure_reason_does_not_leak_into_newer_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text(
                '2026-12-05 07:00:00 ERROR [zzz] 执行异常：绝区零显示设置无法安全备份\n'
                '2026-12-06 07:10:02 INFO [zzz] 执行结束 ok=False（error）\n', encoding='utf-8')
            (logs / 'last_run.json').write_text(json.dumps({
                'started_at': '2026-12-06 07:10:00', 'finished_at': '2026-12-06 07:10:02',
                'results': {'zzz': 'error'}, 'completed_at': {'zzz': '2026-12-06 07:10:02'}}), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertNotIn('显示设置备份', runs['zzz']['reason'])

    def test_legacy_result_uses_matching_terminal_time_but_not_previous_day(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text(
                '2026-12-05 07:20:00 INFO [starrail] 执行结束 ok=True（ok）\n'
                '2026-12-06 07:18:28 INFO [genshin] 执行结束 ok=True（ok）\n', encoding='utf-8')
            (logs / 'last_run.json').write_text(json.dumps({
                'finished_at': '2026-12-06 07:42:55', 'results': {'genshin': 'ok', 'starrail': 'ok'}}), encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertEqual(runs['genshin']['at'], '2026-12-06 07:18:28')
            self.assertEqual(runs['starrail']['at'], '2026-12-06 07:42:55')

    def test_stale_display_error_cannot_describe_new_run_without_new_metadata(self):
        cases = (
            ('2026-12-05 07:10:00', ''),
            ('2026-12-06 07:00:00', ''),
            ('2026-12-06 07:10:00', '2026-12-06 07:10:01 INFO [zzz] 已切换为窗口化（恢复来源=current）\n'),
        )
        for legacy in (False, True):
            for error_at, new_start in cases:
                with self.subTest(legacy=legacy, error_at=error_at, has_start=bool(new_start)), tempfile.TemporaryDirectory() as folder:
                    logs = Path(folder)
                    daily = logs / 'daily.log'
                    daily.write_text(
                        error_at + ' ERROR [zzz] 上次的显示备份尚未恢复\n' + new_start
                        + '2026-12-06 07:10:02 INFO [zzz] 执行结束 ok=False（error）\n', encoding='utf-8')
                    if legacy:
                        (logs / 'last_run.json').write_text(json.dumps({
                            'finished_at': '2026-12-06 07:10:02', 'results': {'zzz': 'error'}}), encoding='utf-8')
                    with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                        runs, _ = api._parse_daily_log()
                    self.assertNotIn('显示设置备份', runs['zzz']['reason'])

    def test_current_backup_exception_has_safe_explanation_without_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            daily = logs / 'daily.log'
            daily.write_text(
                '2026-12-06 07:10:01 ERROR [zzz] 执行异常：绝区零显示设置暂时无法安全备份，已保留现有设置 SyntheticSecret\n'
                '2026-12-06 07:10:02 INFO [zzz] 执行结束 ok=False（error）\n', encoding='utf-8')
            with patch.object(api, 'LOG_DIR', logs), patch.object(api, 'DAILY_LOG', daily):
                runs, _ = api._parse_daily_log()
            self.assertIn('显示设置备份', runs['zzz']['reason'])
            self.assertNotIn('SyntheticSecret', json.dumps(runs))

    def test_change_log_redacts_credentials_inside_parent_object(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / 'logs').mkdir()
            meta = {'label': 'Accounts', 'secret_hints': registry._SECRET_HINTS}
            changes = [{'path': 'genshin', 'old': {'password': 'old-secret'},
                        'new': {'account': '12345678901', 'password': 'new-secret'}}]
            with patch.object(registry, 'BASE', base):
                registry._log_change(meta, changes, 'test')
            text = (base / 'logs' / 'config_changes.log').read_text(encoding='utf-8')
            self.assertNotIn('old-secret', text)
            self.assertNotIn('new-secret', text)
            self.assertNotIn('12345678901', text)
            self.assertIn('REDACTED', text)

    def test_restore_cannot_use_another_files_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            backup = base / 'accounts_20260101.json'
            backup.write_text('{}')
            meta = {'id': 'ours', 'fmt': 'json', 'path': base / 'settings.json'}
            with patch.object(registry, 'BACKUP_DIR', base), patch.object(registry, 'get', return_value=meta):
                with self.assertRaises(ValueError):
                    registry.restore_backup('ours', backup.name)

    def test_run_now_honors_persistent_pause(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            (logs / 'PAUSED').write_text('manual pause')
            helper = types.SimpleNamespace(automation_block_reason=lambda game: '')
            with patch.object(api, 'LOG_DIR', logs), patch.dict('sys.modules', {'login_helper': helper}), \
                    patch.object(api.subprocess, 'run') as run:
                result = api.run_now({'mode': 'all'})
            self.assertFalse(result['ok'])
            run.assert_not_called()


class LocalRequestTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), api.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        result = response.status, response.read()
        connection.close()
        return result

    def test_cross_origin_post_is_rejected_before_writing(self):
        with patch.object(api.R, 'save_ops') as save:
            status, _ = self.request('POST', '/api/save', {'Origin': 'https://untrusted.example',
                                                        'Content-Type': 'application/json'}, '{}')
        self.assertEqual(status, 403)
        save.assert_not_called()

    def test_login_policy_endpoint_accepts_explicit_boolean(self):
        with patch.object(api, 'set_login_policy', return_value={'ok': True, 'configured_auto_login': True}) as save:
            status, body = self.request('POST', '/api/login/policy', {'Content-Type': 'application/json'}, '{"enabled":true}')
        self.assertEqual(status, 200)
        self.assertIs(json.loads(body)['configured_auto_login'], True)
        save.assert_called_once_with({'enabled': True})

    def test_rebinding_host_cannot_read_local_api(self):
        status, _ = self.request('GET', '/api/job', {'Host': 'untrusted.example'})
        self.assertEqual(status, 403)

    def test_our_page_can_read_job_state(self):
        status, body = self.request('GET', '/api/job')
        self.assertEqual(status, 200)
        self.assertIn('running', json.loads(body))


if __name__ == '__main__':
    unittest.main()
