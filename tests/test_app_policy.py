"""Durable UI policy checks. All records use isolated disposable test folders."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
import uuid
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from dictation import config, native
from dictation.app import DictationApp


ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/durable-ui-tests'
PCM = b'\xe8\x03'*16000


class AppPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.folder = TEST_ROOT/uuid.uuid4().hex
        self.patches = [
            patch('dictation.app.native.WindowsService'),
            patch('dictation.app.native.credential_exists', return_value=True),
            patch('dictation.app.native.make_noactivate'),
            patch('dictation.indicator.native.keep_indicator_visible'),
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
        self.app.overlay.show = MagicMock()
        self.first = native.Target(1234, 99, 5678, 'Owned draft', (42, 1), 99, True)
        self.second = native.Target(1234, 99, 5678, 'Owned draft', (42, 2), 99, True)

    def tearDown(self):
        self.app.cancel()
        self.app.closed = True
        self.app.overlay.close()
        self.app.close()
        self.app.deleteLater()
        QApplication.processEvents()

    def preview(self, text='Keep this in the draft.'):
        record = self.app.recovery.create()
        record.pcm_path.write_bytes(PCM)
        record.save_text('raw', text)
        record.set_state('transcribed')
        self.app.current_record = record
        self.app.target = self.first
        self.app._received(text, allow_auto=False)
        return record

    def saved(self, record, text):
        reloaded = self.app.recovery.load(record.id)
        self.assertEqual(reloaded.available_text(), text)
        self.assertEqual(reloaded.pcm_path.read_bytes(), PCM)
        self.assertFalse(reloaded.completed)
        return reloaded

    def test_successful_input_still_needs_confirmation_and_cannot_repeat(self):
        record = self.preview()
        with patch('dictation.app.native.insert_text') as insert:
            self.app.insert()
            self.app.insert()
        insert.assert_called_once_with(self.first, 'Keep this in the draft.', activate=True)
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        self.assertEqual(self.saved(record, self.app.text()).state, 'awaiting_confirmation')
        self.assertTrue(self.app.insertion_blocked)
        self.assertTrue(self.app.preview_protected)

    def test_partial_input_keeps_full_text_audio_and_blocks_full_replay(self):
        record = self.preview()
        error = native.InsertionError('Field changed after a prefix', inserted_units=5, reason='field_changed')
        with patch('dictation.app.native.insert_text', side_effect=error) as insert:
            self.app.insert()
            self.app.insert()
            self.app.insert(automatic=True)
        self.assertEqual(insert.call_count, 1)
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        saved = self.saved(record, self.app.text())
        self.assertEqual(saved.state, 'partial_insertion')
        self.assertEqual(saved.metadata['accepted_units'], 5)
        self.assertTrue(self.app.insertion_blocked)
        self.assertEqual(self.app.partial_units, 5)

    def test_uncertain_partial_input_disables_remainder_but_keeps_original(self):
        record = self.preview('a😀b')
        error = native.InsertionError('Odd event return', inserted_units=2,
                                      accepted_events=3, progress_uncertain=True)
        with patch('dictation.app.native.insert_text', side_effect=error):
            self.app.insert()
        clipboard = MagicMock()
        with patch.object(QApplication, 'clipboard', return_value=clipboard):
            self.app.copy_remaining()
        clipboard.setText.assert_not_called()
        self.assertFalse(self.app.remaining_button.isEnabled())
        self.saved(record, 'a😀b')

    def test_explicit_remainder_copy_keeps_full_backup_and_does_not_inject(self):
        text = 'a😀bč'
        record = self.preview(text)
        self.app.partial_units = 3
        self.app.insertion_blocked = True
        clipboard = MagicMock()
        with patch.object(QApplication, 'clipboard', return_value=clipboard), \
             patch('dictation.app.native.insert_text') as insert:
            self.app.copy_remaining()
        clipboard.setText.assert_called_once_with('bč')
        insert.assert_not_called()
        self.assertEqual(self.app.text(), text)
        self.saved(record, text)

    def test_zero_input_failure_can_be_retried_explicitly_without_losing_backup(self):
        record = self.preview()
        error = native.InsertionError('Focus the original draft', reason='window_changed')
        with patch('dictation.app.native.insert_text', side_effect=[error, 23]) as insert:
            self.app.insert()
            self.assertEqual(self.app.text(), 'Keep this in the draft.')
            self.assertFalse(self.app.insertion_blocked)
            self.app.insert()
        self.assertEqual(insert.call_count, 2)
        self.assertEqual(self.saved(record, self.app.text()).state, 'awaiting_confirmation')

    def test_unknown_native_error_blocks_replay_even_without_a_progress_count(self):
        record = self.preview()
        with patch('dictation.app.native.insert_text', side_effect=RuntimeError('Synthetic unexpected transport failure')) as insert:
            self.app.insert()
            self.app.insert()
        insert.assert_called_once()
        self.assertTrue(self.app.progress_uncertain)
        self.assertTrue(self.app.insertion_blocked)
        self.assertEqual(self.app.partial_units, 0)
        saved = self.saved(record, 'Keep this in the draft.')
        self.assertEqual(saved.state, 'partial_insertion')
        self.assertTrue(saved.metadata['progress_uncertain'])
        self.app.load_record(saved)
        self.assertTrue(self.app.insertion_blocked)

    def test_explicit_copy_retains_preview_audio_and_requires_done(self):
        record = self.preview('Selected transcript only')
        clipboard = MagicMock()
        with patch.object(QApplication, 'clipboard', return_value=clipboard), \
             patch('dictation.app.native.insert_text') as insert:
            self.app.copy()
        clipboard.setText.assert_called_once_with('Selected transcript only')
        insert.assert_not_called()
        self.assertEqual(self.app.text(), 'Selected transcript only')
        self.assertEqual(self.saved(record, self.app.text()).state, 'awaiting_confirmation')
        self.assertTrue(self.app.insertion_blocked)

    def test_done_is_explicit_and_keeps_completed_backup(self):
        record = self.preview()
        self.app.complete_current()
        self.assertEqual(self.app.text(), '')
        self.assertIsNone(self.app.current_record)
        saved = self.app.recovery.load(record.id)
        self.assertTrue(saved.completed)
        self.assertEqual(saved.metadata['outcome'], 'confirmed')
        self.assertEqual(saved.read_text('raw'), 'Keep this in the draft.')
        self.assertEqual(saved.pcm_path.read_bytes(), PCM)

    def test_preview_timeout_may_hide_ui_but_never_resolves_or_erases_audio_text(self):
        record = self.preview()
        self.app.expires_at = 0
        self.app.poll()
        self.saved(record, 'Keep this in the draft.')

    def test_failed_preview_never_auto_expires(self):
        record = self.preview()
        self.app.preview_protected = True
        self.app.state = 'error'
        self.app.expires_at = 0
        self.app.poll()
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        self.saved(record, self.app.text())

    def test_hiding_controls_keeps_unfinished_record_recoverable(self):
        record = self.preview()
        self.app.hide()
        self.saved(record, 'Keep this in the draft.')

    def test_new_recording_preserves_previous_record_before_opening_microphone(self):
        record = self.preview()
        def recorder_factory(**kwargs):
            self.saved(record, 'Keep this in the draft.')
            self.assertEqual(self.app.text(), '')
            self.assertNotEqual(self.app.current_record.id, record.id)
            self.assertEqual(kwargs['recovery_path'], self.app.current_record.pcm_path)
            self.assertGreaterEqual(kwargs['max_seconds'], 600)
            return MagicMock()
        with patch('dictation.app.AudioRecorder', side_effect=recorder_factory), \
             patch.object(self.app.recovery, 'free_bytes', return_value=10**12):
            self.app.toggle(self.second)
        self.app.recorder.start.assert_called_once_with(device_id=-1)
        self.assertEqual(self.app.state, 'recording')
        self.assertEqual(self.app.target, self.second)
        self.saved(record, 'Keep this in the draft.')

    def test_record_button_never_reuses_previous_destination(self):
        record = self.preview()
        with patch('dictation.app.AudioRecorder'), \
             patch.object(self.app.recovery, 'free_bytes', return_value=10**12):
            self.app.toggle()
        self.assertIsNone(self.app.target)
        self.saved(record, 'Keep this in the draft.')

    def test_unarmed_saved_preview_does_not_follow_another_field(self):
        record = self.preview()
        with patch('dictation.app.native.insert_text') as insert:
            self.app._focus_changed(self.second)
        insert.assert_not_called()
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        self.assertEqual(self.app.target, self.first)
        self.saved(record, self.app.text())

    def test_live_request_follows_latest_field_and_inserts_once(self):
        record = self.preview()
        self.app._follow_focus = True
        self.app.state = 'transcribing'
        self.app._focus_changed(self.second)
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._received('Fresh response for review')
            self.app._focus_changed(self.first)
        insert.assert_called_once_with(self.second, 'Fresh response for review', activate=False)
        self.assertEqual(self.app.text(), 'Fresh response for review')
        self.assertEqual(self.app.target, self.second)
        self.saved(record, self.app.text())

    def test_switch_away_then_return_keeps_original_field_usable(self):
        self.preview()
        self.app.state = 'recording'
        self.app._follow_focus = True
        self.app._focus_changed(None)
        self.assertEqual(self.app.target, self.first)
        self.app._focus_changed(self.first)
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._received('Returned to the original field.')
        insert.assert_called_once_with(self.first, 'Returned to the original field.', activate=False)

    def test_finished_text_waits_for_latest_editable_field(self):
        self.preview()
        self.app._follow_focus = True
        self.app.state = 'transcribing'
        with patch('dictation.app.native.same_target_current', return_value=False), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._received('Waiting synthetic text.')
        insert.assert_not_called()
        self.assertTrue(self.app._pending_insert)
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._focus_changed(None)
            password = native.Target(1234, 99, 5678, 'Owned', (42, 3), 99, True, True)
            self.app._focus_changed(password)
            insert.assert_not_called()
            self.app._focus_changed(self.second)
            self.app._focus_changed(self.first)
        insert.assert_called_once_with(self.second, 'Waiting synthetic text.', activate=False)

    def test_pending_insert_expires_without_erasing_backup(self):
        record = self.preview()
        self.app._follow_focus = True
        with patch('dictation.app.native.same_target_current', return_value=False):
            self.app._received('Saved pending transcript.')
        self.app.expires_at = 0
        with patch('dictation.app.native.insert_text') as insert:
            self.app._focus_changed(self.second)
        insert.assert_not_called()
        self.assertFalse(self.app._pending_insert)
        self.saved(record, 'Saved pending transcript.')

    def test_edit_copy_cancel_and_dismiss_disarm_pending_insertion(self):
        for action in ('_edited', 'copy', 'cancel', 'clear_preview'):
            with self.subTest(action=action):
                self.preview()
                self.app._follow_focus = True
                with patch('dictation.app.native.same_target_current', return_value=False):
                    self.app._received('Synthetic pending text.')
                with patch.object(QApplication, 'clipboard'), \
                     patch('dictation.app.native.insert_text') as insert:
                    getattr(self.app, action)()
                    self.app._focus_changed(self.second)
                insert.assert_not_called()
                self.assertFalse(self.app._pending_insert)

    def test_stale_focus_event_cannot_insert_in_a_field_that_is_no_longer_current(self):
        self.preview()
        self.app._follow_focus = True
        with patch('dictation.app.native.same_target_current', return_value=False), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._received('Synthetic pending text.')
            self.app._focus_changed(self.second)
        insert.assert_not_called()
        self.assertTrue(self.app._pending_insert)

    def test_cancel_keeps_captured_audio_and_available_transcript(self):
        record = self.preview()
        self.app.state = 'transcribing'
        self.app.cancel_event = threading.Event()
        self.app.cancel()
        self.assertTrue(self.app.cancel_event.is_set())
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        self.saved(record, self.app.text())

    def test_stale_response_after_cancel_cannot_inject_or_replace_saved_draft(self):
        record = self.preview()
        self.app.generation = 5
        self.app.cancel()
        current_status = self.app.status.text()
        self.app.events.put(('transcript', (5, 'Old response must never return')))
        self.app.events.put(('job_error', (5, 'Old response', 'Old error')))
        with patch('dictation.app.native.insert_text') as insert:
            self.app.poll()
        insert.assert_not_called()
        self.assertEqual(self.app.text(), 'Keep this in the draft.')
        self.assertEqual(self.app.status.text(), current_status)
        self.saved(record, self.app.text())

    def test_long_transcript_automatically_pastes_once_and_keeps_backup(self):
        text = 'Long dictation. '*(config.DIRECT_INPUT_LIMIT//10)
        record = self.preview(text)
        self.app.target = self.first
        self.app.clipboard_paste = MagicMock()
        with patch('dictation.app.native.same_target_current', return_value=True), \
             patch('dictation.app.native.insert_text') as insert:
            self.app._received(text)
        insert.assert_not_called()
        self.app.clipboard_paste.paste.assert_called_once_with(self.first, text, activate=False)
        self.assertTrue(self.app.insertion_blocked)
        self.assertEqual(self.app.text(), text)
        self.saved(record, text)

    def test_explicit_insert_also_avoids_bulk_typing_for_long_transcripts(self):
        text = 'Long dictation. '*(config.DIRECT_INPUT_LIMIT//10)
        record = self.preview(text)
        self.assertTrue(self.app.insert_button.isEnabled())
        self.app.clipboard_paste = MagicMock()
        with patch('dictation.app.native.insert_text') as insert:
            self.app.insert()
        insert.assert_not_called()
        self.app.clipboard_paste.paste.assert_called_once_with(self.first, text, activate=True)
        self.assertEqual(self.app.text(), text)
        self.saved(record, text)

    def test_clear_stops_if_saving_edited_draft_fails(self):
        record = self.preview()
        self.app._set_text('Unsaved but still visible edits')
        with patch.object(record, 'save_text', side_effect=OSError('Synthetic disk full')):
            self.assertFalse(self.app.clear_preview())
        self.assertEqual(self.app.text(), 'Unsaved but still visible edits')
        self.assertIs(self.app.current_record, record)
        self.assertTrue(self.app.preview_protected)
        self.assertEqual(record.read_text('raw'), 'Keep this in the draft.')
        self.assertEqual(record.pcm_path.read_bytes(), PCM)

    def test_explicit_copy_is_available_even_if_draft_disk_write_fails(self):
        record = self.preview()
        self.app._set_text('Emergency clipboard fallback')
        clipboard = MagicMock()
        with patch.object(record, 'save_text', side_effect=OSError('Synthetic disk full')), \
             patch.object(QApplication, 'clipboard', return_value=clipboard):
            self.app.copy()
        clipboard.setText.assert_called_once_with('Emergency clipboard fallback')
        self.assertEqual(self.app.text(), 'Emergency clipboard fallback')
        self.assertIs(self.app.current_record, record)
        self.assertFalse(record.completed)

    def test_capture_failure_keeps_pcm_and_does_not_start_upload(self):
        record = self.preview()
        self.app.state = 'recording'
        self.app.recorder = MagicMock(finished=True)
        self.app.recorder.stop.side_effect = RuntimeError('Synthetic disconnected microphone')
        with patch.object(self.app, '_submit') as submit:
            self.app.stop()
        submit.assert_not_called()
        self.assertEqual(record.pcm_path.read_bytes(), PCM)
        self.assertFalse(record.completed)
        self.assertTrue(self.app.preview_protected)
        self.assertEqual(self.app.current_record.id, record.id)

    def test_editing_after_partial_input_persists_uncertainty_across_reload(self):
        record = self.preview()
        error = native.InsertionError('Stopped after accepted input', inserted_units=5)
        with patch('dictation.app.native.insert_text', side_effect=error):
            self.app.insert()
        self.app.transcript.setPlainText('Edited wording changes the old prefix boundary.')
        saved = self.app.recovery.load(record.id)
        self.assertTrue(saved.metadata['progress_uncertain'])
        self.app.clear_preview()
        self.app.load_record(saved)
        self.assertTrue(self.app.progress_uncertain)
        self.assertTrue(self.app.insertion_blocked)
        self.assertFalse(self.app.remaining_button.isEnabled())
        self.assertEqual(self.app.text(), 'Edited wording changes the old prefix boundary.')
        self.assertEqual(saved.read_text('raw'), 'Keep this in the draft.')

    def test_reloading_awaiting_confirmation_does_not_offer_an_empty_remainder(self):
        record = self.preview()
        with patch('dictation.app.native.insert_text'):
            self.app.insert()
        self.app.clear_preview()
        self.app.load_record(self.app.recovery.load(record.id))
        self.assertEqual(self.app.partial_units, 0)
        self.assertTrue(self.app.remaining_button.isHidden())
        self.assertTrue(self.app.insertion_blocked)
        self.app.target = self.first
        with patch('dictation.app.native.insert_text') as insert:
            self.app.insert()
        insert.assert_not_called()

    def test_slowly_stopping_recorder_is_retained_and_blocks_restart_and_quit(self):
        record = self.preview()
        recorder = MagicMock(finished=False)
        self.app.recorder = recorder
        self.app.state = 'recording'
        self.app.cancel()
        self.assertIs(self.app.recorder, recorder)
        self.assertFalse(self.app.record_button.isEnabled())
        with patch('dictation.app.TranscriptionPipeline') as pipeline:
            self.app.retry()
            self.app.retry_cleanup()
        pipeline.assert_not_called()
        with patch('dictation.app.AudioRecorder') as create, \
             patch.object(QApplication, 'quit') as quit_application:
            self.app.toggle(self.second)
            self.app.quit()
        create.assert_not_called()
        quit_application.assert_not_called()
        self.app.service.close.assert_not_called()
        self.assertFalse(self.app.closed)
        self.assertIs(self.app.recorder, recorder)
        self.saved(record, 'Keep this in the draft.')
        recorder.finished = True  # The owned fake has no actual capture thread.

    def test_start_timeout_does_not_orphan_a_still_running_recorder(self):
        old_record = self.preview()
        recorder = MagicMock(finished=False)
        recorder.start.side_effect = RuntimeError('Synthetic microphone startup timeout')
        with patch('dictation.app.AudioRecorder', return_value=recorder) as create, \
             patch.object(self.app.recovery, 'free_bytes', return_value=10**12):
            self.app.toggle(self.second)
            self.assertIs(self.app.recorder, recorder)
            self.app.toggle(self.second)
        create.assert_called_once()
        self.assertEqual(self.app.state, 'error')
        self.saved(old_record, 'Keep this in the draft.')
        recorder.finished = True

    def test_fresh_process_restores_partial_record_and_recovery_ui_without_replaying(self):
        text = 'Recover every word after restart 😀.'
        record = self.preview(text)
        record.set_state('partial_insertion', accepted_units=5, progress_uncertain=False)
        script = """
