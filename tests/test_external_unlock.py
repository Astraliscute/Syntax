import hashlib
import json
import ctypes
import ctypes.wintypes as wintypes
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as syntax


class ExternalUnlockTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.app = syntax.Api(self.temp.name, controller=Mock())
        self.addCleanup(self.app.shutdown)
        self.sequence = "control|1|2|3|4|5|6|7|8|9|enter"

    def unlock(self):
        with patch.object(syntax, "SYNENTER_HASH", hashlib.sha256(self.sequence.encode()).hexdigest()):
            return self.app.unlock_external(self.sequence)

    def test_default_settings_and_unrelated_saves_omit_optional_key(self):
        self.assertNotIn("synenter", self.app.settings.data)
        self.assertNotIn("synenter", self.app.get_state()["settings"])
        self.app.settings.set("snow", False)
        self.assertNotIn("synenter", json.loads(self.app.settings.path.read_text()))

    def test_disabled_and_malformed_values_are_not_retained(self):
        for value in (False, None, 0, 1, "true", "disabled", [], {}):
            with self.subTest(value=value):
                syntax.atomic_json(self.app.settings.path, {"synenter": value})
                settings = syntax.Settings(self.temp.name)
                self.assertNotIn("synenter", settings.data)
                settings.set("snow", False)
                self.assertNotIn("synenter", json.loads(settings.path.read_text()))

    def test_invalid_sequences_do_not_reveal_or_persist_setting(self):
        for value in (None, True, [], {}, "", "control|enter", "a" * 129, "ı"):
            with self.subTest(value=value):
                self.assertFalse(self.app.unlock_external(value)["ok"])
                self.assertNotIn("synenter", self.app.settings.data)

    def test_hash_match_persists_without_enabling_external(self):
        self.assertTrue(self.unlock()["ok"])
        self.assertTrue(self.app.get_state()["settings"]["synenter"])
        self.assertFalse(self.app.settings.get("external_enabled"))
        self.assertFalse(self.app.external.settings.read()["acknowledged"])
        saved = json.loads(self.app.settings.path.read_text())
        self.assertIs(saved["synenter"], True)
        self.assertNotIn(self.sequence, self.app.settings.path.read_text())
        self.assertTrue(syntax.Settings(self.temp.name).preferences()["synenter"])

    def test_unrelated_preference_save_preserves_unlock(self):
        self.unlock()
        result = self.app.save_preferences(False, False)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["preferences"]["synenter"])
        self.assertTrue(syntax.Settings(self.temp.name).preferences()["synenter"])

    def test_failed_save_does_not_report_or_retain_success(self):
        self.app.settings.set("snow", False)
        original = self.app.settings.path.read_bytes()
        with patch.object(syntax, "replace_shared_file", side_effect=PermissionError("file is locked")):
            result = self.unlock()
        self.assertFalse(result["ok"])
        self.assertNotIn("synenter", self.app.settings.data)
        self.assertEqual(self.app.settings.path.read_bytes(), original)
        self.assertFalse(self.app.settings.path.with_suffix(".json.tmp").exists())

    def test_saved_unlock_is_idempotent(self):
        self.unlock()
        with patch.object(syntax, "replace_shared_file") as replace:
            self.assertTrue(self.unlock()["ok"])
        replace.assert_not_called()

    def test_closing_app_does_not_write_unlock(self):
        self.app._closing = True
        self.assertFalse(self.unlock()["ok"])
        self.assertNotIn("synenter", self.app.settings.data)

    def test_native_and_browser_hashes_match(self):
        html = (syntax.ROOT / "ui.html").read_text(encoding="utf-8")
        digest = re.search(r"const SYNENTER_HASH = '([a-f0-9]{64})';", html)
        self.assertIsNotNone(digest)
        self.assertEqual(digest[1], syntax.SYNENTER_HASH)
        self.assertEqual(hashlib.sha256('control|s|y|n|t|a|x|h|a|x|enter'.encode()).hexdigest(), syntax.SYNENTER_HASH)

    def test_initial_html_exposes_only_a_saved_unlock(self):
        self.assertNotIn('"synenter":', syntax.render_html())
        self.assertNotIn('"synenter":', syntax.render_html({"synenter": False}))
        self.assertIn('"synenter": true', syntax.render_html({"synenter": True}))

    def test_shared_ui_bridge_exposes_unlock(self):
        bridge = syntax.UiBridge(self.app)
        with patch.object(syntax, "SYNENTER_HASH", hashlib.sha256(self.sequence.encode()).hexdigest()):
            self.assertTrue(bridge.unlock_external(self.sequence)["ok"])

    def test_unlock_updates_webview_and_native_preferences_without_switching_pages(self):
        self.app.window = MagicMock()
        self.assertTrue(self.unlock()["ok"])
        self.app.window.run_js.assert_called_once_with("window.syntaxExternalUnlocked && window.syntaxExternalUnlocked()")
        self.assertTrue(self.app.settings.preferences()["synenter"])
        self.assertFalse(self.app.external.settings.read()["enabled"])

    def test_unloaded_window_uses_persisted_preferences_when_created(self):
        self.app.window = MagicMock()
        self.app.window.events.loaded.is_set.return_value = False
        self.assertTrue(self.unlock()["ok"])
        self.app.window.run_js.assert_not_called()
        self.assertTrue(self.app.settings.preferences()["synenter"])

    def test_notification_failure_keeps_successful_persistence(self):
        self.app.window = MagicMock()
        self.app.window.run_js.side_effect = RuntimeError("window is closing")
        self.assertTrue(self.unlock()["ok"])
        self.assertTrue(syntax.Settings(self.temp.name).preferences()["synenter"])


