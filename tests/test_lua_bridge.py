import copy
import math
from pathlib import Path
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import main as syntax
from test_external_loading import FIXTURES


JOB = 'a' * 32
SESSION = 'b' * 32


def request(op='root', **values):
    return syntax.validate_lua_call({'job': JOB, 'op': op,
        'key': 'game' if op == 'root' else '', 'request': syntax.uuid.uuid4().hex,
        'expires': syntax.time.time() + 30, **values}, internal=True)


class LuaValidationTests(unittest.TestCase):
    def test_supported_operations_normalize_optional_fields(self):
        for op in ('root', 'get', 'set', 'children', 'find', 'service', 'parent', 'release'):
            with self.subTest(op=op):
                original = {'job': JOB, 'op': op}
                result = syntax.validate_lua_call(original)
                self.assertEqual(result, {**original, 'ref': 0, 'key': '', 'args': []})
                self.assertEqual(original, {'job': JOB, 'op': op})

    def test_invalid_envelopes_and_unknown_fields_are_rejected(self):
        for value in (None, [], True, 'root', {}, {'job': JOB},
            {'job': JOB, 'op': 'root', 'address': 2162688},
            {'job': JOB, 'op': 'root', 'request': 'c' * 32},
            {'job': JOB, 'op': 'root', 'expires': 10}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                syntax.validate_lua_call(value)

    def test_jobs_and_operations_are_strict(self):
        for value in (None, True, 1, '', 'A' * 32, 'a' * 31, 'a' * 33, '../job'):
            with self.subTest(job=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': value, 'op': 'root'})
        for value in (None, True, 1, 'Root', 'evaluate', 'write_memory', []):
            with self.subTest(op=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': JOB, 'op': value})

    def test_references_reject_booleans_addresses_and_overflow(self):
        for value in (True, False, 1.0, -1, 4097, 2162688, 10 ** 400, math.nan):
            with self.subTest(ref=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': JOB, 'op': 'get', 'ref': value})
        for value in (0, 4096):
            self.assertEqual(syntax.validate_lua_call({'job': JOB, 'op': 'get', 'ref': value})['ref'], value)

    def test_keys_and_arguments_are_bounded(self):
        for value in (None, True, 1, 'x' * 161):
            with self.subTest(key=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': JOB, 'op': 'get', 'key': value})
        for value in (None, True, (), '', [1, 2, 3, 4]):
            with self.subTest(args=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': JOB, 'op': 'set', 'args': value})
        valid = syntax.validate_lua_call({'job': JOB, 'op': 'set', 'key': 'x' * 160,
            'args': [None, False, 'x' * 160]})
        self.assertEqual(valid['args'], [None, False, 'x' * 160])

    def test_nonfinite_huge_and_structured_arguments_are_rejected(self):
        for value in (math.nan, math.inf, -math.inf, 10 ** 400, -(10 ** 400),
            1e15 + 1, 'x' * 161, {}, [], b'fixture'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({'job': JOB, 'op': 'set', 'args': [value]})
        self.assertEqual(syntax.validate_lua_call({'job': JOB, 'op': 'set',
            'args': [-1e15, 1e15, True]})['args'], [-1e15, 1e15, True])

    def test_internal_request_ids_and_deadlines_are_validated(self):
        values = request()
        for value in (None, True, 'A' * 32, 'a' * 31, '../request'):
            with self.subTest(request=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({**values, 'request': value}, internal=True)
        for value in (None, True, '10', math.nan, math.inf, -math.inf, 10 ** 400):
            with self.subTest(expires=value), self.assertRaises(ValueError):
                syntax.validate_lua_call({**values, 'expires': value}, internal=True)
        with self.assertRaises(ValueError):
            syntax.validate_lua_call({**values, 'unexpected': True}, internal=True)


class LuaFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ('windows_api', 'external_windows_api', 'foreground_process'):
            item = patch.object(syntax, name, side_effect=AssertionError('Native access forbidden'))
            item.start()
            self.addCleanup(item.stop)
        config = syntax.default_external_settings()
        config['world']['writes'] = True
        self.engine, self.process, self.controller = FIXTURES['external_fixture_engine'](self.root, config=config)
        self.engine.session = SESSION
        self.addCleanup(self.engine.shutdown)
        self.engine.tick(100.0)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.bridge = self.engine.lua_bridge

    def invoke(self, op='root', snapshot=None, context=None, settings=None, **values):
        return self.bridge.call(self.engine, self.engine.snapshot() if snapshot is None else snapshot,
            self.engine.context if context is None else context,
            self.engine.config if settings is None else settings, request(op, **values))

    def workspace(self):
        return self.invoke(key='workspace')

    def wall(self):
        return self.invoke('find', ref=self.workspace()['ref'], key='Wall')

    def humanoid(self):
        players = self.invoke('service', ref=self.invoke()['ref'], key='Players')
        local = self.invoke('get', ref=players['ref'], key='LocalPlayer')
        character = self.invoke('get', ref=local['ref'], key='Character')
        return self.invoke('find', ref=character['ref'], key='Humanoid')

    def reply(self, values):
        path = self.root / 'external' / 'interface' / 'lua' / (values['request'] + '.json')
        self.assertTrue(path.is_file())
        reply = syntax.config_json(path.read_bytes())
        self.assertEqual(reply['session'], SESSION)
        self.assertEqual(reply['request'], values['request'])
        self.assertIsInstance(reply['created'], (int, float))
        return reply['result']

    def tiny_children(self, count):
        template = self.process.instance('Folder', 'Fixture')
        name = self.engine.memory.field(template, 'Instance', 'NameContainer')
        children = []
        for unused in range(count):
            address = self.process.allocate(128)
            self.process.set(address + self.process.offset('Instance', 'ClassDescriptor'),
                self.process.descriptors['Folder'])
            self.process.set(address + self.process.offset('Instance', 'NameContainer'), name)
            children.append(address)
        self.process.children(self.process.workspace, children)
        return children


class LuaTypedBridgeTests(LuaFixture):
    def test_roots_services_and_ids_return_typed_opaque_references(self):
        game = self.invoke()
        self.assertEqual(set(game), {'kind', 'ref', 'name', 'class'})
        self.assertEqual((game['kind'], game['name'], game['class']), ('instance', 'Ugc', 'DataModel'))
        self.assertIs(type(game['ref']), int)
        self.assertLessEqual(game['ref'], 4096)
        self.assertNotEqual(game['ref'], self.process.datamodel)
        workspace = self.invoke('service', ref=game['ref'], key='Workspace')
        self.assertEqual(workspace, self.workspace())
        self.assertEqual(workspace, self.invoke('get', ref=game['ref'], key='Workspace'))
        self.assertEqual(self.invoke('get', ref=game['ref'], key='PlaceId'), 1234)
        self.assertEqual(self.invoke('get', ref=game['ref'], key='GameId'), 4321)
        with self.assertRaises(ValueError):
            self.invoke('service', ref=workspace['ref'], key='Players')
        with self.assertRaises(ValueError):
            self.invoke('service', ref=game['ref'], key='MissingService')
        with self.assertRaises(ValueError):
            self.invoke(key='arbitrary')

    def test_children_search_parent_and_child_property_follow_real_tree(self):
        workspace = self.workspace()
        children = self.invoke('children', ref=workspace['ref'])
        self.assertEqual({item['name'] for item in children},
            {'Camera', 'LocalUser', 'EnemyUser', 'FriendUser', 'Wall'})
        wall = self.invoke('find', ref=workspace['ref'], key='Wall')
        self.assertEqual(wall, self.invoke('get', ref=workspace['ref'], key='Wall'))
        self.assertEqual(self.invoke('parent', ref=wall['ref']), workspace)
        self.assertIsNone(self.invoke('parent', ref=self.invoke()['ref']))
        self.assertIsNone(self.invoke('find', ref=workspace['ref'], key='Head'))
        head = self.invoke('find', ref=workspace['ref'], key='Head', args=[True])
        self.assertEqual((head['name'], head['class']), ('Head', 'Part'))
        self.assertIsNone(self.invoke('find', ref=workspace['ref'], key='Missing', args=[True]))
        self.assertEqual(self.process.writes, [])

    def test_scalar_vector_color_boolean_and_instance_properties_are_typed(self):
        wall = self.wall()
        for key, expected in (('Name', 'Wall'), ('ClassName', 'Part'), ('CanCollide', True),
            ('Position', {'kind': 'vector3', 'value': [1., 0., 5.]}),
            ('Velocity', {'kind': 'vector3', 'value': [2., 0., 0.]})):
            self.assertEqual(self.invoke('get', ref=wall['ref'], key=key), expected)
        lighting = self.invoke('service', ref=self.invoke()['ref'], key='Lighting')
        self.assertEqual(self.invoke('get', ref=lighting['ref'], key='Ambient'),
            {'kind': 'color3', 'value': [.25, .25, .25]})
        self.assertIs(self.invoke('get', ref=lighting['ref'], key='GlobalShadows'), True)
        camera = self.invoke('get', ref=self.workspace()['ref'], key='CurrentCamera')
        self.assertAlmostEqual(self.invoke('get', ref=camera['ref'], key='FieldOfView'), 70., places=4)
        self.assertEqual(self.invoke('get', ref=self.humanoid()['ref'], key='WalkSpeed'), 16.)
        with self.assertRaises(ValueError):
            self.invoke('get', ref=wall['ref'], key='UnsupportedProperty')

    def test_writes_convert_units_preserve_flags_and_read_back(self):
        humanoid = self.humanoid()
        self.assertTrue(self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[42.5]))
        self.assertEqual(self.process.read(self.process.local_humanoid
            + self.process.offset('Humanoid', 'Walkspeed'), 4), struct.pack('<f', 42.5))
        wall = self.wall()
        self.assertTrue(self.invoke('set', ref=wall['ref'], key='Position', args=[7., 8., 9.]))
        self.assertEqual(self.invoke('get', ref=wall['ref'], key='Position'),
            {'kind': 'vector3', 'value': [7., 8., 9.]})
        self.invoke('set', ref=wall['ref'], key='CanCollide', args=[False])
        primitive = self.engine.memory.field(self.process.wall, 'BasePart', 'Primitive')
        self.assertEqual(self.process.read(primitive + self.process.offset('Primitive', 'Flags'), 1), bytes([32]))
        self.assertIs(self.invoke('get', ref=wall['ref'], key='CanCollide'), False)
        camera = self.invoke('get', ref=self.workspace()['ref'], key='CurrentCamera')
        self.invoke('set', ref=camera['ref'], key='FieldOfView', args=[85.])
        self.assertAlmostEqual(self.engine.memory.field(self.process.camera, 'Camera', 'FieldOfView', 'f'),
            math.radians(85.), places=5)
        lighting = self.invoke('service', ref=self.invoke()['ref'], key='Lighting')
        self.invoke('set', ref=lighting['ref'], key='ClockTime', args=[18.25])
        self.assertEqual(self.engine.memory.field(self.process.lighting, 'Lighting', 'ClockTime', 'q'),
            65700000000)
        self.assertEqual(self.invoke('get', ref=lighting['ref'], key='ClockTime'), 18.25)
        self.invoke('set', ref=lighting['ref'], key='GlobalShadows', args=[False])
        self.assertIs(self.invoke('get', ref=lighting['ref'], key='GlobalShadows'), False)
        self.invoke('set', ref=lighting['ref'], key='Ambient', args=[.5, .75, 1.])
        self.assertEqual(self.invoke('get', ref=lighting['ref'], key='Ambient'),
            {'kind': 'color3', 'value': [.5, .75, 1.]})

    def test_camera_subject_accepts_known_instance_only(self):
        camera = self.invoke('get', ref=self.workspace()['ref'], key='CurrentCamera')
        enemy = self.invoke('find', ref=self.workspace()['ref'], key='EnemyUser')
        humanoid = self.invoke('find', ref=enemy['ref'], key='Humanoid')
        self.invoke('set', ref=camera['ref'], key='CameraSubject', args=[humanoid['ref']])
        self.assertEqual(self.engine.memory.field(self.process.camera, 'Camera', 'CameraSubject'),
            self.process.enemy_humanoid)
        self.assertEqual(self.invoke('get', ref=camera['ref'], key='CameraSubject'), humanoid)
        before = list(self.process.writes)
        for value in (self.process.local_humanoid, 4096, True, self.wall()['ref']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.invoke('set', ref=camera['ref'], key='CameraSubject', args=[value])
        self.assertEqual(self.process.writes, before)

    def test_camera_subject_queued_assignment_and_released_references(self):
        camera = self.invoke('get', ref=self.workspace()['ref'], key='CurrentCamera')
        enemy = self.invoke('find', ref=self.workspace()['ref'], key='EnemyUser')
        humanoid = self.invoke('find', ref=enemy['ref'], key='Humanoid')
        values = request('set', ref=camera['ref'], key='CameraSubject', args=[humanoid['ref']])
        self.engine.command('lua_call', **values)
        self.engine.tick(101.)
        self.assertEqual(self.reply(values), {'ok': True, 'value': True})
        self.assertEqual(self.engine.memory.field(self.process.camera, 'Camera', 'CameraSubject'),
            self.process.enemy_humanoid)
        self.assertEqual(self.invoke('get', ref=camera['ref'], key='CameraSubject'), humanoid)

        self.invoke('release')
        before = list(self.process.writes)
        stale = request('set', ref=camera['ref'], key='CameraSubject', args=[humanoid['ref']])
        self.engine.command('lua_call', **stale)
        self.engine.tick(102.)
        reply = self.reply(stale)
        self.assertFalse(reply['ok'])
        self.assertIn('reference expired', reply['error'])
        self.assertEqual(self.process.writes, before)

    def test_camera_subject_reference_is_resolved_in_request_job(self):
        humanoid = self.humanoid()
        foreign = 'c' * 32
        workspace = self.invoke(key='workspace', job=foreign)
        camera = self.invoke('get', ref=workspace['ref'], key='CurrentCamera', job=foreign)
        self.assertNotIn(humanoid['ref'], self.bridge.jobs[foreign]['refs'])
        with self.assertRaisesRegex(ValueError, 'Instance value required'):
            self.invoke('set', ref=camera['ref'], key='CameraSubject', args=[humanoid['ref']], job=foreign)
        self.assertEqual(self.process.writes, [])

    def test_other_instance_link_properties_remain_read_only(self):
        workspace = self.workspace()
        humanoid = self.humanoid()
        character = self.invoke('parent', ref=humanoid['ref'])
        wall = self.wall()
        for ref, key in ((workspace['ref'], 'CurrentCamera'), (character['ref'], 'PrimaryPart'),
            (humanoid['ref'], 'RootPart'), (wall['ref'], 'CameraSubject')):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'Unsupported Lua property'):
                self.invoke('set', ref=ref, key=key, args=[humanoid['ref']])
        self.assertEqual(self.process.writes, [])

    def test_invalid_write_types_and_ranges_never_touch_memory(self):
        humanoid = self.humanoid()
        wall = self.wall()
        for ref, key, args in ((humanoid['ref'], 'WalkSpeed', []),
            (humanoid['ref'], 'WalkSpeed', [0]), (humanoid['ref'], 'WalkSpeed', [251]),
            (humanoid['ref'], 'WalkSpeed', ['40']), (humanoid['ref'], 'Health', [10]),
            (wall['ref'], 'Size', [-1., 2., 3.]), (wall['ref'], 'Position', [1., 2.]),
            (wall['ref'], 'CanCollide', [1]), (wall['ref'], 'Name', ['Renamed'])):
            with self.subTest(key=key, args=args), self.assertRaises(ValueError):
                self.invoke('set', ref=ref, key=key, args=args)
        self.assertEqual(self.process.writes, [])

    def test_numeric_properties_reject_boolean_values(self):
        humanoid = self.humanoid()
        wall = self.wall()
        for ref, key, args in ((humanoid['ref'], 'WalkSpeed', [True]),
            (wall['ref'], 'Position', [1., True, 2.])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.invoke('set', ref=ref, key=key, args=args)
        self.assertEqual(self.process.writes, [])

    def test_write_permission_focus_and_memory_gates_are_independent(self):
        humanoid = self.humanoid()
        settings = copy.deepcopy(self.engine.config)
        settings['world']['writes'] = False
        with self.assertRaises(ValueError):
            self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40], settings=settings)
        context = {**self.engine.context, 'focused': False, 'editing': False}
        with self.assertRaises(ValueError):
            self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40], context=context)
        self.engine.memory.enable_writes(False)
        with self.assertRaises(ValueError):
            self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
        self.assertEqual(self.process.writes, [])

    def test_manual_values_survive_ticks_and_restore_original_lease(self):
        humanoid = self.humanoid()
        self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
        self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[45])
        self.engine.tick(100.1)
        self.assertEqual(self.invoke('get', ref=humanoid['ref'], key='WalkSpeed'), 45.)
        self.assertIn((self.process.local_humanoid, 'Humanoid.Walkspeed'), self.engine.manual)
        self.invoke('release')
        self.engine.tick(100.2)
        self.assertEqual(self.engine.memory.field(self.process.local_humanoid, 'Humanoid', 'Walkspeed', 'f'), 45.)
        self.engine.command('restore')
        self.engine.tick(100.3)
        self.assertEqual(self.engine.memory.field(self.process.local_humanoid, 'Humanoid', 'Walkspeed', 'f'), 16.)
        self.assertFalse(self.engine.manual)
        self.assertFalse(self.engine.memory.journal.leases)

    def test_failed_backend_and_failed_readback_report_errors(self):
        humanoid = self.humanoid()
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                with patch.object(self.engine.memory, 'write_backend', return_value=accepted):
                    expected = 'verification failed' if accepted else 'property write failed'
                    with self.assertRaisesRegex(ValueError, expected):
                        self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
                self.assertEqual(self.engine.memory.field(self.process.local_humanoid,
                    'Humanoid', 'Walkspeed', 'f'), 16.)
        self.assertEqual(self.process.writes, [])


class LuaReferenceTests(LuaFixture):
    def test_unknown_cross_job_and_raw_address_references_are_rejected(self):
        game = self.invoke()
        for values in ({'ref': 0}, {'ref': 4096}, {'ref': self.process.datamodel},
            {'ref': game['ref'], 'job': 'c' * 32}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.invoke('get', key='Name', **values)
        self.assertEqual(self.process.writes, [])

    def test_reference_limit_uses_real_instances_and_reuses_known_refs(self):
        workspace = self.workspace()
        children = self.tiny_children(4095)
        refs = self.invoke('children', ref=workspace['ref'])
        self.assertEqual(len(refs), 4095)
        self.assertEqual(len({item['ref'] for item in refs}), 4095)
        self.assertEqual(max(item['ref'] for item in refs), 4096)
        self.assertEqual(self.invoke(key='workspace'), workspace)
        self.assertEqual(self.invoke('get', ref=refs[-1]['ref'], key='Name'), 'Fixture')
        self.process.children(self.process.workspace, [*children,
            self.process.instance('Folder', 'Overflow')])
        with self.assertRaisesRegex(ValueError, 'reference limit'):
            self.invoke('children', ref=workspace['ref'])

    def test_child_count_limit_rejects_real_oversized_tree(self):
        workspace = self.workspace()
        self.tiny_children(4097)
        with self.assertRaisesRegex(ValueError, 'child limit'):
            self.invoke('children', ref=workspace['ref'])

    def test_idle_references_expire_after_last_successful_access(self):
        with patch.object(syntax.time, 'monotonic', return_value=100.) as clock:
            game = self.invoke()
            clock.return_value = 114.9
            self.assertEqual(self.invoke('get', ref=game['ref'], key='Name'), 'Ugc')
            clock.return_value = 130.
            with self.assertRaisesRegex(ValueError, 'reference expired'):
                self.invoke('get', ref=game['ref'], key='Name')
            self.assertEqual(self.invoke()['class'], 'DataModel')

    def test_job_limit_release_and_expiry_allow_new_jobs(self):
        with patch.object(syntax.time, 'monotonic', return_value=100.) as clock:
            jobs = [format(index, '032x') for index in range(8)]
            for job in jobs:
                self.invoke(job=job)
            with self.assertRaisesRegex(ValueError, 'job limit'):
                self.invoke(job='c' * 32)
            self.invoke('release', job=jobs[0])
            self.assertEqual(self.invoke(job='c' * 32)['class'], 'DataModel')
            clock.return_value = 116.
            self.assertEqual(self.invoke(job='d' * 32)['class'], 'DataModel')

    def test_invalidation_prevents_reusing_job_until_release(self):
        game = self.invoke()
        self.bridge.invalidate()
        for op, values in (('get', {'ref': game['ref'], 'key': 'Name'}), ('root', {})):
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, 'session changed'):
                self.invoke(op, **values)
        self.invoke('release')
        self.assertEqual(self.invoke()['class'], 'DataModel')

    def test_pid_version_and_datamodel_epoch_changes_reject_old_refs(self):
        for index, field in enumerate(('pid', 'version', 'datamodel')):
            job = format(index, '032x')
            game = self.invoke(job=job)
            snapshot = copy.deepcopy(self.engine.snapshot())
            original = self.process.pid
            if field == 'pid':
                self.process.pid += 1
            elif field == 'version':
                snapshot['version'] = 'version-ffffffffffffffff'
            else:
                snapshot['roots']['datamodel'] += 2048
            try:
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'session changed'):
                    self.invoke('get', ref=game['ref'], key='Name', job=job, snapshot=snapshot)
            finally:
                self.process.pid = original

    def test_scene_changes_restore_writes_and_invalidate_refs(self):
        humanoid = self.humanoid()
        self.invoke('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
        self.process.set(self.process.datamodel + self.process.offset('DataModel', 'PlaceId'), 5678)
        self.engine.cache.root_at = -math.inf
        self.engine.tick(100.1)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertEqual(self.engine.memory.field(self.process.local_humanoid, 'Humanoid', 'Walkspeed', 'f'), 16.)
        self.assertFalse(self.engine.manual)
        with self.assertRaisesRegex(ValueError, 'session changed'):
            self.invoke('get', ref=humanoid['ref'], key='WalkSpeed')

    def test_dead_process_or_profile_change_rejects_existing_refs(self):
        game = self.invoke()
        self.process.running = False
        with self.assertRaisesRegex(ValueError, 'session changed'):
            self.invoke('get', ref=game['ref'], key='Name')
        self.process.running = True
        self.process.identity['version'] = 'version-ffffffffffffffff'
        with self.assertRaisesRegex(ValueError, 'session changed'):
            self.invoke('get', ref=game['ref'], key='Name')


class LuaEngineQueueTests(LuaFixture):
    def test_real_ui_channel_dispatch_publishes_bound_reply(self):
        channel = syntax.ExternalUiChannel(self.root, SESSION)
        values = request()
        channel.send_command('lua_call', values)
        commands = channel.commands()
        self.assertEqual(commands, [('lua_call', values)])
        for action, values in commands:
            self.engine.command(action, **values)
        self.engine.tick(100.1)
        self.assertEqual(self.reply(values)['value']['class'], 'DataModel')
        self.assertEqual(channel.commands(), [])

    def test_wrong_session_commands_are_consumed_without_execution(self):
        current = syntax.ExternalUiChannel(self.root, SESSION)
        foreign = syntax.ExternalUiChannel(self.root, 'c' * 32)
        values = request()
        foreign.send_command('lua_call', values)
        self.assertEqual(current.commands(), [])
        self.assertEqual(list((current.directory / 'commands').glob('*.json')), [])
        self.assertFalse(self.bridge.pending)
        self.assertEqual(self.process.writes, [])

    def test_invalid_queue_payloads_are_dropped_without_crashing_consumer(self):
        channel = syntax.ExternalUiChannel(self.root, SESSION)
        original = request()
        for changes in ({'expires': 10 ** 400}, {'ref': True}, {'op': 'write_memory'},
            {'address': self.process.datamodel}, {'job': '../job'}, {'args': [{}]}):
            with self.subTest(fields=tuple(changes)):
                channel.send_command('lua_call', {**original, **changes})
                self.assertEqual(channel.commands(), [])
        self.assertEqual(list((channel.directory / 'commands').glob('*.json')), [])
        self.assertEqual(self.process.writes, [])

    def test_expired_write_request_never_writes_and_next_request_runs(self):
        humanoid = self.humanoid()
        expired = request('set', ref=humanoid['ref'], key='WalkSpeed', args=[40],
            expires=syntax.time.time() - 1)
        following = request('get', ref=humanoid['ref'], key='WalkSpeed')
        self.engine.command('lua_call', **expired)
        self.engine.command('lua_call', **following)
        self.engine.tick(100.1)
        self.assertFalse(self.reply(expired)['ok'])
        self.assertIn('expired', self.reply(expired)['error'])
        self.assertEqual(self.reply(following), {'ok': True, 'value': 16.})
        self.assertEqual(self.process.writes, [])

    def test_queue_capacity_is_bounded_and_draining_recovers(self):
        for unused in range(64):
            self.engine.command('lua_call', **request())
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.engine.command('lua_call', **request())
        self.engine.tick(100.1)
        self.assertFalse(self.bridge.pending)
        values = request()
        self.engine.command('lua_call', **values)
        self.engine.tick(100.2)
        self.assertTrue(self.reply(values)['ok'])

    def test_disabled_and_unacknowledged_config_drain_without_writes(self):
        humanoid = self.humanoid()
        original = copy.deepcopy(self.engine.config)
        for index, changes in enumerate(({'enabled': False}, {'acknowledged': False})):
            config = {**copy.deepcopy(original), **changes}
            self.engine.configure(config)
            values = request('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
            self.engine.command('lua_call', **values)
            self.engine.tick(101. + index)
            self.assertFalse(self.reply(values)['ok'])
            self.assertEqual(self.process.writes, [])
            self.engine.configure(original)
            self.engine.tick(101.1 + index)

    def test_inspection_editing_can_write_without_foreground_focus(self):
        humanoid = self.humanoid()
        self.engine.focus(focused=False, inspect=True, editing=True, blocked=True)
        values = request('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
        self.engine.command('lua_call', **values)
        self.engine.tick(100.1)
        self.assertEqual(self.reply(values), {'ok': True, 'value': True})
        self.assertEqual(self.engine.memory.field(self.process.local_humanoid, 'Humanoid', 'Walkspeed', 'f'), 40.)
        self.assertEqual(self.controller.moves, [])
        self.assertEqual(self.controller.clicks, 0)

    def test_not_ready_tick_produces_reply_instead_of_timeout(self):
        self.engine.focus(focused=False, inspect=False)
        values = request()
        self.engine.command('lua_call', **values)
        self.engine.tick(100.1)
        self.assertFalse(self.reply(values)['ok'])
        self.assertIn('not connected', self.reply(values)['error'])
        self.assertFalse(self.bridge.pending)

    def test_release_still_succeeds_when_runtime_is_not_ready(self):
        self.invoke()
        self.engine.focus(focused=False, inspect=False)
        values = request('release')
        self.engine.command('lua_call', **values)
        self.engine.tick(100.1)
        self.assertEqual(self.reply(values), {'ok': True, 'value': None})
        self.assertNotIn(JOB, self.bridge.jobs)

    def test_queued_readback_failure_is_returned_as_error(self):
        humanoid = self.humanoid()
        values = request('set', ref=humanoid['ref'], key='WalkSpeed', args=[40])
        self.engine.command('lua_call', **values)
        with patch.object(self.engine.memory, 'write_backend', return_value=True):
            self.engine.tick(100.1)
        result = self.reply(values)
        self.assertFalse(result['ok'])
        self.assertIn('verification failed', result['error'])
        self.assertEqual(self.process.writes, [])
        self.assertEqual(self.engine.memory.field(self.process.local_humanoid, 'Humanoid', 'Walkspeed', 'f'), 16.)

    def test_retry_return_still_drains_pending_requests(self):
        self.engine._detach()
        self.engine.retry_at = 200.
        values = request()
        self.engine.command('lua_call', **values)
        with patch.object(self.engine, 'process_factory', side_effect=AssertionError('Unexpected process')) as factory:
            self.engine.tick(100.1)
        factory.assert_not_called()
        self.assertFalse(self.reply(values)['ok'])
        self.assertFalse(self.bridge.pending)

    def test_loading_error_drains_pending_requests(self):
        values = request()
        self.engine.command('lua_call', **values)
        with patch.object(self.engine.cache, 'frame', side_effect=ValueError('Roblox game loading')):
            self.engine.tick(100.1)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertFalse(self.reply(values)['ok'])
        self.assertFalse(self.bridge.pending)


class LuaManagerTests(LuaFixture):
    def setUp(self):
        super().setUp()
        self.manager = syntax.ExternalManager(self.root, syntax.__file__)
        self.manager.settings.update(enabled=True, acknowledged=True)
        self.manager.channel = syntax.ExternalUiChannel(self.root, SESSION)
        item = patch.object(self.manager, '_running', return_value=True)
        self.running = item.start()
        self.addCleanup(item.stop)

    def call(self):
        return self.manager.lua_call({'job': JOB, 'op': 'root', 'key': 'game'})

    def test_manager_round_trip_uses_real_channel_engine_and_memory(self):
        def pump(delay):
            for action, values in self.manager.channel.commands():
                self.engine.command(action, **values)
            self.engine.tick(100.1)

        with patch.object(syntax.time, 'sleep', side_effect=pump):
            result = self.call()
        self.assertTrue(result['ok'])
        self.assertEqual(result['value']['class'], 'DataModel')
        self.assertEqual(self.manager.lua_pending, 0)
        self.assertEqual(list((self.manager.channel.directory / 'lua').glob('*.json')), [])

    def test_enabled_ack_running_and_channel_are_required(self):
        original = self.manager.channel
        for case in ('enabled', 'acknowledged', 'running', 'channel'):
            self.manager.settings.update(enabled=True, acknowledged=True)
            self.running.return_value = True
            self.manager.channel = original
            if case in ('enabled', 'acknowledged'):
                self.manager.settings.update(**{case: False})
            elif case == 'running':
                self.running.return_value = False
            else:
                self.manager.channel = None
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.call()
            self.assertEqual(self.manager.lua_pending, 0)
            self.assertEqual(original.commands(), [])

    def test_pending_limit_and_send_failure_do_not_leak_slots(self):
        self.manager.lua_pending = 32
        with self.assertRaisesRegex(ValueError, 'busy'):
            self.call()
        self.assertEqual(self.manager.lua_pending, 32)
        self.manager.lua_pending = 0
        with patch.object(self.manager.channel, 'send_command', side_effect=OSError('Fixture failure')):
            with self.assertRaises(OSError):
                self.call()
        self.assertEqual(self.manager.lua_pending, 0)

    def test_timeout_is_bounded_and_releases_pending_slot(self):
        now = [10.]

        def advance(delay):
            now[0] += 1.

        with patch.object(syntax.time, 'monotonic', side_effect=lambda: now[0]), \
            patch.object(syntax.time, 'sleep', side_effect=advance):
            with self.assertRaisesRegex(ValueError, 'timed out'):
                self.call()
        self.assertEqual(now[0], 13.)
        self.assertEqual(self.manager.lua_pending, 0)

    def test_reply_session_request_and_result_shape_are_checked(self):
        for change in ({'session': 'c' * 32}, {'request': 'c' * 32}, {'result': []}):
            def reply(action, values):
                syntax.atomic_json(self.manager.channel.directory / 'lua' / (values['request'] + '.json'),
                    {'session': SESSION, 'request': values['request'], 'result': {'ok': True}, **change})

            with self.subTest(change=change), patch.object(self.manager.channel, 'send_command', side_effect=reply):
                with self.assertRaisesRegex(ValueError, 'reply'):
                    self.call()
            self.assertEqual(self.manager.lua_pending, 0)
            self.assertEqual(list((self.manager.channel.directory / 'lua').glob('*.json')), [])

    def test_non_object_replies_raise_validation_error_and_release_slot(self):
        for malformed in (None, [], True, 'fixture'):
            def reply(action, values):
                syntax.atomic_json(self.manager.channel.directory / 'lua' / (values['request'] + '.json'), malformed)

            with self.subTest(reply=malformed), patch.object(self.manager.channel, 'send_command', side_effect=reply):
                with self.assertRaises(ValueError):
                    self.call()
            self.assertEqual(self.manager.lua_pending, 0)

    def test_reply_cleanup_failure_still_releases_pending_slot(self):
        unlink = Path.unlink

        def reply(action, values):
            syntax.atomic_json(self.manager.channel.directory / 'lua' / (values['request'] + '.json'),
                {'session': SESSION, 'request': values['request'], 'result': {'ok': True}})

        def remove(path, *args, **kwargs):
            if path.parent.name == 'lua' and path.suffix == '.json':
                raise PermissionError('Fixture cleanup failure')
            return unlink(path, *args, **kwargs)

        with patch.object(self.manager.channel, 'send_command', side_effect=reply), \
            patch.object(Path, 'unlink', autospec=True, side_effect=remove):
            with self.assertRaises(PermissionError):
                self.call()
        self.assertEqual(self.manager.lua_pending, 0)


class LuaApiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'fixture.luau'
        self.app = object.__new__(syntax.Api)
        self.app.window = Mock()
        self.app._ui_context = threading.local()
        self.app.external = Mock()
        self.app.window.create_file_dialog.return_value = [str(self.path)]
        self.webview = SimpleNamespace(FileDialog=SimpleNamespace(OPEN='open', SAVE='save'))
        item = patch.dict(sys.modules, {'webview': self.webview})
        item.start()
        self.addCleanup(item.stop)

    def test_load_reads_utf8_bom_and_returns_basename(self):
        source = 'print("merhaba🙂")\n'
        self.path.write_bytes(b'\xef\xbb\xbf' + source.encode('utf-8'))
        self.assertEqual(self.app.load_lua_script(), {'ok': True, 'name': 'fixture.luau', 'source': source})
        self.app.window.create_file_dialog.assert_called_once_with('open', save_filename='',
            allow_multiple=False, file_types=('Lua (*.lua;*.luau)', 'Text (*.txt)'))

    def test_load_rejects_invalid_utf8_nul_and_byte_limit(self):
        for content in (b'\xff', b'print("\x00")', b'x' * 65537, ('é' * 32769).encode('utf-8')):
            with self.subTest(size=len(content)):
                self.path.write_bytes(content)
                result = self.app.load_lua_script()
                self.assertFalse(result['ok'])
                self.assertIn('error', result)
                self.assertNotIn('source', result)

    def test_exact_utf8_byte_limit_is_accepted(self):
        source = 'é' * 32768
        self.path.write_text(source, encoding='utf-8')
        self.assertEqual(self.app.load_lua_script()['source'], source)
        self.assertEqual(self.app.save_lua_script(source), {'ok': True, 'name': self.path.name})
        self.assertEqual(self.path.read_bytes(), source.encode('utf-8'))

    def test_load_and_save_cancellation_leave_existing_file_untouched(self):
        self.path.write_text('original', encoding='utf-8')
        for cancelled in (None, [], ()):
            self.app.window.create_file_dialog.return_value = cancelled
            with self.subTest(cancelled=cancelled):
                self.assertEqual(self.app.load_lua_script(), {'ok': False, 'cancelled': True})
                self.assertEqual(self.app.save_lua_script('replacement'), {'ok': False, 'cancelled': True})
                self.assertEqual(self.path.read_text(encoding='utf-8'), 'original')
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_missing_window_or_missing_file_returns_error(self):
        result = self.app.load_lua_script()
        self.assertFalse(result['ok'])
        self.assertIn('error', result)
        self.app.window = None
        self.assertFalse(self.app.load_lua_script()['ok'])
        self.assertFalse(self.app.save_lua_script('print(1)')['ok'])

    def test_save_uses_utf8_and_sanitizes_suggested_name(self):
        source = 'print("ö🙂")\n'
        self.app.window.create_file_dialog.return_value = str(self.path)
        result = self.app.save_lua_script(source, 'C:\\scripts\\example.luau')
        self.assertEqual(result, {'ok': True, 'name': 'fixture.luau'})
        self.assertEqual(self.path.read_bytes(), source.encode('utf-8'))
        self.app.window.create_file_dialog.assert_called_once_with('save', save_filename='example.luau',
            allow_multiple=False, file_types=('Lua (*.lua;*.luau)', 'Text (*.txt)'))
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_invalid_suggested_names_use_default(self):
        for name in (None, '', 'x' * 121, 'bad\x00name', 123):
            self.app.window.create_file_dialog.reset_mock()
            with self.subTest(name=name):
                self.assertTrue(self.app.save_lua_script('return 1', name)['ok'])
                self.assertEqual(self.app.window.create_file_dialog.call_args.kwargs['save_filename'], 'script.lua')

    def test_invalid_source_is_rejected_before_dialog(self):
        self.path.write_text('original', encoding='utf-8')
        for source in (None, True, b'print(1)', 'x\x00y', 'x' * 65537, 'é' * 32769, '\ud800'):
            with self.subTest(kind=type(source).__name__):
                result = self.app.save_lua_script(source)
                self.assertFalse(result['ok'])
                self.assertIn('error', result)
        self.app.window.create_file_dialog.assert_not_called()
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'original')

    def test_replace_failure_preserves_existing_file_and_removes_temporary(self):
        self.path.write_text('original', encoding='utf-8')
        with patch.object(syntax, 'replace_shared_file', side_effect=PermissionError('Fixture failure')):
            result = self.app.save_lua_script('replacement')
        self.assertFalse(result['ok'])
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'original')
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_temporary_write_failure_preserves_existing_file(self):
        self.path.write_text('original', encoding='utf-8')
        with patch.object(Path, 'write_text', side_effect=OSError('Fixture failure')):
            result = self.app.save_lua_script('replacement')
        self.assertFalse(result['ok'])
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'original')
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_runtime_api_returns_loader_result_and_validation_errors(self):
        assets = {'runtime': 'fixture-runtime', 'worker': 'fixture-worker', 'bootstrap': 'return true'}
        with patch.object(syntax, 'load_lua_assets', return_value=assets):
            self.assertEqual(self.app.get_lua_runtime(), {'ok': True, **assets})
        for error in (ValueError('Invalid Luau runtime'), OSError('Fixture failure'),
            UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid')):
            with self.subTest(error=type(error).__name__), patch.object(syntax, 'load_lua_assets', side_effect=error):
                result = self.app.get_lua_runtime()
                self.assertFalse(result['ok'])
                self.assertIn('error', result)
                self.assertNotIn('runtime', result)

    def test_external_api_propagates_result_and_bounds_validation_errors(self):
        values = {'job': JOB, 'op': 'root', 'key': 'game'}
        self.app.external.lua_call.return_value = {'ok': True, 'value': 7}
        self.assertEqual(self.app.lua_external_call(values), {'ok': True, 'value': 7})
        self.app.external.lua_call.assert_called_once_with(values)
        for error in (ValueError('x' * 300), TypeError('Fixture failure'),
            OverflowError('Fixture failure'), OSError('Fixture failure')):
            self.app.external.lua_call.side_effect = error
            result = self.app.lua_external_call(values)
            self.assertFalse(result['ok'])
            self.assertLessEqual(len(result['error']), 240)

    def test_ui_bridge_exposes_lua_methods_and_routes_program_dialog(self):
        bridge = syntax.UiBridge(self.app)
        for name in ('get_lua_runtime', 'load_lua_script', 'save_lua_script', 'lua_external_call'):
            self.assertTrue(callable(getattr(bridge, name)))
        self.assertFalse(hasattr(bridge, '_lua_dialog'))
        self.app.window.create_file_dialog.return_value = [str(self.path)]
        self.assertTrue(bridge.save_lua_script('print(1)')['ok'])
        self.app.window.create_file_dialog.assert_called_once()
        self.assertIs(self.app._ui_window(), self.app.window)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'print(1)')


if __name__ == '__main__':
    unittest.main()
