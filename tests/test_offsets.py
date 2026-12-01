import ast
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


VERSION = 'version-1234567890abcdef'
NEXT_VERSION = 'version-0123456789abcdef'
HEADER = '\n'.join((
    '#include <cstdint>',
    'namespace FFlagOffsets {',
    'inline std::string ClientVersion = "' + VERSION + '";',
    'namespace FFlags { uintptr_t First=0x2000; }',
    '}',
))


class Response:
    def __init__(self, text):
        self.content = text.encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, size):
        yield self.content


class TargetDetectionTests(unittest.TestCase):
    def detect(self, running=(), installed=()):
        with patch.object(syntax, 'running_roblox_paths', return_value=running), \
                patch.object(syntax, 'installed_roblox_paths', return_value=installed):
            return syntax.detect_roblox_version()

    def test_running_version_takes_precedence_over_newer_install(self):
        running = {'pid': 42, 'path': 'C:/Roblox/Versions/' + VERSION + '/RobloxPlayerBeta.exe'}
        installed = {'path': 'C:/Roblox/Versions/' + NEXT_VERSION + '/RobloxPlayerBeta.exe', 'modified': 20}
        self.assertEqual(self.detect([running], [installed]), {**running, 'version': VERSION, 'target': 'running'})

    def test_unreadable_running_version_cannot_fall_back_to_installed(self):
        installed = {'path': 'C:/Roblox/Versions/' + VERSION + '/RobloxPlayerBeta.exe', 'modified': 20}
        for path in ('', 'C:/Roblox/RobloxPlayerBeta.exe', 'C:/Roblox/' + VERSION + '-backup/RobloxPlayerBeta.exe'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Roblox version unavailable'):
                self.detect([{'pid': 42, 'path': path}], [installed])

    def test_multiple_running_builds_are_ambiguous(self):
        running = [{'pid': index, 'path': 'C:/Roblox/' + version + '/RobloxPlayerBeta.exe'}
            for index, version in enumerate((VERSION, NEXT_VERSION), 1)]
        with self.assertRaisesRegex(ValueError, 'Multiple Roblox versions running'):
            self.detect(running)
        running[1]['path'] = running[0]['path']
        self.assertEqual(self.detect(running)['version'], VERSION)

    def test_newest_complete_installed_version_is_selected(self):
        installed = [{'path': 'C:/Roblox/' + version + '/RobloxPlayerBeta.exe', 'modified': index}
            for index, version in enumerate((VERSION, NEXT_VERSION), 1)]
        self.assertEqual(self.detect(installed=installed), {
            'version': NEXT_VERSION, 'target': 'installed', 'pid': 0, 'path': installed[1]['path']})
        installed[0]['modified'] = installed[1]['modified']
        with self.assertRaisesRegex(ValueError, 'Roblox installation ambiguous'):
            self.detect(installed=installed)

    def test_no_installation_does_not_guess_a_build(self):
        with self.assertRaisesRegex(ValueError, 'Roblox version unavailable'):
            self.detect()

    def test_path_version_is_case_insensitive_and_requires_complete_directory(self):
        self.assertEqual(syntax.roblox_version_from_path('C:/Roblox/' + VERSION.upper() + '/RobloxPlayerBeta.exe'), VERSION)
        self.assertEqual(syntax.roblox_version_from_path('C:/Roblox/' + VERSION + '-backup/RobloxPlayerBeta.exe'), '')
        self.assertEqual(syntax.roblox_version_from_path('C:/Roblox/' + VERSION + '/RobloxStudioBeta.exe'), '')

    def test_installed_scan_requires_exact_version_and_player_filename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'Roblox' / 'Versions'
            for name, executable in ((VERSION, 'RobloxPlayerBeta.exe'),
                (NEXT_VERSION, 'RobloxStudioBeta.exe'), (VERSION + '-backup', 'RobloxPlayerBeta.exe')):
                path = root / name
                path.mkdir(parents=True)
                (path / executable).write_bytes(b'fixture')
            with patch.object(sys, 'platform', 'win32'), patch.dict(syntax.os.environ,
                {'LOCALAPPDATA': directory, 'ProgramFiles': directory, 'ProgramFiles(x86)': directory}):
                paths = syntax.installed_roblox_paths()
            self.assertEqual([item['path'] for item in paths], [str(root / VERSION / 'RobloxPlayerBeta.exe')])

    def test_running_lookup_requests_query_access_and_closes_handles(self):
        kernel = Mock()
        kernel.OpenProcess.side_effect = [91, 0]

        def query(handle, flags, output, size):
            output.value = 'C:/Roblox/' + VERSION + '/RobloxPlayerBeta.exe'
            return True

        kernel.QueryFullProcessImageNameW.side_effect = query
        with patch.object(sys, 'platform', 'win32'), \
                patch.object(syntax, 'windows_api', return_value=(Mock(), kernel)), \
                patch.object(syntax, 'find_roblox_processes', return_value=[11, 12], create=True):
            paths = syntax.running_roblox_paths()
        self.assertEqual([call.args for call in kernel.OpenProcess.call_args_list], [(0x1000, False, 11), (0x1000, False, 12)])
        self.assertEqual(paths[1], {'pid': 12, 'path': ''})
        kernel.CloseHandle.assert_called_once_with(91)


class OffsetLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.identity = {'version': VERSION, 'target': 'installed'}
        self.detect = Mock(side_effect=lambda: self.identity.copy())
        self.get = Mock(return_value=Response(HEADER))
        self.store = syntax.OffsetStore(self.directory, get=self.get, detect=self.detect)
        self.addCleanup(self.store.close)

    def test_detected_version_uses_only_the_documented_version_url(self):
        document = self.store.document()
        self.assertEqual(document['version'], VERSION)
        self.assertEqual(self.get.call_args.args[0], 'https://offsets.imtheo.lol/' + VERSION + '/fflags.hpp')
        self.assertEqual(self.store.snapshot(), {'state': 'ready', 'message': 'Offsets ready',
            'version': VERSION, 'target': 'installed', 'source': 'theo', 'temporary': True, 'count': 1})
        self.assertFalse((self.directory / 'offsets').exists())

    def test_unknown_version_never_downloads_or_returns_a_warm_cache(self):
        catalog = syntax.OffsetCatalog(store=self.store)
        catalog.entries()
        self.detect.side_effect = ValueError('Roblox version unavailable')
        with self.assertRaisesRegex(ValueError, 'Roblox version unavailable'):
            catalog.entries()
        self.assertIsNone(catalog.known_names)
        self.assertEqual(catalog._offsets, {})
        self.assertEqual(self.store.snapshot()['state'], 'unavailable')
        self.assertEqual(self.get.call_count, 1)

    def test_version_switch_invalidates_catalog_before_its_ttl(self):
        catalog = syntax.OffsetCatalog(store=self.store)
        self.assertEqual(catalog.entries()[0]['rva'], '0x2000')
        self.identity['version'] = NEXT_VERSION
        self.get.return_value = Response(HEADER.replace(VERSION, NEXT_VERSION).replace('0x2000', '0x3000'))
        self.assertEqual(catalog.entries()[0]['rva'], '0x3000')
        self.assertEqual(catalog.version, NEXT_VERSION)
        self.assertEqual(self.get.call_count, 2)

    def test_refresh_rechecks_target_version_without_materializing_entries(self):
        catalog = syntax.OffsetCatalog(store=self.store)
        with patch.object(catalog, 'entries', side_effect=AssertionError('Entries were materialized')):
            self.assertIsNone(catalog.refresh())
            self.identity['version'] = NEXT_VERSION
            self.get.return_value = Response(HEADER.replace(VERSION, NEXT_VERSION))
            catalog.refresh()
            self.assertEqual(catalog.version, NEXT_VERSION)
            self.detect.side_effect = ValueError('Roblox version unavailable')
            with self.assertRaisesRegex(ValueError, 'Roblox version unavailable'):
                catalog.refresh()
        self.assertEqual(self.detect.call_count, 3)
        self.assertIsNone(catalog.known_names)
        self.assertEqual(catalog._offsets, {})

    def test_mismatched_download_and_legacy_cache_cannot_supply_offsets(self):
        syntax.atomic_json(self.directory / 'offsets' / (NEXT_VERSION + '.json'), syntax.parse_theo(HEADER))
        self.identity['version'] = NEXT_VERSION
        for force in (False, True):
            with self.subTest(force=force), self.assertRaisesRegex(ValueError, 'Offsets unavailable for Roblox ' + NEXT_VERSION):
                self.store.document(force=force)
        self.assertEqual(self.store._cached, {})
        self.assertFalse(self.store.directory.exists())

    def test_missing_upstream_version_never_uses_latest(self):
        response = syntax.requests.Response()
        response.status_code = 404
        self.get.side_effect = syntax.requests.HTTPError(response=response)
        with self.assertRaisesRegex(ValueError, 'Offsets unavailable for Roblox ' + VERSION):
            self.store.document()
        self.get.assert_called_once()
        self.assertNotEqual(self.get.call_args.args[0], syntax.THEO_URL)

    def test_same_session_disk_cache_is_revalidated(self):
        self.store.document()
        self.store._cached.clear()
        self.get.side_effect = syntax.requests.ConnectionError('offline')
        path = self.store.directory / (VERSION + '.json')
        wrong = syntax.parse_theo(HEADER.replace(VERSION, NEXT_VERSION))
        syntax.atomic_json(path, wrong)
        with self.assertRaises(syntax.requests.ConnectionError):
            self.store.document()

    def test_close_deletes_files_and_prevents_late_download_write(self):
        self.store.document()
        root = self.store.directory.parent
        self.store.close()
        self.assertFalse(root.exists())
        with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
            self.store.document(self.identity)
        self.assertFalse(root.exists())

    def test_new_session_cannot_recover_prior_offsets_offline(self):
        self.store.document()
        other = syntax.OffsetStore(self.directory, get=Mock(side_effect=OSError('offline')), detect=self.detect)
        self.addCleanup(other.close)
        self.assertNotEqual(self.store.directory, other.directory)
        with self.assertRaises(OSError):
            other.document()

    def test_conflicting_versions_and_commented_offsets_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Roblox version ambiguous'):
            syntax.parse_theo(HEADER + '\n// ' + NEXT_VERSION)
        for declaration in ('// uintptr_t First=0x2000;\n', '/* uintptr_t First=0x2000; */'):
            with self.subTest(declaration=declaration), self.assertRaises(ValueError):
                syntax.parse_theo(HEADER.replace('uintptr_t First=0x2000;', declaration))
        with self.assertRaisesRegex(ValueError, 'Conflicting flag offsets'):
            syntax.parse_theo(HEADER + '\nnamespace FFlags { uintptr_t First=0x3000; }')


class ExternalOffsetLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(Path(syntax.__file__).read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'run_tests')
        assignment = next(node for node in function.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == 'EXTERNAL_FIXTURE_PROFILE' for target in node.targets))
        cls.profile = ast.literal_eval(assignment.value)

    def test_external_cache_is_temporary_and_removed_on_close(self):
        with tempfile.TemporaryDirectory() as directory:
            store = syntax.ExternalProfileStore(directory)
            root = store.directory.parent
            try:
                path = store.save(self.profile)
                self.assertTrue(path.is_file())
                self.assertFalse((Path(directory) / 'external' / 'offsets').exists())
            finally:
                store.close()
            self.assertFalse(root.exists())
            with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                store.save(self.profile)
            self.assertFalse(root.exists())

    def test_inflight_external_download_cannot_recreate_closed_cache(self):
        started, release = threading.Event(), threading.Event()

        def get(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise AssertionError('Download was not released')
            return Response(syntax.json.dumps(self.profile))

        with tempfile.TemporaryDirectory() as directory:
            store = syntax.ExternalProfileStore(directory, get=get)
            root = store.directory.parent
            errors = []

            def run():
                try:
                    store.document(VERSION)
                except RuntimeError as error:
                    errors.append(str(error))

            worker = threading.Thread(target=run)
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                store.close()
            finally:
                release.set()
                worker.join(3)
                store.close()
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, ['Download cancelled'])
            self.assertFalse(root.exists())
            self.assertEqual(store.cached, {})


class AutomaticOffsetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = syntax.Api(temporary.name, controller=Mock())
        self.addCleanup(self.app.shutdown)
        self.app.offset_store._detect = Mock(return_value={'version': VERSION, 'target': 'installed'})
        self.app.offset_store._get = Mock(return_value=Response(HEADER))

    def test_background_resolution_updates_status_without_saved_flags(self):
        self.assertEqual(self.app.rows, [])
        with patch.object(self.app.offset_store.cancel, 'wait', return_value=True), \
                patch.object(self.app.catalog, 'entries', side_effect=AssertionError('Entries were materialized')):
            self.app._resolve_offsets()
        state = self.app.get_state()
        self.assertEqual(state['version'], 'v2.1')
        self.assertEqual(state['offsets']['state'], 'ready')
        self.assertEqual(state['offsets']['version'], VERSION)
        self.assertTrue(state['settings']['wallpaper_tint'])
        self.assertTrue(self.app.save_preferences(True, True, wallpaper_tint=False)['ok'])
        self.assertFalse(self.app.get_state()['settings']['wallpaper_tint'])
        self.app.controller.request_apply.assert_not_called()

    def test_startup_starts_catalog_even_with_an_empty_profile(self):
        self.assertEqual(self.app.rows, [])
        with patch.object(self.app, '_initialize_desktop'), \
                patch.object(self.app, '_start_catalog') as start_catalog, \
                patch.object(self.app, '_start_rpc'), \
                patch.object(self.app, '_start_auto_updates'), \
                patch.object(self.app, 'refresh_configs'), \
                patch.object(self.app.external, 'start_if_enabled'):
            self.app._start_services()
        start_catalog.assert_called_once_with()

    def test_catalog_and_sync_keep_the_requested_version_in_errors(self):
        response = syntax.requests.Response()
        response.status_code = 404
        self.app.offset_store._get.side_effect = syntax.requests.HTTPError(response=response)
        for action in (self.app.get_catalog, self.app.sync_offsets):
            with self.subTest(action=action.__name__):
                result = action()
                self.assertFalse(result['ok'])
                self.assertEqual(result['error'], 'Offsets unavailable for Roblox ' + VERSION)

    def test_application_shutdown_removes_the_offset_directory(self):
        self.app.offset_store.document()
        root = self.app.offset_store.directory.parent
        self.app.shutdown()
        self.assertFalse(root.exists())


if __name__ == '__main__':
    unittest.main()
