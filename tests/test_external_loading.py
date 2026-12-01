import ast
import copy
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


def fixture_namespace():
    tree = ast.parse(Path(syntax.__file__).read_text(encoding='utf-8'))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
        and node.name == 'run_tests')
    names = {'ExternalFixture', 'ExternalFixtureProfiles', 'ExternalFixtureInput', 'Response',
        'external_fixture_engine'}
    nodes = [node for node in function.body if getattr(node, 'name', '') in names
        or isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
            and target.id == 'EXTERNAL_FIXTURE_PROFILE' for target in node.targets)]
    namespace = {**vars(syntax), 'syntax': syntax}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), syntax.__file__, 'exec'), namespace)
    return namespace


FIXTURES = fixture_namespace()


class ExternalLoadingTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.engine, self.process, self.controller = FIXTURES['external_fixture_engine'](self.temp.name)
        self.addCleanup(self.engine.shutdown)

    def clear_roots(self):
        self.process.set(self.process.base_address + 4352, 0)
        self.process.set(self.process.base_address + 4368, 0)

    def restore_roots(self):
        self.process.set(self.process.base_address + 4352, self.process.fake)
        self.process.set(self.process.base_address + 4368, self.process.visual)

    def tick_loading_stage(self, now, roots_ready):
        if roots_ready:
            self.restore_roots()
        else:
            self.clear_roots()
        self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
        self.engine.tick(now)

    def test_prolonged_null_roots_report_unavailable_and_recover(self):
        self.clear_roots()
        self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.engine.tick(22)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertIn('Roblox data unavailable', self.engine.snapshot()['message'])
        self.assertEqual(self.process.writes, [])
        self.restore_roots()
        self.engine.tick(23)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertIsNone(self.engine.loading_at)
        self.assertIsNone(self.engine.loading_started_at)

    def test_background_pause_does_not_count_as_loading(self):
        self.clear_roots()
        self.engine.tick(1)
        self.engine.focus(focused=False, inspect=False)
        self.engine.tick(22)
        self.assertEqual(self.engine.snapshot()['state'], 'paused')
        self.assertIsNone(self.engine.loading_started_at)
        self.engine.focus(focused=True)
        self.engine.tick(50)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.loading_started_at, 50)

    def test_new_loading_stage_resets_timeout(self):
        self.clear_roots()
        self.engine.tick(1)
        self.restore_roots()
        self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
        self.engine.tick(10)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.engine.tick(25)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.engine.tick(31)
        self.assertEqual(self.engine.snapshot()['state'], 'error')

    def test_alternating_stages_reach_overall_loading_deadline(self):
        for index, now in enumerate(range(1, 52, 10)):
            self.tick_loading_stage(now, bool(index % 2))
            self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.tick_loading_stage(60.999, False)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.tick_loading_stage(61, True)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.engine.snapshot()['message'],
            'Roblox data unavailable: Roblox game loading')
        self.tick_loading_stage(71, False)
        state = self.engine.snapshot()
        self.assertEqual(state['state'], 'error')
        self.assertEqual(state['message'], 'Roblox data unavailable: DataModel not ready')
        self.assertEqual(state['entities'], ())
        self.assertIsNone(state['local'])
        self.assertEqual(state['roots'], {})
        self.assertEqual(self.process.writes, [])

    def test_ready_resets_overall_loading_deadline(self):
        for index, now in enumerate(range(1, 62, 10)):
            self.tick_loading_stage(now, bool(index % 2))
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.restore_roots()
        self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 1, 'B')
        self.engine.tick(62)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertIsNone(self.engine.loading_started_at)
        self.assertIsNone(self.engine.loading_at)
        self.assertEqual(self.engine.loading_stage, '')
        self.tick_loading_stage(100, False)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.loading_started_at, 100)

    def test_process_change_resets_uninterrupted_loading_deadline(self):
        for index, now in enumerate(range(1, 52, 10)):
            self.tick_loading_stage(now, bool(index % 2))
        previous = self.process
        replacement = FIXTURES['ExternalFixture']()
        replacement.pid += 1
        self.process = replacement
        self.engine.process_factory = lambda pid: replacement
        self.engine.focus(pid=replacement.pid)
        self.tick_loading_stage(61, False)
        self.assertEqual(previous.closed, 1)
        self.assertIs(self.engine.memory.process, replacement)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.loading_at, 61)
        self.assertEqual(self.engine.loading_started_at, 61)

    def test_read_failure_remains_an_error_during_loading(self):
        self.tick_loading_stage(1, False)
        with patch.object(self.engine.cache, 'frame',
                side_effect=ValueError('FakeDataModel pointer unreadable')):
            self.engine.tick(2)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.engine.snapshot()['message'], 'FakeDataModel pointer unreadable')
        self.assertIsNone(self.engine.loading_started_at)
        self.tick_loading_stage(100, True)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.loading_started_at, 100)


