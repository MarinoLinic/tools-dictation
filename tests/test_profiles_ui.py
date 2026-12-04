"""Light/Post profile controls on hidden Qt widgets with isolated recovery."""
from pathlib import Path
import unittest
import uuid
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QDialogButtonBox, QPlainTextEdit
from shiboken6 import isValid

from dictation import config, native
from dictation.app import DictationApp


TEST_ROOT = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/profile-ui-tests'
RAW = 'Um, this is a synthetic transcript for the selected profile.'
PCM = b'\xe8\x03'*16000


class ProfilesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.folder = TEST_ROOT/uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.patches = [patch('dictation.app.native.WindowsService'),
                        patch('dictation.app.native.make_noactivate'),
                        patch('dictation.app.native.credential_exists', return_value=True),
                        patch('dictation.app.native.credential_read', return_value='synthetic-profile-test-key'),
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
            if isValid(dialog):
                dialog.close()
        if hasattr(self.app, '_caption_filter'):
            self.qt.removeEventFilter(self.app._caption_filter)
        self.app.close()
        self.app.deleteLater()
        QApplication.processEvents()

    def choose_mode(self, value):
        selector = self.app.cleanup_mode_selector
        index = selector.findData(value)
        self.assertGreaterEqual(index, 0, value)
        selector.setCurrentIndex(index)

    def dialog_controls(self):
        self.app.settings_dialog()
        dialog = self.app._settings_dialog
        profile = dialog.findChild(QComboBox, 'cleanupProfileSelector')
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        effort = dialog.findChild(QComboBox, 'cleanupEffortSelector')
        prompt = dialog.findChild(QPlainTextEdit, 'cleanupPrompt')
        buttons = dialog.findChild(QDialogButtonBox)
        for value in (profile, model, effort, prompt, buttons):
            self.assertIsNotNone(value)
        return dialog, profile, model, effort, prompt, buttons

    def set_profile(self, profile, value):
        index = profile.findData(value)
        self.assertGreaterEqual(index, 0, value)
        profile.setCurrentIndex(index)

    def set_effort(self, effort, value):
        index = effort.findData(value)
        self.assertGreaterEqual(index, 0, value)
        effort.setCurrentIndex(index)

    def submit(self):
        record = self.app.recovery.create()
        record.pcm_path.write_bytes(PCM)
        record.set_state('captured')
        self.app.current_record = record
        deferred = []
        class DeferredThread:
            def __init__(self, target, **_kwargs): deferred.append(target)
            def start(self): pass
        with patch('dictation.app.threading.Thread', DeferredThread), \
             patch('dictation.pipeline.Transcriber') as transcriber, \
             patch('dictation.pipeline.TextCleaner') as cleaner:
            transcriber.return_value.transcribe.return_value = RAW
            cleaner.return_value.clean.return_value = 'Edited synthetic transcript.'
            self.app._submit()
            self.assertEqual(len(deferred), 1)
            deferred[0]()
            self.app.poll()
        return transcriber, cleaner, record

    def test_post_selection_persists_while_off_and_makes_no_editing_request(self):
        self.app.cleanup_toggle.setChecked(False)
        self.choose_mode('post')
        saved = config.load(self.folder)
        self.assertEqual(saved.cleanup_mode, 'post')
        self.assertFalse(saved.cleanup_enabled)
        _transcriber, cleaner, record = self.submit()
        cleaner.assert_not_called()
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(self.app.text(), RAW)

    def test_post_defaults_are_separate_from_existing_light_fields(self):
        self.app.settings.cleanup_model = 'gpt-6.1-terra'
        self.app.settings.cleanup_effort = 'high'
        self.app.settings.cleanup_prompt = 'Existing light custom instructions.'
        self.choose_mode('post')
        _dialog, profile, model, effort, prompt, _buttons = self.dialog_controls()
        self.set_profile(profile, 'post')
        self.assertEqual(model.currentText(), 'gpt-6.1-sol')
        self.assertEqual(effort.currentData(), 'medium')
        self.assertNotEqual(prompt.toPlainText(), self.app.settings.cleanup_prompt)
        self.set_profile(profile, 'light')
        self.assertEqual(model.currentText(), 'gpt-6.1-terra')
        self.assertEqual(effort.currentData(), 'high')
        self.assertEqual(prompt.toPlainText(), 'Existing light custom instructions.')

    def test_profile_switches_keep_unsaved_model_effort_and_prompt_independent(self):
        _dialog, profile, model, effort, prompt, buttons = self.dialog_controls()
        self.set_profile(profile, 'light')
        model.setCurrentText('gpt-6.1-terra')
        self.set_effort(effort, 'high')
        prompt.setPlainText('Unsent light profile edits, preserving every fact.')
        self.set_profile(profile, 'post')
        model.setCurrentText('gpt-6-astra')
        self.set_effort(effort, 'low')
        prompt.setPlainText('Unsent post profile edits, producing plain paragraphs.')
        self.set_profile(profile, 'light')
        self.assertEqual((model.currentText(), effort.currentData(), prompt.toPlainText()),
                         ('gpt-6.1-terra', 'high', 'Unsent light profile edits, preserving every fact.'))
        self.set_profile(profile, 'post')
        self.assertEqual((model.currentText(), effort.currentData(), prompt.toPlainText()),
                         ('gpt-6-astra', 'low', 'Unsent post profile edits, producing plain paragraphs.'))
        buttons.button(QDialogButtonBox.StandardButton.Save).click()
        saved = config.load(self.folder)
        self.assertEqual((saved.cleanup_model, saved.cleanup_effort, saved.cleanup_prompt),
                         ('gpt-6.1-terra', 'high', 'Unsent light profile edits, preserving every fact.'))
        self.assertEqual((saved.post_model, saved.post_effort, saved.post_prompt),
                         ('gpt-6-astra', 'low', 'Unsent post profile edits, producing plain paragraphs.'))
        self.assertEqual(saved.cleanup_mode, 'post')
        self.assertEqual(self.app.cleanup_mode_selector.currentData(), 'post')

    def test_cancel_discards_both_profiles_unsaved_changes(self):
        config.save(self.app.settings, self.folder)
        before = config.load(self.folder)
        dialog, profile, model, effort, prompt, _buttons = self.dialog_controls()
        self.set_profile(profile, 'light')
        prompt.setPlainText('Cancelled light edits')
        self.set_profile(profile, 'post')
        model.setCurrentText('gpt-6-astra')
        self.set_effort(effort, 'max')
        prompt.setPlainText('Cancelled post edits')
        dialog.reject()
        self.assertEqual(config.load(self.folder), before)
        self.assertEqual(self.app.settings, before)

    def test_enabled_post_runs_its_own_model_effort_and_prompt(self):
        self.choose_mode('post')
        self.app.cleanup_toggle.setChecked(True)
        self.app.settings.post_model = 'gpt-6.1-sol'
        self.app.settings.post_effort = 'medium'
        self.app.settings.post_prompt = 'Synthetic post-specific editing rule.'
        _transcriber, cleaner, record = self.submit()
        kwargs = cleaner.return_value.clean.call_args.kwargs
        self.assertEqual((kwargs['model'], kwargs['effort'], kwargs['prompt']),
                         ('gpt-6.1-sol', 'medium', 'Synthetic post-specific editing rule.'))
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(self.app.text(), 'Edited synthetic transcript.')

    def test_light_post_and_appearance_changes_preserve_saved_text_and_destination(self):
        self.app._received('Synthetic in-progress draft must stay intact.', allow_auto=False)
        record = self.app.current_record
        target = native.Target(1234, 99, 5678, 'Owned draft', (42, 1), 99, True)
        self.app.target = target
        generation = self.app.generation
        with patch('dictation.pipeline.TextCleaner') as cleaner, patch('dictation.app.native.insert_text') as insert:
            for profile in ('light', 'post'):
                self.choose_mode(profile)
                for appearance in ('light', 'dark'):
                    self.app.set_theme(appearance)
                    self.assertEqual(self.app.text(), 'Synthetic in-progress draft must stay intact.')
                    self.assertIs(self.app.current_record, record)
                    self.assertEqual(self.app.target, target)
                    self.assertEqual(self.app.generation, generation)
            cleaner.assert_not_called()
            insert.assert_not_called()
        self.assertEqual(record.available_text(), 'Synthetic in-progress draft must stay intact.')


if __name__ == '__main__':
    unittest.main()
