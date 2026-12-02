import copy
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
HEADER = VERSION + '\nnamespace FFlags { uintptr_t First=0x2000; }'


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, size):
        yield HEADER.encode()


class AutomaticDumpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.target = {'pid': 42, 'path': 'C:/Roblox/' + VERSION + '/RobloxPlayerBeta.exe'}
        self.targets = [self.target]
        self.identity = {'version': VERSION, 'timestamp': 123, 'image_size': 65536}
        self.document = {'schema': 1, 'source': 'local', 'version': VERSION,
            'identity': self.identity.copy(), 'created': 1, 'layout': {},
            'flags': {'First': 0x3000, 'Second': 0x3010, 'Third': 0x3020, 'Fourth': 0x3030}}
        response = syntax.requests.Response()
        response.status_code = 404
        self.error = syntax.requests.HTTPError(response=response)
        self.get = Mock(side_effect=self.error)
        self.detect = Mock(side_effect=lambda: {**self.target, 'version': VERSION, 'target': 'running'})
        self.store = syntax.OffsetStore(self.directory, get=self.get, detect=self.detect)
        self.addCleanup(self.store.close)
        self.processes = []

        def create(*args, **kwargs):
            process = Mock()
            process.identity = self.identity.copy()
            process.alive.return_value = True
            self.processes.append(process)
            return process

        self.factory = patch.object(syntax, 'AdvancedInjector', side_effect=create, create=True).start()
        self.paths = patch.object(syntax, 'running_roblox_paths', side_effect=lambda: copy.deepcopy(self.targets)).start()
        self.dumper = patch.object(syntax, 'EDumper').start()
        self.dumper.return_value.dump.side_effect = lambda hints: copy.deepcopy(self.document)
        self.addCleanup(patch.stopall)

    def test_missing_theo_offsets_dump_readonly_and_keep_automatic_selection(self):
        result = self.store.document()
        self.assertEqual(result, self.document)
        self.factory.assert_called_once()
        self.assertEqual(self.factory.call_args.args[0], 42)
        self.assertTrue(self.factory.call_args.kwargs['read_only'])
        logger = self.factory.call_args.args[1]
        self.assertIsNone(logger('Roblox base'))
        self.assertEqual(self.store.source, 'theo')
        self.assertEqual(self.store.snapshot()['source'], 'local')
        self.assertEqual(self.store.snapshot()['state'], 'ready')
        self.assertEqual(self.store.snapshot()['count'], 4)
        self.assertTrue((self.store.directory / 'latest.json').is_file())
        self.processes[0].close.assert_called_once_with()
        self.assertEqual(self.get.call_args.args[0], 'https://offsets.imtheo.lol/' + VERSION + '/fflags.hpp')

    def test_valid_theo_offsets_do_not_open_or_dump_a_process(self):
        self.get.side_effect = None
        self.get.return_value = Response()
        self.assertEqual(self.store.document()['source'], 'theo')
        self.factory.assert_not_called()
        self.dumper.assert_not_called()

    def test_running_process_appearing_bypasses_theo_failure_cooldown(self):
        self.targets = []
        with self.assertRaisesRegex(ValueError, 'Offsets unavailable'):
            self.store.document()
        self.factory.assert_not_called()
        self.targets = [self.target]
        self.assertEqual(self.store.document(), self.document)
        self.get.assert_called_once()

    def test_repeated_fallback_reuses_exact_dump_without_writes(self):
        self.store.document()
        revision = self.store.revision
        with patch.object(self.store, 'save_dump', side_effect=AssertionError('Repeated write')):
            self.assertEqual(self.store.document(self.identity), self.document)
        self.assertEqual(self.dumper.call_count, 1)
        self.assertEqual(self.store.revision, revision)
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(len(self.processes), 2)
        self.assertTrue(all(process.close.call_count == 1 for process in self.processes))

    def test_latest_dump_with_a_different_image_never_supplies_offsets(self):
        other = copy.deepcopy(self.document)
        other['identity']['timestamp'] += 1
        self.store.save_dump(other)
        self.assertEqual(self.store.document(), self.document)
        self.dumper.assert_called_once()

    def test_consumer_pid_selects_the_matching_running_client(self):
        self.targets.append({'pid': 43, 'path': 'C:/Roblox/' + VERSION + '/RobloxPlayerBeta.exe'})
        self.assertEqual(self.store.document(self.identity, process_id=43), self.document)
        self.factory.assert_called_once()
        self.assertEqual(self.factory.call_args.args[0], 43)

    def test_process_identity_mismatch_is_closed_without_dumping(self):
        for identity in ({**self.identity, 'timestamp': 124}, {**self.identity, 'version': NEXT_VERSION}):
            with self.subTest(identity=identity):
                self.store._dump_failures.clear()
                self.identity = identity
                with self.assertRaisesRegex(ValueError, 'Roblox version changed'):
                    self.store.document(self.document['identity'])
                self.processes[-1].close.assert_called_once_with()
        self.dumper.assert_not_called()
        self.assertFalse(self.store.directory.exists())

    def test_unrelated_builds_and_stale_pids_do_not_trigger_dump(self):
        for targets in ([], [{'pid': 42, 'path': 'C:/Roblox/' + NEXT_VERSION + '/RobloxPlayerBeta.exe'}],
            [self.target, {'pid': 43, 'path': 'C:/Roblox/RobloxPlayerBeta.exe'}]):
            with self.subTest(targets=targets):
                self.targets = targets
                with self.assertRaisesRegex(ValueError, 'Offsets unavailable'):
                    self.store.document()
        self.targets = [{**self.target, 'pid': 43}]
        with self.assertRaisesRegex(ValueError, 'Roblox version changed'):
            self.store.document()
        self.factory.assert_not_called()

    def test_process_change_during_dump_cannot_publish_a_result(self):
        def dump(hints):
            self.targets = [{'pid': 43, 'path': 'C:/Roblox/' + NEXT_VERSION + '/RobloxPlayerBeta.exe'}]
            return copy.deepcopy(self.document)

        self.dumper.return_value.dump.side_effect = dump
        with self.assertRaisesRegex(ValueError, 'Roblox version changed'):
            self.store.document()
        self.assertFalse(self.store.directory.exists())
        self.processes[0].close.assert_called_once_with()

    def test_dump_cancellation_does_not_publish_or_recreate_files(self):
        def dump(hints):
            self.store.cancel.set()
            return copy.deepcopy(self.document)

        self.dumper.return_value.dump.side_effect = dump
        with self.assertRaisesRegex(RuntimeError, 'Dump cancelled'):
            self.store.document()
        self.assertFalse(self.store.directory.exists())
        self.processes[0].close.assert_called_once_with()

    def test_invalid_dump_cannot_be_saved(self):
        self.document['identity']['timestamp'] += 1
        with self.assertRaisesRegex(ValueError, 'Offsets mismatch'):
            self.store.document()
        self.assertFalse(self.store.directory.exists())
        self.processes[0].close.assert_called_once_with()

    def test_dump_failures_are_throttled_and_explicit_refresh_retries(self):
        self.dumper.return_value.dump.side_effect = TimeoutError('Dump timed out')
        for attempt in range(2):
            with self.assertRaisesRegex(TimeoutError, 'Dump timed out'):
                self.store.document()
        self.dumper.assert_called_once()
        self.dumper.return_value.dump.side_effect = lambda hints: copy.deepcopy(self.document)
        self.assertEqual(self.store.document(force=True), self.document)
        self.assertEqual(self.dumper.call_count, 2)
        self.assertEqual(self.store.snapshot()['state'], 'ready')

    def test_manual_local_selection_does_not_start_automatic_dumping(self):
        self.store.set_source('local')
        with self.assertRaisesRegex(ValueError, 'Dump offsets first'):
            self.store.document()
        self.get.assert_not_called()
        self.factory.assert_not_called()

    def test_theo_recovery_replaces_automatic_local_source(self):
        catalog = syntax.OffsetCatalog(store=self.store)
        catalog.refresh()
        self.assertEqual(catalog.find('First')['rva'], '0x3000')
        self.get.side_effect = None
        self.get.return_value = Response()
        catalog._at -= 31
        self.store._failures[VERSION] = (syntax.time.monotonic() - 31, self.error)
        catalog.refresh()
        self.assertEqual(catalog.find('First')['rva'], '0x2000')
        self.assertEqual(self.store.snapshot()['source'], 'theo')

    def test_concurrent_requests_share_a_single_dump(self):
        started, release = threading.Event(), threading.Event()
        results, errors = [], []

        def dump(hints):
            started.set()
            if not release.wait(3):
                raise AssertionError('Dump not released')
            return copy.deepcopy(self.document)

        def run():
            try:
                results.append(self.store.document())
            except Exception as error:
                errors.append(error)

        self.dumper.return_value.dump.side_effect = dump
        workers = [threading.Thread(target=run) for index in range(2)]
        try:
            workers[0].start()
            self.assertTrue(started.wait(2))
            workers[1].start()
        finally:
            release.set()
            for worker in workers:
                if worker.ident is not None:
                    worker.join(3)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(results, [self.document, self.document])
        self.dumper.assert_called_once()

    def test_automatic_fallback_serializes_with_a_manual_dump(self):
        requested = threading.Event()
        result, errors = [], []

        def download(*args, **kwargs):
            requested.set()
            raise self.error

        def run():
            try:
                result.append(self.store.document())
            except Exception as error:
                errors.append(error)

        self.get.side_effect = download
        with self.store._dump_lock:
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(requested.wait(2))
            self.factory.assert_not_called()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, [self.document])
        self.dumper.assert_called_once()

    def test_background_resolution_is_silent_and_reports_source_in_settings_data(self):
        app = syntax.Api(self.directory, controller=Mock())
        self.addCleanup(app.shutdown)
        app.offset_store._detect = self.detect
        app.offset_store._get = self.get
        with patch.object(app.offset_store.cancel, 'wait', return_value=True):
            app._resolve_offsets()
        state = app.get_state()
        self.assertEqual(state['rows'], [])
        self.assertEqual(state['offsets']['state'], 'ready')
        self.assertEqual(state['offsets']['source'], 'local')
        self.assertEqual(state['settings']['offset_source'], 'theo')
        self.assertEqual(state['logs'], [])
        self.assertEqual(state['dump']['state'], 'idle')
        self.assertEqual(app.catalog.find('First')['rva'], '0x3000')
        app.controller.request_apply.assert_not_called()


if __name__ == '__main__':
    unittest.main()
