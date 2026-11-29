from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main as syntax


class IntPtr:

    def __init__(self, value):
        self.value = value

    def __int__(self):
        raise TypeError('IntPtr requires ToInt64')

    def ToInt64(self):
        return self.value


class NativeWindow:

    def __init__(self, handle, required=False):
        self.handle = handle
        self.InvokeRequired = required
        self.IsDisposed = False
        self.inside = not required
        self.opacity = 1.0
        self.writes = []

    @property
    def Handle(self):
        if not self.inside:
            raise AssertionError('Handle accessed outside UI thread')
        return self.handle

    @property
    def Opacity(self):
        if not self.inside:
            raise AssertionError('Opacity accessed outside UI thread')
        return self.opacity

    @Opacity.setter
    def Opacity(self, value):
        if not self.inside:
            raise AssertionError('Opacity changed outside UI thread')
        self.writes.append(value)
        self.opacity = value

    def Invoke(self, action):
        self.inside = True
        try:
            action()
        finally:
            self.inside = False


class StartupTests(unittest.TestCase):

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.temporary.cleanup)
        self.app = syntax.Api(self.temporary.name, controller=Mock())
        self.addCleanup(self.app.shutdown)
        self.starters = {}
        for name in ('_initialize_desktop', '_start_catalog', '_start_rpc', '_start_auto_updates', 'refresh_configs'):
            item = patch.object(self.app, name)
            self.starters[name] = item.start()
            self.addCleanup(item.stop)
        item = patch.object(self.app.external, 'start_if_enabled')
        self.starters['external'] = item.start()
        self.addCleanup(item.stop)

    def test_native_handle_accepts_python_and_dotnet_handles(self):
        for value in (0, 123, 0x123456789ABC):
            for handle in (value, IntPtr(value)):
                with self.subTest(value=value, handle=type(handle).__name__):
                    self.assertEqual(syntax.native_window_handle(NativeWindow(handle)), value)

    def test_opacity_converts_intptr_on_the_native_thread(self):
        native = NativeWindow(IntPtr(0x123456789ABC), required=True)
        self.app.window = types.SimpleNamespace(native=native)
        with patch.object(sys, 'platform', 'win32'), \
                patch.dict(sys.modules, {'System': types.SimpleNamespace(Action=lambda action: action)}), \
                patch.object(syntax, 'set_opacity') as opacity:
            result = self.app.apply_menu_opacity(.63)
        self.assertTrue(result['ok'], result)
        self.assertEqual(native.opacity, .63)
        self.assertFalse(native.inside)
        opacity.assert_called_once_with(0x123456789ABC, .63)

    def test_invalid_handle_fails_before_opacity_changes(self):
        native = NativeWindow(object())
        self.app.window = types.SimpleNamespace(native=native)
        with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'set_opacity') as opacity:
            self.assertFalse(self.app.apply_menu_opacity(.7)['ok'])
        self.assertEqual(native.writes, [])
        opacity.assert_not_called()

    def test_native_failure_cannot_expand_the_loading_window(self):
        self.app._startup_state['state'] = 'ready'
        self.app.window = object()
        with patch.object(self.app, 'apply_menu_opacity', return_value={'ok': False, 'error': 'Native failed'}), \
                patch.object(syntax, 'set_window_layout') as layout:
            self.assertFalse(self.app.show_main_window()['ok'])
        layout.assert_not_called()
        self.assertFalse(self.app._main_window_shown)

    def test_main_window_is_committed_only_after_native_setup(self):
        self.app._startup_state['state'] = 'ready'
        self.app.window = object()
        events = []

        def opacity():
            self.assertFalse(self.app._main_window_shown)
            events.append('opacity')
            return {'ok': True}

        def layout(window, main=False):
            self.assertFalse(self.app._main_window_shown)
            self.assertTrue(main)
            events.append('layout')

        with patch.object(self.app, 'apply_menu_opacity', side_effect=opacity), \
                patch.object(syntax, 'set_window_layout', side_effect=layout):
            self.assertTrue(self.app.show_main_window()['ok'])
            self.assertTrue(self.app.show_main_window()['ok'])
        self.assertEqual(events, ['opacity', 'layout', 'opacity'])
        self.assertTrue(self.app._main_window_shown)

    def test_failed_expansion_restores_loading_layout_and_can_retry(self):
        self.app._startup_state['state'] = 'ready'
        self.app.window = object()
        with patch.object(self.app, 'apply_menu_opacity', side_effect=[{'ok': True}, {'ok': False, 'error': 'Native failed'}]), \
                patch.object(syntax, 'set_window_layout') as layout:
            self.assertFalse(self.app.show_main_window()['ok'])
        self.assertEqual(layout.call_args_list, [call(self.app.window, main=True), call(self.app.window)])
        self.assertFalse(self.app._main_window_shown)
        with patch.object(self.app, 'apply_menu_opacity', return_value={'ok': True}), \
                patch.object(syntax, 'set_window_layout'):
            self.assertTrue(self.app.show_main_window()['ok'])

    def test_missing_window_does_not_commit_expansion(self):
        self.app._startup_state['state'] = 'ready'
        self.assertFalse(self.app.show_main_window()['ok'])
        self.assertFalse(self.app._main_window_shown)

    def test_pending_remote_update_cannot_block_local_readiness(self):
        requested = threading.Event()
        release = threading.Event()
        observed = []

        def check(owner, repo):
            observed.append(self.app._startup_state['state'])
            requested.set()
            if not release.wait(3):
                raise AssertionError('Update request was not released')
            return {'state': 'current'}

        with patch.object(syntax, 'check_release', side_effect=check), \
                patch.object(self.app._startup_checked, 'wait', side_effect=AssertionError('Startup waited for network')) as wait:
            try:
                self.app._run_startup()
                self.assertTrue(requested.wait(2))
                wait.assert_not_called()
                self.assertEqual(observed, ['ready'])
                self.assertFalse(self.app._startup_checked.is_set())
                self.assertEqual(self.app._startup_state['state'], 'ready')
                self.app.controller.start.assert_called_once()
            finally:
                release.set()
        self.assertTrue(self.app._startup_checked.wait(2))

    def test_late_update_still_notifies_the_ready_workspace(self):
        release = threading.Event()
        window = Mock()
        window.events.loaded.is_set.return_value = True
        self.app.window = window

        def check(owner, repo):
            if not release.wait(3):
                raise AssertionError('Update request was not released')
            return {'state': 'available', 'latest': 'v9.0', 'asset': 'Syntax.exe.zip'}

        with patch.object(syntax, 'check_release', side_effect=check):
            try:
                self.app._run_startup()
                self.assertEqual(self.app._startup_state['state'], 'ready')
            finally:
                release.set()
            self.assertTrue(self.app._startup_checked.wait(2))
        self.assertEqual(self.app._startup_state['state'], 'ready')
        self.assertEqual(self.app._startup_state['update_state'], 'available')
        self.assertIn('"state": "available"', window.run_js.call_args.args[0])

    def test_update_launch_failure_does_not_revert_readiness(self):
        with patch.object(self.app, 'check_updates', side_effect=RuntimeError('Network unavailable')):
            self.app._run_startup()
        self.assertEqual(self.app._startup_state['state'], 'ready')
        self.app.controller.start.assert_called_once()

    def test_main_starts_backend_before_webview_and_preserves_early_expansion(self):
        for early in (False, True):
            with self.subTest(early=early):
                events = []
                app = Mock()
                app.lock = threading.RLock()
                app._closing = False
                app._background = False
                app._main_window_shown = early
                app.settings.get.return_value = False
                window = MagicMock()
                window.events.loaded.wait.return_value = True
                instance = Mock(primary=True)
                app.start.side_effect = lambda: events.append('backend')

                def webview_start(callback, **kwargs):
                    events.append('webview')
                    callback()

                webview = types.SimpleNamespace(create_window=Mock(return_value=window), start=webview_start)
                with patch.dict(sys.modules, {'webview': webview}), \
                        patch.object(syntax, 'SingleInstance', return_value=instance), \
                        patch.object(syntax, 'Api', return_value=app), \
                        patch.object(syntax, 'configure_logging'), \
                        patch.object(syntax, 'render_html', return_value='html'), \
                        patch.object(syntax, 'prepare_wine_webview'), \
                        patch.object(syntax, 'set_window_layout') as layout:
                    syntax.main()
                self.assertEqual(events, ['backend', 'webview'])
                app.start.assert_called_once()
                if early:
                    layout.assert_not_called()
                else:
                    layout.assert_called_once_with(window)
                window.show.assert_called_once()
                app.shutdown.assert_called_once()


