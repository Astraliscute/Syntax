import base64
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax
from PIL import Image


def image_data(size=(80, 60), color='red', format='PNG'):
    output = io.BytesIO()
    Image.new('RGB', size, color).save(output, format=format)
    return output.getvalue()


def image_url(raw):
    return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')


def html_preferences(settings=None):
    html = syntax.render_html(settings)
    return json.JSONDecoder().raw_decode(html.split('window.syntaxPreferences = ', 1)[1])[0]


class NativeWindow:

    def __init__(self, required=True):
        self.InvokeRequired = required
        self.IsDisposed = False
        self.inside = not required
        self.invocations = 0
        self.opacity = 1.0

    @property
    def Handle(self):
        if not self.inside:
            raise AssertionError('Wrong UI thread')
        return 123

    @property
    def Opacity(self):
        if not self.inside:
            raise AssertionError('Wrong UI thread')
        return self.opacity

    @Opacity.setter
    def Opacity(self, value):
        if not self.inside:
            raise AssertionError('Wrong UI thread')
        self.opacity = value

    def Invoke(self, action):
        self.invocations += 1
        self.inside = True
        try:
            action()
        finally:
            self.inside = False


class CustomizeTests(unittest.TestCase):

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.app = syntax.Api.__new__(syntax.Api)
        self.app.settings = syntax.Settings(self.directory)
        self.app.lock = threading.RLock()
        self.app.window = None
        self.app._ui_context = threading.local()
        self.app.unlock_service = syntax.ExternalUnlockService(self.app)
        self.app.log = Mock()
        self.app.desktop = Mock()
        self.app.desktop.icon = None
        self.app.desktop.ready = threading.Event()
        self.app.external = Mock()
        self.app.external.settings.read.return_value = {'acknowledged': True}
        self.app.controller = Mock()
        self.app._services_started = False
        self.app._closing = False
        self.app._main_window_shown = False
        self.app._startup_state = {'state': 'ready'}
        self.startup = patch.object(syntax, 'set_startup').start()
        self.addCleanup(patch.stopall)
        with syntax._wallpaper_cache_lock:
            syntax._wallpaper_cache.clear()
        self.addCleanup(syntax._wallpaper_cache.clear)

    def upload(self, name='Original Name.png', raw=None):
        result = self.app.import_wallpaper(name, image_url(raw if raw is not None else image_data()))
        self.assertTrue(result['ok'], result)
        return result

    def use_native(self, required=True):
        native = NativeWindow(required)
        self.app.window = types.SimpleNamespace(native=native)
        return native

    def test_default_customization_matches_rendered_preferences(self):
        expected = {'theme': 'purple', 'wallpaper': 'builtin-grid', 'wallpaper_name': 'Light Grid',
            'wallpaper_tint': True, 'custom_color': '', 'menu_opacity': 1.0}
        self.assertEqual({key: self.app.settings.get(key) for key in expected}, expected)
        self.assertEqual(syntax.THEME_COLORS['purple'], '#b09bc9')
        self.assertFalse(self.app.settings.path.exists())
        for settings in (None, {}):
            with self.subTest(settings=settings):
                preferences = html_preferences(settings)
                self.assertEqual({key: preferences[key] for key in expected}, expected)

    def test_rendered_html_waits_for_native_bridge(self):
        html = syntax.render_html()
        self.assertIn('window.syntaxNative = true;', html)
        self.assertNotIn('window.syntaxNative = false;', html)
        self.assertIn('if (!window.syntaxNative && !window.pywebview?.api)', html)
        self.assertIn('if (app.loaded || !window.pywebview?.api) return;', html)

    def test_settings_without_wallpaper_use_default(self):
        saved = {'theme': 'ocean', 'menu_opacity': .7}
        syntax.atomic_json(self.app.settings.path, saved)
        self.app.settings = syntax.Settings(self.directory)
        preferences = html_preferences(saved)
        expected = {**saved, 'wallpaper': 'builtin-grid', 'wallpaper_name': 'Light Grid'}
        self.assertEqual({key: self.app.settings.get(key) for key in expected}, expected)
        self.assertEqual({key: preferences[key] for key in expected}, expected)

    def test_saved_none_does_not_use_default(self):
        for saved in ({'wallpaper': ''}, {'wallpaper': '', 'wallpaper_name': 'Purple Nebula'}):
            with self.subTest(saved=saved):
                syntax.atomic_json(self.app.settings.path, saved)
                self.app.settings = syntax.Settings(self.directory)
                self.assertEqual(self.app.settings.get('wallpaper'), '')
                self.assertEqual(self.app.settings.get('wallpaper_name'), '')
                listed = self.app.list_wallpapers()
                self.assertTrue(listed['ok'])
                for key in ('current', 'name', 'url'):
                    self.assertEqual(listed[key], '')
                self.assertFalse(any(item['selected'] for item in listed['suggestions']))
                preferences = html_preferences(saved)
                self.assertEqual(preferences['wallpaper'], '')
                self.assertEqual(preferences['wallpaper_name'], '')
                self.app.settings.set_many({})
                reloaded = syntax.Settings(self.directory)
                self.assertEqual(reloaded.get('wallpaper'), '')
                self.assertEqual(reloaded.get('wallpaper_name'), '')

    def test_wallpaper_tint_persists_and_old_positional_calls_preserve_it(self):
        result = self.app.save_preferences(True, True, wallpaper_tint=False)
        self.assertTrue(result['ok'], result)
        self.assertFalse(result['preferences']['wallpaper_tint'])
        self.assertFalse(syntax.Settings(self.directory).get('wallpaper_tint'))
        self.assertFalse(html_preferences(self.app.settings.preferences())['wallpaper_tint'])
        result = self.app.save_preferences(True, True, True, 'purple', True, True, True, True, False, False, None, '', 1)
        self.assertTrue(result['ok'], result)
        self.assertFalse(result['preferences']['wallpaper_tint'])
        self.app.external.configure.assert_not_called()
        bridge = syntax.UiBridge(self.app)
        result = bridge.save_preferences(True, True, True, 'purple', True, True, True, True, False, False, None, '', 1, True)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['preferences']['wallpaper_tint'])
        self.assertTrue(syntax.Settings(self.directory).get('wallpaper_tint'))

    def test_wallpaper_tint_requires_a_boolean_and_invalid_saved_values_use_default(self):
        self.app.settings.set_many({})
        before = self.app.settings.path.read_bytes()
        for value in (0, 1, 'false', [], {}):
            with self.subTest(value=value):
                self.assertFalse(self.app.save_preferences(True, True, wallpaper_tint=value)['ok'])
                with self.assertRaisesRegex(ValueError, 'Invalid wallpaper tint'):
                    self.app.settings.set('wallpaper_tint', value)
                self.assertEqual(self.app.settings.path.read_bytes(), before)
                syntax.atomic_json(self.app.settings.path, {'wallpaper_tint': value, 'wallpaper': 'builtin-nebula'})
                restored = syntax.Settings(self.directory)
                self.assertTrue(restored.get('wallpaper_tint'))
                self.assertEqual(restored.get('wallpaper'), 'builtin-nebula')
                self.assertTrue(html_preferences({'wallpaper_tint': value})['wallpaper_tint'])
                self.app.settings.path.write_bytes(before)

    def test_tint_change_preserves_builtin_urls_and_skips_native_integrations(self):
        before = self.app.list_wallpapers()
        self.assertTrue(self.app.save_preferences(True, True, wallpaper_tint=False)['ok'])
        self.assertEqual(self.app.list_wallpapers(), before)
        self.app.desktop.set_theme.assert_not_called()
        self.app.external.configure.assert_not_called()
        self.app.controller.set_LockF.assert_not_called()

    def test_wallpaper_uses_settings_directory(self):
        with patch.object(syntax, 'data_directory', side_effect=AssertionError('Global directory used')):
            result = self.upload('Gökyüzü güzel.jpeg')
            listed = self.app.list_wallpapers()
        path = self.directory / 'wallpapers' / result['current']
        self.assertTrue(path.is_file())
        self.assertEqual(result, listed)
        self.assertEqual(result['name'], 'Gökyüzü güzel.jpeg')
        self.assertTrue(result['wallpapers'][0]['selected'])
        self.assertEqual(result['wallpapers'][0]['name'], result['name'])
        saved = json.loads(self.app.settings.path.read_text())
        self.assertEqual(saved['wallpaper'], result['current'])
        self.assertEqual(saved['wallpaper_names'][result['current']], result['name'])

    def test_builtin_wallpapers_are_listed_selected_and_reloaded(self):
        expected = (
            ('builtin-nebula', 'Purple Nebula'),
            ('builtin-aurora', 'Lavender Aurora'),
            ('builtin-grid', 'Light Grid'),
            ('builtin-peaks', 'Purple Peaks'),
            ('builtin-bokeh', 'Soft Bokeh'),
        )
        self.assertEqual(syntax.BUILTIN_WALLPAPER_NAMES, expected)
        listed = self.app.list_wallpapers()
        self.assertTrue(listed['ok'])
        self.assertEqual([(item['id'], item['name']) for item in listed['suggestions']], list(expected))
        self.assertEqual(listed['current'], 'builtin-grid')
        self.assertEqual(listed['name'], 'Light Grid')
        self.assertEqual([item['id'] for item in listed['suggestions'] if item['selected']], ['builtin-grid'])
        self.assertTrue(all(item['url'].startswith('data:image/jpeg;base64,') for item in listed['suggestions']))
        for identifier, name in expected:
            with self.subTest(identifier=identifier):
                selected = self.app.select_wallpaper(identifier)
                self.assertTrue(selected['ok'])
                self.assertEqual(selected['current'], identifier)
                self.assertEqual(selected['name'], name)
                self.assertEqual(selected['url'], next(item['url'] for item in selected['suggestions'] if item['id'] == identifier))
                self.assertEqual([item['id'] for item in selected['suggestions'] if item['selected']], [identifier])
                self.app.settings = syntax.Settings(self.directory)
                self.assertEqual(self.app.settings.get('wallpaper'), identifier)
                self.assertEqual(self.app.settings.get('wallpaper_name'), name)
                self.assertEqual(self.app.list_wallpapers()['url'], selected['url'])
        self.app.select_wallpaper('')
        self.assertEqual(self.app.list_wallpapers()['current'], '')

    def test_saved_builtin_wallpaper_names_are_canonical_english(self):
        legacy_names = ('Mor Nebula', 'Lavanta Aurora', 'Isik Izgarasi', 'Mor Daglar', 'Isik Noktalari')
        for (identifier, name), legacy_name in zip(syntax.BUILTIN_WALLPAPER_NAMES, legacy_names):
            with self.subTest(identifier=identifier):
                saved = {'wallpaper': identifier, 'wallpaper_name': legacy_name}
                syntax.atomic_json(self.app.settings.path, saved)
                self.app.settings = syntax.Settings(self.directory)
                self.assertEqual(self.app.settings.get('wallpaper'), identifier)
                self.assertEqual(self.app.settings.get('wallpaper_name'), name)
                listed = self.app.list_wallpapers()
                self.assertEqual(listed['current'], identifier)
                self.assertEqual(listed['name'], name)
                preferences = html_preferences(saved)
                self.assertEqual(preferences['wallpaper'], identifier)
                self.assertEqual(preferences['wallpaper_name'], name)

    def test_original_names_survive_selection_and_restart(self):
        first = self.upload('Original Name.jpg')
        self.upload('Second Photo.png')
        self.app.settings = syntax.Settings(self.directory)
        selected = self.app.select_wallpaper(first['current'])
        self.assertTrue(selected['ok'])
        self.assertEqual(selected['name'], 'Original Name.jpg')
        self.assertEqual(syntax.Settings(self.directory).get('wallpaper_name'), selected['name'])
        preferences = html_preferences({key: self.app.settings.get(key) for key in ('wallpaper', 'wallpaper_name')})
        self.assertEqual(preferences['wallpaper'], first['current'])
        self.assertEqual(preferences['wallpaper_name'], 'Original Name.jpg')

    def test_selection_can_be_cleared(self):
        self.upload()
        cleared = self.app.select_wallpaper('')
        self.assertTrue(cleared['ok'])
        for key in ('current', 'name', 'url'):
            self.assertEqual(cleared[key], '')
        self.assertTrue(cleared['wallpapers'])
        self.assertFalse(any(item['selected'] for item in cleared['wallpapers']))
        self.assertFalse(any(item['selected'] for item in cleared['suggestions']))
        restored = syntax.Settings(self.directory)
        self.assertEqual(restored.get('wallpaper'), '')
        self.assertEqual(restored.get('wallpaper_name'), '')

    def test_import_keeps_aspect_and_bounds(self):
        for size in ((4000, 2000), (2000, 4000), (120, 80)):
            with self.subTest(size=size):
                result = self.upload(raw=image_data(size))
                raw = base64.b64decode(result['url'].split(',', 1)[1])
                with Image.open(io.BytesIO(raw)) as image:
                    self.assertLessEqual(image.width, 2560)
                    self.assertLessEqual(image.height, 1440)
                    self.assertAlmostEqual(image.width / image.height, size[0] / size[1], places=2)
                    self.assertLessEqual(image.width, size[0])
                    self.assertLessEqual(image.height, size[1])
                    self.assertEqual(image.format, 'PNG')
                self.assertLessEqual(len(raw), syntax.WALLPAPER_LIMIT)

    def test_noisy_jpeg_fits_output_limit(self):
        image = Image.frombytes('RGB', (2600, 1500), random.Random(5).randbytes(2600 * 1500 * 3))
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=80)
        raw = output.getvalue()
        self.assertLess(len(raw), syntax.WALLPAPER_LIMIT)
        result = self.upload('Noisy.jpg', raw)
        content = base64.b64decode(result['url'].split(',', 1)[1])
        self.assertLessEqual(len(content), syntax.WALLPAPER_LIMIT)
        with Image.open(io.BytesIO(content)) as saved:
            saved.load()
            self.assertLessEqual(saved.width, 2560)
            self.assertLessEqual(saved.height, 1440)
            self.assertAlmostEqual(saved.width / saved.height, 26 / 15, places=2)

    def test_input_length_is_checked_before_decode(self):
        encoded = 'A' * (4 * ((syntax.WALLPAPER_LIMIT + 2) // 3) + 1)
        with patch.object(base64, 'b64decode', side_effect=AssertionError('Decoded oversized input')):
            result = self.app.import_wallpaper('Huge.png', 'data:image/png;base64,' + encoded)
        self.assertFalse(result['ok'])
        self.assertFalse(self.app.settings.path.exists())

    def test_raw_size_and_pixels_are_limited(self):
        result = self.app.import_wallpaper('Huge.png', image_url(b'a' * (syntax.WALLPAPER_LIMIT + 1)))
        self.assertFalse(result['ok'])
        with patch.object(syntax, 'WALLPAPER_MAX_PIXELS', 100):
            result = self.app.import_wallpaper('Pixels.png', image_url(image_data((11, 10))))
        self.assertFalse(result['ok'])
        self.assertFalse((self.directory / 'wallpapers').exists())

    def test_invalid_import_does_not_mutate(self):
        valid = self.upload()
        previous = self.app.settings.path.read_bytes()
        for value in (None, '', 'data:text/plain;base64,YQ==', 'data:image/png;base64,!!!!', image_url(b'invalid')):
            self.assertFalse(self.app.import_wallpaper('Invalid.png', value)['ok'])
        self.assertEqual(self.app.settings.path.read_bytes(), previous)
        self.assertEqual(self.app.list_wallpapers()['current'], valid['current'])

    def test_selection_rejects_paths_and_bad_content(self):
        current = self.upload()['current']
        root = self.directory / 'wallpapers'
        bad = root / 'bad-12345678.png'
        bad.write_bytes(b'not PNG')
        oversized = root / 'huge-12345678.png'
        with oversized.open('wb') as stream:
            stream.truncate(syntax.WALLPAPER_LIMIT + 1)
        linked = root / 'link-12345678.png'
        try:
            linked.symlink_to(root / current)
        except (OSError, NotImplementedError):
            linked = None
        values = [None, 1, '../' + current, str(root / current), 'missing-12345678.png', bad.name, oversized.name]
        if linked is not None:
            values.append(linked.name)
        for value in values:
            with self.subTest(value=value):
                self.assertFalse(self.app.select_wallpaper(value)['ok'])
                self.assertEqual(self.app.settings.get('wallpaper'), current)
        listed = self.app.list_wallpapers()
        self.assertTrue(listed['ok'])
        self.assertEqual([item['file'] for item in listed['wallpapers']], [current])

    def test_selected_item_survives_gallery_cap(self):
        first = self.upload('Old Selected.jpg')
        directory = self.directory / 'wallpapers'
        stamp = (directory / first['current']).stat().st_mtime_ns
        for index in range(15):
            path = directory / f'other-{index:08x}.png'
            path.write_bytes(image_data())
            os.utime(path, ns=(stamp + index + 1, stamp + index + 1))
        listed = self.app.list_wallpapers()
        self.assertEqual(len(listed['wallpapers']), 12)
        selected = [item for item in listed['wallpapers'] if item['selected']]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]['file'], first['current'])
        self.assertEqual(selected[0]['name'], first['name'])

    def test_warm_gallery_reuses_thumbnails_without_decoding(self):
        expected = self.upload()
        with patch.object(Image, 'open', side_effect=AssertionError('Decoded cached image')), \
                patch.object(syntax, 'read_limited', wraps=syntax.read_limited) as read:
            for _ in range(5):
                self.assertEqual(self.app.list_wallpapers(), expected)
        self.assertEqual(read.call_count, 5)

    def test_gallery_cache_never_retains_full_images(self):
        expected = self.upload()
        cached = list(syntax._wallpaper_cache.values())
        self.assertNotIn(expected['url'], cached)
        self.assertIn(expected['wallpapers'][0]['url'], cached)

    def test_cache_invalidates_when_file_changes(self):
        first = self.upload()
        path = self.directory / 'wallpapers' / first['current']
        path.write_bytes(image_data(color='blue'))
        second = self.app.list_wallpapers()
        self.assertTrue(second['ok'])
        self.assertNotEqual(first['url'], second['url'])
        self.assertNotEqual(first['wallpapers'][0]['url'], second['wallpapers'][0]['url'])

    def test_unavailable_selection_is_cleared_once(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                selected = self.upload()
                path = self.directory / 'wallpapers' / selected['current']
                if missing:
                    path.unlink()
                else:
                    path.write_bytes(b'invalid image')
                result = self.app.list_wallpapers()
                self.assertTrue(result['ok'])
                self.assertEqual(result['current'], '')
                self.assertEqual(self.app.settings.get('wallpaper'), '')
                self.assertEqual(self.app.settings.get('wallpaper_name'), '')
                with patch.object(self.app.settings, 'set_many') as save:
                    self.assertTrue(self.app.list_wallpapers()['ok'])
                save.assert_not_called()

    def test_cache_honors_entry_and_byte_caps(self):
        directory = self.directory / 'wallpapers'
        directory.mkdir()
        with patch.object(syntax, 'WALLPAPER_CACHE_ENTRIES', 3), patch.object(syntax, 'WALLPAPER_CACHE_LIMIT', 1000):
            for index in range(8):
                path = directory / f'cached-{index:08x}.png'
                path.write_bytes(image_data())
                syntax.wallpaper_uri(path)
            self.assertLessEqual(len(syntax._wallpaper_cache), 3)
            self.assertLessEqual(sum(map(len, syntax._wallpaper_cache.values())), 1000)

    def test_failed_import_removes_new_file(self):
        first = self.upload()
        directory = self.directory / 'wallpapers'
        before = sorted(path.name for path in directory.iterdir())
        with patch.object(self.app.settings, 'set_many', side_effect=OSError('Disk full')):
            result = self.app.import_wallpaper('New.png', image_url(image_data()))
        self.assertFalse(result['ok'])
        self.assertEqual(sorted(path.name for path in directory.iterdir()), before)
        self.assertEqual(self.app.list_wallpapers(), first)

    def test_legacy_wallpaper_name_is_migrated(self):
        first = self.upload('Legacy Name.jpg')
        data = json.loads(self.app.settings.path.read_text())
        data.pop('wallpaper_names')
        syntax.atomic_json(self.app.settings.path, data)
        self.app.settings = syntax.Settings(self.directory)
        self.assertEqual(self.app.settings.get('wallpaper_names')[first['current']], first['name'])
        self.assertEqual(self.app.list_wallpapers()['name'], first['name'])

    def test_preferences_return_canonical_custom_values(self):
        result = self.app.save_preferences(True, True, theme='custom', custom_color='#EF4444', menu_opacity=.7244)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['menu_opacity'], .724)
        self.assertEqual(result['preferences']['menu_opacity'], .724)
        self.assertEqual(result['preferences']['custom_color'], '#ef4444')
        self.assertEqual(result['custom']['logoTheme'], 'custom_red')
        self.app.desktop.set_theme.assert_called_once_with('custom')
        restored = syntax.Settings(self.directory)
        self.assertEqual(restored.get('menu_opacity'), .724)
        self.assertEqual(restored.get('theme'), 'custom')

    def test_unrelated_preferences_skip_integrations(self):
        self.app.settings.set_many({})
        self.app._services_started = True
        self.app._start_rpc = Mock()
        self.app._start_auto_updates = Mock()
        result = self.app.save_preferences(True, False, True, 'purple', True, True, True, True, False, False, None, '', .7)
        self.assertTrue(result['ok'], result)
        self.app.desktop.start.assert_not_called()
        self.app.desktop.set_theme.assert_not_called()
        self.app.desktop.set_stream_proof.assert_not_called()
        self.app.external.configure.assert_not_called()
        self.app.external.settings.read.assert_not_called()
        self.app.external.settings.update.assert_not_called()
        self.app.controller.set_LockF.assert_not_called()
        self.app._start_rpc.assert_not_called()
        self.app._start_auto_updates.assert_not_called()
        self.startup.assert_not_called()

    def test_noop_preferences_skip_disk_and_logo(self):
        self.app.settings.set_many({})
        stamp = self.app.settings.path.stat().st_mtime_ns
        with patch.object(syntax.os, 'fsync') as sync:
            result = self.app.save_preferences(True, True, theme='purple', tray=True, startup=True, auto_update=True)
        self.assertTrue(result['ok'])
        sync.assert_not_called()
        self.assertEqual(stamp, self.app.settings.path.stat().st_mtime_ns)
        self.app.desktop.start.assert_not_called()
        self.app.desktop.set_theme.assert_not_called()

    def test_auto_update_preference_can_be_saved_before_packaging(self):
        self.app.settings.set('auto_update', False)
        with patch.object(self.app, 'auto_update_supported', return_value=False):
            result = self.app.save_preferences(True, True, auto_update=True)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['preferences']['auto_update'])
        self.assertTrue(syntax.Settings(self.directory).get('auto_update'))
        self.assertFalse(self.app.install_update()['ok'])

    def test_noop_full_preferences_skip_external(self):
        self.app.settings.set_many({})
        result = self.app.save_preferences(True, True, True, 'purple', True, True, True, True, False, False, None, '', 1)
        self.assertTrue(result['ok'])
        self.app.external.configure.assert_not_called()
        self.app.external.settings.read.assert_not_called()

    def test_explicit_external_sync_preserves_failure(self):
        self.app.external.configure.side_effect = OSError('External failed')
        result = self.app.save_preferences(True, True, external_enabled=False)
        self.assertFalse(result['ok'])
        self.assertFalse(self.app.settings.get('external_enabled'))

    def test_custom_color_change_updates_active_tray(self):
        self.app.settings.set_many({'theme': 'custom', 'custom_color': '#ef4444'})
        self.assertTrue(self.app.save_preferences(True, True, custom_color='#06b6d4')['ok'])
        self.app.desktop.set_theme.assert_called_once_with('custom')

    def test_inactive_custom_color_skips_tray(self):
        self.assertTrue(self.app.save_preferences(True, True, custom_color='#06b6d4')['ok'])
        self.app.desktop.set_theme.assert_not_called()

    def test_preferences_wallpaper_uses_validated_content(self):
        first = self.upload('Chosen Original.png')
        self.app.select_wallpaper('')
        result = self.app.save_preferences(True, True, wallpaper=first['current'])
        self.assertTrue(result['ok'])
        self.assertEqual(result['preferences']['wallpaper_name'], first['name'])
        self.assertFalse(self.app.save_preferences(True, True, wallpaper=False)['ok'])
        self.assertTrue(self.app.save_preferences(True, True, wallpaper='')['ok'])
        self.assertEqual(self.app.settings.get('wallpaper_name'), '')

    def test_opacity_rejects_invalid_values(self):
        for value in (.4999, 1.0001, float('nan'), float('inf'), -float('inf'), True, '0.7', [], 1 << 2000):
            with self.subTest(value=value):
                self.assertFalse(self.app.apply_menu_opacity(value)['ok'])
                self.assertFalse(self.app.save_preferences(True, True, menu_opacity=value)['ok'])
        self.assertEqual(self.app.settings.get('menu_opacity'), 1)

    def test_opacity_marshals_native_access(self):
        native = self.use_native()
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'System': types.SimpleNamespace(Action=lambda action: action)}), \
                patch.object(syntax, 'set_opacity') as opacity:
            result = self.app.save_preferences(True, True, menu_opacity=.7244)
        self.assertTrue(result['ok'], result)
        self.assertEqual(native.invocations, 1)
        self.assertEqual(native.opacity, .724)
        opacity.assert_called_once_with(123, .724)

    def test_opacity_can_run_on_ui_thread(self):
        native = self.use_native(False)
        with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'set_opacity') as opacity:
            self.assertTrue(self.app.apply_menu_opacity(.5)['ok'])
        self.assertEqual(native.invocations, 0)
        self.assertEqual(native.opacity, .5)
        opacity.assert_called_once_with(123, .5)

    def test_initial_opacity_uses_saved_preference(self):
        native = self.use_native(False)
        self.app.settings.set('menu_opacity', .63)
        with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'set_opacity') as opacity:
            self.assertTrue(self.app.apply_menu_opacity()['ok'])
        self.assertEqual(native.opacity, .63)
        opacity.assert_called_once_with(123, .63)

    def test_failed_native_opacity_does_not_save(self):
        native = self.use_native()
        before = self.app.settings.get('menu_opacity')
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'System': types.SimpleNamespace(Action=lambda action: action)}), \
                patch.object(syntax, 'set_opacity', side_effect=OSError('Native failed')):
            self.assertFalse(self.app.save_preferences(True, False, menu_opacity=.7)['ok'])
        self.assertEqual(self.app.settings.get('menu_opacity'), before)
        self.assertEqual(native.opacity, before)
        self.assertTrue(self.app.settings.get('motion'))

    def test_failed_settings_save_rolls_back_native_opacity(self):
        native = self.use_native()
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'System': types.SimpleNamespace(Action=lambda action: action)}), \
                patch.object(syntax, 'set_opacity') as opacity, \
                patch.object(self.app.settings, 'set_many', side_effect=OSError('Disk full')):
            self.assertFalse(self.app.save_preferences(True, True, menu_opacity=.7)['ok'])
        self.assertEqual(native.opacity, 1)
        self.assertEqual([call.args for call in opacity.call_args_list], [(123, .7), (123, 1.0)])

    def test_main_expansion_reapplies_chosen_opacity(self):
        native = self.use_native()
        self.app.settings.set('menu_opacity', .61)
        def layout(window, main):
            native.opacity = 1
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'System': types.SimpleNamespace(Action=lambda action: action)}), \
                patch.object(syntax, 'set_opacity'), patch.object(syntax, 'set_window_layout', side_effect=layout):
            self.assertTrue(self.app.show_main_window()['ok'])
        self.assertEqual(native.opacity, .61)
        self.assertTrue(self.app._main_window_shown)

    def test_closed_or_missing_native_does_not_succeed(self):
        native = self.use_native(False)
        native.IsDisposed = True
        with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'set_opacity') as opacity:
            self.assertFalse(self.app.apply_menu_opacity(.7)['ok'])
            self.app.window.native = None
            self.assertFalse(self.app.apply_menu_opacity(.7)['ok'])
        opacity.assert_not_called()

    def test_failed_main_opacity_leaves_expansion_retryable(self):
        self.app.window = object()
        with patch.object(syntax, 'set_window_layout'), \
                patch.object(self.app, 'apply_menu_opacity', return_value={'ok': False, 'error': 'Native failed'}):
            self.assertFalse(self.app.show_main_window()['ok'])
        self.assertFalse(self.app._main_window_shown)

    def test_unsupported_opacity_reports_failure(self):
        self.app.window = object()
        with patch.object(sys, 'platform', 'linux'):
            self.assertFalse(self.app.save_preferences(True, True, menu_opacity=.7)['ok'])
        self.assertEqual(self.app.settings.get('menu_opacity'), 1)

    def test_palette_preserves_builtin_themes(self):
        self.assertEqual(len(syntax.THEMES), 7)
        self.assertEqual(tuple(syntax.THEME_COLORS), syntax.THEMES)
        self.assertEqual(len(syntax.CUSTOM_LOGO_COLORS), 10)
        self.assertTrue(set(syntax.CUSTOM_LOGO_COLORS).isdisjoint(syntax.THEMES))
        for name, color in syntax.LOGO_COLORS.items():
            self.assertEqual(syntax.nearest_theme(color), name)
        self.assertEqual(syntax.nearest_theme('#ff0000'), 'custom_red')

    def test_custom_logos_preserve_existing_shape(self):
        logos = syntax.theme_logos(syntax.RESOURCES)
        self.assertEqual(set(logos), set(syntax.LOGO_COLORS))
        with Image.open(syntax.RESOURCES / 'syntax.ico') as original:
            source = original.convert('RGBA')
        for name in syntax.CUSTOM_LOGO_COLORS:
            image = syntax.theme_image(name, syntax.RESOURCES)
            self.assertEqual(image.getchannel('A').tobytes(), source.getchannel('A').tobytes())
            image.thumbnail((96, 96), Image.Resampling.LANCZOS)
            raw = base64.b64decode(logos[name].split(',', 1)[1])
            with Image.open(io.BytesIO(raw)) as shipped:
                self.assertEqual(shipped.tobytes(), image.tobytes())

    def test_bundled_logos_avoid_runtime_recolor(self):
        with patch.object(syntax, 'theme_image', side_effect=AssertionError('Recolored bundled logos')):
            logos = syntax.theme_logos(syntax.RESOURCES)
        self.assertEqual(set(logos), set(syntax.LOGO_COLORS))

    def test_html_exposes_logo_palette_and_custom_accent(self):
        html = syntax.render_html({'theme': 'custom', 'custom_color': '#EF4444', 'menu_opacity': .7})
        self.assertIn('"custom_red": "#ef4444"', html)
        self.assertIn('"logoTheme": "custom_red"', html)
        self.assertIn('"accent": "' + syntax.accent_color('#ef4444') + '"', html)
        self.assertIn('window.syntaxLogoColors = ', html)
        self.assertNotIn('window.syntaxLogoColors = {};', html)

    def test_html_custom_startup_logo_uses_exact_hex_color(self):
        html = syntax.render_html({'theme': 'custom', 'custom_color': '#12ab34'})
        marker = '<img class="startup-logo" src="'
        start = html.index(marker) + len(marker)
        logo = html[start:html.index('"', start)]
        image = syntax.theme_image('custom', syntax.RESOURCES, '#12ab34')
        image.thumbnail((96, 96), Image.Resampling.LANCZOS)
        self.assertEqual(logo, syntax.image_data_uri(image))
        self.assertNotEqual(logo, syntax.theme_logos(syntax.RESOURCES)[syntax.nearest_theme('#12ab34')])

    def test_html_preference_text_cannot_close_script(self):
        html = syntax.render_html({'wallpaper': 'custom-12345678.png', 'wallpaper_name': '</script><script>unexpected()</script>'})
        self.assertNotIn('</script><script>unexpected()', html)
        self.assertIn('\\u003c/script>\\u003cscript>unexpected()', html)


if __name__ == '__main__':
    unittest.main()
