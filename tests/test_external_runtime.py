import ast
import copy
import math
from pathlib import Path
import random
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


class ExternalVersionTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(Path(syntax.__file__).read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
            and node.name == 'run_tests')
        assignment = next(node for node in function.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == 'EXTERNAL_FIXTURE_PROFILE'
                for target in node.targets))
        cls.profile = ast.literal_eval(assignment.value)

    def headers(self, metadata):
        external = '\n'.join([metadata, *(f'namespace {group} {{'
            + ''.join(f'uintptr_t {name}=0x{value:x};' for name, value in fields.items())
            + '}' for group, fields in self.profile['offsets'].items())])
        theo = metadata + '\nnamespace FFlags { uintptr_t First=0x2000; }'
        return external, theo

    def test_embedded_suffixed_and_overlong_versions_are_not_partial_matches(self):
        version = self.profile['version']
        malformed = (version + 'z', version + '-backup', version + '_backup',
            'prefix-' + version, 'prefix_' + version, 'version-' + 'f' * 65,
            'version-' + 'a' * 7)
        for metadata in malformed:
            with self.subTest(metadata=metadata):
                external, theo = self.headers('// ' + metadata)
                with self.assertRaisesRegex(ValueError, 'External version ambiguous'):
                    syntax.parse_external_profile(external)
                document = syntax.parse_theo(theo)
                self.assertEqual(document['version'], '')
                self.assertFalse(syntax.matches_identity(document, {'version': version}))

    def test_complete_comment_version_tokens_preserve_bounds_and_hex_case(self):
        for version in ('version-deadbeef', self.profile['version'], 'version-' + 'A' * 64):
            for metadata in ('// Roblox Version: ' + version, '/* [' + version + '] */'):
                with self.subTest(metadata=metadata):
                    external, theo = self.headers(metadata)
                    self.assertEqual(syntax.parse_external_profile(external)['version'], version.lower())
                    self.assertEqual(syntax.parse_theo(theo)['version'], version.lower())

    def test_invalid_mentions_do_not_shadow_the_valid_version(self):
        version = self.profile['version']
        external, theo = self.headers('// version-deadbeef-backup\n// ' + version)
        self.assertEqual(syntax.parse_external_profile(external)['version'], version)
        self.assertEqual(syntax.parse_theo(theo)['version'], version)


