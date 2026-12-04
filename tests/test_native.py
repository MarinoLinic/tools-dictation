"""No tests register actual shortcuts, read credentials, or inject desktop input."""
import ctypes
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dictation import native


class ShortcutParsing(unittest.TestCase):
    def test_supported_combinations_are_canonical(self):
        self.assertEqual(native.parse_shortcut(' alt + control + space '), (3, 32, 'Ctrl+Alt+Space'))
        self.assertEqual(native.parse_shortcut('Ctrl+Shift+F9'), (6, 120, 'Ctrl+Shift+F9'))
        self.assertEqual(native.parse_shortcut('Win+Alt+F12'), (9, 123, 'Alt+Win+F12'))

    def test_invalid_or_typing_shortcuts_are_rejected(self):
        for value in ('Space', 'Ctrl++Space', 'Ctrl+Ctrl+F9', 'Alt+Space',
                      'Shift+F9', 'Ctrl+A', 'Ctrl+F1', 'Command+Space'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                native.parse_shortcut(value)


class UnicodeInsertion(unittest.TestCase):
    def setUp(self):
        self.target = native.Target(1234, 99, 5678, 'Owned test destination', (42, 1), 99, True)

    def test_inputs_use_only_unicode_without_virtual_enter_or_clipboard(self):
        text = 'Hello č\n😀'
        units = native.unicode_units(text)
        self.assertEqual(units[-2:], [0xD83D, 0xDE00])
        inputs = native.unicode_inputs(units)
        self.assertEqual(len(inputs), 2*len(units))
        for index, event in enumerate(inputs):
            self.assertEqual(event.type, 1)
            self.assertEqual(event.ki.wVk, 0)
            self.assertEqual(event.ki.dwFlags, 4 if index % 2 == 0 else 6)
        self.assertIn(10, [event.ki.wScan for event in inputs])

    def test_changed_target_never_receives_input(self):
        with patch.object(native, '_target_valid', return_value=False), \
             patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(native.InsertionError):
                native.insert_text(self.target, 'Do not insert')
        send.assert_not_called()

    def test_current_focus_required_without_activation(self):
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, 'same_target_current', return_value=False), \
             patch.object(native._user32, 'SetForegroundWindow') as activate, \
             patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(native.InsertionError):
                native.insert_text(self.target, 'Do not insert')
        send.assert_not_called()
        activate.assert_not_called()

    def test_unicode_can_be_sent_to_verified_target(self):
        sent_events = []
        def send(count, events, size):
            self.assertEqual(size, ctypes.sizeof(native.INPUT))
            sent_events.extend((event.ki.wVk, event.ki.wScan, event.ki.dwFlags) for event in events)
            return count
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', return_value='ready'), \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native._user32, 'SendInput', side_effect=send):
            self.assertEqual(native.insert_text(self.target, 'Č\n😀'), 3)
        self.assertTrue(all(vk == 0 for vk, scan, flags in sent_events))

    def test_interrupted_insertion_reports_partial_progress(self):
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', side_effect=['ready', 'ready', 'field_changed']), \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native._user32, 'SendInput', side_effect=lambda n, a, s: n):
            with self.assertRaises(native.InsertionError) as error:
                native.insert_text(self.target, 'x'*200)
        self.assertEqual(error.exception.inserted_units, 128)
        self.assertEqual(error.exception.accepted_events, 256)
        self.assertEqual(error.exception.reason, 'field_changed')
        self.assertFalse(error.exception.progress_uncertain)

    def test_long_unicode_input_preserves_all_units_and_surrogate_boundaries(self):
        text = ('Četiri 😀\n' * 1000)
        accepted = []
        def send(count, events, size):
            units = [events[index].ki.wScan for index in range(0, count, 2)]
            self.assertLessEqual(len(units), 128)
            self.assertFalse(0xD800 <= units[-1] <= 0xDBFF)
            accepted.extend(units)
            return count
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', return_value='ready'), \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native._user32, 'SendInput', side_effect=send):
            self.assertEqual(native.insert_text(self.target, text), len(text))
        self.assertEqual(accepted, native.unicode_units(text))

    def test_odd_partial_event_reports_uncertainty_instead_of_understating_progress(self):
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', return_value='ready'), \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native._user32, 'SendInput', return_value=3) as send:
            with self.assertRaises(native.InsertionError) as error:
                native.insert_text(self.target, 'abc')
        send.assert_called_once()
        self.assertEqual(error.exception.accepted_events, 3)
        self.assertEqual(error.exception.accepted_units, 2)
        self.assertTrue(error.exception.progress_uncertain)

    def test_even_partial_event_on_half_surrogate_is_also_uncertain(self):
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', return_value='ready'), \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native._user32, 'SendInput', return_value=4):
            with self.assertRaises(native.InsertionError) as error:
                native.insert_text(self.target, 'a😀b')
        self.assertEqual(error.exception.accepted_units, 2)
        self.assertTrue(error.exception.progress_uncertain)

    def test_safe_remaining_text_respects_utf16_and_original_is_unchanged(self):
        original = 'a😀bč'
        self.assertEqual(native.remaining_text(original, 1), '😀bč')
        self.assertEqual(native.remaining_text(original, 3), 'bč')
        self.assertEqual(native.remaining_text(original, 0), original)
        self.assertEqual(native.remaining_text(original, 5), '')
        with self.assertRaises(ValueError):
            native.remaining_text(original, 2)

    def test_held_modifier_prevents_any_input(self):
        with patch.object(native, '_target_valid', return_value=True), \
             patch.object(native, '_wait_for_target', return_value='ready'), \
             patch.object(native, '_modifiers_down', return_value=True), \
             patch.object(native.time, 'monotonic', side_effect=[0, 2]), \
             patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(native.InsertionError) as error:
                native.insert_text(self.target, 'Must not type a shortcut')
        send.assert_not_called()
        self.assertEqual(error.exception.reason, 'modifiers')

    def test_oversized_transcript_is_rejected(self):
        with patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(ValueError):
                native.insert_text(self.target, 'x'*30001)
        send.assert_not_called()

    def test_explicit_activation_rechecks_the_original_field(self):
        with patch.object(native, '_target_valid', return_value=True) as valid, \
             patch.object(native, 'same_target_current', return_value=False), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=9999), \
             patch.object(native._user32, 'SetForegroundWindow') as activate, \
             patch.object(native.time, 'monotonic', side_effect=[0, 1]), \
             patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(native.InsertionError):
                native.insert_text(self.target, 'Keep this in a draft', activate=True)
        valid.assert_called_once_with(self.target, require_focus=False)
        activate.assert_called_once_with(self.target.hwnd)
        send.assert_not_called()


