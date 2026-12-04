"""Rolling retention safety; only synthetic folders and a fake recycler."""
from pathlib import Path
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from dictation.recovery import RecoveryStore
from dictation.retention import RecycleError, eligible_for_retention, plan_completed, prune_completed


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.out = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/retention-tests'/uuid.uuid4().hex
        self.store = RecoveryStore(self.out/'recovery')
        self.bin = self.out/'fake-recycle-bin'
        self.bin.mkdir(parents=True)

    def record(self, index, state='completed'):
        record = self.store.create()
        record.set_state(state)
        metadata = dict(record.metadata, created_at=f'2026-01-01T00:{index//60:02d}:{index%60:02d}+00:00')
        record._save_metadata(metadata)
        record.pcm_path.write_bytes(b'\x00\x01'*10)
        return record

    def fake_recycle(self, store, records):
        moved = 0
        for listed in records:
            record = store.load(listed.id)
            if not eligible_for_retention(record):
                continue
            # A test-only move with both resolved endpoints confined to its
            # explicitly allocated temporary root; nothing is deleted.
            source = record.folder.resolve()
            destination = (self.bin/record.id).resolve()
            self.assertEqual(source.parent, store.root.resolve())
            self.assertEqual(destination.parent, self.bin.resolve())
            source.rename(destination)
            moved += 1
        return moved

    def test_fifty_records_keep_newest_fifteen_completed_and_every_failure(self):
        records = [self.record(index, 'processing_failed' if index%5 == 0 else 'completed') for index in range(50)]
        completed = [record for record in records if record.completed]
        expected = {record.id for record in completed[:-15]}
        self.assertEqual({record.id for record in plan_completed(self.store, 15)}, expected)
        with patch('dictation.retention._recycle', side_effect=self.fake_recycle):
            result = prune_completed(self.store, 15)
        self.assertIsNone(result['error'])
        self.assertEqual(result['recycled'], 25)
        self.assertEqual(result['remaining_completed'], 15)
        self.assertEqual(result['unfinished'], 10)
        self.assertTrue(all(record.folder.exists() for record in records if not record.completed))
        self.assertTrue(all(record.folder.exists() for record in completed[-15:]))

    def test_default_keeps_ten_recent_usable_and_protects_ambiguous_work(self):
        usable = [self.record(index, 'awaiting_confirmation' if index % 2 else 'ready')
                  for index in range(14)]
        for record in usable:
            record.save_text('raw', 'Fictional usable transcript.')
        partial = self.record(14, 'ready')
        partial.save_text('raw', 'Incomplete provider result.')
        partial.set_state('ready', completed_parts=1, total_parts=2)
        uncertain = self.record(15, 'awaiting_confirmation')
        uncertain.save_text('raw', 'Unknown insertion progress.')
        uncertain.set_state('awaiting_confirmation', progress_uncertain=True)
        missing = self.record(16, 'ready')
        interrupted = self.record(17, 'transcribing')
        interrupted.save_text('raw', 'A saved prefix is not a completed result.')
        failed = self.record(18, 'transcription_failed')
        failed.save_text('raw', 'A saved prefix is not a completed result.')
        draft = self.record(20, 'ready')
        draft.save_text('raw', 'Fictional usable transcript.')
        draft.save_text('draft', 'Unconfirmed edits from an earlier version.')
        protected = self.record(19, 'ready')
        protected.save_text('raw', 'An open transcript is protected.')

        with patch('dictation.retention._recycle', side_effect=self.fake_recycle):
            result = prune_completed(self.store, protect_ids=(protected.id,))
        self.assertIsNone(result['error'])
        self.assertEqual(result['keep'], 10)
        self.assertEqual(result['recycled'], 5)
        self.assertTrue(all(not record.folder.exists() for record in usable[:5]))
        self.assertTrue(all(record.folder.exists() for record in
                            [*usable[5:], partial, uncertain, missing, interrupted, failed, protected, draft]))

    def test_disabled_policy_never_calls_recycler(self):
        self.record(1)
        with patch('dictation.retention._recycle') as recycle:
            result = prune_completed(self.store, 0)
        recycle.assert_not_called()
        self.assertFalse(result['enabled'])
        self.assertEqual(result['recycled'], 0)

    def test_protected_old_record_stays_beyond_window(self):
        records = [self.record(index) for index in range(22)]
        protected = records[0]
        with patch('dictation.retention._recycle', side_effect=self.fake_recycle):
            result = prune_completed(self.store, 20, protect_ids=protected.id)
        self.assertIsNone(result['error'])
        self.assertTrue(protected.folder.exists())
        self.assertFalse(records[1].folder.exists())
        self.assertEqual(result['remaining_completed'], 21)

    def test_metadata_changed_after_plan_never_recycles_unfinished_record(self):
        records = [self.record(index) for index in range(11)]
        def race(store, records):
            records[0].set_state('transcription_failed')
            return self.fake_recycle(store, records)
        with patch('dictation.retention._recycle', side_effect=race):
            result = prune_completed(self.store, 10)
        self.assertIsNone(result['error'])
        self.assertTrue(records[0].folder.exists())
        self.assertFalse(self.store.load(records[0].id).completed)
        self.assertEqual(result['recycled'], 0)

    def test_corrupt_metadata_is_protected(self):
        records = [self.record(index) for index in range(12)]
        records[0].metadata_path.write_text('{bad')
        with patch('dictation.retention._recycle', side_effect=self.fake_recycle):
            result = prune_completed(self.store, 10)
        self.assertIsNone(result['error'])
        self.assertTrue(records[0].folder.exists())
        self.assertEqual(result['unfinished'], 1)

    def test_partial_recycle_failure_reports_observed_count_without_retry(self):
        records = [self.record(index) for index in range(13)]
        def partial(store, selected):
            self.fake_recycle(store, selected[:1])
            raise RecycleError('Synthetic partial refusal', confirmed=1)
        with patch('dictation.retention._recycle', side_effect=partial) as recycle:
            result = prune_completed(self.store, 10)
        self.assertEqual(recycle.call_count, 1)
        self.assertEqual(result['recycled'], 1)
        self.assertEqual(result['remaining_completed'], 12)
        self.assertIn('did not finish', result['error'])
        self.assertEqual(sum(record.folder.exists() for record in records), 12)

    def test_successful_transport_does_not_claim_folders_were_removed(self):
        for index in range(11):
            self.record(index)
        with patch('dictation.retention._recycle', return_value=1):
            result = prune_completed(self.store, 10)
        self.assertEqual(result['recycled'], 0)
        self.assertIsNotNone(result['error'])
        self.assertEqual(result['remaining_completed'], 11)

    def test_same_root_workers_do_not_overlap(self):
        for index in range(12):
            self.record(index)
        active = 0
        peak = 0
        guard = threading.Lock()
        results = []
        def slow(store, records):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(.04)
            value = self.fake_recycle(store, records)
            with guard:
                active -= 1
            return value
        with patch('dictation.retention._recycle', side_effect=slow):
            workers = [threading.Thread(target=lambda: results.append(prune_completed(self.store, 10))) for _ in range(2)]
            for worker in workers: worker.start()
            for worker in workers: worker.join(3)
        self.assertEqual(peak, 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(result['recycled'] for result in results), 2)
        self.assertTrue(all(result['error'] is None for result in results))

    def test_invalid_settings_fail_before_any_recycle(self):
        with patch('dictation.retention._recycle') as recycle:
            for value in (-1, 1, 25, True, '15', None):
                with self.assertRaises(ValueError):
                    prune_completed(self.store, value)
            with self.assertRaises(ValueError):
                prune_completed(self.store, 15, protect_ids=(None,))
        recycle.assert_not_called()

    def test_containment_error_fails_closed(self):
        for index in range(11):
            self.record(index)
        with patch('dictation.recovery_ui._safe_record_folder', side_effect=ValueError('Outside root')), \
             patch('dictation.retention._recycle') as recycle:
            result = prune_completed(self.store, 10)
        recycle.assert_not_called()
        self.assertEqual(result['recycled'], 0)
        self.assertIsNotNone(result['error'])