class ExternalGeometryRegressionTests(unittest.TestCase):
    @staticmethod
    def transform(rotation, value, inverse=False):
        return tuple(sum(rotation[column * 3 + row if inverse else row * 3 + column] * value[column]
            for column in range(3)) for row in range(3))

    @staticmethod
    def clip(matrix, position):
        if not syntax.ExternalGeometry.valid(matrix, 16) or not syntax.ExternalGeometry.valid(position):
            return None
        vector = (*position, 1.)
        return tuple(sum(matrix[row * 4 + column] * vector[column] for column in range(4)) for row in (0, 1, 3))

    def reference_box(self, matrix, corners, size):
        lines = []
        for first, second in syntax.EXTERNAL_BOX_EDGES:
            a, b = self.clip(matrix, corners[first]), self.clip(matrix, corners[second])
            if not a or not b or max(a[2], b[2]) < .001:
                continue
            if min(a[2], b[2]) < .001:
                fraction = (.001 - a[2]) / (b[2] - a[2])
                near = tuple(left + fraction * (right - left) for left, right in zip(a, b))
                a, b = (near, b) if a[2] < .001 else (a, near)
            points = tuple(((value[0] / value[2] + 1) * size[0] / 2,
                (1 - value[1] / value[2]) * size[1] / 2) for value in (a, b))
            line = syntax.ExternalGeometry.clip_line(*points, size)
            if line:
                lines.append(line)
        points = [point for line in lines for point in line]
        if not points:
            return None
        bounds = (min(point[0] for point in points), min(point[1] for point in points),
            max(point[0] for point in points), max(point[1] for point in points))
        return bounds if bounds[2] - bounds[0] >= 2 and bounds[3] - bounds[1] >= 2 else None

    def test_rotations_preserve_forward_and_inverse_transforms(self):
        rng = random.Random(2411)
        for unused in range(200):
            angle = rng.uniform(-math.pi, math.pi)
            rotation = (math.cos(angle), 0., math.sin(angle), 0., 1., 0.,
                -math.sin(angle), 0., math.cos(angle))
            value = tuple(rng.uniform(-1000, 1000) for axis in range(3))
            for inverse in (False, True):
                self.assertEqual(syntax.ExternalGeometry.transform(rotation, value, inverse),
                    self.transform(rotation, value, inverse))

    def test_rotated_body_corners_preserve_previous_bounds(self):
        rng = random.Random(1125)
        for unused in range(40):
            angle = rng.uniform(-math.pi, math.pi)
            part = {'position': tuple(rng.uniform(-50, 50) for axis in range(3)),
                'rotation': (math.cos(angle), 0., math.sin(angle), 0., 1., 0.,
                    -math.sin(angle), 0., math.cos(angle)),
                'size': tuple(rng.uniform(.1, 8) for axis in range(3))}
            expected = tuple(tuple(a + b for a, b in zip(part['position'], self.transform(part['rotation'],
                tuple(part['size'][axis] * (.5 if index & (1 << axis) else -.5) for axis in range(3)))))
                for index in range(8))
            self.assertEqual(syntax.ExternalGeometry.corners(part), expected)

    def test_boxes_match_reference_across_viewport_and_near_plane(self):
        rng = random.Random(601)
        matrix = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 1., 0.)
        for unused in range(100):
            angle = rng.uniform(-math.pi, math.pi)
            part = {'position': (rng.uniform(-8, 8), rng.uniform(-8, 8), rng.uniform(-2, 8)),
                'rotation': (math.cos(angle), 0., math.sin(angle), 0., 1., 0.,
                    -math.sin(angle), 0., math.cos(angle)), 'size': (2., 4., 1.5)}
            corners = syntax.ExternalGeometry.corners(part)
            self.assertEqual(syntax.ExternalGeometry.box(matrix, corners, (800, 600)),
                self.reference_box(matrix, corners, (800, 600)))

    def test_invalid_projection_inputs_remain_rejected(self):
        matrix = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
        corners = ((0., 0., 0.),) * 8
        self.assertIsNone(syntax.ExternalGeometry.box((math.nan,) + matrix[1:], corners, (800, 600)))
        self.assertIsNone(syntax.ExternalGeometry.box(matrix, corners[:7], (800, 600)))
        self.assertIsNone(syntax.ExternalGeometry.project(matrix, (math.inf, 0, 0), (800, 600)))