class HotkeyReplacement(unittest.TestCase):
    def test_collision_preserves_previous_registration(self):
        # Bypass __init__: no native window registration is needed for this test.
        service = native.WindowsService.__new__(native.WindowsService)
        service.events = queue.Queue()
        service.hwnd = 123
        service.hotkey = 'Ctrl+Alt+Space'
        service._hotkey_id = 1
        with patch.object(native._user32, 'RegisterHotKey', return_value=False), \
             patch.object(native._user32, 'UnregisterHotKey') as unregister:
            service._install_hotkey('Ctrl+Shift+F9')
        unregister.assert_not_called()
        self.assertEqual(service.hotkey, 'Ctrl+Alt+Space')
        self.assertEqual(service._hotkey_id, 1)
        self.assertEqual(service.events.get_nowait()[0], 'error')


class FieldIdentity(unittest.TestCase):
    def setUp(self):
        self.first = native.Target(1234, 99, 5678, 'First draft', (42, 1), 99, True)
        self.second = native.Target(1234, 99, 5678, 'Second draft', (42, 2), 99, True)

    def probe(self, target):
        return native.focus_probe.FocusIdentity(target.runtime_id, target.element_pid,
                                               target.editable, target.password)

    def test_two_fields_in_same_browser_window_are_distinct(self):
        self.assertFalse(native.same_field(self.first, self.second))
        with patch.object(native, '_identity', return_value=(99, 5678)), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', return_value=self.probe(self.second)), \
             patch.object(native._user32, 'SendInput') as send:
            self.assertFalse(native.same_target_current(self.first))
            with self.assertRaises(native.InsertionError):
                native.insert_text(self.first, 'Must not leak into second field')
        send.assert_not_called()

    def test_exact_field_matches_even_when_window_title_changes(self):
        renamed = native.Target(1234, 99, 5678, 'Changed title', [42, 1], 99, True)
        self.assertTrue(native.same_field(self.first, renamed))
        with patch.object(native, '_identity', return_value=(99, 5678)), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', return_value=self.probe(self.first)):
            self.assertTrue(native.same_target_current(self.first))

    def test_unknown_password_and_readonly_controls_fail_closed(self):
        controls = (None, native.focus_probe.FocusIdentity((42, 1),99,False,True),
                    native.focus_probe.FocusIdentity((42, 1),99,False,False))
        for control in controls:
            with self.subTest(control=control), \
                 patch.object(native, '_identity', return_value=(99, 5678)), \
                 patch.object(native._user32, 'IsWindow', return_value=True), \
                 patch.object(native.focus_probe, 'snapshot', return_value=control):
                self.assertFalse(native._target_valid(self.first))
        legacy = native.Target(1234,99,5678,'Unverified')
        with patch.object(native, '_identity', return_value=(99,5678)), \
             patch.object(native._user32,'IsWindow',return_value=True), \
             patch.object(native.focus_probe,'snapshot') as snapshot:
            self.assertFalse(native._target_valid(legacy, require_focus=False))
        snapshot.assert_not_called()

    def test_capture_ignores_own_window_without_inspecting_accessibility(self):
        with patch.object(native._user32,'GetForegroundWindow',return_value=1234), \
             patch.object(native,'_identity',return_value=(native.os.getpid(),5678)), \
             patch.object(native.focus_probe,'snapshot') as snapshot:
            self.assertIsNone(native.capture_target())
        snapshot.assert_not_called()

    def test_capture_discards_snapshot_when_native_focus_changes(self):
        with patch.object(native._user32,'GetForegroundWindow',return_value=1234), \
             patch.object(native,'_identity',side_effect=[(99,5678),(99,9999)]), \
             patch.object(native.focus_probe,'snapshot',return_value=self.probe(self.first)):
            self.assertIsNone(native.capture_target())

    def test_monitor_emits_same_window_different_field_and_ignores_own_gui(self):
        service = native.WindowsService.__new__(native.WindowsService)
        service.events = queue.Queue()
        service._last_focus = object()
        with patch.object(native._user32,'GetForegroundWindow',return_value=1234), \
             patch.object(native,'_identity',side_effect=[(99,5678),(99,5678),(native.os.getpid(),5678)]), \
             patch.object(native,'capture_target',side_effect=[self.first,self.second]) as capture:
            service._poll_focus()
            service._poll_focus()
            service._poll_focus()
        self.assertEqual(capture.call_count,2)
        self.assertEqual(list(service.events.queue), [('focus',self.first),('focus',self.second)])

    def test_unavailable_provider_is_retried_only_until_same_field_is_verified(self):
        with patch.object(native, '_identity', return_value=(99,5678)), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', side_effect=[None,self.probe(self.first)]) as snapshot, \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native.time, 'sleep') as sleep:
            self.assertEqual(native._wait_for_target(self.first), 'ready')
        self.assertEqual(snapshot.call_count,2)
        sleep.assert_called_once()

    def test_different_runtime_id_is_never_retried_as_transient(self):
        with patch.object(native, '_identity', return_value=(99,5678)), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', return_value=self.probe(self.second)) as snapshot, \
             patch.object(native.time, 'sleep') as sleep:
            self.assertEqual(native._wait_for_target(self.first), 'field_changed')
        snapshot.assert_called_once()
        sleep.assert_not_called()

    def test_provider_timeout_is_bounded_and_sends_nothing(self):
        with patch.object(native, '_identity', return_value=(99,5678)), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', return_value=None) as snapshot, \
             patch.object(native, '_modifiers_down', return_value=False), \
             patch.object(native.time, 'sleep'), \
             patch.object(native._user32, 'SendInput') as send:
            with self.assertRaises(native.InsertionError) as error:
                native.insert_text(self.first, 'Keep this saved')
        self.assertEqual(error.exception.reason, 'identity_unavailable')
        self.assertEqual(snapshot.call_count,3)
        send.assert_not_called()

    def test_native_field_change_during_provider_timeout_aborts_without_retry(self):
        with patch.object(native, '_identity', side_effect=[(99,5678),(99,9999)]), \
             patch.object(native._user32, 'IsWindow', return_value=True), \
             patch.object(native._user32, 'GetForegroundWindow', return_value=1234), \
             patch.object(native.focus_probe, 'snapshot', return_value=None) as snapshot, \
             patch.object(native.time, 'sleep') as sleep:
            self.assertEqual(native._wait_for_target(self.first), 'field_changed')
        snapshot.assert_called_once()
        sleep.assert_not_called()


