"""One shared two-hour fixture covers capture, resumable processing and paste."""
from pathlib import Path
import sys
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from verify_hour import verify_hour, AUDIO_BYTES


class HourRecording(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/hour-tests'/uuid.uuid4().hex
        cls.report = verify_hour(cls.output)

    def test_exact_120_minutes_are_durably_bounded(self):
        self.assertEqual(self.report['capture']['seconds'], 7200)
        self.assertEqual(self.report['capture']['audio_bytes'], AUDIO_BYTES)
        self.assertEqual(self.report['capture']['full_audio_memory_chunks'], 0)

    def test_hour_resume_uploads_only_34_unfinished_parts(self):
        self.assertEqual(self.report['pipeline']['resumed_requested_parts'], list(range(7,41)))
        self.assertEqual(self.report['pipeline']['successful_parts'], list(range(1,41)))
        self.assertLess(self.report['pipeline']['max_upload_bytes'], 25_000_000)
        self.assertTrue(self.report['pipeline']['cache_replay_no_api'])

    def test_full_two_hour_transcript_is_retained(self):
        self.assertGreater(self.report['pipeline']['cleaned_characters'], 120_000)
        self.assertLessEqual(self.report['pipeline']['max_cleanup_input_characters'], 12_000)
        self.assertTrue(self.report['pipeline']['all_part_markers_once'])

    def test_full_text_restores_and_pastes_exactly_in_owned_editor(self):
        self.assertEqual(self.report['qt']['restored_characters'], self.report['pipeline']['cleaned_characters'])
        self.assertEqual(self.report['qt']['pasted_characters'], self.report['qt']['restored_characters'])
        self.assertTrue(self.report['qt']['owned_editor_ctrl_v_exact'])
        self.assertTrue(self.report['audio_preserved_after_restart_copy_paste'])

    def test_the_same_hotkey_event_starts_and_stops_capture(self):
        self.assertTrue(self.report['qt']['same_shortcut_start_stop'])


if __name__ == '__main__':
    unittest.main()