import json, sys, time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from dictation.app import DictationApp
qt=QApplication([])
qt.setQuitOnLastWindowClosed(False)
with patch('dictation.app.native.WindowsService'), patch('dictation.app.native.make_noactivate'), \
     patch('dictation.app.native.credential_exists',return_value=True), \
     patch('dictation.app.QDialog.open'), patch.object(DictationApp,'show'), \
     patch('dictation.app.native.insert_text') as insert:
    app=DictationApp(folder=Path(sys.argv[1]))
    app.timer.stop()
    qt.processEvents()
    app.recovery_dialog()
    model = app._recovery_dialog.model
    deadline = time.monotonic() + 3
    while model.rowCount() == 0 and time.monotonic() < deadline:
        qt.processEvents()
        time.sleep(.02)
    result={'text':app.text(),'id':app.current_record.id if app.current_record else None,
            'blocked':app.insertion_blocked,'partial_units':app.partial_units,
            'records_in_ui':model.rowCount()}
    app.insert()
    result['input_calls']=insert.call_count
    app.closed=True
    app.overlay.close()
    app.close()
    print(json.dumps(result,ensure_ascii=False))
"""
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONUTF8='1')
        child = subprocess.run([sys.executable, '-X', 'utf8', '-c', script, str(self.folder)],
                               cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=20)
        self.assertEqual(child.returncode, 0, child.stderr)
        result = json.loads(child.stdout.strip().splitlines()[-1])
        self.assertEqual(result['text'], text)
        self.assertEqual(result['id'], record.id)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['partial_units'], 5)
        self.assertGreaterEqual(result['records_in_ui'], 1)
        self.assertEqual(result['input_calls'], 0)
        self.saved(record, text)


if __name__ == '__main__':
    unittest.main()