class RetentionDialogHooks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from PySide6.QtWidgets import QWidget
        self.root = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/retention-ui-tests'/uuid.uuid4().hex
        self.store = RecoveryStore(self.root)
        self.record = self.store.create()
        self.record.set_state('processing_failed')
        self.parent = QWidget()
        self.dialog = None

    def tearDown(self):
        from PySide6.QtWidgets import QApplication
        if self.dialog:
            self.dialog.close()
            self.dialog.deleteLater()
        self.parent.close()
        self.parent.deleteLater()
        QApplication.processEvents()

    def wait_for_snapshot(self):
        deadline = time.monotonic() + 3
        while self.dialog.model.rowCount() == 0 and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(.02)
        self.assertEqual(self.dialog.model.rowCount(), 1)

    def test_done_schedules_retention_only_after_confirmation_is_persisted(self):
        from dictation.recovery_ui import RecoveryDialog
        observed = []
        def on_completed():
            observed.append(self.store.load(self.record.id).completed)
        self.dialog = RecoveryDialog(self.parent, self.store, lambda _: None,
                                     on_completed=on_completed, keep_completed=20)
        self.wait_for_snapshot()
        with patch('dictation.recovery_ui.subprocess.run') as shell:
            self.dialog.mark_done()
        self.assertEqual(observed, [True])
        self.assertIn('Keep 20 recent saved backups', self.dialog.summary.text())
        self.assertTrue(self.record.folder.exists())
        shell.assert_not_called()

    def test_hook_failure_keeps_confirmed_record_and_reports_retention_failure(self):
        from dictation.recovery_ui import RecoveryDialog
        def failure():
            raise RuntimeError('Synthetic scheduler failure')
        self.dialog = RecoveryDialog(self.parent, self.store, lambda _: None,
                                     on_completed=failure, keep_completed=0)
        self.wait_for_snapshot()
        self.dialog.mark_done()
        self.assertTrue(self.store.load(self.record.id).completed)
        self.assertTrue(self.record.folder.exists())
        self.assertIn('Automatic cleanup off', self.dialog.summary.text())
        self.assertIn('could not start', self.dialog.status.text())


if __name__ == '__main__':
    unittest.main()
