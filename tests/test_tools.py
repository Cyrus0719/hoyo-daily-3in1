import tempfile
import unittest
import zipfile
import urllib.request
import os
import subprocess
from unittest.mock import Mock
from pathlib import Path
from unittest.mock import patch

import tools_manager as tm


class ToolUpdateTests(unittest.TestCase):
    def test_failed_environment_preparation_keeps_old_tool_and_user_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / 'OneDragon-ref'
            (target / 'src/zzz_od/gui').mkdir(parents=True)
            (target / 'src/zzz_od/gui/app.py').write_text('old source')
            (target / 'config').mkdir()
            (target / 'config/game.yml').write_text('personal settings')
            (target / '.hoyo-runtime/python').mkdir(parents=True)
            (target / '.hoyo-runtime/python/python.exe').write_bytes(b'old runtime')
            archive = root / 'Full-Environment.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('wrapper/src/zzz_od/gui/app.py', 'new source')
                z.writestr('wrapper/config/game.yml', 'new defaults')
            def fail_preparation(staged):
                self.assertEqual((staged / 'config/game.yml').read_text(), 'personal settings')
                self.assertEqual((staged / '.hoyo-runtime/python/python.exe').read_bytes(), b'old runtime')
                raise RuntimeError('injected offline dependency failure')
            with patch.object(tm, 'BASE', root), patch.object(tm, 'DL_DIR', root), \
                    patch.object(tm, 'tool_running', return_value=False), \
                    patch.object(tm, 'latest_asset', return_value=(archive.name, 'https://example.invalid/official.zip', archive.stat().st_size)), \
                    patch.object(tm, 'prepare_onedragon', side_effect=fail_preparation):
                with self.assertRaisesRegex(RuntimeError, 'injected offline dependency'):
                    tm.install_one('onedragon')
            self.assertEqual((target / 'src/zzz_od/gui/app.py').read_text(), 'old source')
            self.assertEqual((target / 'config/game.yml').read_text(), 'personal settings')
            self.assertEqual((target / '.hoyo-runtime/python/python.exe').read_bytes(), b'old runtime')

    def test_custom_mirror_order_is_saved_and_used_for_download(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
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
            root = Path(folder).resolve()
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
            root = Path(folder).resolve()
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
            root = Path(folder).resolve()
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
            root = Path(folder).resolve()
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
            root = Path(folder).resolve()
            archive = root / 'bad.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('../outside.txt', 'bad')
            with self.assertRaises(ValueError):
                tm.extract(archive, root / 'target')
            self.assertFalse((root / 'outside.txt').exists())

    def test_zip_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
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


class FirstUseEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name).resolve()
        self.tool = self.base / 'OneDragon-ref'
        self.patch = patch.object(tm, 'BASE', self.base)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def seed(self, runtime=False, models=False):
        entry = self.tool / 'src/zzz_od/gui/app.py'
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text('synthetic source')
        (self.tool / 'pyproject.toml').write_text('[project]\nrequires-python=">=3.11.9,<3.12"\ndependencies=["numpy==2.4.6"]\n')
        if runtime:
            python = self.tool / '.venv/Scripts/python.exe'
            python.parent.mkdir(parents=True)
            python.write_bytes(b'not executable')
        if models:
            root = self.tool / 'assets/models/onnx_ocr/ppocrv6'
            root.mkdir(parents=True)
            for name in tm._OCR_FILES:
                (root / name).write_bytes(b'synthetic model')

    def test_official_source_environment_bundle_is_selected_instead_of_frozen_runtime(self):
        self.assertEqual(tm.TOOLS['onedragon']['match'], 'Full-Environment')
        self.assertIn('.hoyo-runtime', tm.TOOLS['onedragon']['preserve'])

    def test_downloaded_source_without_python_and_models_is_not_ready(self):
        self.seed()
        with patch.object(tm, '_probe_onedragon') as probe:
            state = tm.status()
        self.assertTrue(state['installed']['onedragon'])
        self.assertFalse(state['readiness']['onedragon']['ready'])
        self.assertEqual(state['readiness']['onedragon']['state'], 'setup-required')
        self.assertIn('独立 Python 运行环境', state['readiness']['onedragon']['missing'])
        self.assertIn('OCR 识别模型', state['readiness']['onedragon']['missing'])
        probe.assert_not_called()

    def test_frozen_launcher_is_never_used_as_an_interpreter(self):
        self.seed()
        (self.tool / '.runtime').mkdir()
        (self.tool / 'OneDragon-RuntimeLauncher.exe').write_bytes(b'frozen')
        self.assertIsNone(tm.onedragon_python(self.tool))

    def test_valid_existing_environment_is_preserved_without_installing(self):
        self.seed(runtime=True, models=True)
        with patch.object(tm, '_probe_onedragon', return_value={'ok': True}), \
                patch.object(tm, '_environment_process') as install:
            tm.prepare_onedragon(self.tool)
        install.assert_not_called()
        self.assertEqual(tm.onedragon_python(self.tool), self.tool / '.venv/Scripts/python.exe')

    def test_ready_requires_successful_probe_and_is_cached_then_rechecked(self):
        self.seed(runtime=True, models=True)
        with patch.object(tm, '_probe_onedragon', return_value={'ok': True}) as probe:
            self.assertTrue(tm.readiness('onedragon')['ready'])
            self.assertTrue(tm.readiness('onedragon')['ready'])
            self.assertEqual(probe.call_count, 1)
            self.assertTrue(tm.readiness('onedragon', force=True)['ready'])
            self.assertEqual(probe.call_count, 2)

    def test_import_failure_is_setup_required_instead_of_false_ready(self):
        self.seed(runtime=True, models=True)
        with patch.object(tm, '_probe_onedragon', return_value={'ok': False, 'missing': ['onnxruntime']}):
            state = tm.readiness('onedragon')
        self.assertFalse(state['ready'])
        self.assertIn('onnxruntime', state['missing'])

    def test_new_verified_private_environment_has_priority_without_removing_old_venv(self):
        self.seed(runtime=True, models=True)
        python = self.tool / '.hoyo-runtime/python/python.exe'
        python.parent.mkdir(parents=True)
        python.write_bytes(b'new runtime')
        self.assertEqual(tm.onedragon_python(self.tool), python)
        self.assertTrue((self.tool / '.venv/Scripts/python.exe').is_file())

    def test_environment_process_cannot_inherit_user_pip_index_or_python_paths(self):
        with patch.dict(os.environ, {'PIP_INDEX_URL': 'https://untrusted.invalid', 'PYTHONPATH': 'unrelated', 'PYTHONHOME': 'unrelated'}), \
                patch.object(tm.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            tm._environment_process(['synthetic'], self.base, 1)
        environment = run.call_args.kwargs['env']
        self.assertNotIn('PIP_INDEX_URL', environment)
        self.assertNotIn('PYTHONPATH', environment)
        self.assertNotIn('PYTHONHOME', environment)
        self.assertEqual(environment['PYTHONNOUSERSITE'], '1')

    def test_offline_dependency_list_cannot_request_network_or_inject_pip_flags(self):
        self.seed()
        for dependency in ('--index-url', 'package @ https://example.invalid/a.whl'):
            with self.subTest(dependency=dependency):
                (self.tool / 'pyproject.toml').write_text('[project]\ndependencies=[' + repr(dependency) + ']\n')
                with self.assertRaises(ValueError):
                    tm._project_requirements(self.tool)


class FirstUseToolApiTests(unittest.TestCase):
    def test_batch_installer_validates_and_deduplicates_only_known_tools(self):
        from config_center import api
        with patch.object(api, '_running_procs', return_value=[]), \
                patch.object(tm, 'tool_running', return_value=False), \
                patch.object(tm, 'start_install', return_value=True) as install:
            response = api.tools_install({'keys': ['bettergi', 'onedragon', 'bettergi']})
        self.assertTrue(response['ok'])
        install.assert_called_once_with(['bettergi', 'onedragon'])
        with patch.object(tm, 'start_install') as install:
            for bad in ('bettergi', [], ['unknown'], [None], ['bettergi'] * 4):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    api.tools_install({'keys': bad})
            install.assert_not_called()

    def test_downloaded_but_unready_tool_cannot_be_launched(self):
        from config_center import api
        with patch.object(tm, 'readiness', return_value={'ready': False, 'message': '缺少 OCR 模型'}), \
                patch.object(api.subprocess, 'Popen') as start:
            result = api.tools_launch({'key': 'onedragon'})
        self.assertFalse(result['ok'])
        self.assertIn('OCR', result['error'])
        start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