class ExternalUnlockInputTests(unittest.TestCase):
    def setUp(self):
        self.keys = syntax.ExternalUnlockInput()
        self.sequence = "control|1|2|3|4|5|6|7|8|9|enter"
        self.codes = [17, *range(49, 58), 13]

    def tap(self, key):
        self.keys.feed(key, True)
        self.keys.feed(key, False)

    def enter(self):
        for key in self.codes:
            self.tap(key)

    def native(self):
        native = SimpleNamespace(user=Mock(), kernel=Mock(), hook_callback=lambda callback: callback)
        native.user.GetAsyncKeyState.return_value = 0
        native.user.SetWindowsHookExW.return_value = 123
        native.user.CallNextHookEx.return_value = 77
        native.user.UnhookWindowsHookEx.return_value = True
        native.user.PeekMessageW.return_value = False
        return native

    def test_sequence_completes_only_after_final_release(self):
        for key in self.codes[:-1]:
            self.tap(key)
        self.keys.feed(13, True)
        self.assertIsNone(self.keys.take())
        self.keys.feed(13, False)
        self.assertEqual(self.keys.take(), self.sequence)
        self.assertIsNone(self.keys.take())

    def test_left_and_right_control_are_normalized(self):
        for key in (162, 163):
            self.tap(key)
            for code in self.codes[1:]:
                self.tap(code)
            self.assertEqual(self.keys.take(), self.sequence)

    def test_held_chords_repeats_and_modifiers_do_not_complete(self):
        for prefix in ([(17, True), (49, True), (49, False), (17, False)],
                [(17, True), (17, True), (17, False)],
                [(17, True), (17, False), (16, True), (16, False)]):
            with self.subTest(prefix=prefix):
                self.keys.close()
                for key, down in prefix:
                    self.keys.feed(key, down)
                for key in self.codes[1:]:
                    self.tap(key)
                self.assertIsNone(self.keys.take())
                self.enter()
                self.assertEqual(self.keys.take(), self.sequence)

    def test_arbitrary_typing_is_not_retained(self):
        for key in [65, 66, 67, 13] * 100:
            self.tap(key)
        self.assertEqual(self.keys.values, [])
        self.assertEqual(self.keys.down, set())
        self.assertIsNone(self.keys.take())

    def test_requested_physical_sequence_works_across_keyboard_layouts(self):
        scans = [0x1D, 0x1F, 0x15, 0x31, 0x14, 0x1E, 0x2D, 0x23, 0x1E, 0x2D, 0x1C]
        layouts = {
            'US': [162, 83, 89, 78, 84, 65, 88, 72, 65, 88, 13],
            'German': [163, 83, 90, 78, 84, 65, 88, 72, 65, 88, 13],
            'French': [162, 83, 89, 78, 84, 81, 88, 72, 81, 88, 13],
            'Turkish': [163, 83, 89, 78, 84, 65, 88, 72, 65, 88, 13],
            'Non Latin': [162, 223, 224, 225, 226, 227, 228, 229, 227, 228, 13],
        }
        for layout, codes in layouts.items():
            with self.subTest(layout=layout):
                self.keys.close()
                for code, scan in zip(codes, scans):
                    self.keys.feed(code, True, scan)
                    self.keys.feed(code, False, scan)
                sequence = self.keys.take()
                self.assertIsNotNone(sequence)
                self.assertEqual(hashlib.sha256(sequence.encode()).hexdigest(), syntax.SYNENTER_HASH)

    def test_logical_letters_work_on_dvorak_positions(self):
        scans = [0x1D, 0x27, 0x14, 0x26, 0x25, 0x1E, 0x30, 0x24, 0x1E, 0x30, 0x1C]
        codes = [162, 83, 89, 78, 84, 65, 88, 72, 65, 88, 13]
        for code, scan in zip(codes, scans):
            self.keys.feed(code, True, scan)
            self.keys.feed(code, False, scan)
        candidates = [sequence for sequence in (self.keys.take(), self.keys.take()) if sequence]
        self.assertTrue(any(hashlib.sha256(sequence.encode()).hexdigest() == syntax.SYNENTER_HASH
            for sequence in candidates))

    def test_scancode_release_clears_preheld_side_control(self):
        self.keys.down = {162}
        self.keys.blocked = True
        self.keys.feed(162, False, 0x1D)
        self.assertEqual(self.keys.down, set())
        self.assertFalse(self.keys.blocked)

    def test_restart_control_discards_partial_sequence(self):
        for key in self.codes[:5]:
            self.tap(key)
        self.enter()
        self.assertEqual(self.keys.take(), self.sequence)

    def test_native_hook_keeps_input_and_releases_callback(self):
        native = self.native()
        with patch.object(syntax, "external_windows_api", return_value=native):
            self.keys.start()
            self.keys.start()
        native.user.SetWindowsHookExW.assert_called_once()
        self.assertEqual(native.user.SetWindowsHookExW.call_args.args[0], 13)
        for key in self.codes:
            data = (wintypes.DWORD * 5)(key, 0, 0, 0, 0)
            for message in (0x100, 0x101):
                self.assertEqual(self.keys.callback(0, message, ctypes.addressof(data)), 77)
        self.assertEqual(self.keys.take(), self.sequence)
        self.assertEqual(native.user.CallNextHookEx.call_count, 22)
        self.keys.pump()
        self.keys.close()
        native.user.UnhookWindowsHookEx.assert_called_once_with(123)
        self.assertIsNone(self.keys.callback)
        self.assertIsNone(self.keys.native)

    def test_preheld_key_at_hook_start_requires_a_new_press(self):
        native = self.native()
        native.user.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key in (17, 162) else 0
        with patch.object(syntax, "external_windows_api", return_value=native):
            self.keys.start()
        self.addCleanup(self.keys.close)
        self.keys.feed(162, False)
        for key in self.codes[1:]:
            self.tap(key)
        self.assertIsNone(self.keys.take())
        self.enter()
        self.assertEqual(self.keys.take(), self.sequence)

    def test_hook_failure_and_failed_cleanup_keep_ownership(self):
        native = self.native()
        native.user.SetWindowsHookExW.return_value = 0
        with patch.object(syntax, "external_windows_api", return_value=native):
            with self.assertRaisesRegex(OSError, "Keyboard shortcut unavailable"):
                self.keys.start()
            self.assertIsNone(self.keys.callback)
            native.user.SetWindowsHookExW.return_value = 123
            self.keys.start()
        native.user.UnhookWindowsHookEx.return_value = False
        with self.assertRaisesRegex(OSError, "cleanup failed"):
            self.keys.close()
        self.assertEqual(self.keys.hook, 123)
        self.assertIsNotNone(self.keys.callback)
        native.user.UnhookWindowsHookEx.return_value = True
        self.keys.close()

    def test_message_pump_owns_a_separate_thread(self):
        native = self.native()
        pumped = threading.Event()
        owners = {}
        count = 0

        def install(*args):
            owners["install"] = threading.get_ident()
            return 123

        def pump(*args):
            nonlocal count
            count += 1
            if count >= 5:
                owners["pump"] = threading.get_ident()
                pumped.set()
            return False

        def release(*args):
            owners["release"] = threading.get_ident()
            return True

        native.user.SetWindowsHookExW.side_effect = install
        native.user.PeekMessageW.side_effect = pump
        native.user.UnhookWindowsHookEx.side_effect = release
        with patch.object(syntax, "external_windows_api", return_value=native):
            try:
                self.keys.listen()
                self.keys.listen()
                self.assertTrue(pumped.wait(2))
                self.assertTrue(self.keys.thread.is_alive())
            finally:
                self.keys.close()
        self.assertNotEqual(owners["install"], threading.get_ident())
        self.assertEqual(owners["install"], owners["pump"])
        self.assertEqual(owners["install"], owners["release"])
        native.user.SetWindowsHookExW.assert_called_once()
        self.assertIsNone(self.keys.thread)
        self.assertIsNone(self.keys.callback)

    def test_shutdown_prevents_a_late_listener_restart(self):
        self.keys.shutdown()
        with patch.object(syntax, "external_windows_api") as native:
            self.keys.listen()
        native.assert_not_called()

    def test_shutdown_serializes_with_hook_startup(self):
        native = self.native()
        entered = threading.Event()
        release = threading.Event()
        closed = threading.Event()
        errors = []

        def install(*args):
            entered.set()
            if not release.wait(2):
                raise OSError("fixture timed out")
            return 123

        def listen():
            try:
                self.keys.listen()
            except BaseException as error:
                errors.append(error)

        def shutdown():
            try:
                self.keys.shutdown()
            except BaseException as error:
                errors.append(error)
            finally:
                closed.set()

        native.user.SetWindowsHookExW.side_effect = install
        with patch.object(syntax, "external_windows_api", return_value=native):
            starter = threading.Thread(target=listen, daemon=True)
            closer = threading.Thread(target=shutdown, daemon=True)
            try:
                starter.start()
                self.assertTrue(entered.wait(1))
                closer.start()
                self.assertFalse(closed.wait(0.1))
            finally:
                release.set()
                starter.join(3)
                if closer.ident is not None:
                    closer.join(3)
        self.assertEqual(errors, [])
        self.assertFalse(starter.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertIsNone(self.keys.hook)
        self.assertIsNone(self.keys.thread)
        self.keys.listen()
        native.user.SetWindowsHookExW.assert_called_once()

    def test_failed_worker_cleanup_cannot_reuse_an_old_hook(self):
        native = self.native()
        failed = threading.Event()

        def pump(*args):
            failed.set()
            raise OSError("pump failed")

        native.user.PeekMessageW.side_effect = pump
        native.user.UnhookWindowsHookEx.return_value = False
        with patch.object(syntax, "external_windows_api", return_value=native):
            try:
                self.keys.listen()
                self.assertTrue(failed.wait(2))
                self.keys.thread.join(2)
                with self.assertRaisesRegex(OSError, "cleanup failed"):
                    self.keys.close()
                self.assertIsNotNone(self.keys.thread)
                with self.assertRaisesRegex(OSError, "cleanup failed"):
                    self.keys.listen()
                native.user.SetWindowsHookExW.assert_called_once()
            finally:
                native.user.UnhookWindowsHookEx.return_value = True
                self.keys.close()


if __name__ == "__main__":
    unittest.main()
