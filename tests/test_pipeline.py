"""Resumable long-audio flow with synthetic files and fake paid providers."""
from dataclasses import replace
import io
from pathlib import Path
import threading
import unittest
import uuid
from unittest.mock import MagicMock, patch
import wave

from dictation import config, recovery
from dictation.api import APIError, TranscriptionCancelled
from dictation.audio import SAMPLE_RATE
from dictation.pipeline import CHUNK_FRAMES, CleanupFailure, PipelineError, TranscriptionPipeline, frame_ranges, text_chunks
from dictation.recovery import RecoveryStore


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/pipeline-tests'/uuid.uuid4().hex
        self.record = RecoveryStore(self.root).create()
        self.settings = config.Settings()

    def audio(self, seconds, *, silent=False):
        # Repeated synthetic PCM does not open or depend on a microphone.
        block = (b'\x00\x00' if silent else b'\xe8\x03')*SAMPLE_RATE
        with self.record.pcm_path.open('wb') as target:
            for _ in range(seconds):
                target.write(block)

    def test_fifteen_minutes_are_covered_once_in_five_bounded_uploads(self):
        self.audio(900)
        frames = []
        def result(wav, *_args, **_kwargs):
            self.assertLess(len(wav), 25_000_000)
            with wave.open(io.BytesIO(wav)) as source:
                frames.append(source.getnframes())
            return f'Part {len(frames)}'
        with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
            provider.return_value.transcribe.side_effect = result
            output = TranscriptionPipeline().run(self.record, 'test-only-placeholder', self.settings)
        self.assertEqual(frames, [180*SAMPLE_RATE]*5)
        self.assertEqual(sum(frames), 900*SAMPLE_RATE)
        self.assertEqual(output, 'Part 1\n\nPart 2\n\nPart 3\n\nPart 4\n\nPart 5')
        self.assertEqual(self.record.read_text('raw'), output)
        cleaner.assert_not_called()

    def test_interim_stereo_backup_keeps_its_format_and_bounds_api_parts(self):
        rate, channels, seconds = 48000, 2, 130
        (self.record.folder/'capture.json').write_text('{"rate":48000,"channels":2}', encoding='utf-8')
        source = self.record.pcm_path
        pcm_frame = b'\xe8\x03\x18\xfc'
        with source.open('wb') as target:
            for _ in range(seconds):
                target.write(pcm_frame * rate)
            target.write(b'\x01')  # A torn frame stays on disk and is never uploaded.

        uploads = []
        def inspect_wav(data, *_args, **_kwargs):
            self.assertLess(len(data), 25_000_000)
            with wave.open(io.BytesIO(data), 'rb') as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels()), (rate, channels))
                self.assertEqual(wav.readframes(1), pcm_frame)
                uploads.append(wav.getnframes())
            return 'Synthetic speech'

        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.side_effect = inspect_wav
            TranscriptionPipeline().run(self.record, 'fixture', self.settings)
        self.assertEqual(len(uploads), 2)
        self.assertEqual(sum(uploads), rate * seconds)
        self.assertEqual(source.stat().st_size, rate * seconds * len(pcm_frame) + 1)

    def test_failed_part_retries_only_missing_parts_after_process_restart(self):
        self.audio(540)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.side_effect = ['First complete', APIError('network failed')]
            with self.assertRaises(PipelineError) as caught:
                TranscriptionPipeline().run(self.record, 'test-key', self.settings)
        self.assertEqual(caught.exception.original_text, 'First complete')
        self.assertEqual(self.record.read_text('raw'), 'First complete')
        restarted = RecoveryStore(self.root).load(self.record.id)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.side_effect = ['Second complete', 'Third complete']
            result = TranscriptionPipeline().run(restarted, 'test-key', self.settings)
            self.assertEqual(provider.return_value.transcribe.call_count, 2)
        self.assertEqual(result, 'First complete\n\nSecond complete\n\nThird complete')

    def test_model_terms_and_same_size_pcm_changes_do_not_reuse_old_result(self):
        self.audio(1)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.side_effect = ['Model A', 'Model B', 'Hint changed', 'Audio changed']
            pipeline = TranscriptionPipeline()
            self.assertEqual(pipeline.run(self.record, 'key', self.settings), 'Model A')
            other = replace(self.settings, model='gpt-4o-transcribe')
            self.assertEqual(pipeline.run(self.record, 'key', other), 'Model B')
            other.terms = 'Marino'
            self.assertEqual(pipeline.run(self.record, 'key', other), 'Hint changed')
            with self.record.pcm_path.open('r+b') as audio:
                audio.write(b'\xe9\x03')
            self.assertEqual(pipeline.run(self.record, 'key', other), 'Audio changed')
            self.assertEqual(provider.return_value.transcribe.call_count, 4)

    def test_cancel_after_return_keeps_checkpoint_and_retry_uses_it(self):
        self.audio(181)
        cancel = threading.Event()
        def result(*_args, **_kwargs):
            cancel.set()
            return 'Returned just before cancellation'
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.side_effect = result
            with self.assertRaises(TranscriptionCancelled):
                TranscriptionPipeline().run(self.record, 'key', self.settings, cancel_event=cancel)
        self.assertEqual(self.record.read_text('raw'), 'Returned just before cancellation')
        cancel.clear()
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.return_value = 'Last second'
            output = TranscriptionPipeline().run(self.record, 'key', self.settings, cancel_event=cancel)
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        self.assertIn('Returned just before cancellation', output)

    def test_cleanup_failure_preserves_full_original_and_retry_does_not_retranscribe(self):
        self.audio(1)
        enabled = replace(self.settings, cleanup_enabled=True)
        with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
            provider.return_value.transcribe.return_value = 'Um, all my original speech.'
            cleaner.return_value.clean.side_effect = APIError('editor unavailable')
            with self.assertRaises(CleanupFailure) as caught:
                TranscriptionPipeline().run(self.record, 'key', enabled)
        self.assertEqual(caught.exception.original_text, 'Um, all my original speech.')
        self.assertEqual(self.record.read_text('raw'), 'Um, all my original speech.')
        with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
            cleaner.return_value.clean.return_value = 'All my original speech.'
            self.assertEqual(TranscriptionPipeline().run(self.record, 'key', enabled), 'All my original speech.')
            provider.return_value.transcribe.assert_not_called()
        self.assertEqual(self.record.read_text('cleaned'), 'All my original speech.')

    def test_silent_segment_is_cached_without_upload_and_speech_is_kept(self):
        self.audio(180, silent=True)
        with self.record.pcm_path.open('ab') as audio:
            audio.write(b'\xe8\x03'*SAMPLE_RATE)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.return_value = 'Speech after silence'
            self.assertEqual(TranscriptionPipeline().run(self.record, 'key', self.settings), 'Speech after silence')
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        with patch('dictation.pipeline.Transcriber') as provider:
            self.assertEqual(TranscriptionPipeline().run(self.record, 'key', self.settings), 'Speech after silence')
            provider.return_value.transcribe.assert_not_called()

    def test_all_silence_and_too_short_files_remain_saved(self):
        self.audio(1, silent=True)
        with patch('dictation.pipeline.Transcriber') as provider:
            with self.assertRaises(PipelineError):
                TranscriptionPipeline().run(self.record, 'key', self.settings)
            provider.return_value.transcribe.assert_not_called()
        self.assertTrue(self.record.pcm_path.exists())

    def test_tiny_trailing_fragment_is_covered_in_valid_sized_ranges(self):
        total = CHUNK_FRAMES+100
        ranges = frame_ranges(total)
        self.assertEqual(sum(count for _, count in ranges), total)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[1][0], ranges[0][1])
        self.assertTrue(all(.12*SAMPLE_RATE <= frames <= CHUNK_FRAMES for _, frames in ranges))

    def test_observer_failure_does_not_lose_transcript_or_trigger_retry(self):
        self.audio(1)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.return_value = 'Saved despite a closed progress observer'
            output = TranscriptionPipeline().run(self.record, 'key', self.settings,
                                                progress=MagicMock(side_effect=RuntimeError('UI closed')))
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        self.assertEqual(self.record.read_text('raw'), output)

    def test_long_cleanup_partitions_every_source_character_once_and_saves_full_result(self):
        raw = ('Keep every substantive point and qualification. '*900)+'Final sentence.'
        self.assertGreater(len(raw), 30000)
        self.record.save_text('raw', raw)
        inputs = []
        def clean(text, *_args, **_kwargs):
            inputs.append(text)
            return text.strip()
        with patch('dictation.pipeline.TextCleaner') as cleaner:
            cleaner.return_value.clean.side_effect = clean
            result = TranscriptionPipeline().run_cleanup(self.record, 'key', self.settings)
        self.assertEqual(''.join(inputs), raw)
        self.assertTrue(all(len(text) <= 12000 for text in inputs))
        self.assertEqual(self.record.read_text('cleaned'), result)
        self.assertEqual(self.record.read_text('raw'), raw)
        self.assertEqual(result.count('Keep every substantive point'), 900)

    def test_failed_cleanup_part_resumes_without_repeating_completed_editing_requests(self):
        raw = ('This is original speech. '*1700)+'Final words.'
        self.record.save_text('raw', raw)
        total = len(text_chunks(raw))
        with patch('dictation.pipeline.TextCleaner') as cleaner:
            cleaner.return_value.clean.side_effect = ['First edited part', APIError('editing network failed')]
            with self.assertRaises(CleanupFailure) as caught:
                TranscriptionPipeline().run_cleanup(self.record, 'key', self.settings)
        self.assertEqual(caught.exception.original_text, raw)
        self.assertEqual(caught.exception.completed_parts, 1)
        restarted = RecoveryStore(self.root).load(self.record.id)
        with patch('dictation.pipeline.TextCleaner') as cleaner, patch('dictation.pipeline.Transcriber') as transcriber:
            cleaner.return_value.clean.side_effect = [f'Edited remaining {i}' for i in range(total-1)]
            result = TranscriptionPipeline().run_cleanup(restarted, 'key', self.settings)
            self.assertEqual(cleaner.return_value.clean.call_count, total-1)
            transcriber.assert_not_called()
        self.assertTrue(result.startswith('First edited part'))
        self.assertEqual(restarted.metadata['cleanup_completed_parts'], total)

    def test_cleanup_cache_does_not_mix_different_prompt_model_or_effort(self):
        self.record.save_text('raw', 'Keep this exact original.')
        options = replace(self.settings)
        with patch('dictation.pipeline.TextCleaner') as cleaner:
            cleaner.return_value.clean.return_value = 'Edited result'
            pipeline = TranscriptionPipeline()
            pipeline.run_cleanup(self.record, 'key', options)
            pipeline.run_cleanup(self.record, 'key', options)
            options.cleanup_prompt += ' Keep paragraphs.'
            pipeline.run_cleanup(self.record, 'key', options)
            options.cleanup_model = 'gpt-6.1-terra'
            pipeline.run_cleanup(self.record, 'key', options)
            options.cleanup_effort = 'medium'
            pipeline.run_cleanup(self.record, 'key', options)
            self.assertEqual(cleaner.return_value.clean.call_count, 4)

    def test_cleanup_refuses_to_label_partial_transcription_as_complete(self):
        self.record.save_text('raw', 'Only the first saved portion.')
        self.record.set_state('transcription_failed', completed_parts=1, total_parts=3)
        with patch('dictation.pipeline.TextCleaner') as cleaner:
            with self.assertRaises(PipelineError) as caught:
                TranscriptionPipeline().run_cleanup(self.record, 'key', self.settings)
            cleaner.assert_not_called()
        self.assertEqual(caught.exception.original_text, 'Only the first saved portion.')

    def test_checkpoint_write_failure_retains_just_returned_transcript_for_recovery(self):
        self.audio(1)
        with patch('dictation.pipeline.Transcriber') as provider, \
             patch('dictation.pipeline._atomic_write', side_effect=OSError('Cache folder is unavailable')):
            provider.return_value.transcribe.return_value = 'Speech already returned by OpenAI'
            with self.assertRaises(PipelineError) as caught:
                TranscriptionPipeline().run(self.record, 'key', self.settings)
            self.assertEqual(provider.return_value.transcribe.call_count, 1)
        self.assertEqual(caught.exception.original_text, 'Speech already returned by OpenAI')
        self.assertEqual(self.record.read_text('raw'), 'Speech already returned by OpenAI')

    def test_retry_promotes_a_fully_written_checkpoint_after_failed_publication(self):
        self.audio(1)
        publish = recovery._publish_temporary

        def sharing_lock(temporary, destination):
            if destination.name == 'part-000000.txt':
                raise PermissionError('Synthetic Windows sharing violation')
            return publish(temporary, destination)

        with patch('dictation.pipeline.Transcriber') as provider, \
             patch('dictation.recovery._publish_temporary', side_effect=sharing_lock):
            provider.return_value.transcribe.return_value = 'Retain the response before renaming.'
            with self.assertRaises(PipelineError):
                TranscriptionPipeline().run(self.record, 'key', self.settings)

        restarted = RecoveryStore(self.root).load(self.record.id)
        with patch('dictation.pipeline.Transcriber') as provider:
            result = TranscriptionPipeline().run(restarted, 'key', self.settings)
            provider.return_value.transcribe.assert_not_called()
        self.assertEqual(result, 'Retain the response before renaming.')
        self.assertEqual(restarted.read_text('raw'), result)
        self.assertFalse(list(restarted.folder.glob('transcription/*/*.tmp')))

    def test_retry_ignores_a_torn_staging_file_and_keeps_the_audio(self):
        self.audio(1)
        audio = self.record.pcm_path.read_bytes()
        publish = recovery._publish_temporary

        def interrupted(temporary, destination):
            if destination.name == 'part-000000.txt':
                temporary.write_bytes(b'Truncated')
                raise OSError('Synthetic interrupted staging write')
            return publish(temporary, destination)

        with patch('dictation.pipeline.Transcriber') as provider, \
             patch('dictation.recovery._publish_temporary', side_effect=interrupted):
            provider.return_value.transcribe.return_value = 'First complete result.'
            with self.assertRaises(PipelineError):
                TranscriptionPipeline().run(self.record, 'key', self.settings)

        restarted = RecoveryStore(self.root).load(self.record.id)
        with patch('dictation.pipeline.Transcriber') as provider:
            provider.return_value.transcribe.return_value = 'Recovered complete result.'
            result = TranscriptionPipeline().run(restarted, 'key', self.settings)
            provider.return_value.transcribe.assert_called_once()
        self.assertEqual(result, 'Recovered complete result.')
        self.assertEqual(restarted.pcm_path.read_bytes(), audio)

    def test_cached_replay_restores_cleaned_variant_after_raw_checkpoint_rebuild(self):
        self.audio(181)
        enabled = replace(self.settings, cleanup_enabled=True)
        with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
            provider.return_value.transcribe.side_effect = ['Um, first portion.', 'Um, second portion.']
            cleaner.return_value.clean.return_value = 'First portion. Second portion.'
            result = TranscriptionPipeline().run(self.record, 'key', enabled)
        self.assertEqual(result, 'First portion. Second portion.')
        self.record.save_text('draft', 'An older partial preview.')
        # Ensure the prior cleaned file is older than the replay's raw writes.
        import os
        os.utime(self.record.folder/'cleaned.txt', ns=(1000000000, 1000000000))
        with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
            replay = TranscriptionPipeline().run(self.record, 'key', enabled)
            provider.return_value.transcribe.assert_not_called()
            cleaner.return_value.clean.assert_not_called()
        self.assertEqual(replay, result)
        restarted = RecoveryStore(self.root).load(self.record.id)
        self.assertEqual(restarted.available_text(), result)
        self.assertEqual(restarted.metadata['source_text_kind'], 'cleaned')


if __name__ == '__main__':
    unittest.main()