class AccessibilityMetadata(unittest.TestCase):
    def element(self, readonly=False, password=False, control_type=50004):
        class Element:
            CurrentProcessId = 99
            CurrentIsEnabled = True
            CurrentIsKeyboardFocusable = True
            CurrentIsPassword = password
            CurrentControlType = control_type
            def GetRuntimeId(self): return (42,1)
            def GetCurrentPattern(self, pattern):
                if pattern == 10002:
                    return SimpleNamespace(QueryInterface=lambda interface: SimpleNamespace(CurrentIsReadOnly=readonly))
                return object()  # Even TextEditPattern must not override read-only.
            def __getattr__(self, name):
                raise AssertionError('Unexpected accessibility content read: '+name)
        return Element()

    def test_only_identity_and_editability_metadata_are_requested(self):
        automation = SimpleNamespace(GetFocusedElement=lambda: self.element())
        interfaces = SimpleNamespace(IUIAutomationValuePattern=object())
        result = native.focus_probe.read_identity(automation,interfaces)
        self.assertTrue(result.editable)
        self.assertEqual(result.runtime_id,(42,1))

    def test_password_readonly_and_nontext_controls_are_not_editable(self):
        interfaces = SimpleNamespace(IUIAutomationValuePattern=object())
        for element in (self.element(password=True),self.element(readonly=True),self.element(control_type=50000)):
            automation = SimpleNamespace(GetFocusedElement=lambda: element)
            result = native.focus_probe.read_identity(automation,interfaces)
            self.assertFalse(result.editable)


