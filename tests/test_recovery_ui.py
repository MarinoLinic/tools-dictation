"""Recovery/export/cleanup safety checks; never delete or touch user backups."""
import base64
from array import array
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import uuid
import wave
from PySide6.QtCore import QAbstractAnimation, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget, QMessageBox
from dictation.recovery import RecoveryStore
from dictation.recovery_ui import (RecoveryDialog, completed_backups, export_audio,
    _safe_record_folder, _recycle_command)

out = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/ui-safety-tests'/uuid.uuid4().hex
out.mkdir(parents=True)

class RecoveryUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.store = RecoveryStore(out/uuid.uuid4().hex)
        self.first = self.store.create()
        self.first.set_state('partial_insertion')
        self.first.pcm_path.write_bytes(array('h',[1234]*16000).tobytes())
        self.first.save_text('raw', 'Synthetic private phrase that must not appear in the list.')
        self.done = self.store.create()
        self.done.mark_completed('copied')
        self.parent = QWidget()
        self.callback = MagicMock()
        self.dialog = RecoveryDialog(self.parent,self.store,self.callback)
        self.wait_for_snapshot()

    def tearDown(self):
        self.dialog.close()
        self.parent.close()
        self.dialog.deleteLater()
        self.parent.deleteLater()
        QApplication.processEvents()

    def wait_for_snapshot(self):
        for _ in range(150):
            if self.dialog._scan_cancel is None:
                return
            QApplication.processEvents()
            time.sleep(.02)
        self.fail('The synthetic backup lookup did not finish.')

    def select(self, identifier):
        self.assertTrue(self.dialog.select_record(identifier))

    def test_completed_filter_never_selects_unfinished(self):
        self.assertEqual([r.id for r in completed_backups(self.store)],[self.done.id])

    def test_external_folder_is_rejected(self):
        with self.assertRaises(ValueError):
            _safe_record_folder(self.store,SimpleNamespace(folder=out,id='foreign'))

    def test_cleanup_payload_contains_completed_child_only(self):
        command,payload,count=_recycle_command(self.store,[self.first,self.done])
        self.assertEqual(count,1)
        script = Path(command[-1]).read_text(encoding='utf-8')
        self.assertIn('SendToRecycleBin', script)
        self.assertNotIn('Remove-Item', script)
        plan=json.loads(base64.b64decode(payload))
        self.assertEqual(plan['paths'],[str(self.done.folder.resolve())])

    def test_completion_is_rechecked_before_cleanup(self):
        self.done.set_state('failed')
        self.assertEqual(_recycle_command(self.store,[self.done]),([],b'',0))

    def test_selected_recycler_accepts_large_batches_and_protects_open_work(self):
        records = [self.store.create() for _ in range(130)]
        command, payload, count = _recycle_command(
            self.store, records, mode='selected', protected_ids=(records[0].id,))
        plan = json.loads(base64.b64decode(payload))
        self.assertEqual(count, 129)
        self.assertNotIn(str(records[0].folder), plan['paths'])
        self.assertEqual(plan['mode'], 'selected')
        self.assertLess(sum(map(len, command)), 32_767)
        script = Path(command[-1]).read_text(encoding='utf-8')
        # Exercise real PowerShell's stdin, paths and guards without invoking
        # the Recycle Bin. The copied command reports which paths it would move.
        recycle_line = '[DictationRecycleBackups]::SendToRecycleBin($fresh.FullName)'
        self.assertIn(recycle_line, script)
        checked = script.replace(recycle_line, 'Write-Output "eligible"')
        checked = checked.replace("Add-Type -Path (Join-Path $PSScriptRoot 'RecycleBackups.cs')", '')
        stub = self.store.root.parent / 'inspect-recycle-plan.ps1'
        stub.write_text(checked, encoding='utf-8')
        command[-1] = str(stub)
        result = subprocess.run(command, input=payload, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(result.stdout.split().count(b'eligible'), count)
        self.assertTrue(all(record.folder.exists() for record in records))

    def test_keyboard_select_all_and_delete_recycle_only_unprotected_rows(self):
        self.dialog.protected_ids = lambda: (self.first.id,)
        self.dialog.show()
        self.dialog.list.setFocus()
        QApplication.processEvents()
        QTest.keyClick(self.dialog.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(set(self.dialog._selected_ids()), {self.first.id, self.done.id})
        self.assertFalse(self.dialog.open_button.isEnabled())
        self.select(self.done.id)
        self.assertEqual(self.dialog._selected_ids(), (self.done.id,))
        QTest.keyClick(self.dialog.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        target = self.store.root.parent / (self.done.id + '-fake-recycled')

        def recycle(store, records, **options):
            self.assertEqual(options['mode'], 'selected')
            self.assertEqual([record.id for record in records], [self.done.id])
            records[0].folder.rename(target)
            return len(records)

        with patch('dictation.recovery_ui.recycle_backups', side_effect=recycle):
            QTest.keyClick(self.dialog.list, Qt.Key.Key_Delete)
            for _ in range(150):
                QApplication.processEvents()
                if not self.dialog.recycling and self.dialog.model.rowCount() == 1:
                    break
                time.sleep(.02)
        self.assertTrue(self.first.folder.exists())
        self.assertTrue(target.exists())
        self.assertEqual(self.dialog.model.rowCount(), 1)
        self.assertIn('Kept 1 open or active', self.dialog.status.text())

    def test_cleanup_cancel_does_not_run_a_shell(self):
        with patch('dictation.recovery_ui.QMessageBox.question',return_value=QMessageBox.StandardButton.No), \
             patch('dictation.recovery_ui.subprocess.run') as run:
            self.dialog.clean_completed()
        run.assert_not_called()
        self.assertTrue(self.first.folder.exists())
        self.assertTrue(self.done.folder.exists())

    def test_copy_does_not_mark_done_or_touch_user_clipboard(self):
        self.select(self.first.id)
        clipboard=MagicMock()
        with patch.object(QApplication,'clipboard',return_value=clipboard):
            self.dialog.copy_selected()
        clipboard.setText.assert_called_once_with(self.first.available_text())
        self.assertFalse(self.store.load(self.first.id).completed)

    def test_open_closes_and_calls_back_record(self):
        self.select(self.first.id)
        self.dialog.open_selected()
        self.assertEqual(self.callback.call_args.args[0].id,self.first.id)

    def test_audio_export_is_valid_and_original_unchanged(self):
        original=self.first.pcm_path.read_bytes()
        destination=out/(uuid.uuid4().hex+'.wav')
        export_audio(self.store,self.first,destination)
        with wave.open(str(destination),'rb') as reader:
            self.assertEqual(reader.getnframes(),16000)
            self.assertEqual(reader.readframes(16000),original)
        self.assertEqual(self.first.pcm_path.read_bytes(),original)
        with self.assertRaises(FileExistsError):
            export_audio(self.store,self.first,destination)

    def test_malformed_metadata_is_visible_and_never_cleaned(self):
        self.first.metadata_path.write_text('{bad')
        self.dialog.refresh()
        self.wait_for_snapshot()
        self.assertEqual(self.dialog.model.rowCount(), 2)
        self.assertEqual([r.id for r in completed_backups(self.store)],[self.done.id])
        model = self.dialog.model
        table = ' '.join(model.data(model.index(i, c)) for i in range(2) for c in range(4))
        self.assertNotIn('Synthetic private phrase',table)

    def test_busy_dialog_disables_open_cleanup_and_mutation(self):
        self.dialog.busy=True
        self.dialog._buttons()
        self.assertFalse(self.dialog.open_button.isEnabled())
        self.assertFalse(self.dialog.clean_button.isEnabled())
        self.assertFalse(self.dialog.done_button.isEnabled())
        self.dialog.open_selected()
        self.callback.assert_not_called()

    def test_tabs_and_refresh_preserve_visible_selection_without_reading_transcripts(self):
        with patch('dictation.recovery.RecoveryRecord.available_text') as available:
            self.select(self.first.id)
            self.dialog.filters['unfinished'].click()
            self.assertEqual(self.dialog.model.rowCount(), 1)
            self.assertEqual(self.dialog.selected().id, self.first.id)
            self.dialog.refresh()
            self.wait_for_snapshot()
            self.assertEqual(self.dialog.selected().id, self.first.id)
            self.dialog.filters['done'].click()
            self.assertEqual(self.dialog.model.rowCount(), 1)
            self.assertEqual(self.dialog.selected().id, self.done.id)
            self.assertFalse(self.dialog.done_button.isEnabled())
            available.assert_not_called()

    def test_selection_transition_retargets_and_honors_reduced_motion(self):
        self.dialog.show()
        QApplication.processEvents()
        self.assertEqual(self.dialog.selected().id, self.done.id)
        with patch('dictation.theme.allows_motion', return_value=True):
            self.select(self.first.id)
            animation = self.dialog.selection_animation
            self.assertEqual(animation.state(), QAbstractAnimation.State.Running)
            self.select(self.done.id)
            self.assertIs(self.dialog.selection_animation, animation)
            self.assertEqual(self.dialog.selected().id, self.done.id)
        with patch('dictation.theme.allows_motion', return_value=False):
            self.select(self.first.id)
            self.assertEqual(animation.state(), QAbstractAnimation.State.Stopped)
            self.assertFalse(self.dialog.selection_effect.isEnabled())
            self.assertEqual(self.dialog.selected().id, self.first.id)
