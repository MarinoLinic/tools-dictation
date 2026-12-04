"""Independent Light/Post routing and whole-source post safety; no paid calls."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from dictation import config
from dictation.api import APIError, TranscriptionCancelled
from dictation.audio import SAMPLE_RATE
from dictation.pipeline import CleanupFailure, POST_MAX_CHARS, TranscriptionPipeline
from dictation.recovery import RecoveryStore


class CleanupProfileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/profile-tests'/uuid.uuid4().hex
        self.store = RecoveryStore(self.root)
        self.record = self.store.create()
        self.settings = config.Settings(cleanup_enabled=True,
            cleanup_model='gpt-6-luna', cleanup_effort='none', cleanup_prompt='Light edits only.',
            post_model='gpt-6.1-sol', post_effort='medium', post_prompt='Compose one coherent post without losing points.')

    def audio(self, record=None):
        record = record or self.record
        record.pcm_path.write_bytes(b'\xe8\x03'*SAMPLE_RATE)
        return record.pcm_path.read_bytes()

    def raw(self, text, record=None):
        record = record or self.record
        record.save_text('raw', text)
        record.set_state('ready', completed_parts=1, total_parts=1)
        return text

    def test_light_and_post_use_separate_models_efforts_prompts_and_metadata(self):
        pipeline = TranscriptionPipeline()
        for mode, model, effort, prompt in (
            ('light', 'gpt-6-luna', 'none', self.settings.cleanup_prompt),
            ('post', 'gpt-6.1-sol', 'medium', self.settings.post_prompt)):
            with self.subTest(mode=mode):
                self.settings.cleanup_mode = mode
                record = self.store.create()
                original = self.raw('Um, this is a new spoken source for '+mode, record)
                with patch('dictation.pipeline.TextCleaner') as editor:
                    editor.return_value.clean.return_value = 'Edited '+mode
                    self.assertEqual(pipeline.run_cleanup(record, 'test-key', self.settings), 'Edited '+mode)
                    editor.return_value.clean.assert_called_once_with(original, 'test-key', model=model,
                        effort=effort, prompt=prompt, cancel_event=None)
                self.assertEqual(record.metadata['cleanup_mode'], mode)
                self.assertEqual(record.metadata['cleanup_model'], model)
                self.assertEqual(record.metadata['cleanup_effort'], effort)
                self.assertEqual(record.read_text('raw'), original)

    def test_run_snapshots_active_profile_before_audio_or_provider_callbacks(self):
        for mode in ('light', 'post'):
            with self.subTest(mode=mode):
                record = self.store.create()
                self.audio(record)
                settings = replace(self.settings, cleanup_mode=mode)
                expected = config.cleanup_options(settings)
                def transcript(*_args, **_kwargs):
                    settings.cleanup_mode = 'light' if mode == 'post' else 'post'
                    settings.cleanup_model = 'gpt-6-astra'
                    settings.cleanup_effort = 'max'
                    settings.cleanup_prompt = 'Changed Light prompt.'
                    settings.post_model = 'gpt-6-astra'
                    settings.post_effort = 'max'
                    settings.post_prompt = 'Changed Post prompt.'
                    return 'Complete original source.'
                with patch('dictation.pipeline.Transcriber') as transcriber, \
                     patch('dictation.pipeline.TextCleaner') as editor:
                    transcriber.return_value.transcribe.side_effect = transcript
                    editor.return_value.clean.return_value = 'Final edited text.'
                    TranscriptionPipeline().run(record, 'test-key', settings)
                call = editor.return_value.clean.call_args
                self.assertEqual(call.kwargs['model'], expected.cleanup_model)
                self.assertEqual(call.kwargs['effort'], expected.cleanup_effort)
                self.assertEqual(call.kwargs['prompt'], expected.cleanup_prompt)
                self.assertEqual(record.metadata['cleanup_mode'], mode)

    def test_explicit_retry_snapshots_profile_before_progress_callbacks(self):
        self.settings.cleanup_mode = 'post'
        raw = self.raw('Original source for a post.')
        expected = config.cleanup_options(self.settings)
        def progress(*_args):
            self.settings.cleanup_mode = 'light'
            self.settings.post_prompt = 'A later preference must not change this request.'
            self.settings.post_model = 'gpt-6-astra'
            self.settings.post_effort = 'max'
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.return_value = 'A coherent post.'
            TranscriptionPipeline().run_cleanup(self.record, 'test-key', self.settings, progress=progress)
        editor.return_value.clean.assert_called_once_with(raw, 'test-key',
            model=expected.cleanup_model, effort=expected.cleanup_effort,
            prompt=expected.cleanup_prompt, cancel_event=None)

    def test_post_passes_eighty_thousand_characters_as_one_complete_context(self):
        self.settings.cleanup_mode = 'post'
        original = self.raw('Opening premise. '+('A point and its qualification. '*2700)+' Closing conclusion.')
        self.assertGreater(len(original), 80000)
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.return_value = 'One coherent post preserving the supplied points.'
            result = TranscriptionPipeline().run_cleanup(self.record, 'test-key', self.settings)
        editor.assert_called_once_with(timeout=300)
        self.assertEqual(editor.return_value.clean.call_count, 1)
        self.assertEqual(editor.return_value.clean.call_args.args[0], original)
        self.assertEqual(self.record.read_text('raw'), original)
        self.assertEqual(self.record.read_text('cleaned'), result)
        self.assertEqual(self.record.metadata['cleanup_total_parts'], 1)

    def test_mode_alone_isolates_cache_and_switching_back_reuses_prior_result(self):
        original = self.raw('The same complete original source in both modes.')
        # Identical provider options still cannot conflate the semantic mode.
        self.settings.post_model = self.settings.cleanup_model
        self.settings.post_effort = self.settings.cleanup_effort
        self.settings.post_prompt = self.settings.cleanup_prompt
        pipeline = TranscriptionPipeline()
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.side_effect = ['Light result.', 'Post result.']
            self.settings.cleanup_mode = 'light'
            self.assertEqual(pipeline.run_cleanup(self.record, 'test-key', self.settings), 'Light result.')
            self.settings.cleanup_mode = 'post'
            self.assertEqual(pipeline.run_cleanup(self.record, 'test-key', self.settings), 'Post result.')
            self.settings.cleanup_mode = 'light'
            restarted = RecoveryStore(self.root).load(self.record.id)
            self.assertEqual(pipeline.run_cleanup(restarted, 'test-key', self.settings), 'Light result.')
        self.assertEqual(editor.return_value.clean.call_count, 2)
        self.assertEqual(len(list((self.record.folder/'cleanup').iterdir())), 2)
        self.assertEqual(restarted.metadata['cleanup_mode'], 'light')
        self.assertEqual(restarted.available_text(), 'Light result.')
        self.assertEqual(restarted.read_text('raw'), original)

    def test_pre_profile_light_cache_migrates_without_rebilling_and_is_never_post(self):
        original = self.raw('The complete original from a pre-profile version.')
        old_options = {'version': 1, 'model': self.settings.cleanup_model,
                       'effort': self.settings.cleanup_effort, 'prompt': self.settings.cleanup_prompt,
                       'raw_sha256': hashlib.sha256(original.encode('utf-8')).hexdigest(),
                       'chunk_chars': 12000}
        digest = hashlib.sha256(json.dumps(old_options, sort_keys=True,
                                          ensure_ascii=False).encode('utf-8')).hexdigest()
        old_cache = self.record.folder/'cleanup'/digest
        old_cache.mkdir(parents=True)
        (old_cache/'part-000000.txt').write_text('Already paid Light result.', encoding='utf-8')
        self.settings.post_model = self.settings.cleanup_model
        self.settings.post_effort = self.settings.cleanup_effort
        self.settings.post_prompt = self.settings.cleanup_prompt
        pipeline = TranscriptionPipeline()
        self.settings.cleanup_mode = 'post'
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.return_value = 'New complete Post result.'
            self.assertEqual(pipeline.run_cleanup(self.record, 'test-key', self.settings), 'New complete Post result.')
            editor.return_value.clean.assert_called_once()
        self.settings.cleanup_mode = 'light'
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.side_effect = AssertionError('Legacy Light checkpoint should prevent rebilling')
            self.assertEqual(pipeline.run_cleanup(self.record, 'test-key', self.settings), 'Already paid Light result.')
            editor.return_value.clean.assert_not_called()
        self.assertEqual((old_cache/'part-000000.txt').read_text(encoding='utf-8'), 'Already paid Light result.')
        self.assertEqual(self.record.read_text('raw'), original)

    def test_post_failure_keeps_complete_raw_audio_and_allows_edit_only_retry(self):
        self.settings.cleanup_mode = 'post'
        pcm = self.audio()
        original = 'The complete source with uncertainty, names, numbers and a final point.'
        def fail(*_args, **_kwargs):
            self.assertEqual(self.record.read_text('raw'), original)
            raise APIError('Synthetic post timeout')
        with patch('dictation.pipeline.Transcriber') as transcriber, \
             patch('dictation.pipeline.TextCleaner') as editor:
            transcriber.return_value.transcribe.return_value = original
            editor.return_value.clean.side_effect = fail
            with self.assertRaises(CleanupFailure) as failure:
                TranscriptionPipeline().run(self.record, 'test-key', self.settings)
        self.assertEqual(failure.exception.original_text, original)
        self.assertEqual(self.record.read_text('raw'), original)
        self.assertEqual(self.record.pcm_path.read_bytes(), pcm)
        self.assertEqual(self.record.metadata['cleanup_mode'], 'post')
        self.assertFalse(self.record.completed)
        with patch('dictation.pipeline.Transcriber') as transcriber, \
             patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.return_value = 'The recovered complete post.'
            result = TranscriptionPipeline().run_cleanup(self.record, 'test-key', self.settings)
        transcriber.assert_not_called()
        self.assertEqual(result, 'The recovered complete post.')

    def test_oversized_post_never_silently_splits_or_loses_original(self):
        self.settings.cleanup_mode = 'post'
        original = self.raw('x'*(POST_MAX_CHARS+1))
        with patch('dictation.pipeline.TextCleaner') as editor, self.assertRaises(CleanupFailure) as failure:
            TranscriptionPipeline().run_cleanup(self.record, 'test-key', self.settings)
        editor.assert_not_called()
        self.assertEqual(failure.exception.original_text, original)
        self.assertEqual(self.record.read_text('raw'), original)
        self.assertEqual(self.record.metadata['cleanup_mode'], 'post')
        self.assertIn('120,000', str(failure.exception))
        self.assertFalse(self.record.completed)

    def test_cancelled_post_keeps_raw_and_never_commits_partial_output(self):
        self.settings.cleanup_mode = 'post'
        original = self.raw('The complete source should remain recoverable.')
        cancel = threading.Event()
        def cancelled_result(*_args, **_kwargs):
            cancel.set()
            return 'Returned just before cancellation.'
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.side_effect = cancelled_result
            with self.assertRaises(TranscriptionCancelled):
                TranscriptionPipeline().run_cleanup(self.record, 'test-key', self.settings, cancel_event=cancel)
        self.assertEqual(self.record.read_text('raw'), original)
        self.assertEqual(self.record.read_text('cleaned'), '')
        self.assertEqual(self.record.metadata['cleanup_mode'], 'post')
        self.assertFalse(self.record.completed)

    def test_already_selected_post_namespace_does_not_fall_back_to_light(self):
        options = SimpleNamespace(cleanup_enabled=True, cleanup_mode='post', cleanup_model='gpt-6.1-sol',
                                  cleanup_effort='medium', cleanup_prompt='Already selected Post instructions.')
        original = self.raw('Source passed from the recording snapshot.')
        with patch('dictation.pipeline.TextCleaner') as editor:
            editor.return_value.clean.return_value = 'Post output.'
            TranscriptionPipeline().run_cleanup(self.record, 'test-key', options)
        editor.return_value.clean.assert_called_once_with(original, 'test-key', model='gpt-6.1-sol',
            effort='medium', prompt=options.cleanup_prompt, cancel_event=None)


if __name__ == '__main__':
    unittest.main()
