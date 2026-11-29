import tempfile
import unittest
import zipfile
import urllib.request
import os
from pathlib import Path
from unittest.mock import patch

import tools_manager as tm


class ToolUpdateTests(unittest.TestCase):
    def test_custom_mirror_order_is_saved_and_used_for_download(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(tm, '_SRC_FILE', root / 'sources.json'):
                mirrors = ['https://mirror.example/', 'https://second-mirror.example/']
                info = tm.save_sources(order=['extra1', 'extra0', 'direct'], extra_mirrors=mirrors)
                self.assertEqual(info['order'][:2], ['extra1', 'extra0'])
                self.assertEqual([row['id'] for row in info['sources']].count('extra0'), 1)
                self.assertEqual([row['prefix'] for row in info['sources'] if row['id'].startswith('extra')], mirrors)
                with patch.object(tm, '_download_one') as download:
                    tm.download_any('https://github.com/a/b/releases/file.zip', root / 'file.zip')
                self.assertEqual(download.call_args.args[0], 'https://second-mirror.example/https://github.com/a/b/releases/file.zip')

    def test_saved_proxy_is_used_and_survives_source_reordering(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(tm, '_SRC_FILE', Path(folder) / 'sources.json'):
                tm.save_sources(proxy='http://127.0.0.1:8899')
                tm.save_sources(order=['local', 'direct'])
                self.assertEqual(tm._url_for('local', 'https://github.com/file.zip'),
                                 ('https://github.com/file.zip', 'http://127.0.0.1:8899'))

    def test_running_tool_is_rejected_before_downloading(self):
        with patch.object(tm, 'tool_running', return_value=True), patch.object(tm, 'latest_asset') as asset:
            with self.assertRaises(RuntimeError):
                tm.install_one('bettergi')
        asset.assert_not_called()

    def test_merge_copy_failure_keeps_complete_old_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'engine'
            (target / 'User').mkdir(parents=True)
            (target / 'User' / 'config.json').write_text('my config')
            (target / 'engine.exe').write_text('old engine')
            archive = root / 'release.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('wrapper/engine.exe', 'new engine')
            original_copy = tm.shutil.copytree
            def fail_stage(source, destination, *args, **kwargs):
                if '-extract-' in str(destination):
                    raise OSError('injected copy failure')
                return original_copy(source, destination, *args, **kwargs)
            with patch.object(tm, 'BASE', root), patch.object(tm.shutil, 'copytree', side_effect=fail_stage):
                with self.assertRaises(OSError):
                    tm.extract(archive, target, preserve=('User',), expected='engine.exe')
            self.assertEqual((target / 'engine.exe').read_text(), 'old engine')
            self.assertEqual((target / 'User' / 'config.json').read_text(), 'my config')

    def test_publish_rename_failure_restores_complete_old_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'engine'
            target.mkdir()
            (target / 'engine.exe').write_text('old engine')
            (target / 'config.yaml').write_text('my config')
            archive = root / 'release.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('wrapper/engine.exe', 'new engine')
            original_replace = os.replace
            def fail_publish(source, destination):
                if '-extract-' in str(source):
                    raise OSError('injected rename failure')
                return original_replace(source, destination)
            with patch.object(tm.os, 'replace', side_effect=fail_publish):
                with self.assertRaises(RuntimeError):
                    tm.extract(archive, target, expected='engine.exe')
            self.assertEqual((target / 'engine.exe').read_text(), 'old engine')
            self.assertEqual((target / 'config.yaml').read_text(), 'my config')
            self.assertFalse(list(root.glob('.engine-previous-*')))

    def test_redirect_strips_credentials_before_following_other_host(self):
        original = urllib.request.Request('https://api.github.com/download', headers={'Authorization': 'token dummy-secret'})
        redirected = tm._SafeRedirect().redirect_request(original, None, 302, 'Found', {}, 'https://release-assets.githubusercontent.com/file')
        self.assertIsNone(redirected.get_header('Authorization'))

    def test_redirect_rejects_http_downgrade(self):
        original = urllib.request.Request('https://api.github.com/download')
        with self.assertRaises(ValueError):
            tm._SafeRedirect().redirect_request(original, None, 302, 'Found', {}, 'http://example.com/file')

    def test_download_urls_cannot_embed_credentials(self):
        with self.assertRaises(ValueError):
            tm._headers('https://name:secret@example.com/file', 'dummy-token')

    def test_incompatible_archive_keeps_existing_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'target'
            target.mkdir()
            (target / 'engine.exe').write_text('old')
            archive = root / 'release.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('wrapper/unrelated.txt', 'new')
            with self.assertRaises(RuntimeError):
                tm.extract(archive, target, expected='engine.exe')
            self.assertEqual((target / 'engine.exe').read_text(), 'old')

    def test_installed_engine_target_matches_executable_parent(self):
        for info in tm.TOOLS.values():
            if info.get('exe'):
                self.assertEqual(Path(info['target']), Path(info['exe']).parent)

    def test_update_preserves_user_config_and_scripts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / 'tools' / 'BetterGI'
            user = target / 'User'
            user.mkdir(parents=True)
            (user / 'config.json').write_text('my settings')
            (user / 'custom.txt').write_text('my script')
            archive = root / 'release.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('BetterGI/BetterGI.exe', 'new engine')
                z.writestr('BetterGI/User/config.json', 'defaults')
                z.writestr('BetterGI/User/new-resource.txt', 'new resource')
            with patch.object(tm, 'BASE', root):
                tm.extract(archive, target, preserve=('User',))
            self.assertEqual((user / 'config.json').read_text(), 'my settings')
            self.assertEqual((user / 'custom.txt').read_text(), 'my script')
            self.assertEqual((user / 'new-resource.txt').read_text(), 'new resource')
            self.assertEqual((target / 'BetterGI.exe').read_text(), 'new engine')

    def test_mirror_never_receives_github_authorization(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return b'{}'
        class Opener:
            request = None
            def open(self, request, **kwargs):
                self.request = request
                return Response()
        opener = Opener()
        with patch.object(tm, '_read_sources', return_value=(['ghproxy'], [])), \
                patch.object(tm, '_opener', return_value=opener):
            tm._api_json('https://api.github.com/repos/a/b/releases/latest', token='dummy-secret')
        self.assertIsNone(opener.request.get_header('Authorization'))

    def test_zip_traversal_fails_before_installing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'bad.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('../outside.txt', 'bad')
            with self.assertRaises(ValueError):
                tm.extract(archive, root / 'target')
            self.assertFalse((root / 'outside.txt').exists())

    def test_zip_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'bad.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                link = zipfile.ZipInfo('wrapper/link')
                link.create_system = 3
                link.external_attr = 0o120777 << 16
                z.writestr(link, '../outside')
            with self.assertRaises(ValueError):
                tm.extract(archive, root / 'target')

    def test_failed_tar_does_not_replace_existing_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'target'
            target.mkdir()
            sentinel = target / 'existing.txt'
            sentinel.write_text('keep')
            result = type('Result', (), {'returncode': 1, 'stdout': '', 'stderr': 'tar: invalid archive'})()
            with patch.object(tm.subprocess, 'run', return_value=result):
                with self.assertRaises(RuntimeError):
                    tm.extract(Path(folder) / 'bad.7z', target)
            self.assertEqual(sentinel.read_text(), 'keep')


if __name__ == '__main__':
    unittest.main()
