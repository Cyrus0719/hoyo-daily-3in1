import tempfile
import http.client
import json
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from config_center import registry as registry
from config_center import api


class ConfigPrivacyTests(unittest.TestCase):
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

    def test_rebinding_host_cannot_read_local_api(self):
        status, _ = self.request('GET', '/api/job', {'Host': 'untrusted.example'})
        self.assertEqual(status, 403)

    def test_our_page_can_read_job_state(self):
        status, body = self.request('GET', '/api/job')
        self.assertEqual(status, 200)
        self.assertIn('running', json.loads(body))


if __name__ == '__main__':
    unittest.main()
