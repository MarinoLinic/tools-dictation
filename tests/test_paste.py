"""Temporary paste uses a fake clipboard, never the user's Windows clipboard."""
import unittest
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication, QWidget
from dictation import native
from dictation.paste import ClipboardPaste, TOKEN_FORMAT


class FakeClipboard:
    def __init__(self, mime): self.current = mime
    def mimeData(self): return self.current
    def setMimeData(self, mime): self.current = mime


class PasteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.owner = QWidget()
        self.manager = ClipboardPaste(self.owner)
        self.seed = QMimeData()
        self.seed.setText('Previous synthetic clipboard')
        self.seed.setHtml('<b>Previous synthetic clipboard</b>')
        self.seed.setData('application/x-qa-custom', b'custom bytes')
        self.seed.setUrls([QUrl('https://example.com/synthetic')])
        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(QColor('red'))
        self.seed.setImageData(image)
        self.clipboard = FakeClipboard(self.seed)
        self.patches = [patch.object(QApplication, 'clipboard', return_value=self.clipboard),
                        patch('dictation.paste.native.prepare_insertion'),
                        patch('dictation.paste.native.paste_clipboard')]
        self.mocks = [item.start() for item in self.patches]

    def tearDown(self):
        self.manager.timer.stop()
        for item in reversed(self.patches): item.stop()
        self.owner.close()

    def test_long_unicode_paste_restores_text_html_custom_urls_and_image(self):
        text = 'Četiri 😀\n'*10000
        self.manager.paste('target', text)
        self.assertEqual(self.clipboard.mimeData().text(), text)
        self.mocks[2].assert_called_once_with('target')
        self.manager.restore()
        restored = self.clipboard.mimeData()
        self.assertEqual(restored.text(), self.seed.text())
        self.assertEqual(restored.html(), self.seed.html())
        self.assertEqual(restored.urls(), self.seed.urls())
        self.assertEqual(restored.imageData(), self.seed.imageData())
        self.assertEqual(bytes(restored.data('application/x-qa-custom')), b'custom bytes')
        self.assertIsNone(self.manager.original)

    def test_transfer_requests_exclusion_from_windows_history_and_cloud(self):
        self.manager.paste('target', 'Synthetic speech')
        for name in ('CanIncludeInClipboardHistory', 'CanUploadToCloudClipboard', 'ExcludeClipboardContentFromMonitorProcessing'):
            format_name = f'application/x-qt-windows-mime;value="{name}"'
            self.assertEqual(bytes(self.clipboard.mimeData().data(format_name)), b'\0'*4)
        self.assertTrue(self.clipboard.mimeData().hasFormat(TOKEN_FORMAT))

    def test_user_copy_during_transfer_is_never_overwritten(self):
        self.manager.paste('target', 'Synthetic speech')
        replacement = QMimeData()
        replacement.setText('New user-selected clipboard')
        self.clipboard.setMimeData(replacement)
        self.manager.restore()
        self.assertIs(self.clipboard.mimeData(), replacement)

    def test_back_to_back_pastes_keep_the_original_backup(self):
        self.manager.paste('first', 'First synthetic speech')
        self.manager.paste('second', 'Second synthetic speech')
        self.manager.restore()
        self.assertEqual(self.clipboard.mimeData().text(), self.seed.text())

    def test_invalid_destination_leaves_clipboard_untouched(self):
        self.mocks[1].side_effect = native.InsertionError('Field changed')
        with self.assertRaises(native.InsertionError):
            self.manager.paste('target', 'Synthetic speech')
        self.assertIs(self.clipboard.mimeData(), self.seed)
        self.mocks[2].assert_not_called()

    def test_large_clipboard_refuses_before_replacing_it(self):
        with patch('dictation.paste.MAX_BACKUP_BYTES', 4), self.assertRaises(OSError):
            self.manager.paste('target', 'Synthetic speech')
        self.assertIs(self.clipboard.mimeData(), self.seed)
        self.mocks[2].assert_not_called()

    def test_interrupted_paste_retains_restore_timer_and_never_repeats(self):
        self.mocks[2].side_effect = native.InsertionError('Interrupted', progress_uncertain=True)
        with self.assertRaises(native.InsertionError):
            self.manager.paste('target', 'Synthetic speech')
        self.assertTrue(self.manager.timer.isActive())
        self.manager.restore()
        self.assertEqual(self.clipboard.mimeData().text(), self.seed.text())
        self.mocks[2].assert_called_once()

    def test_locked_restore_retries_are_bounded_and_keep_backup(self):
        self.manager.paste('target', 'Synthetic speech')
        errors = []
        self.manager.error.connect(errors.append)
        with patch.object(self.clipboard, 'setMimeData'):
            for _ in range(3): self.manager.restore()
        self.assertFalse(self.manager.timer.isActive())
        self.assertIsNotNone(self.manager.original)
        self.assertEqual(len(errors), 1)
        self.manager.restore()
        self.assertEqual(self.clipboard.mimeData().text(), self.seed.text())


class NativePasteTests(unittest.TestCase):
    def test_paste_sends_one_ctrl_v_sequence_without_enter(self):
        events = []
        def send(count, data, size):
            events.extend((data[i].ki.wVk, data[i].ki.dwFlags) for i in range(count))
            return count
        with patch('dictation.native.prepare_insertion'), patch.object(native._user32, 'SendInput', side_effect=send):
            native.paste_clipboard('target')
        self.assertEqual(events, [(0x11,0), (0x56,0), (0x56,2), (0x11,2)])

    def test_partial_paste_releases_ctrl_and_reports_uncertain_progress(self):
        with patch('dictation.native.prepare_insertion'), \
             patch.object(native._user32, 'SendInput', side_effect=[1,1]) as send, \
             self.assertRaises(native.InsertionError) as raised:
            native.paste_clipboard('target')
        self.assertEqual(send.call_count, 2)
        self.assertTrue(raised.exception.progress_uncertain)
        self.assertEqual(raised.exception.accepted_units, 0)
