from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main as syntax


class ExternalLaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.request = self.root / 'launch-page.json'
        self.app = Mock()
        self.app.lock = threading.RLock()
        self.app._closing = False
        self.app._background = False
        self.app._main_window_shown = False
        self.app.settings.get.return_value = False
        self.app.settings.preferences.return_value = {"snow": False}
        self.window = MagicMock()
        self.window.events.loaded.wait.return_value = True
        self.instance = Mock(primary=True)
        self.after_start = lambda: None
        self.webview = types.SimpleNamespace(create_window=Mock(return_value=self.window), start=self.start)
        self.mocks = {}
        for name, arguments in {
            'SingleInstance': {'return_value': self.instance},
            'Api': {'return_value': self.app},
            'configure_logging': {},
            'render_html': {'return_value': 'html'},
            'prepare_wine_webview': {},
            'set_window_layout': {},
        }.items():
            item = patch.object(syntax, name, **arguments)
            self.mocks[name] = item.start()
            self.addCleanup(item.stop)
        item = patch.dict(sys.modules, {'webview': self.webview})
        item.start()
        self.addCleanup(item.stop)

    def start(self, callback, **arguments):
        callback()
        self.after_start()

    def test_external_initial_page_preserves_directory_and_preferences(self):
        syntax.main(initial_page='external', directory=self.root)
        self.mocks['Api'].assert_called_once_with(self.root, background=False)
        self.mocks['SingleInstance'].assert_called_once_with(self.root)
        self.mocks['configure_logging'].assert_called_once_with(self.root)
        self.assertEqual(self.mocks['render_html'].call_args.kwargs, {'initial_page': 'external'})
        self.window.run_js.assert_called_once_with('switchPage("external");')
        self.assertFalse(self.request.exists())
        self.assertFalse(syntax.ExternalSettings(self.root).path.exists())
        self.window.show.assert_called_once()
        self.app.shutdown.assert_called_once()

    def test_plain_launch_keeps_default_page(self):
        syntax.main(directory=self.root)
        self.assertEqual(self.mocks['render_html'].call_args.kwargs, {'initial_page': 'flags'})
        self.window.run_js.assert_not_called()
        self.assertFalse(self.request.exists())

    def test_external_request_switches_existing_application(self):
        secondary = Mock(primary=False)
        self.mocks['SingleInstance'].side_effect = [self.instance, secondary]

        def existing():
            syntax.main(initial_page='external', directory=self.root)
            self.assertTrue(self.request.exists())
            self.instance.listen.call_args.args[0]()

        self.after_start = existing
        syntax.main(directory=self.root)
        self.assertEqual(self.mocks['SingleInstance'].call_args_list, [call(self.root), call(self.root)])
        self.mocks['Api'].assert_called_once()
        self.webview.create_window.assert_called_once()
        self.window.run_js.assert_called_once_with('switchPage("external");')
        self.app.desktop.restore.assert_called_once()
        secondary.close.assert_called_once()
        self.assertFalse(self.request.exists())

    def test_stale_page_request_is_discarded(self):
        syntax.atomic_json(self.request, {'page': 'external', 'created': syntax.time.time() - 60})
        syntax.main(directory=self.root)
        self.window.run_js.assert_not_called()
        self.assertFalse(self.request.exists())

    def test_invalid_page_request_does_not_block_restore(self):
        def invalid():
            syntax.atomic_json(self.request, {'page': 'external', 'created': 'invalid'})
            self.instance.listen.call_args.args[0]()

        self.after_start = invalid
        syntax.main(directory=self.root)
        self.window.run_js.assert_not_called()
        self.app.desktop.restore.assert_called_once()
        self.assertFalse(self.request.exists())


class ExternalInitialPageTests(unittest.TestCase):
    def test_render_html_selects_only_supported_initial_page(self):
        for page, expected in (('external', 'external'), ('flags', 'flags'), ('unsupported', 'flags')):
            with self.subTest(page=page):
                html = syntax.render_html(initial_page=page)
                self.assertIn('window.syntaxInitialPage = "' + expected + '";', html)
                self.assertNotIn("window.syntaxInitialPage = 'flags';", html)


if __name__ == '__main__':
    unittest.main()
