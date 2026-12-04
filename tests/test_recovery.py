"""Crash/restart and disk-failure policies; synthetic owned files only."""
import json
import os
from pathlib import Path
import unittest
import uuid
from unittest.mock import patch

from dictation.recovery import RecoveryStore, _atomic_write


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/recovery-tests'/uuid.uuid4().hex
        self.store = RecoveryStore(self.root)

    def test_atomic_replace_retries_a_temporary_windows_sharing_lock(self):
        target=self.root/'shared.txt'
        original_replace=os.replace
        locked=OSError('Synthetic sharing violation')
        locked.winerror=32
        calls=[]
        def replace_once(source,destination):
            calls.append(1)
            if len(calls)==1:
                raise locked
            return original_replace(source,destination)
        with patch('dictation.recovery.os.replace',side_effect=replace_once), patch('dictation.recovery.time.sleep'):
            _atomic_write(target,b'Complete saved text')
        self.assertEqual(target.read_bytes(),b'Complete saved text')
        self.assertEqual(len(calls),2)

    def test_persistent_windows_lock_keeps_previous_file_and_durable_temporary(self):
        target=self.root/'shared.txt'
        _atomic_write(target,b'Prior saved text')
        locked=OSError('Synthetic sharing violation')
        locked.winerror=5
        with patch('dictation.recovery.os.replace',side_effect=locked) as replace_file, patch('dictation.recovery.time.sleep'):
            with self.assertRaises(OSError):
                _atomic_write(target,b'New saved text')
        self.assertEqual(replace_file.call_count,5)
        self.assertEqual(target.read_bytes(),b'Prior saved text')
        self.assertTrue(any(p.read_bytes()==b'New saved text' for p in self.root.glob('.shared.txt.*.tmp')))

    def test_restart_preserves_audio_and_original_and_draft(self):
        record = self.store.create({'model': 'gpt-transcribe', 'cleanup_model': 'gpt-6-luna',
                                    'api_key': 'do-not-store', 'title': 'private title', 'cleanup_prompt': 'private prompt'})
        record.pcm_path.write_bytes(b'\x00\x01'*100)
        record.save_text('raw', 'My complete original speech.')
        record.save_text('cleaned', 'My complete original speech.')
        record.save_text('draft', 'My edited preview.')
        record.set_state('partial_insertion', inserted_units=8, total_units=25, api_key='do-not-store')
        restarted = RecoveryStore(self.root).load(record.id)
        self.assertEqual(restarted.pcm_path.read_bytes(), b'\x00\x01'*100)
        self.assertEqual(restarted.available_text(), 'My edited preview.')
        self.assertEqual(restarted.read_text('raw'), 'My complete original speech.')
        self.assertEqual(restarted.metadata['inserted_units'], 8)
        metadata = restarted.metadata_path.read_text()
        self.assertNotIn('do-not-store', metadata)
        self.assertNotIn('private title', metadata)
        self.assertNotIn('private prompt', metadata)

    def test_corrupt_metadata_and_orphan_audio_remain_discoverable(self):
        record = self.store.create()
        record.metadata_path.write_text('{interrupted')
        record.pcm_path.write_bytes(b'\x11\x22'*800)
        record.save_text('raw', 'Recovered transcript')
        orphan = self.root/'orphan-audio'
        orphan.mkdir()
        (orphan/'audio.pcm').write_bytes(b'\x11\x22'*800)
        records = RecoveryStore(self.root).list_records(include_completed=False)
        self.assertEqual({r.id for r in records}, {record.id, orphan.name})
        loaded = next(r for r in records if r.id == record.id)
        self.assertEqual(loaded.state, 'recovered')
        self.assertEqual(loaded.available_text(), 'Recovered transcript')

    def test_partial_insertion_cancel_and_old_age_do_not_remove_unresolved(self):
        for state in ('partial_insertion', 'cancelled', 'transcription_failed'):
            record = self.store.create()
            record.save_text('raw', 'Protected speech')
            record.set_state(state)
            metadata = record.metadata
            metadata['created_at'] = '2000-01-01T00:00:00+00:00'
            record.metadata_path.write_text(json.dumps(metadata))
        self.assertEqual(len(self.store.list_records(False)), 3)
        self.assertEqual(self.store.usage()['unresolved'], 3)
        self.assertTrue(all(r.read_text('raw') == 'Protected speech' for r in self.store.list_records()))

    def test_completed_records_are_counted_but_not_automatically_deleted(self):
        record = self.store.create()
        record.save_text('raw', 'Completed speech')
        record.mark_completed('inserted')
        self.assertEqual(self.store.list_records(False), [])
        self.assertEqual(len(self.store.list_records()), 1)
        self.assertGreater(self.store.usage()['completed_bytes'], 0)
        self.assertGreater(self.store.free_bytes(), 0)
        self.assertTrue(record.folder.exists())

    def test_explicit_confirmation_is_completed_and_preserves_evidence(self):
        record = self.store.create()
        record.save_text('raw', 'Confirmed by the user')
        record.set_state('awaiting_confirmation', accepted_units=21, progress_uncertain=True,
                         cleanup_completed_parts=2, cleanup_total_parts=2)
        self.assertFalse(record.completed)
        record.mark_completed('confirmed')
        self.assertTrue(record.completed)
        self.assertEqual(record.metadata['outcome'], 'confirmed')
        self.assertEqual(record.read_text('raw'), 'Confirmed by the user')

    def test_atomic_replace_failure_keeps_old_text_and_new_recovery_temporary(self):
        record = self.store.create()
        record.save_text('draft', 'First preview')
        with patch('dictation.recovery.os.replace', side_effect=OSError('disk failed')):
            with self.assertRaises(OSError):
                record.save_text('draft', 'Second preview')
        self.assertEqual(record.read_text('draft'), 'First preview')
        temporaries = list(record.folder.glob('.draft.txt.*.tmp'))
        self.assertEqual(len(temporaries), 1)
        self.assertEqual(temporaries[0].read_text(), 'Second preview')

    def test_disk_full_preserves_prior_original_before_replacing_it(self):
        record = self.store.create()
        record.save_text('raw', 'Original before retry')
        with patch('dictation.recovery.os.fsync', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                record.save_text('raw', 'Retry result')
        self.assertEqual(record.read_text('raw'), 'Original before retry')

    def test_retranscription_archives_original_while_draft_stays_bounded(self):
        record = self.store.create()
        record.save_text('raw', 'Original')
        record.save_text('raw', 'Second result')
        self.assertEqual(record.read_text('raw'), 'Second result')
        self.assertEqual([p.read_text() for p in (record.folder/'revisions').glob('raw-*.txt')], ['Original'])
        for i in range(20):
            record.save_text('draft', f'Edit {i}')
        self.assertEqual(record.read_text('draft'), 'Edit 19')
        self.assertEqual(len(list((record.folder/'revisions').glob('*'))), 1)

    def test_chunk_checkpoints_survive_restart_in_numeric_order(self):
        record = self.store.create()
        record.save_part(10, 'Eleventh part')
        record.save_part(2, 'Third part')
        loaded = RecoveryStore(self.root).load(record.id)
        self.assertEqual(loaded.parts(), {2: 'Third part', 10: 'Eleventh part'})
        self.assertEqual(loaded.available_text(), 'Third part\nEleventh part')

    def test_new_full_worker_result_wins_over_old_partial_gui_draft_after_restart(self):
        record = self.store.create()
        record.save_text('draft', 'Only the first recovered portion.')
        record.save_text('raw', 'Every portion of the completed original speech.')
        # Deterministic ordering independent of the test filesystem timestamp resolution.
        os.utime(record.folder/'draft.txt', ns=(1000000000, 1000000000))
        os.utime(record.folder/'raw.txt', ns=(2000000000, 2000000000))
        self.assertEqual(RecoveryStore(self.root).load(record.id).available_text(),
                         'Every portion of the completed original speech.')
        record.save_text('cleaned', 'The complete edited speech.')
        os.utime(record.folder/'cleaned.txt', ns=(3000000000, 3000000000))
        self.assertEqual(RecoveryStore(self.root).load(record.id).available_text(), 'The complete edited speech.')
        record.save_text('draft', 'User edits after the complete result.')
        os.utime(record.folder/'draft.txt', ns=(4000000000, 4000000000))
        self.assertEqual(RecoveryStore(self.root).load(record.id).available_text(),
                         'User edits after the complete result.')
        self.assertEqual(record.read_text('raw'), 'Every portion of the completed original speech.')

    def test_committed_identical_text_refreshes_order_without_new_revision(self):
        record = self.store.create()
        record.save_text('raw', 'Same original result')
        os.utime(record.folder/'raw.txt', ns=(1000000000, 1000000000))
        record.save_text('raw', 'Same original result')
        self.assertEqual((record.folder/'raw.txt').stat().st_mtime_ns, 1000000000)
        record.save_text('draft', 'An older preview')
        record.save_text('raw', 'Same original result', committed=True)
        self.assertGreater((record.folder/'raw.txt').stat().st_mtime_ns, 1000000000)
        self.assertEqual(record.available_text(), 'Same original result')
        self.assertFalse((record.folder/'revisions').exists())

    def test_metadata_error_redaction_and_path_guards(self):
        record = self.store.create()
        record.set_state('failed', error='Bearer secret-value and sk-secret-value',
                         inserted_units=True, duration_seconds=float('inf'), unknown='ignored')
        self.assertEqual(record.metadata['error'], 'Bearer [redacted] and [redacted]')
        self.assertNotIn('inserted_units', record.metadata)
        self.assertNotIn('duration_seconds', record.metadata)
        self.assertNotIn('unknown', record.metadata)
        for value in ('..', '../escape', 'C:\\outside', '/outside'):
            with self.assertRaises(ValueError):
                self.store.load(value)
        with self.assertRaises(ValueError):
            record.save_text('../escape', 'bad')


if __name__ == '__main__':
    unittest.main()
