"""Hidden Qt + real durable pipeline, with synthetic PCM and fake API clients."""
from pathlib import Path
import unittest
import uuid
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QPlainTextEdit

from dictation import config, native
from dictation.app import DictationApp


RAW = 'Um, I think we should, we should publish Monday, if the tests pass.'
CLEAN = 'I think we should publish Monday, if the tests pass.'
PCM = b'\xe8\x03'*16000
TEST_ROOT = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/durable-cleanup-tests'


class CleanupFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.folder = TEST_ROOT/uuid.uuid4().hex
        self.patches = [
            patch('dictation.app.native.WindowsService'),
            patch('dictation.app.native.credential_exists', return_value=True),
            patch('dictation.app.native.credential_read', return_value='test-only-placeholder'),
            patch('dictation.app.native.make_noactivate'),
            patch('dictation.app.native.capture_target', return_value=None),
            patch('dictation.app.config.load', side_effect=lambda _: config.Settings()),
            patch('dictation.app.config.save'),
            patch('dictation.app.QDialog.open'),
            patch.object(DictationApp, 'show'),
            patch.object(DictationApp, '_restore_latest'),
            patch.object(DictationApp, '_schedule_retention'),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.app = DictationApp(folder=self.folder)
        self.app.timer.stop()
        self.first = native.Target(1234, 99, 5678, 'Owned draft', (42, 1), 99, True)
        self.second = native.Target(1234, 99, 5678, 'Owned draft', (42, 2), 99, True)

    def tearDown(self):
        self.app.cancel()
        self.app.closed = True
        self.app.overlay.close()
        for dialog in self.app.findChildren(QDialogButtonBox):
            dialog.parentWidget().close()
        self.app.close()
        self.app.deleteLater()
        QApplication.processEvents()

    def submit(self, enabled=True, fail=False, before_work=None, before_poll=None):
        """Exercise real saved-audio orchestration without a mic or network."""
        self.app.settings.cleanup_enabled = enabled
        self.app.target = self.first
        self.app._follow_focus = True
        record = self.app.recovery.create()
        record.pcm_path.write_bytes(PCM)
        record.set_state('captured')
        self.app.current_record = record
        deferred = []
        class DeferredThread:
            def __init__(self, target, **kwargs): deferred.append(target)
            def start(self): pass
        with patch('dictation.app.threading.Thread', DeferredThread), \
             patch('dictation.pipeline.Transcriber') as transcriber, \
             patch('dictation.pipeline.TextCleaner') as cleaner:
            transcriber.return_value.transcribe.return_value = RAW
            cleaner.return_value.clean.return_value = CLEAN
            if fail:
                cleaner.return_value.clean.side_effect = RuntimeError('Synthetic cleanup unavailable')
            self.app._submit()
            if before_work:
                before_work()
            deferred[0]()
            if before_poll:
                before_poll()
            self.app.poll()
            return transcriber, cleaner, record

    def test_cleanup_off_sends_no_text_generation_request_and_saves_raw_audio(self):
        self.app.settings.auto_insert = False
        _, cleaner, record = self.submit(enabled=False)
        cleaner.assert_not_called()
        self.assertEqual(self.app.text(), RAW)
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.pcm_path.read_bytes(), PCM)
        self.assertFalse(record.completed)

    def test_cleanup_on_queues_only_cleaned_text_then_waits_for_confirmation(self):
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            _, cleaner, record = self.submit()
        cleaner.return_value.clean.assert_called_once()
        insert.assert_called_once_with(self.first, CLEAN, activate=False)
        self.assertEqual(self.app.text(), CLEAN)
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.read_text('cleaned'), CLEAN)
        self.assertEqual(record.pcm_path.read_bytes(), PCM)
        self.assertEqual(record.state, 'awaiting_confirmation')
        self.assertFalse(record.completed)
        self.assertTrue(self.app.insertion_blocked)

    def test_cleanup_failure_keeps_original_audio_preview_and_retry_without_auto_insert(self):
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            _, cleaner, record = self.submit(fail=True)
        cleaner.return_value.clean.assert_called_once()
        insert.assert_not_called()
        self.assertEqual(self.app.text(), RAW)
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.pcm_path.read_bytes(), PCM)
        self.assertIsNone(self.app.expires_at)
        self.assertTrue(self.app.preview_protected)
        self.assertFalse(record.completed)
        self.assertFalse(self.app.retry_button.isHidden())
        self.assertFalse(self.app.cleanup_retry_button.isHidden())

    def test_retry_cleanup_uses_saved_original_without_retranscribing_audio(self):
        self.app.settings.auto_insert = False
        _, _, record = self.submit(fail=True)
        deferred = []
        class DeferredThread:
            def __init__(self, target, **kwargs): deferred.append(target)
            def start(self): pass
        with patch('dictation.app.threading.Thread', DeferredThread), \
             patch('dictation.pipeline.Transcriber') as transcriber, \
             patch('dictation.pipeline.TextCleaner') as cleaner:
            cleaner.return_value.clean.return_value = CLEAN
            self.app.retry_cleanup()
            deferred[0]()
            self.app.poll()
        transcriber.assert_not_called()
        cleaner.return_value.clean.assert_called_once()
        self.assertEqual(cleaner.return_value.clean.call_args.args[0], RAW)
        self.assertEqual(self.app.text(), CLEAN)
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.pcm_path.read_bytes(), PCM)

    def test_changing_field_during_cleanup_follows_latest_field(self):
        def changed():
            self.app.state = 'cleaning'
            self.app._focus_changed(self.second)
        with patch('dictation.app.native.insert_text') as insert:
            _, _, record = self.submit(before_poll=changed)
        insert.assert_not_called()
        self.assertEqual(self.app.text(), CLEAN)
        self.assertEqual(self.app.target, self.second)
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.read_text('cleaned'), CLEAN)
        self.assertFalse(record.completed)

    def test_cancel_ignores_queued_result_but_retains_already_saved_audio_and_text(self):
        with patch('dictation.app.native.insert_text') as insert:
            _, _, record = self.submit(before_poll=self.app.cancel)
        insert.assert_not_called()
        self.assertEqual(self.app.state, 'ready')
        self.assertEqual(record.read_text('raw'), RAW)
        self.assertEqual(record.read_text('cleaned'), CLEAN)
        self.assertEqual(record.pcm_path.read_bytes(), PCM)
        self.assertFalse(record.completed)

    def test_request_uses_snapshot_of_transcription_and_cleanup_settings(self):
        self.app.settings.auto_insert = False
        self.app.settings.model = 'gpt-4o-mini-transcribe'
        self.app.settings.terms = 'Initial vocabulary'
        self.app.settings.cleanup_model = 'gpt-6.1-terra'
        self.app.settings.cleanup_effort = 'medium'
        self.app.settings.cleanup_prompt = 'Preserve every qualification.'
        def changed():
            self.app.settings.model = 'gpt-transcribe'
            self.app.settings.terms = 'Changed vocabulary'
            self.app.settings.cleanup_enabled = False
            self.app.settings.cleanup_model = 'gpt-6-luna'
            self.app.settings.cleanup_effort = 'none'
            self.app.settings.cleanup_prompt = 'Changed after submission'
        transcriber, cleaner, _ = self.submit(before_work=changed)
        transcription = transcriber.return_value.transcribe.call_args.kwargs
        self.assertEqual(transcription['model'], 'gpt-4o-mini-transcribe')
        self.assertEqual(transcription['terms'], 'Initial vocabulary')
        editing = cleaner.return_value.clean.call_args.kwargs
        self.assertEqual(editing['model'], 'gpt-6.1-terra')
        self.assertEqual(editing['effort'], 'medium')
        self.assertEqual(editing['prompt'], 'Preserve every qualification.')
        self.assertEqual(self.app.text(), CLEAN)

    def test_cleaning_is_busy_and_cancel_remains_available(self):
        self.app.state = 'cleaning'
        self.app._buttons()
        self.assertFalse(self.app.record_button.isEnabled())
        self.assertFalse(self.app.cleanup_toggle.isEnabled())
        self.assertFalse(self.app.settings_button.isEnabled())
        self.assertFalse(self.app.clear_button.isEnabled())
        self.assertFalse(self.app.cancel_button.isHidden())

    def test_main_cleanup_toggle_saves_without_registering_another_shortcut(self):
        self.app.service.configure_hotkey.reset_mock()
        self.app.cleanup_toggle.setChecked(True)
        self.assertTrue(self.app.settings.cleanup_enabled)
        self.app.cleanup_toggle.setChecked(False)
        self.assertFalse(self.app.settings.cleanup_enabled)
        self.app.service.configure_hotkey.assert_not_called()

    def test_settings_dialog_offers_more_models_and_saves_effort_prompt_and_limit(self):
        self.app.settings_dialog()
        dialog = self.app._settings_dialog
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        effort = dialog.findChild(QComboBox, 'cleanupEffortSelector')
        prompt = dialog.findChild(QPlainTextEdit, 'cleanupPrompt')
        limit = dialog.findChild(QComboBox, 'recordingLimit')
        self.assertGreaterEqual(model.count(), 4)
        for option in ('gpt-6-luna', 'gpt-6.1-terra', 'gpt-6.1-sol', 'gpt-6-astra'):
            self.assertGreaterEqual(model.findText(option), 0)
        model.setCurrentText('gpt-6.1-terra')
        for option in ('none', 'low', 'medium', 'high', 'xhigh', 'max', 'default'):
            self.assertGreaterEqual(effort.findData(option), 0)
        effort.setCurrentIndex(effort.findData('medium'))
        prompt.setPlainText('Only remove accidental repetition.')
        self.assertGreaterEqual(limit.findData(120), 0)
        limit.setCurrentIndex(limit.findData(60))
        box = dialog.findChild(QDialogButtonBox)
        box.button(QDialogButtonBox.StandardButton.Save).click()
        self.assertEqual(self.app.settings.cleanup_model, 'gpt-6.1-terra')
        self.assertEqual(self.app.settings.cleanup_effort, 'medium')
        self.assertEqual(self.app.settings.cleanup_prompt, 'Only remove accidental repetition.')
        self.assertEqual(self.app.settings.recording_minutes, 60)


if __name__ == '__main__':
    unittest.main()
