import ctypes
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


class MemoryTests(unittest.TestCase):

    def test_import_defers_http_libraries(self):
        script = 'import sys, main; assert "requests" not in sys.modules; main.requests.get; assert "requests" in sys.modules'
        subprocess.run([sys.executable, '-c', script], cwd=Path(syntax.__file__).parent, check=True, timeout=30)

    def test_flag_names_match_materialized_names(self):
        offsets = {'FFlagAlpha': 1, 'DFFlagAlpha': 2, 'FIntBeta': 3, 'Plain': 4, 'DFLogGamma': 5}
        expected = frozenset(syntax.flag_parts(name)[1] for name in offsets)
        names = syntax.FlagNames(offsets)
        self.assertEqual(names, expected)
        self.assertEqual(len(names), 4)
        for name in ('Alpha', 'Beta', 'Plain', 'Gamma', 'FFlagAlpha', 'FIntPlain', 'Missing', '', None):
            self.assertEqual(name in names, name in expected, name)

    def test_default_lookup_resolves_only_unique_suffixes(self):
        document = {'FIntSingle': 1, 'FIntShared': 2, 'DFIntShared': 3, 'Plain': True}
        with tempfile.TemporaryDirectory() as directory:
            defaults = syntax.FlagDefaults(directory)
            defaults.values = defaults.parse(json.dumps(document).encode())
            self.assertEqual(defaults.find('Single'), ('FIntSingle', '1'))
            self.assertIsNone(defaults.find('Shared'))
            self.assertEqual(defaults.find('Shared', 'DFInt'), ('DFIntShared', '3'))
            self.assertEqual(defaults.find(' Plain '), ('Plain', 'true'))
            self.assertIsNone(defaults.find('FFlagSingle'))

    def test_cached_offsets_are_isolated_from_callers(self):
        document = {'version': 'x', 'flags': {'A': 1}, 'layout': {'B': 2}}
        copied = syntax.copy_offsets(document)
        copied['flags']['A'] = copied['layout']['B'] = 9
        self.assertEqual(document, {'version': 'x', 'flags': {'A': 1}, 'layout': {'B': 2}})

    def test_overlay_strips_match_whole_frame(self):
        for size in ((97, 64), (97, 65), (40, 200)):
            for mode in ('RGBA', 'RGBa'):
                with self.subTest(size=size, mode=mode):
                    image = Image.new('RGBA', size)
                    ImageDraw.Draw(image).ellipse((5, 5, size[0] - 3, size[1] - 2), fill=(200, 90, 30, 120))
                    image = image.convert(mode)
                    expected = (image if mode == 'RGBa' else image.convert('RGBa')).tobytes('raw', 'BGRa')
                    buffer = ctypes.create_string_buffer(len(expected))
                    overlay = object.__new__(syntax.ExternalOverlay)
                    overlay.native, overlay.handle, overlay.size = MagicMock(), 1, size
                    overlay.screen = overlay.dc = overlay.bitmap = 1
                    overlay.bits, overlay.visible = ctypes.c_void_p(ctypes.addressof(buffer)), False
                    with patch.object(ctypes, 'byref', lambda value: value):
                        overlay.draw(image, (0, 0, *size))
                    self.assertEqual(buffer.raw, expected)

    def activity_app(self):
        app = object.__new__(syntax.Api)
        app.window, app.window_active = Mock(), True
        return app

    def test_memory_is_trimmed_once_after_hiding(self):
        app = self.activity_app()
        with patch.object(syntax, 'trim_process_memory') as trim, patch.object(syntax, 'set_browser_memory') as browser:
            app.set_window_activity(False)
            app.set_window_activity(False)
            trim.assert_called_once_with()
            app.set_window_activity(True)
            trim.assert_called_once_with()
        self.assertEqual([call.args[1] for call in browser.call_args_list], [False, False, True])
        self.assertTrue(app.window_active)

    def windows_modules(self):
        level = types.SimpleNamespace(Normal='normal', Low='low')
        names = ('System', 'Microsoft', 'Microsoft.Web', 'Microsoft.Web.WebView2', 'Microsoft.Web.WebView2.Core')
        modules = {name: types.ModuleType(name) for name in names}
        modules['System'].Action = lambda call: call
        modules['Microsoft.Web.WebView2.Core'].CoreWebView2MemoryUsageTargetLevel = level
        return modules

    def test_browser_memory_level_follows_visibility(self):
        window = Mock()
        window.native.IsDisposed = False
        window.native.BeginInvoke = lambda call: call()
        with patch.dict(sys.modules, self.windows_modules()), patch.object(sys, 'platform', 'win32'):
            for active, expected in ((False, 'low'), (True, 'normal')):
                syntax.set_browser_memory(window, active)
                self.assertEqual(window.native.webview.CoreWebView2.MemoryUsageTargetLevel, expected)

    def test_unsupported_browser_runtime_keeps_window_usable(self):
        class Core:
            @property
            def MemoryUsageTargetLevel(self):
                return None

            @MemoryUsageTargetLevel.setter
            def MemoryUsageTargetLevel(self, value):
                raise RuntimeError('No such interface')
        window = Mock()
        window.native.IsDisposed = False
        window.native.webview.CoreWebView2 = Core()
        window.native.BeginInvoke = lambda call: call()
        with patch.dict(sys.modules, self.windows_modules()), patch.object(sys, 'platform', 'win32'):
            syntax.set_browser_memory(window, False)

    def test_process_trim_requests_unlimited_working_set(self):
        library = Mock()
        with patch.object(sys, 'platform', 'win32'), patch.object(ctypes, 'WinDLL', return_value=library, create=True):
            syntax.trim_process_memory()
        handle, minimum, maximum = library.SetProcessWorkingSetSize.call_args.args
        self.assertEqual(handle.value, ctypes.c_void_p(-1).value)
        self.assertEqual((minimum, maximum), (ctypes.c_size_t(-1).value,) * 2)


if __name__ == '__main__':
    unittest.main()