@unittest.skipUnless(shutil.which('node'), 'Node.js required for UI regression checks')
class UiStartupTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / 'ui.html').read_text(encoding='utf-8')

    def run_js(self, body, functions=('updateStartup',)):
        declarations = []
        for name in functions:
            match = re.search(r'^(?:async )?function ' + name + r'\([^\n]*\).*?^}', self.html, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(match, name)
            declarations.append(match.group())
        harness = r'''
const assert = require('node:assert/strict');
const events = [];
const timers = new Map();
let timerId = 0, pollTimer, startupTimer;
const setTimeout = (callback, delay) => { timers.set(++timerId, { callback, delay }); return timerId; };
const clearTimeout = id => timers.delete(id);
let requestAnimationFrame = callback => callback();
const classes = new Set(['starting']);
const elements = Object.fromEntries(['startup-screen', 'workspace-shell', 'startup-message', 'desktop'].map(id => [id, {
  hidden: id === 'workspace-shell', inert: id === 'workspace-shell', attributes: {}, textContent: '',
  setAttribute(name, value) { this.attributes[name] = value; },
  removeAttribute(name) { delete this.attributes[name]; },
  contains() { return false; },
}]));
const document = {
  hidden: false, activeElement: null,
  body: { classList: { add: name => classes.add(name), remove: name => classes.delete(name) } },
  getElementById: id => elements[id], querySelector: () => null,
};
const window = { pywebview: { api: { get_state() {} } } };
const app = { loaded: false, ready: false, opening: false, startupDelayed: false,
  startupState: { state: 'ready' }, update: { state: 'current' }, windowActive: true };
let render = () => events.push('render');
const updateEffects = () => events.push('effects');
const updateRelease = () => events.push('release');
let api = async method => { events.push(method); return { ok: true }; };
'''
        script = harness + '\n(async () => {\n' + '\n'.join(declarations) + '\n' + body + '\n})().then(() => console.log("Startup UI regression passed.")).catch(error => { console.error(error); process.exitCode = 1; });\n'
        result = subprocess.run(['node', '-'], input=script, text=True, capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), 'Startup UI regression passed.')

    def test_workspace_is_rendered_visible_and_painted_before_native_resize(self):
        self.run_js(r'''
const frames = [];
requestAnimationFrame = callback => frames.push(callback);
api = async method => {
  assert.equal(method, 'show_main_window');
  assert.equal(events[0], 'render');
  assert.equal(elements['startup-screen'].hidden, true);
  assert.equal(elements['workspace-shell'].hidden, false);
  assert.equal(elements['workspace-shell'].inert, true);
  assert.equal(classes.has('starting'), false);
  assert.equal(app.ready, false);
  events.push('native');
  return { ok: true };
};
const opening = updateStartup();
assert.deepEqual(events, ['render']);
frames.shift()();
assert.equal(events.includes('native'), false);
frames.shift()();
await opening;
assert.equal(app.ready, true);
assert.equal(app.opening, false);
assert.equal(elements['workspace-shell'].inert, false);
assert.equal(elements.desktop.attributes['aria-busy'], 'false');
assert.equal(timers.size, 0);
''')

    def test_failed_native_reveal_can_retry(self):
        self.run_js(r'''
api = async () => ({ ok: false });
await updateStartup();
assert.equal(app.ready, false);
assert.equal(app.opening, false);
assert.equal(elements['startup-screen'].hidden, false);
assert.equal(elements['workspace-shell'].hidden, true);
assert.equal(elements['workspace-shell'].inert, true);
assert.equal(classes.has('starting'), true);
api = async () => ({ ok: true });
await updateStartup();
assert.equal(app.ready, true);
assert.equal(app.opening, false);
''')

    def test_render_failure_happens_before_native_resize_and_can_retry(self):
        self.run_js(r'''
render = () => { throw new Error('Transient render failure'); };
await updateStartup();
assert.equal(events.includes('show_main_window'), false);
assert.equal(app.ready, false);
assert.equal(app.opening, false);
render = () => events.push('render');
await updateStartup();
assert.equal(app.ready, true);
''')

    def test_rejected_native_reveal_releases_the_opening_guard(self):
        self.run_js(r'''
api = async () => { throw new Error('Temporary bridge failure'); };
await updateStartup();
assert.equal(app.ready, false);
assert.equal(app.opening, false);
assert.equal(elements['workspace-shell'].hidden, true);
api = async () => ({ ok: true });
await updateStartup();
assert.equal(app.ready, true);
''')

    def test_suspended_animation_frames_do_not_stall_reveal(self):
        self.run_js(r'''
requestAnimationFrame = () => {};
const opening = updateStartup();
assert.equal(app.ready, false);
assert.equal(events.includes('show_main_window'), false);
const fallback = [...timers.values()].find(timer => timer.delay === 50);
assert.ok(fallback);
fallback.callback();
await opening;
assert.equal(app.ready, true);
''')

    def test_hidden_startup_does_not_wait_for_animation_frames(self):
        self.run_js(r'''
document.hidden = true;
requestAnimationFrame = () => { throw new Error('Hidden frame requested'); };
await updateStartup();
assert.equal(app.ready, true);
''')

    def test_bridge_must_expose_get_state_before_init_is_latched(self):
        self.run_js(r'''
let polls = 0;
async function poll() { polls++; }
window.pywebview.api = {};
await init();
assert.equal(app.loaded, false);
assert.equal(polls, 0);
assert.equal(timers.size, 0);
window.pywebview.api.get_state = () => {};
await init();
assert.equal(app.loaded, true);
assert.equal(polls, 1);
assert.equal(timers.size, 1);
await init();
assert.equal(polls, 1);
assert.equal(timers.size, 1);
''', functions=('init', 'schedulePoll'))

    def test_initial_and_repeated_poll_errors_keep_recovery_scheduled(self):
        self.run_js(r'''
let polls = 0;
async function poll() {
  if (++polls < 3) throw new Error('Temporary poll failure');
  await updateStartup();
}
await init();
assert.equal(app.loaded, true);
assert.equal(app.startupDelayed, true);
assert.equal(polls, 1);
assert.equal(timers.size, 1);
await timers.get(pollTimer).callback();
assert.equal(polls, 2);
assert.equal(timers.size, 1);
await timers.get(pollTimer).callback();
assert.equal(polls, 3);
assert.equal(app.ready, true);
assert.equal(app.opening, false);
assert.equal(timers.size, 1);
''', functions=('updateStartup', 'init', 'schedulePoll'))


if __name__ == '__main__':
    unittest.main()
