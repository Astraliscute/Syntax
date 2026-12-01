import ast
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


class Response:
    def __init__(self, document):
        self.content = json.dumps(document).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, size):
        yield self.content


class CatalogDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = syntax.Api(self.temp.name, controller=Mock())
        self.addCleanup(self.app.shutdown)
        store = types.SimpleNamespace(revision=1, document=lambda **kwargs: {
            'flags': {'First': 0x2000, 'Second': 0x3000, 'Zero': 0x4000, 'Text': 0x5000}})
        self.app.catalog = syntax.OffsetCatalog(store=store)
        self.get = self.app.flag_defaults.get = Mock(return_value=Response({
            'DFIntFirst': 35, 'FFlagOnlyInValues': True, 'FFlagZero': False, 'FStringText': ''}))

    def test_offsets_determine_membership_and_defaults_use_tracker(self):
        self.app.add_flag('DFIntFirst', '999')
        result = self.app.get_catalog()
        self.assertTrue(result['ok'], result)
        entries = {item['clean']: item for item in result['items']}
        self.assertEqual(set(entries), {'First', 'Second', 'Zero', 'Text'})
        self.assertEqual(entries['First']['value'], '35')
        self.assertEqual(entries['First']['rva'], '0x2000')
        self.assertEqual(entries['Second']['value'], '***')
        self.assertEqual(entries['Zero']['value'], 'false')
        self.assertEqual(entries['Text']['value'], '')
        self.get.assert_called_once()
        self.assertEqual(self.get.call_args.args[0], syntax.FLAG_VALUES_URL)

    def test_missing_values_never_hide_offset_entries(self):
        self.get.side_effect = syntax.requests.ConnectionError('offline')
        result = self.app.get_catalog()
        self.assertTrue(result['ok'], result)
        self.assertEqual(len(result['items']), 4)
        self.assertTrue(all(item['value'] == '***' for item in result['items']))
        self.assertEqual(result['values_error'], 'Default values unavailable')

    def test_add_uses_default_and_rejects_values_only_flags(self):
        self.assertTrue(self.app.add_catalog_flag('First')['ok'])
        self.assertEqual(self.app.rows[0]['name'], 'DFIntFirst')
        self.assertEqual(self.app.rows[0]['value'], '35')
        self.assertFalse(self.app.add_catalog_flag('OnlyInValues')['ok'])
        self.assertTrue(self.app.add_catalog_flag('Second')['ok'])
        self.assertNotEqual(self.app.rows[0]['value'], '***')

    def test_defaults_cache_recovers_offline_and_refresh_is_bounded(self):
        self.app.get_catalog()
        defaults = syntax.FlagDefaults(self.temp.name, get=Mock(side_effect=OSError('offline')))
        defaults.load()
        self.assertEqual(defaults.find('First'), ('DFIntFirst', '35'))
        defaults.load()
        defaults.get.assert_called_once()
        defaults.load(force=True)
        self.assertEqual(defaults.get.call_count, 2)

    def test_exact_prefixed_names_do_not_join_another_flag_type(self):
        self.app.flag_defaults.load()
        self.assertIsNone(self.app.flag_defaults.find('FFlagFirst'))
        self.assertEqual(self.app.flag_defaults.find('DFIntFirst'), ('DFIntFirst', '35'))

    def test_ambiguous_suffix_requires_an_exact_prefix(self):
        self.get.return_value = Response({'FFlagSame': True, 'FIntSame': 4})
        self.app.flag_defaults.load()
        self.assertIsNone(self.app.flag_defaults.find('Same'))
        self.assertEqual(self.app.flag_defaults.find('Same', 'FInt'), ('FIntSame', '4'))


class UninjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(Path(syntax.__file__).read_text())
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'run_tests')
        nodes = [node for node in function.body if getattr(node, 'name', '') in ('FakeInjector', 'FakeManager', 'fake_engine')]
        cls.fixtures = {**vars(syntax), 'syntax': syntax, 'types': types}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), syntax.__file__, 'exec'), cls.fixtures)

    def setUp(self):
        self.pids = [123]
        self.worker = syntax.LockFController(Mock(), self.fixtures['fake_engine'](self.pids), platform='win32')
        self.addCleanup(self.worker._disconnect, restore=True)

    def apply(self, source='{"DFIntFirst":"50","DFIntSecond":"60"}'):
        self.worker.set_flags(syntax.parse_flags(source))
        self.worker._tick()
        return self.worker._manager.injector

    def test_restores_all_original_values_and_stays_suspended(self):
        injector = self.apply()
        self.worker.request_uninject()
        self.worker._tick()
        self.assertEqual(injector.values, {4096: '10', 8192: '20'})
        self.assertFalse(injector.is_attached)
        self.assertEqual(self.worker.snapshot()['state'], 'un-injected')
        for index in range(5):
            self.worker._tick()
        self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"75"}'))
        self.worker.refresh()
        self.worker.set_LockF(True)
        self.worker._tick()
        self.assertIsNone(self.worker._manager)
        self.worker.request_apply()
        self.worker._tick()
        self.assertEqual(self.worker._manager.injector.values[4096], '75')

    def test_failed_restore_retains_ownership_for_retry(self):
        injector = self.apply()
        with patch.object(injector, 'write_flag_at_address', return_value=(False, 'denied')):
            self.worker.request_uninject()
            self.worker._tick()
        self.assertEqual(self.worker.snapshot()['state'], 'restore-failed')
        self.assertEqual(self.worker.snapshot()['remaining'], 2)
        self.assertTrue(injector.is_attached)
        self.assertEqual(len(self.worker._originals), 2)
        with self.assertRaisesRegex(RuntimeError, 'Restore remaining'):
            self.worker.request_apply()
        self.worker.request_uninject()
        self.worker._tick()
        self.assertEqual(self.worker.snapshot()['state'], 'un-injected')
        self.assertEqual(injector.values[4096], '10')

    def test_verifies_restoration_instead_of_trusting_write_success(self):
        injector = self.apply()
        with patch.object(injector, 'write_flag_at_address', return_value=(True, 'OK')):
            self.worker.request_uninject()
            self.worker._tick()
        self.assertEqual(self.worker.snapshot()['state'], 'restore-failed')
        self.assertEqual(len(self.worker._originals), 2)

    def test_concurrent_external_value_is_not_overwritten(self):
        injector = self.apply()
        injector.values[4096] = '77'
        self.worker.request_uninject()
        self.worker._tick()
        self.assertEqual(injector.values[4096], '77')
        self.assertEqual(injector.values[8192], '20')
        self.assertEqual(self.worker.snapshot()['remaining'], 1)

    def test_uninject_interrupts_batch_and_cancels_queued_apply(self):
        injector_class = self.fixtures['FakeInjector']
        write = injector_class.write_flag_at_address

        def interrupt(injector, kind, address, value):
            result = write(injector, kind, address, value)
            if value == '50':
                self.worker.request_uninject()
            return result

        with patch.object(injector_class, 'write_flag_at_address', interrupt):
            injector = self.apply()
            self.worker._tick()
        self.assertEqual(injector.writes, [(4096, '50'), (4096, '10')])
        self.assertEqual(self.worker._pending_apply, 0)
        self.assertIsNone(self.worker._manager)

    def test_uninject_with_no_client_and_explicit_reapply(self):
        self.pids.clear()
        self.worker.request_apply()
        self.worker.request_uninject()
        with self.assertRaisesRegex(RuntimeError, 'in progress'):
            self.worker.request_apply()
        self.worker._tick()
        self.pids.append(123)
        self.worker._tick()
        self.assertIsNone(self.worker._manager)
        self.assertEqual(self.worker.snapshot()['state'], 'un-injected')


class ProgramOnlyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = syntax.Api(self.temp.name, controller=Mock())
        self.addCleanup(self.app.shutdown)

    def test_single_runtime_source_and_no_ingame_menu(self):
        self.assertEqual(syntax.SOURCES, ('main.py',))
        self.assertEqual([path.name for path in syntax.ROOT.glob('*.py')], ['main.py'])
        self.assertFalse(hasattr(self.app, 'in_game'))
        self.assertNotIn('in_game_ui', self.app.settings.preferences())
        self.assertFalse(self.app.external_command('menu', {'visible': True})['ok'])

    def test_main_bridge_queues_uninject_without_changing_saved_flags(self):
        self.app.add_flag('DFIntSaved', '9')
        bridge = syntax.UiBridge(self.app)
        self.assertEqual(bridge.uninject_flags(), {'ok': True, 'queued': True})
        self.app.controller.request_uninject.assert_called_once()
        self.assertEqual(self.app.rows[0]['value'], '9')

    def test_global_sequence_works_without_any_game_menu_or_focus(self):
        sequence = 'control|s|y|n|t|a|x|h|a|x|enter'
        self.assertEqual(hashlib.sha256(sequence.encode()).hexdigest(), syntax.SYNENTER_HASH)
        self.app.window = Mock()
        self.app.window.events.loaded.is_set.return_value = True
        self.app.window_active = False
        keys = Mock(take=Mock(return_value=sequence), disabled=False)
        keys.shutdown.side_effect = lambda: setattr(keys, 'disabled', True)
        stop = Mock(wait=Mock(side_effect=[False, False, True]))
        with patch.object(self.app.unlock_service, 'stop', stop), patch.object(self.app.unlock_service, 'unlock_input', keys):
            self.app.unlock_service._listen()
        self.assertTrue(self.app.settings.preferences()['synenter'])
        self.assertFalse(self.app.settings.get('external_enabled'))
        keys.listen.assert_called_once()
        keys.shutdown.assert_called_once()
        keys.close.assert_called_once()


class BrowserPreviewContractTests(unittest.TestCase):
    def test_standalone_controls_match_native_defaults_and_schema(self):
        html = (syntax.ROOT / 'ui.html').read_text(encoding='utf-8')
        decoder = json.JSONDecoder()
        defaults = decoder.raw_decode(html.split('const BROWSER_EXTERNAL_DEFAULTS = ', 1)[1])[0]
        schema = decoder.raw_decode(html.split('const BROWSER_EXTERNAL_SCHEMA = ', 1)[1])[0]
        self.assertEqual(defaults, syntax.default_external_settings())
        self.assertEqual(schema, [group for group in syntax.external_ui_schema() if group['tab'] != 'settings'])


if __name__ == '__main__':
    unittest.main()
