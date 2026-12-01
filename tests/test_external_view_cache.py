import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


class ExternalViewCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.now = 100.0
        clock = patch.object(syntax.time, 'time', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.manager = syntax.ExternalManager(self.directory, syntax.__file__)
        self.manager.settings.update(enabled=True, acknowledged=True)
        self.manager._running = Mock(return_value=True)
        self.manager.session = 'a' * 32
        self.manager.channel = syntax.ExternalUiChannel(self.directory, self.manager.session)
        self.path = self.manager.channel.directory / 'state.json'
        self.snapshot = {'state': 'ready', 'message': 'Roblox connected', 'version': 'version-1234567890abcdef',
            'players': [{'id': 17, 'display': 'Player'}], 'selected': 17, 'writes': True,
            'menu_open': False, 'explorer': {**syntax.empty_external_explorer(), 'items': [
                {'address': 65536, 'name': 'Workspace', 'class': 'Workspace'}]}}
        self.snapshot = json.loads(json.dumps(self.snapshot))
        self.publish()

    def publish(self, snapshot=None, **metadata):
        data = copy.deepcopy(self.snapshot if snapshot is None else snapshot)
        revision = hashlib.blake2b(json.dumps(data, sort_keys=True, allow_nan=False).encode(), digest_size=16).hexdigest()
        envelope = {'session': self.manager.channel.session, 'created': self.now, 'revision': revision, 'data': data}
        envelope.update(metadata)
        syntax.atomic_json(self.path, envelope, indent=None)
        return envelope

    def test_unchanged_view_skips_state_read_schema_build_and_full_serialization(self):
        first = self.manager.view()
        encode = syntax.json.dumps

        def small_only(value, *args, **kwargs):
            if isinstance(value, dict) and ('snapshot' in value or 'explorer' in value):
                raise AssertionError('Unchanged snapshot was serialized')
            return encode(value, *args, **kwargs)

        with patch.object(syntax, 'read_limited', side_effect=AssertionError('Unchanged state was read')), \
                patch.object(syntax, 'external_ui_schema', side_effect=AssertionError('Static schema rebuilt')), \
                patch.object(syntax.json, 'dumps', side_effect=small_only):
            for unused in range(5):
                result = self.manager.view(first['revision'])
                self.assertEqual(result, {'ok': True, 'revision': first['revision'], 'data': None})

    def test_cached_state_expires_on_every_request_without_file_changes(self):
        first = self.manager.view()
        self.now += 4.99
        self.assertIsNone(self.manager.view(first['revision'])['data'])
        self.now = 105.0
        with patch.object(syntax, 'read_limited', side_effect=AssertionError('Expired state was reread')):
            expired = self.manager.view(first['revision'])
        self.assertEqual(expired['data']['snapshot']['state'], 'waiting')
        self.assertFalse(expired['data']['snapshot']['writes'])
        self.assertNotEqual(expired['revision'], first['revision'])
        self.publish()
        resumed = self.manager.view(expired['revision'])
        self.assertEqual(resumed['data']['snapshot'], self.snapshot)

    def test_cached_state_rejects_clock_rollback(self):
        first = self.manager.view()
        self.now = 99.0
        result = self.manager.view(first['revision'])
        self.assertEqual(result['data']['snapshot']['state'], 'waiting')
        self.assertFalse(result['data']['snapshot']['writes'])

    def test_returned_schema_and_snapshot_cannot_poison_cache(self):
        first = self.manager.view()
        first['data']['snapshot']['players'][0]['display'] = 'Changed'
        first['data']['snapshot']['explorer']['items'].clear()
        first['data']['schema'][0]['controls'].clear()
        first['data']['settings']['esp']['enabled'] = False
        second = self.manager.view()
        self.assertEqual(second['revision'], first['revision'])
        self.assertEqual(second['data']['snapshot'], self.snapshot)
        self.assertTrue(second['data']['schema'][0]['controls'])
        self.assertTrue(second['data']['settings']['esp']['enabled'])
        direct = self.manager.channel.state()
        direct['players'].clear()
        self.assertEqual(self.manager.channel.state(), self.snapshot)

    def test_atomic_replacement_is_seen_even_when_size_and_mtime_are_preserved(self):
        first = self.manager.view()
        status = self.path.stat()
        changed = copy.deepcopy(self.snapshot)
        changed['players'][0]['display'] = 'Second'
        self.publish(changed)
        os.utime(self.path, ns=(status.st_atime_ns, status.st_mtime_ns))
        self.assertEqual(self.path.stat().st_size, status.st_size)
        second = self.manager.view(first['revision'])
        self.assertNotEqual(second['revision'], first['revision'])
        self.assertEqual(second['data']['snapshot']['players'][0]['display'], 'Second')

    def test_reused_producer_revision_cannot_hide_a_changed_payload_or_version(self):
        first = self.manager.view()
        original = syntax.config_json(self.path.read_bytes())
        for field, value in (('version', 'version-0123456789abcdef'), ('writes', False)):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.snapshot)
                changed[field] = value
                self.publish(changed, revision=original['revision'])
                result = self.manager.view(first['revision'])
                self.assertEqual(result['data']['snapshot']['state'], 'waiting')
                self.assertFalse(result['data']['snapshot']['writes'])

    def test_invalid_revision_and_foreign_session_cannot_replace_current_snapshot(self):
        first = self.manager.view()
        for metadata in ({'revision': ''}, {'revision': 'g' * 32}, {'revision': ['a' * 32]},
            {'revision': '0' * 32}, {'session': 'b' * 32}, {'created': 106.0}, {'created': True}, {'created': 10 ** 1000}):
            with self.subTest(metadata=metadata):
                self.publish(**metadata)
                result = self.manager.view(first['revision'])
                self.assertEqual(result['data']['snapshot']['state'], 'waiting')
                self.assertEqual(result['data']['snapshot']['players'], [])

    def test_session_and_source_path_changes_invalidate_equal_content(self):
        first = self.manager.view()
        self.manager.channel.session = 'b' * 32
        foreign = self.manager.view(first['revision'])
        self.assertEqual(foreign['data']['snapshot']['state'], 'waiting')
        self.publish()
        new_session = self.manager.view(first['revision'])
        self.assertNotEqual(new_session['revision'], first['revision'])
        self.assertEqual(new_session['data']['snapshot'], self.snapshot)
        other = self.directory / 'other'
        self.manager.channel = syntax.ExternalUiChannel(other, 'b' * 32)
        self.path = self.manager.channel.directory / 'state.json'
        self.publish()
        new_source = self.manager.view(new_session['revision'])
        self.assertNotEqual(new_source['revision'], new_session['revision'])
        self.assertEqual(new_source['data']['snapshot'], self.snapshot)

    def test_runtime_session_change_cannot_reuse_previous_channel_cache(self):
        del self.manager._running
        runtime = {'pid': 12, 'session': 'a' * 32, 'standalone': True, 'build_id': syntax.APP_BUILD_ID}
        with patch.object(syntax, 'external_runtime', side_effect=lambda directory: runtime.copy()):
            first = self.manager.view()
            runtime['session'] = 'b' * 32
            second = self.manager.view(first['revision'])
            self.assertEqual(self.manager.channel.session, 'b' * 32)
            self.assertEqual(second['data']['snapshot']['state'], 'waiting')
            self.assertFalse(second['data']['snapshot']['players'])
            self.publish()
            third = self.manager.view(second['revision'])
            self.assertEqual(third['data']['snapshot'], self.snapshot)

    def test_settings_changes_invalidate_view_while_state_file_stays_cached(self):
        first = self.manager.view()
        external = syntax.ExternalSettings(self.directory)
        external.update(esp={'names': False})
        read = syntax.read_limited
        paths = []

        def record(path, limit):
            paths.append(Path(path))
            return read(path, limit)

        with patch.object(syntax, 'read_limited', side_effect=record):
            second = self.manager.view(first['revision'])
        self.assertNotEqual(first['revision'], second['revision'])
        self.assertFalse(second['data']['settings']['esp']['names'])
        self.assertNotIn(self.path, paths)
        self.assertIsNone(self.manager.view(second['revision'])['data'])

    def test_state_change_during_read_retries_the_atomic_replacement(self):
        read = syntax.read_limited
        old = self.path.read_bytes()
        changed = copy.deepcopy(self.snapshot)
        changed['players'][0]['display'] = 'Second'
        replaced = False

        def replace(path, limit):
            nonlocal replaced
            if Path(path) == self.path and not replaced:
                replaced = True
                self.publish(changed)
                return old
            return read(path, limit)

        with patch.object(syntax, 'read_limited', side_effect=replace):
            result = self.manager.view()
        self.assertTrue(replaced)
        self.assertEqual(result['data']['snapshot']['players'][0]['display'], 'Second')

    def test_deleted_or_malformed_files_drop_previously_cached_players(self):
        first = self.manager.view()
        for content in (None, '[1,2,3]', '{', '{"revision":false}'):
            with self.subTest(content=content):
                if content is None:
                    self.path.unlink()
                else:
                    self.path.write_text(content, encoding='utf-8')
                result = self.manager.view(first['revision'])
                self.assertEqual(result['data']['snapshot']['state'], 'waiting')
                self.assertFalse(result['data']['snapshot']['players'])

    def test_deep_valid_state_and_parser_limit_fail_closed_and_recover(self):
        first = self.manager.view()
        wrapper = SimpleNamespace(external=self.manager)
        for depth in (600, sys.getrecursionlimit() + 100):
            with self.subTest(depth=depth):
                body = b'{"deep": ' + b'{"a": ' * depth + b'0' + b'}' * depth + b'}'
                if depth == 600:
                    parsed = json.loads(body)
                    self.assertEqual(json.dumps(parsed, sort_keys=True).encode(), body)
                key = hashlib.blake2b(body, digest_size=16).hexdigest()
                envelope = json.dumps({'session': self.manager.session, 'created': self.now, 'revision': key})[:-1]
                self.path.write_bytes(envelope.encode() + b', "data": ' + body + b'}')
                self.assertEqual(self.manager.channel.state()['state'], 'waiting')
                result = syntax.Api.get_external_view(wrapper, first['revision'])
                self.assertTrue(result['ok'])
                self.assertEqual(result['data']['snapshot']['state'], 'waiting')
                self.assertFalse(result['data']['snapshot']['writes'])
                self.assertFalse(result['data']['snapshot']['players'])
                self.assertNotEqual(result['revision'], first['revision'])
                self.assertIsNone(self.manager.channel.received_state)
                self.assertIsNone(self.manager.view(result['revision'])['data'])
                self.publish()
                recovered = self.manager.view(result['revision'])
                self.assertEqual(recovered['revision'], first['revision'])
                self.assertEqual(recovered['data']['snapshot'], self.snapshot)

    def test_serialization_and_response_decode_recursion_use_waiting_revision(self):
        original_encode = json.dumps

        def encode(value, *args, **kwargs):
            if value == self.snapshot:
                raise RecursionError('Fixture serialization recursion')
            return original_encode(value, *args, **kwargs)

        with patch.object(syntax.json, 'dumps', side_effect=encode):
            waiting = self.manager.view()
        self.assertEqual(waiting['data']['snapshot']['state'], 'waiting')
        first = self.manager.view(waiting['revision'])
        original_decode = json.loads
        body = self.manager.channel.received_state['body']

        def decode(value, *args, **kwargs):
            if value == body:
                raise RecursionError('Fixture response recursion')
            return original_decode(value, *args, **kwargs)

        with patch.object(syntax.json, 'loads', side_effect=decode):
            result = self.manager.view()
            self.assertEqual(result['revision'], waiting['revision'])
            self.assertEqual(result['data']['snapshot']['state'], 'waiting')
            self.assertIsNone(self.manager.view(waiting['revision'])['data'])
            self.assertEqual(self.manager.channel.state()['state'], 'waiting')

    def test_response_body_stays_paired_with_revision_during_concurrent_state_read(self):
        first = self.manager.view()
        old_body = self.manager.channel.received_state['body']
        changed = copy.deepcopy(self.snapshot)
        changed['players'][0]['display'] = 'Second'
        original_decode = json.loads
        advanced = False

        def decode(value, *args, **kwargs):
            nonlocal advanced
            if value == old_body and not advanced:
                advanced = True
                self.publish(changed)
                self.assertEqual(self.manager.channel.state(), changed)
            return original_decode(value, *args, **kwargs)

        with patch.object(syntax.json, 'loads', side_effect=decode):
            result = self.manager.view()
        self.assertTrue(advanced)
        self.assertEqual(result['revision'], first['revision'])
        self.assertEqual(result['data']['snapshot'], self.snapshot)
        next_result = self.manager.view(result['revision'])
        self.assertNotEqual(next_result['revision'], result['revision'])
        self.assertEqual(next_result['data']['snapshot'], changed)

    def test_large_flat_explorer_uses_decoded_independent_responses(self):
        snapshot = copy.deepcopy(self.snapshot)
        snapshot['explorer']['items'] = [{'address': 65536 + index * 256, 'name': 'Part' + str(index),
            'depth': 1, 'class': 'Part', 'expanded': False} for index in range(16384)]
        self.publish(snapshot)
        original_copy = copy.deepcopy

        def small_copy(value, *args, **kwargs):
            if isinstance(value, dict) and 'explorer' in value:
                raise AssertionError('Large snapshot was deepcopied')
            return original_copy(value, *args, **kwargs)

        with patch.object(syntax.copy, 'deepcopy', side_effect=small_copy):
            first = self.manager.view()
            second = self.manager.view()
        self.assertEqual(first['data']['snapshot'], snapshot)
        self.assertEqual(second['revision'], first['revision'])
        first['data']['snapshot']['explorer']['items'][0]['name'] = 'Changed'
        self.assertEqual(second['data']['snapshot']['explorer']['items'][0]['name'], 'Part0')


class ExternalStatusChecksTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.manager = syntax.ExternalManager(temporary.name, syntax.__file__)

    def test_ordinary_status_calls_check_runtime_once(self):
        with patch.object(syntax, 'external_runtime', return_value={}) as runtime:
            for unused in range(100):
                self.assertFalse(self.manager.status()['running'])
        self.assertEqual(runtime.call_count, 100)

    def test_restart_attempt_rechecks_running_and_preserves_failure_cooldown(self):
        self.manager.active = True
        self.manager.settings.update(enabled=True, acknowledged=True)
        self.manager.supported = Mock(return_value=True)
        with patch.object(self.manager, '_running', side_effect=[False, True]) as running, \
                patch.object(self.manager, '_start_child', return_value=True) as start:
            self.assertTrue(self.manager.status()['running'])
        self.assertEqual(running.call_count, 2)
        start.assert_called_once_with()
        with patch.object(self.manager, '_running', return_value=False) as running, \
                patch.object(self.manager, '_start_child', side_effect=OSError('Unavailable')) as start:
            self.assertFalse(self.manager.status()['running'])
            self.assertFalse(self.manager.status()['running'])
        self.assertEqual(running.call_count, 3)
        start.assert_called_once_with()

    def test_status_still_requires_matching_session_and_recent_metadata(self):
        self.manager.session = 'a' * 32
        path = self.manager.settings.path.parent / 'status.json'
        with patch.object(self.manager, '_running', return_value=True), \
                patch.object(syntax.time, 'time', return_value=100.0):
            for session, created in (('b' * 32, 100), ('a' * 32, 94)):
                syntax.atomic_json(path, {'session': session, 'created': created, 'pid': 12, 'players': 19})
                self.assertEqual(self.manager.status()['players'], 0)
            syntax.atomic_json(path, {'session': 'a' * 32, 'created': 100, 'pid': 12, 'players': 19})
            self.assertEqual(self.manager.status()['players'], 19)


if __name__ == '__main__':
    unittest.main()
