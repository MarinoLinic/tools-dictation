"""Theme policies and actual rendered contrast; no user windows or credentials."""
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from PySide6.QtCore import Qt, QEvent
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QDialogButtonBox

from dictation import config, theme
from dictation.app import DictationApp
from shiboken6 import isValid


def contrast(a, b):
    def luminance(color):
        values = [channel/255 for channel in (color.red(), color.green(), color.blue())]
        values = [value/12.92 if value <= .04045 else ((value+.055)/1.055)**2.4 for value in values]
        return sum(value*weight for value, weight in zip(values, (.2126,.7152,.0722)))
    first, second = sorted((luminance(a), luminance(b)), reverse=True)
    return (first+.05)/(second+.05)


class ThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.folder = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/theme-tests'/uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.patches = [patch('dictation.app.native.WindowsService'),
                        patch('dictation.app.native.make_noactivate'),
                        patch('dictation.app.native.credential_exists', return_value=True),
                        patch.object(DictationApp, '_restore_latest'),
                        patch.object(DictationApp, '_schedule_retention'),
                        patch.object(DictationApp, 'show'),
                        patch('dictation.app.QDialog.open'),
                        patch('dictation.theme.native_caption')]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.app = DictationApp(folder=self.folder)
        self.app.timer.stop()

    def tearDown(self):
        self.app.cancel()
        self.app.closed = True
        self.app.overlay.close()
        for dialog in self.app.findChildren(QDialog):
            dialog.close()
        self.qt.removeEventFilter(self.app._caption_filter)
        self.app.close()
        self.app.deleteLater()
        QApplication.processEvents()

    def test_system_theme_uses_os_hint_while_explicit_modes_override_it(self):
        self.assertEqual(theme.resolve_theme('system', Qt.ColorScheme.Dark), 'dark')
        self.assertEqual(theme.resolve_theme('system', Qt.ColorScheme.Light), 'light')
        self.assertEqual(theme.resolve_theme('light', Qt.ColorScheme.Dark), 'light')
        self.assertEqual(theme.resolve_theme('dark', Qt.ColorScheme.Light), 'dark')

    def test_system_changes_update_only_system_mode(self):
        self.app.settings.theme = 'system'
        with patch('dictation.app.theme.resolve_theme', return_value='dark'):
            self.app._system_theme_changed()
        self.assertEqual(self.app.resolved_theme, 'dark')
        self.app.set_theme('light')
        with patch.object(self.app, 'apply_theme') as apply:
            self.app._system_theme_changed()
        apply.assert_not_called()

    def test_switching_modes_persists_without_changing_saved_text_or_job(self):
        self.app._received('Synthetic preview must survive appearance changes.', allow_auto=False)
        record = self.app.current_record
        generation = self.app.generation
        for mode in ('dark','light','system'):
            self.app.set_theme(mode)
            self.assertEqual(config.load(self.folder).theme, mode)
            self.assertEqual(self.app.text(), 'Synthetic preview must survive appearance changes.')
            self.assertEqual(self.app.current_record.id, record.id)
            self.assertEqual(self.app.generation, generation)
        self.app.service.configure_hotkey.assert_not_called()

    def test_unknown_mode_is_rejected_without_mutating_settings(self):
        self.app.set_theme('dark')
        with self.assertRaises(ValueError):
            self.app.set_theme('arbitrary')
        self.assertEqual(self.app.settings.theme, 'dark')

    def test_actual_root_pixels_and_editor_palette_follow_the_selected_theme(self):
        self.app.resize(640,800)
        for mode in ('light','dark'):
            self.app.set_theme(mode)
            self.app.ensurePolished()
            self.app.content_scroll.widget().layout().activate()
            QApplication.processEvents()
            image = self.app.grab().toImage()
            self.assertEqual(image.pixelColor(5,5).name(), theme.COLORS[mode]['window'])
            palette = self.app.transcript.palette()
            self.assertGreaterEqual(contrast(palette.color(QPalette.ColorRole.Text),
                                             palette.color(QPalette.ColorRole.Base)), 7)
            self.assertGreaterEqual(contrast(palette.color(QPalette.ColorRole.PlaceholderText),
                                             palette.color(QPalette.ColorRole.Base)), 4.5)

    def test_dark_and_light_text_selection_and_buttons_have_readable_contrast(self):
        for mode in ('light','dark'):
            colors = theme.COLORS[mode]
            self.assertGreaterEqual(contrast(QColor(colors['text']), QColor(colors['card'])), 7)
            self.assertGreaterEqual(contrast(QColor(colors['muted']), QColor(colors['window'])), 4.5)
            self.assertGreaterEqual(contrast(QColor(colors['selected_text']), QColor(colors['selected'])), 4.5)
            self.assertGreaterEqual(contrast(QColor('white'), QColor(colors['accent'])), 4.5)

    def test_settings_appearance_selector_saves_and_updates_open_dialogs(self):
        self.app.settings_dialog()
        dialog = self.app._settings_dialog
        selector = dialog.findChild(QComboBox, 'themeSelector')
        self.assertEqual([selector.itemData(index) for index in range(selector.count())], list(theme.MODES))
        selector.setCurrentIndex(selector.findData('dark'))
        dialog.findChild(QDialogButtonBox).accepted.emit()
        self.assertEqual(self.app.resolved_theme, 'dark')
        self.assertEqual(config.load(self.folder).theme, 'dark')

    def test_recovery_and_overlay_follow_the_same_palette(self):
        self.app.set_theme('dark')
        self.app.recovery_dialog()
        dialog = self.app._recovery_dialog
        dialog.ensurePolished()
        self.assertEqual(dialog.list.palette().color(QPalette.ColorRole.Base).name(), theme.COLORS['dark']['card'])
        image = self.app.overlay.grab().toImage()
        self.assertEqual(image.pixelColor(6, image.height()//2).name(), theme.STRIP['background'])
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.app.set_theme('light')
        image = self.app.overlay.grab().toImage()
        self.assertEqual(image.pixelColor(6, image.height()//2).name(), theme.STRIP['background'])
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)

    def test_repeated_windows_share_one_filter_and_do_not_reset_qt_style(self):
        controller = self.app._caption_filter
        with patch.object(self.qt, 'setStyle', wraps=self.qt.setStyle) as reset_style:
            for index in range(12):
                window = DictationApp(folder=self.folder/f'lifecycle-{index}')
                window.timer.stop()
                for mode in ('light','dark','system'):
                    window.set_theme(mode, persist=False)
                self.assertIs(window._caption_filter, controller)
                window.closed = True
                window.overlay.close()
                window.close()
                window.deleteLater()
                QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QApplication.processEvents()
                self.assertTrue(isValid(controller))
        reset_style.assert_not_called()


if __name__ == '__main__':
    unittest.main()