class ExternalRootReadTests(unittest.TestCase):
    def setUp(self):
        self.process = FIXTURES['ExternalFixture']()
        self.memory = syntax.ExternalMemory(self.process, self.process.profile,
            self.process.write_external)
        self.addCleanup(self.memory.close)

    def deny(self, *addresses, partial=False):
        read = self.process.read
        return patch.object(self.process, 'read', side_effect=lambda address, size:
            bytes(size - 1) if partial and address in addresses
            else None if address in addresses else read(address, size))

    def visual_alternate(self):
        self.process.set(self.process.visual
            + self.process.offset('VisualEngine', 'FakeDataModel'), self.process.fake)

    def scheduler_alternate(self, indirect=False):
        self.memory.offsets['TaskScheduler'] = {'Pointer': 4384,
            'JobStart': 0x10, 'JobEnd': 0x18, 'JobName': 0x40}
        self.memory.offsets['RenderJob'] = {'RealDataModel': 0x80, 'FakeDataModel': 0x88}
        scheduler = self.process.allocate(128)
        job = self.process.allocate(256)
        start = self.process.allocate(16)
        self.process.set(self.process.base_address + 4384, scheduler)
        self.process.set(scheduler + 0x10, start)
        self.process.set(scheduler + 0x18, start + 16)
        self.process.set(start, job)
        self.process.string('RenderJob', job + 0x40)
        self.process.set(job + (0x88 if indirect else 0x80),
            self.process.fake if indirect else self.process.datamodel)
        return scheduler, start, job

    def primary_candidate(self):
        datamodel = self.process.instance('DataModel', 'Previous')
        workspace = self.process.instance('Workspace', 'Workspace')
        players = self.process.instance('Players', 'Players')
        self.process.children(datamodel, [workspace, players])
        self.process.set(datamodel + self.process.offset('DataModel', 'Workspace'), workspace)
        self.process.set(datamodel + self.process.offset('DataModel', 'GameLoaded'), 1, 'B')
        self.process.set(workspace + self.process.offset('Workspace', 'CurrentCamera'),
            self.process.camera)
        fake = self.process.allocate(768)
        self.process.set(fake + self.process.offset('FakeDataModel', 'RealDataModel'), datamodel)
        self.process.set(self.process.base_address + 4352, fake)
        self.visual_alternate()
        return datamodel

    def test_null_globals_are_loading(self):
        for group in ('FakeDataModel', 'VisualEngine'):
            self.process.set(self.process.base_address + self.memory.offset(group, 'Pointer'), 0)
            self.assertEqual(self.memory.global_pointer(group), 0)
        with self.assertRaisesRegex(ValueError, '^DataModel not ready$'):
            self.memory.roots()

    def test_unreadable_globals_are_errors(self):
        for group in ('FakeDataModel', 'VisualEngine'):
            address = self.process.base_address + self.memory.offset(group, 'Pointer')
            for partial in (False, True):
                with self.subTest(group=group, partial=partial), self.deny(address, partial=partial):
                    with self.assertRaisesRegex(ValueError, group + ' pointer unreadable'):
                        self.memory.global_pointer(group)
                    with self.assertRaisesRegex(ValueError, group + ' pointer unreadable'):
                        self.memory.roots()

    def test_invalid_globals_are_errors(self):
        for value in (1, 65537, 1 << 47):
            self.process.set(self.process.base_address + 4352, value)
            with self.assertRaisesRegex(ValueError, 'Invalid FakeDataModel pointer'):
                self.memory.roots()

    def test_invalid_global_layout_is_an_error(self):
        self.memory.offsets['FakeDataModel']['Pointer'] = self.process.image_size
        with self.assertRaisesRegex(ValueError, 'Invalid FakeDataModel layout'):
            self.memory.roots()
        self.memory.offsets['FakeDataModel']['Pointer'] = 4352
        with patch.object(self.process, 'is_data_address', return_value=False):
            with self.assertRaisesRegex(ValueError, 'Invalid VisualEngine section'):
                self.memory.roots()

    def test_unreadable_primary_global_uses_visual(self):
        self.visual_alternate()
        with self.deny(self.process.base_address + 4352):
            self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)
        self.assertEqual(self.process.writes, [])

    def test_invalid_primary_layout_uses_visual(self):
        self.visual_alternate()
        self.memory.offsets['FakeDataModel']['Pointer'] = self.process.image_size
        self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

    def test_unreadable_primary_link_uses_scheduler(self):
        self.scheduler_alternate()
        with self.deny(self.process.fake
                + self.process.offset('FakeDataModel', 'RealDataModel')):
            self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

    def test_scheduler_fake_route_survives_direct_read_failure(self):
        scheduler, start, job = self.scheduler_alternate(indirect=True)
        with self.deny(self.process.base_address + 4352, job + 0x80):
            self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

    def test_scheduler_null_vector_is_loading(self):
        scheduler, start, job = self.scheduler_alternate()
        self.process.set(self.process.base_address + 4352, 0)
        for begin, end in ((0, 0), (start, start)):
            self.process.set(scheduler + 0x10, begin)
            self.process.set(scheduler + 0x18, end)
            with self.assertRaisesRegex(ValueError, '^DataModel not ready$'):
                self.memory.roots()

    def test_incomplete_scheduler_layout_is_error(self):
        self.scheduler_alternate()
        self.process.set(self.process.base_address + 4352, 0)
        for field in ('JobStart', 'JobEnd', 'JobName'):
            value = self.memory.offsets['TaskScheduler'].pop(field)
            with self.assertRaisesRegex(ValueError, 'Invalid scheduler layout'):
                self.memory.roots()
            self.memory.offsets['TaskScheduler'][field] = value
        self.memory.offsets['RenderJob'].clear()
        with self.assertRaisesRegex(ValueError, 'Invalid render job layout'):
            self.memory.roots()

    def test_primary_children_failure_uses_visual(self):
        primary = self.primary_candidate()
        with self.deny(primary + self.process.offset('Instance', 'ChildrenStart')):
            self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

    def test_primary_invalid_children_uses_visual(self):
        primary = self.primary_candidate()
        self.process.set(primary + self.process.offset('Instance', 'ChildrenStart'), 9)
        self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

    def test_unreadable_root_class_is_error(self):
        with self.deny(self.process.datamodel
                + self.process.offset('Instance', 'ClassDescriptor')):
            with self.assertRaisesRegex(ValueError, 'Instance pointer unreadable'):
                self.memory.roots()

    def test_null_root_class_pointer_is_loading(self):
        self.process.set(self.process.datamodel
            + self.process.offset('Instance', 'ClassDescriptor'), 0)
        with self.assertRaisesRegex(ValueError, '^DataModel not ready$'):
            self.memory.roots()

    def test_unreadable_class_text_is_error(self):
        descriptor = self.memory.field(self.process.datamodel, 'Instance', 'ClassDescriptor')
        address = self.memory.field(descriptor, 'Instance', 'ClassName')
        for partial in (False, True):
            with self.deny(address, partial=partial):
                with self.assertRaisesRegex(ValueError, 'Instance class unreadable'):
                    self.memory.roots()

    def test_null_children_and_empty_vectors_are_loading(self):
        field = self.process.datamodel + self.process.offset('Instance', 'ChildrenStart')
        container = self.memory.scalar(field)
        start = self.memory.scalar(container)
        for begin, end in ((0, 0), (start, start)):
            self.process.set(container, begin)
            self.process.set(container + self.process.offset('Instance', 'ChildrenEnd'), end)
            self.assertEqual(self.memory.child_span(self.process.datamodel), (0, 0))
            with self.assertRaisesRegex(ValueError, '^Roblox services not ready$'):
                self.memory.roots()
        self.process.set(field, 0)
        self.assertEqual(self.memory.child_span(self.process.datamodel), (0, 0))
        with self.assertRaisesRegex(ValueError, '^Roblox services not ready$'):
            self.memory.roots()

    def test_unreadable_children_are_errors(self):
        field = self.process.datamodel + self.process.offset('Instance', 'ChildrenStart')
        container = self.memory.scalar(field)
        end = container + self.process.offset('Instance', 'ChildrenEnd')
        start = self.memory.scalar(container)
        for address in (field, container, end, start):
            for partial in (False, True):
                with self.subTest(address=address, partial=partial), self.deny(address, partial=partial):
                    with self.assertRaisesRegex(ValueError, 'unreadable'):
                        tuple(self.memory.all_children(self.process.datamodel))
                    with self.assertRaisesRegex(ValueError, 'unreadable'):
                        self.memory.roots()

    def test_unreadable_child_parent_is_error(self):
        with self.deny(self.process.workspace + self.process.offset('Instance', 'Parent')):
            with self.assertRaisesRegex(ValueError, 'Instance pointer unreadable'):
                self.memory.roots()

    def test_invalid_children_spans_are_errors(self):
        field = self.process.datamodel + self.process.offset('Instance', 'ChildrenStart')
        container = self.memory.scalar(field)
        start = self.memory.scalar(container)
        for begin, end in ((1, 1), (start, start + 3), (start, start - 16),
                (0, start), (start, 0), (start, 1 << 47)):
            self.process.set(container, begin)
            self.process.set(container + self.process.offset('Instance', 'ChildrenEnd'), end)
            with self.subTest(begin=begin, end=end):
                with self.assertRaisesRegex(ValueError, 'Invalid children layout'):
                    self.memory.roots()

    def test_null_camera_is_loading_but_unreadable_is_error(self):
        field = self.process.workspace + self.process.offset('Workspace', 'CurrentCamera')
        with self.deny(field):
            with self.assertRaisesRegex(ValueError, 'Workspace pointer unreadable'):
                self.memory.roots()
        self.process.set(field, 0)
        self.assertEqual(self.memory.roots()['camera'], 0)

    def test_name_zero_container_profile_remains_valid(self):
        profile = copy.deepcopy(self.process.profile)
        profile['version'] = 'version-2c6fd5e09aaf4cfa'
        content = '\n'.join([profile['version'], *(f'namespace {group} {{'
            + ''.join(f'uintptr_t {name}=0x{value:x};' for name, value in fields.items())
            + '}' for group, fields in profile['offsets'].items())])
        parsed = syntax.parse_external_profile(content)
        self.assertEqual(parsed['offsets']['Instance']['Name'], 0)
        self.assertEqual(parsed['offsets']['Instance']['NameContainer'], 0x68)
        self.process.identity['version'] = profile['version']
        memory = syntax.ExternalMemory(self.process, parsed)
        self.assertEqual(memory.name(self.process.local), 'LocalUser')


class ExternalLoadingStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='syntax-loading-')
        self.addCleanup(self.directory.cleanup)
        self.engine, self.process, self.controller = FIXTURES['external_fixture_engine'](
            self.directory.name)
        self.addCleanup(self.engine.shutdown)

    def status(self):
        path = Path(self.directory.name) / 'external' / 'status.json'
        return syntax.config_json(path.read_bytes())

    def test_initial_fetch_publishes_version_and_empty_state(self):
        observed = []
        document = self.engine.profiles.document

        def fetch(version, force=False):
            observed.append(self.engine.snapshot())
            self.assertEqual(self.status()['state'], 'offsets')
            self.assertEqual(self.status()['version'], self.process.identity['version'])
            return document(version, force=force)

        with patch.object(self.engine.profiles, 'document', side_effect=fetch):
            self.engine.tick(0.1)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]['state'], 'offsets')
        self.assertEqual(observed[0]['message'], 'Downloading Roblox offsets')
        self.assertEqual(observed[0]['version'], self.process.identity['version'])
        self.assertEqual(observed[0]['entities'], ())
        self.assertIsNone(observed[0]['local'])
        self.assertEqual(self.status()['state'], 'ready')
        self.assertEqual(self.engine.snapshot()['state'], 'ready')

    def test_refresh_fetch_restores_writes_and_publishes_without_locking(self):
        self.engine.config['world'].update(writes=True, speed_enabled=True)
        self.engine.tick(1)
        address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
        entered = threading.Event()
        release = threading.Event()
        errors = []
        document = self.engine.profiles.document

        def fetch(version, force=False):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Fixture wait expired')
            return document(version, force=force)

        def tick():
            try:
                self.engine.tick(1.04)
            except BaseException as error:
                errors.append(error)

        self.engine.command('refresh')
        with patch.object(self.engine.profiles, 'document', side_effect=fetch):
            worker = threading.Thread(target=tick, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                state = self.engine.snapshot()
                self.assertEqual(state['state'], 'offsets')
                self.assertEqual(state['message'], 'Downloading Roblox offsets')
                self.assertEqual(state['version'], self.process.identity['version'])
                self.assertEqual(state['entities'], ())
                self.assertEqual(state['roots'], {})
                self.assertFalse(state.get('writes', False))
                self.assertEqual(self.status()['state'], 'offsets')
                self.assertFalse(self.status()['writes'])
                self.assertFalse(self.engine.memory.write_enabled)
                self.assertEqual(struct.unpack('<f', self.process.read(address, 4))[0], 16)
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertEqual(self.status()['state'], 'ready')

    def test_automatic_profile_check_preserves_manual_writes(self):
        self.engine.config['world']['writes'] = True
        self.engine.tick(1)
        owner = self.process.local_humanoid
        self.assertTrue(self.engine.memory.journal.apply(owner, 'Humanoid.Walkspeed', 40))
        self.engine.manual.add((owner, 'Humanoid.Walkspeed'))
        self.engine.tick(31)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertEqual(self.engine.memory.field(owner, 'Humanoid', 'Walkspeed', 'f'), 40)
        self.assertEqual(self.process.closed, 0)
        self.engine.command('restore')
        self.engine.tick(31.04)
        self.assertEqual(self.engine.memory.field(owner, 'Humanoid', 'Walkspeed', 'f'), 16)

    def test_slow_cached_refresh_keeps_frames_and_manual_values(self):
        store = syntax.ExternalProfileStore(self.directory.name)
        store.save(self.process.profile)
        store.attempted[self.process.profile['version']] = syntax.time.monotonic()
        self.engine.profiles = store
        self.engine.config['world']['writes'] = True
        self.engine.tick(1)
        owner = self.process.local_humanoid
        self.assertTrue(self.engine.memory.journal.apply(owner, 'Humanoid.Walkspeed', 40))
        self.engine.manual.add((owner, 'Humanoid.Walkspeed'))
        entered = threading.Event()
        release = threading.Event()

        def fetch(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Fixture wait expired')
            return FIXTURES['Response'](json.dumps(self.process.profile))

        store.get = Mock(side_effect=fetch)
        store.attempted[self.process.profile['version']] = -math.inf
        pending = None
        try:
            self.engine.tick(31)
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertTrue(self.engine.snapshot()['writes'])
            self.assertEqual(self.status()['state'], 'ready')
            with store.lock:
                pending = store.pending[self.process.profile['version']]
            self.assertEqual(store.document(self.process.profile['version'], background=True), self.process.profile)
            self.engine.tick(31.04)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertEqual(self.engine.memory.field(owner, 'Humanoid', 'Walkspeed', 'f'), 40)
            store.get.assert_called_once()
        finally:
            release.set()
            if pending is not None:
                pending.result(timeout=3)

    def test_cancelled_background_refresh_cannot_replace_cache(self):
        entered = threading.Event()
        release = threading.Event()
        changed = copy.deepcopy(self.process.profile)
        changed['offsets']['Humanoid']['RigType'] += 8

        def fetch(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Fixture wait expired')
            return FIXTURES['Response'](json.dumps(changed))

        store = syntax.ExternalProfileStore(self.directory.name, get=fetch)
        self.addCleanup(store.close)
        path = store.save(self.process.profile)
        pending = None
        try:
            self.assertEqual(store.document(changed['version'], background=True), self.process.profile)
            self.assertTrue(entered.wait(2))
            with store.lock:
                pending = store.pending[changed['version']]
            store.cancel.set()
        finally:
            release.set()
            if pending is not None:
                with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                    pending.result(timeout=3)
        self.assertEqual(store.cached[changed['version']], self.process.profile)
        self.assertEqual(syntax.config_json(path.read_bytes()), self.process.profile)

    def test_downloaded_profile_change_restores_and_rebinds(self):
        changed = copy.deepcopy(self.process.profile)
        changed['offsets']['Humanoid']['RigType'] += 8
        entered = threading.Event()
        release = threading.Event()

        def fetch(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Fixture wait expired')
            return FIXTURES['Response'](json.dumps(changed))

        store = syntax.ExternalProfileStore(self.directory.name, get=fetch)
        store.save(self.process.profile)
        store.attempted[changed['version']] = syntax.time.monotonic()
        self.engine.profiles = store
        self.engine.config['world']['writes'] = True
        self.engine.tick(1)
        owner = self.process.local_humanoid
        self.assertTrue(self.engine.memory.journal.apply(owner, 'Humanoid.Walkspeed', 40))
        self.engine.manual.add((owner, 'Humanoid.Walkspeed'))
        store.attempted[changed['version']] = -math.inf
        pending = None
        try:
            self.engine.tick(31)
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            with store.lock:
                pending = store.pending[changed['version']]
        finally:
            release.set()
            if pending is not None:
                pending.result(timeout=3)
        replacement = FIXTURES['ExternalFixture']()
        self.engine.process_factory = lambda pid: replacement
        self.engine.tick(61)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertEqual(self.process.closed, 1)
        self.assertEqual(struct.unpack('<f', self.process.read(owner
            + self.process.offset('Humanoid', 'Walkspeed'), 4))[0], 16)
        self.assertIs(self.engine.memory.process, replacement)
        self.assertEqual(self.engine.memory.profile, changed)

    def test_synchronous_reader_waits_for_pending_refresh(self):
        changed = copy.deepcopy(self.process.profile)
        changed['offsets']['Humanoid']['RigType'] += 8
        for offline in (False, True):
            with self.subTest(offline=offline):
                entered = threading.Event()
                release = threading.Event()
                started = threading.Event()
                finished = threading.Event()
                result = {}

                def fetch(*args, **kwargs):
                    entered.set()
                    if not release.wait(3):
                        raise RuntimeError('Fixture wait expired')
                    if offline:
                        raise syntax.requests.ConnectionError('offline')
                    return FIXTURES['Response'](json.dumps(changed))

                store = syntax.ExternalProfileStore(self.directory.name, get=Mock(side_effect=fetch))
                self.addCleanup(store.close)
                store.save(self.process.profile)

                def read():
                    started.set()
                    try:
                        result['profile'] = store.document(changed['version'])
                    except BaseException as error:
                        result['error'] = error
                    finally:
                        finished.set()

                reader = threading.Thread(target=read, daemon=True)
                try:
                    self.assertEqual(store.document(changed['version'], background=True), self.process.profile)
                    self.assertTrue(entered.wait(2))
                    reader.start()
                    self.assertTrue(started.wait(2))
                    self.assertFalse(finished.wait(0.1))
                finally:
                    release.set()
                    if reader.ident is not None:
                        reader.join(3)
                self.assertFalse(reader.is_alive())
                self.assertNotIn('error', result)
                self.assertEqual(result['profile'], self.process.profile if offline else changed)
            self.assertEqual(store.get.call_count, 1)

    def test_profile_failure_recovers_without_stale_ready(self):
        self.engine.tick(1)
        with patch.object(self.engine.profiles, 'document',
                side_effect=syntax.requests.ConnectionError('offline')):
            self.engine.tick(31)
        state = self.engine.snapshot()
        self.assertEqual(state['state'], 'error')
        self.assertEqual(state['message'], 'offline')
        self.assertEqual(state['version'], self.process.identity['version'])
        self.assertEqual(state['entities'], ())
        self.assertIsNone(state['local'])
        self.assertEqual(self.status()['state'], 'error')
        self.engine.tick(31.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')

    def test_initial_fetch_failure_closes_and_reattaches(self):
        with patch.object(self.engine.profiles, 'document',
                side_effect=syntax.requests.ConnectionError('offline')):
            self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.process.closed, 1)
        replacement = FIXTURES['ExternalFixture']()
        self.engine.process_factory = lambda pid: replacement
        self.engine.command('refresh')
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertIs(self.engine.memory.process, replacement)
        self.assertEqual(replacement.writes, [])

    def test_fetch_cancellation_keeps_process_cleanup(self):
        with patch.object(self.engine.profiles, 'document',
                side_effect=RuntimeError('Download cancelled')):
            self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.engine.snapshot()['message'], 'Download cancelled')
        self.assertEqual(self.process.closed, 1)
        self.assertIsNone(self.engine.memory)
        self.assertEqual(self.process.writes, [])

    def test_unreadable_root_reports_error_and_recovers(self):
        field = self.process.base_address + 4352
        read = self.process.read
        with patch.object(self.process, 'read', side_effect=lambda address, size:
                None if address == field else read(address, size)):
            self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.engine.snapshot()['message'], 'FakeDataModel pointer unreadable')
        self.assertEqual(self.engine.snapshot()['entities'], ())
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')
        self.assertEqual(self.process.writes, [])

    def test_null_root_reports_loading_and_recovers(self):
        self.process.set(self.process.base_address + 4352, 0)
        self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.snapshot()['message'], 'DataModel not ready')
        self.process.set(self.process.base_address + 4352, self.process.fake)
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')

    def test_children_failure_reports_error_and_recovers(self):
        container = self.process.datamodel + self.process.offset('Instance', 'ChildrenStart')
        read = self.process.read
        with patch.object(self.process, 'read', side_effect=lambda address, size:
                None if address == container else read(address, size)):
            self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'error')
        self.assertEqual(self.engine.snapshot()['entities'], ())
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')

    def test_null_children_report_loading_and_recover(self):
        address = self.process.datamodel + self.process.offset('Instance', 'ChildrenStart')
        container = struct.unpack('<Q', self.process.read(address, 8))[0]
        self.process.set(address, 0)
        self.engine.tick(1)
        self.assertEqual(self.engine.snapshot()['state'], 'loading')
        self.assertEqual(self.engine.snapshot()['message'], 'Roblox services not ready')
        self.process.set(address, container)
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')

    def test_explorer_read_failure_discards_ready_frame(self):
        with patch.object(self.engine, '_explore', side_effect=ValueError('Children page unreadable')):
            self.engine.tick(1)
        state = self.engine.snapshot()
        self.assertEqual(state['state'], 'error')
        self.assertEqual(state['entities'], ())
        self.assertEqual(state['roots'], {})
        self.assertEqual(state['explorer']['address'], 0)
        self.engine.tick(1.04)
        self.assertEqual(self.engine.snapshot()['state'], 'ready')


class ExternalImageVersionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(Path(syntax.__file__).read_text(encoding='utf-8'))
        injector = next(node for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == 'AdvancedInjector')
        method = next(node for node in injector.body
            if isinstance(node, ast.FunctionDef) and node.name == '_load_image')
        cls.namespace = {**vars(syntax), '_k32': Mock()}
        exec(compile(ast.Module(body=[method], type_ignores=[]), syntax.__file__, 'exec'), cls.namespace)

    def identity(self, path):
        base = 0x140000000
        dos = bytearray(64)
        dos[:2] = b'MZ'
        struct.pack_into('<I', dos, 60, 64)
        header = bytearray(264)
        header[:4] = b'PE\x00\x00'
        for offset, value in ((4, 34404), (6, 1), (20, 240), (24, 523)):
            struct.pack_into('<H', header, offset, value)
        struct.pack_into('<I', header, 8, 123)
        struct.pack_into('<I', header, 80, 131072)
        section = bytearray(40)
        struct.pack_into('<III', section, 8, 65536, 4096, 65536)
        struct.pack_into('<I', section, 36, 0x80000000)
        chunks = {base: bytes(dos), base + 64: bytes(header), base + 328: bytes(section)}
        process = SimpleNamespace(base_address=base, _h_process=1, sections=[],
            read=lambda address, size: chunks.get(address))

        def image_path(handle, flags, buffer, length):
            buffer.value = path
            return True

        self.namespace['_k32'].QueryFullProcessImageNameW.side_effect = image_path
        self.namespace['_load_image'](process)
        return process.identity

    def test_nearest_complete_version_directory_wins(self):
        path = r'C:\version-deadbeef\Roblox\Versions\version-2c6fd5e09aaf4cfa\RobloxPlayerBeta.exe'
        self.assertEqual(self.identity(path)['version'], 'version-2c6fd5e09aaf4cfa')

    def test_version_directory_is_case_insensitive(self):
        path = r'C:\Roblox\VERSION-2C6FD5E09AAF4CFA\RobloxPlayerBeta.exe'
        self.assertEqual(self.identity(path)['version'], 'version-2c6fd5e09aaf4cfa')

    def test_embedded_and_suffixed_substrings_are_ignored(self):
        paths = (r'C:\prefix-version-deadbeef\RobloxPlayerBeta.exe',
            r'C:\version-deadbeef-backup\RobloxPlayerBeta.exe',
            r'C:\version-deadbeef0g\RobloxPlayerBeta.exe',
            'C:/version-' + 'f' * 65 + '/RobloxPlayerBeta.exe',
            r'C:\Roblox\version-deadbeef.exe')
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.identity(path)['version'], '')

    def test_mixed_separators_and_invalid_nearer_component(self):
        path = 'C:/VERSION-DEADBEEF/cache-version-12345678/RobloxPlayerBeta.exe'
        identity = self.identity(path)
        self.assertEqual(identity['version'], 'version-deadbeef')
        self.assertEqual(identity['timestamp'], 123)
        self.assertEqual(identity['image_size'], 131072)


if __name__ == '__main__':
    unittest.main()