class Credentials(unittest.TestCase):
    def test_write_uses_utf8_user_credential_and_does_not_return_key(self):
        inspected = []
        def write(pointer, flags):
            value = ctypes.cast(pointer, ctypes.POINTER(native.CREDENTIALW)).contents
            inspected.append((value.Type, value.Persist, value.TargetName,
                              ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize)))
            return True
        with patch.object(native._advapi32, 'CredWriteW', side_effect=write):
            result = native.credential_write('  unit-test-only-č  ', target='UnitTest.UnusedCredential')
        self.assertIsNone(result)
        self.assertEqual(inspected, [(1, 2, 'UnitTest.UnusedCredential', 'unit-test-only-č'.encode())])

    def test_missing_credential_returns_none_without_freeing_unallocated_memory(self):
        with patch.object(native._advapi32, 'CredReadW', return_value=False), \
             patch.object(native.ctypes, 'get_last_error', return_value=1168), \
             patch.object(native._advapi32, 'CredFree') as free:
            self.assertIsNone(native.credential_read('UnitTest.UnusedCredential'))
        free.assert_not_called()

    def test_read_frees_native_allocation(self):
        blob = (native.wt.BYTE * 4).from_buffer_copy(b'test')
        value = native.CREDENTIALW(CredentialBlobSize=4,
                                  CredentialBlob=ctypes.cast(blob, ctypes.POINTER(native.wt.BYTE)))
        def read(target, kind, flags, output):
            ctypes.cast(output, ctypes.POINTER(ctypes.POINTER(native.CREDENTIALW)))[0] = ctypes.pointer(value)
            return True
        with patch.object(native._advapi32, 'CredReadW', side_effect=read), \
             patch.object(native._advapi32, 'CredFree') as free:
            self.assertEqual(native.credential_read('UnitTest.UnusedCredential'), 'test')
        free.assert_called_once()


if __name__ == '__main__':
    unittest.main()