class ExternalStandaloneTests(unittest.TestCase):
    def interface(self):
        return syntax.ExternalInterface(MagicMock(), Mock(), Mock(), syntax.RESOURCES,
            syntax.default_external_settings())

    def test_menu_starts_hidden_and_insert_toggles_once_per_press(self):
        interface = self.interface()
        controller = Mock()
        self.assertFalse(interface.menu_open)
        self.assertEqual(interface.config['menu_key'], 0x2D)
        controller.key_down.return_value = False
        self.assertFalse(interface.poll_menu(controller))
        controller.key_down.return_value = True
        self.assertTrue(interface.poll_menu(controller))
        self.assertTrue(interface.menu_open)
        self.assertFalse(interface.poll_menu(controller))
        self.assertTrue(interface.menu_open)
        controller.key_down.return_value = False
        self.assertFalse(interface.poll_menu(controller))
        controller.key_down.return_value = True
        self.assertTrue(interface.poll_menu(controller))
        self.assertFalse(interface.menu_open)
        controller.key_down.assert_called_with(0x2D)

    def test_insert_held_during_startup_does_not_open_menu(self):
        interface = self.interface()
        controller = Mock()
        controller.key_down.return_value = True
        self.assertFalse(interface.poll_menu(controller))
        self.assertFalse(interface.menu_open)
        controller.key_down.return_value = False
        interface.poll_menu(controller)
        controller.key_down.return_value = True
        self.assertTrue(interface.poll_menu(controller))
        self.assertTrue(interface.menu_open)

    def test_key_binding_capture_does_not_toggle_menu(self):
        interface = self.interface()
        controller = Mock()
        controller.key_down.return_value = False
        interface.poll_menu(controller)
        interface.capture = {'field': 'aim.key'}
        controller.key_down.return_value = True
        self.assertFalse(interface.poll_menu(controller))
        interface.capture = None
        self.assertFalse(interface.poll_menu(controller))
        self.assertFalse(interface.menu_open)

    @staticmethod
    def dispatch(arguments):
        tree = ast.parse(Path(syntax.__file__).read_text(encoding='utf-8'))
        guard = next(node for node in reversed(tree.body) if isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'")
        namespace = vars(syntax).copy()
        namespace['__name__'] = '__main__'
        namespace['main'] = Mock()
        namespace['run_external_standalone'] = Mock(return_value=17)
        namespace['run_external'] = Mock(return_value=19)
        with patch.object(sys, 'argv', ['main.py', *arguments]):
            try:
                exec(compile(ast.Module(body=guard.body, type_ignores=[]), syntax.__file__, 'exec'), namespace)
            except SystemExit as result:
                namespace['exit_code'] = result.code
        return namespace

    def test_external_argument_opens_main_external_tab(self):
        state = self.dispatch(['--external'])
        state['run_external_standalone'].assert_not_called()
        state['main'].assert_called_once_with(initial_page='external')
        state['run_external'].assert_not_called()
        self.assertNotIn('exit_code', state)

    def test_companion_arguments_keep_parent_and_stop_path(self):
        state = self.dispatch(['--external-companion', 'fixture', '1234', 'fixture.stop'])
        state['run_external'].assert_called_once_with('fixture', 1234, 'fixture.stop')
        state['run_external_standalone'].assert_not_called()
        state['main'].assert_not_called()
        self.assertEqual(state['exit_code'], 19)

    def test_malformed_companion_does_not_start_ui(self):
        for arguments in (['--external-companion'], ['--external-companion', 'fixture', 'bad', 'stop']):
            state = self.dispatch(arguments)
            self.assertEqual(state['exit_code'], 1)
            state['run_external'].assert_not_called()
            state['main'].assert_not_called()

    def test_plain_launch_still_uses_main(self):
        state = self.dispatch([])
        state['main'].assert_called_once_with()
        state['run_external_standalone'].assert_not_called()

    def test_standalone_defers_first_launch_acceptance_to_ui(self):
        with tempfile.TemporaryDirectory(prefix='syntax-external-test-') as directory:
            with patch.object(syntax.sys, 'platform', 'win32'), \
                patch.object(syntax, 'main', return_value=0) as run:
                self.assertEqual(syntax.run_external_standalone(directory), 0)
            self.assertFalse(syntax.ExternalSettings(directory).path.exists())
            run.assert_called_once_with(initial_page='external', directory=directory)

    def test_first_launch_countdown_and_acceptance_preserve_preferences(self):
        with tempfile.TemporaryDirectory(prefix='syntax-external-test-') as directory:
            interface = object.__new__(syntax.ExternalInterface)
            interface.store = syntax.ExternalSettings(directory)
            interface.config = interface.store.update(theme='ocean', opacity=.8, position=[80, 90])
            previous = copy.deepcopy(interface.config)
            interface.engine = Mock()
            interface.dpg = Mock()
            interface.ack_ready = 110.
            interface.ack_remaining = None
            with patch.object(syntax.time, 'monotonic', return_value=109.99):
                interface.accept_ack()
            self.assertEqual(interface.store.read(), previous)
            interface.engine.configure.assert_not_called()
            self.assertTrue(interface.update_ack(109.99))
            interface.dpg.configure_item.assert_called_with('external_ack_yes', enabled=False)
            self.assertTrue(interface.update_ack(110.))
            interface.dpg.configure_item.assert_called_with('external_ack_yes', enabled=True)
            with patch.object(syntax.time, 'monotonic', return_value=110.):
                interface.accept_ack()
            saved = interface.store.read()
            self.assertTrue(saved['enabled'])
            self.assertTrue(saved['acknowledged'])
            for key in ('theme', 'opacity', 'position', 'size', 'esp', 'aim', 'trigger', 'world'):
                self.assertEqual(saved[key], previous[key])
            self.assertIsNone(interface.ack_ready)
            self.assertFalse(interface.update_ack(120.))
            interface.engine.configure.assert_called_once_with(saved)


class ExternalCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='syntax-external-test-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = syntax.ExternalSettings(self.root)
        self.store.update(acknowledged=True, enabled=True, theme='ocean')
        self.runtime = {'pid': 1234, 'session': 'a' * 32, 'standalone': True, 'created': syntax.time.time()}

    def manager(self):
        manager = syntax.ExternalManager(self.root, syntax.__file__)
        manager.supported = Mock(return_value=True)
        return manager

    def test_main_startup_adopts_without_disabling_or_spawning(self):
        with patch.object(syntax.ExternalManager, 'supported', return_value=True), \
            patch.object(syntax, 'external_runtime', return_value=self.runtime), \
            patch.object(syntax.subprocess, 'Popen') as spawn:
            app = syntax.Api(self.root)
            try:
                self.assertTrue(app.settings.get('external_enabled'))
                self.assertTrue(self.store.read()['enabled'])
                app.external.start_if_enabled()
                self.assertTrue(app.external.status()['running'])
                self.assertEqual(app.external.session, self.runtime['session'])
                self.assertEqual(app.external.channel.commands(), [])
                spawn.assert_not_called()
            finally:
                app.shutdown()
        self.assertTrue(self.store.read()['enabled'])
        self.assertFalse((self.store.path.parent / 'session.stop').exists())

    def test_adoption_keeps_html_state_settings_and_commands_on_same_session(self):
        channel = syntax.ExternalUiChannel(self.root, self.runtime['session'])
        channel.publish_state({'state': 'ready', 'entities': [{'id': 17, 'display': 'Fixture'}], 'selected': 17}, True)
        syntax.atomic_json(self.store.path.parent / 'status.json', {**self.runtime,
            'state': 'ready', 'players': 1, 'message': 'Roblox connected'})
        manager = self.manager()
        with patch.object(syntax, 'external_runtime', return_value=self.runtime), \
            patch.object(syntax.subprocess, 'Popen') as spawn:
            manager.start_if_enabled()
            self.assertEqual(manager.status()['players'], 1)
            view = manager.view()
            self.assertEqual(view['data']['snapshot']['players'][0]['id'], 17)
            self.assertEqual(manager.channel.session, channel.session)
            self.assertEqual(channel.commands(), [])
            manager.command('select', {'id': 17})
            self.assertEqual(channel.commands(), [('select', {'id': 17})])
            manager.set_setting('esp.names', False)
            self.assertFalse(self.store.read()['esp']['names'])
            spawn.assert_not_called()

    def test_missing_runtime_reports_a_hidden_menu(self):
        manager = self.manager()
        with patch.object(syntax, 'external_runtime', return_value={}):
            self.assertFalse(manager.view()['data']['snapshot']['menu_open'])
        self.assertFalse(syntax.ExternalUiChannel(self.root, 'b' * 32).state()['menu_open'])

    def test_shutdown_does_not_stop_a_promoted_owned_process(self):
        manager = self.manager()
        process = manager.process = Mock(pid=1234)
        process.poll.return_value = None
        manager.session = self.runtime['session']
        with patch.object(syntax, 'external_runtime', return_value=self.runtime):
            manager.shutdown()
        process.wait.assert_not_called()
        process.terminate.assert_not_called()
        process.kill.assert_not_called()
        self.assertFalse(manager.stop_path.exists())
        self.assertIsNone(manager.process)

    def test_explicit_disable_still_disables_adopted_standalone(self):
        manager = self.manager()
        manager.active = True
        with patch.object(syntax, 'external_runtime', return_value=self.runtime):
            manager.status()
            manager.configure(False)
        self.assertFalse(self.store.read()['enabled'])
        self.assertTrue(self.store.read()['acknowledged'])

    def test_standalone_request_promotes_existing_shared_instance(self):
        instance = MagicMock(primary=False)
        path = self.store.path.parent / 'runtime.json'
        syntax.atomic_json(path, {**self.runtime, 'standalone': False})
        previous = path.read_bytes()
        with patch.object(syntax, 'SingleInstance', return_value=instance) as acquire, \
            patch.object(syntax, 'external_runtime', return_value={**self.runtime, 'standalone': False}):
            runtime = syntax.ExternalRuntime(self.root, standalone=True)
            self.assertFalse(runtime.primary)
            runtime.close()
        acquire.assert_called_once_with(self.store.path.parent / 'instance')
        claim = syntax.config_json((self.store.path.parent / 'standalone.json').read_bytes())
        self.assertEqual(claim, {'pid': 1234, 'session': self.runtime['session']})
        self.assertEqual(path.read_bytes(), previous)
        instance.close.assert_called_once()

    def test_matching_promotion_is_visible_before_owner_polls(self):
        syntax.atomic_json(self.store.path.parent / 'runtime.json', {**self.runtime, 'standalone': False})
        syntax.atomic_json(self.store.path.parent / 'standalone.json', {'pid': 1234, 'session': self.runtime['session']})
        with patch.object(syntax.sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=True):
            self.assertTrue(syntax.external_runtime(self.root)['standalone'])
        syntax.atomic_json(self.store.path.parent / 'standalone.json', {'pid': 1234, 'session': 'b' * 32})
        with patch.object(syntax.sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=True):
            self.assertFalse(syntax.external_runtime(self.root)['standalone'])

    def test_standalone_waits_for_a_closing_owner_to_release_guard(self):
        first = MagicMock(primary=False)
        replacement = MagicMock(primary=True)
        with patch.object(syntax, 'SingleInstance', side_effect=[first, replacement]), \
            patch.object(syntax, 'external_runtime', return_value={}), patch.object(syntax.time, 'sleep'):
            runtime = syntax.ExternalRuntime(self.root, standalone=True)
            self.assertTrue(runtime.primary)
            first.close.assert_called_once()
            replacement.listen.assert_called_once()
            runtime.close()
        replacement.close.assert_called_once()

    def test_stale_or_dead_runtime_is_not_adopted(self):
        path = self.store.path.parent / 'runtime.json'
        syntax.atomic_json(path, {**self.runtime, 'created': syntax.time.time() - 6})
        with patch.object(syntax.sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=True):
            self.assertEqual(syntax.external_runtime(self.root), {})
        syntax.atomic_json(path, self.runtime)
        with patch.object(syntax.sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=False):
            self.assertEqual(syntax.external_runtime(self.root), {})
        syntax.atomic_json(path, {**self.runtime, 'closing': True})
        with patch.object(syntax.sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=True):
            self.assertEqual(syntax.external_runtime(self.root), {})

    def test_simultaneous_main_initialization_and_standalone_keep_enabled(self):
        def read_runtime(directory):
            try:
                return syntax.config_json((Path(directory) / 'external' / 'runtime.json').read_bytes())
            except OSError:
                return {}
        barrier = threading.Barrier(2)
        errors = []
        runtime_holder = []
        manager = self.manager()
        def initialize():
            try:
                barrier.wait(2)
                manager.initialize(False)
            except Exception as error:
                errors.append(error)
        with patch.object(syntax, 'SingleInstance', return_value=MagicMock(primary=True)), \
            patch.object(syntax, 'external_runtime', side_effect=read_runtime):
            thread = threading.Thread(target=initialize)
            thread.start()
            barrier.wait(2)
            runtime_holder.append(syntax.ExternalRuntime(self.root, standalone=True))
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            self.assertTrue(self.store.read()['enabled'])
            runtime_holder[0].close()


if __name__ == '__main__':
    unittest.main()
