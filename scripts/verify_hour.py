"""Verify two-hour data without a microphone, real API or OS clipboard.

The capture is accelerated synthetic PCM, not an elapsed two-hour device test.
Providers are deterministic fakes. Qt paste runs in a separate offscreen
process using its virtual clipboard and an owned editor, never T3/Codex.
"""
from __future__ import annotations

import argparse
from array import array
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import MagicMock, patch
import uuid
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dictation import config
from dictation.api import APIError
from dictation.audio import AudioRecorder, SAMPLE_RATE, SAMPLE_WIDTH
from dictation.pipeline import PipelineError, TranscriptionPipeline
from dictation.recovery import RecoveryStore


DURATION_SECONDS = 7200
AUDIO_BYTES = DURATION_SECONDS*SAMPLE_RATE*SAMPLE_WIDTH
EXPECTED_PARTS = DURATION_SECONDS // 180


def part_text(index):
    sentence = ('This fictional two-hour dictation must preserve uncertainty, the number 123, '
                'the instruction do not send, Croatian čćžšđ and the symbol 👋. ')
    return f'Checkpoint {index:02d} begins. '+sentence*30+f'Checkpoint {index:02d} ends.'


def capture_hour(record):
    """Exercise the actual recorder writer/limit with a fake capture device."""
    def synthetic_capture(recorder, _device):
        recorder._ready.set()
        for minute in range(DURATION_SECONDS // 60):
            block = array('h', [1000+minute]*(SAMPLE_RATE*60)).tobytes()
            recorder._append(block)
        recorder._append(array('h', [2000]*SAMPLE_RATE).tobytes())
    with patch.object(AudioRecorder, '_capture', synthetic_capture):
        recorder = AudioRecorder(max_seconds=DURATION_SECONDS, recovery_path=record.pcm_path)
        recorder.start()
        recorder._thread.join(90)
        assert not recorder._thread.is_alive(), 'Accelerated fixture capture did not finish'
        recorder.stop(return_audio=False)
    assert record.pcm_path.stat().st_size == AUDIO_BYTES
    assert recorder.seconds == DURATION_SECONDS
    assert recorder._stop.is_set(), 'Configured two-hour limit was not reached'
    assert not recorder._chunks, 'Durable capture accumulated full audio in memory'
    record.set_state('captured', audio_seconds=DURATION_SECONDS, audio_bytes=AUDIO_BYTES)
    return {'seconds': recorder.seconds, 'audio_bytes': record.pcm_path.stat().st_size,
            'limit_exact': True, 'full_audio_memory_chunks': len(recorder._chunks)}


def process_hour(store, record):
    """Fail part seven, restart and prove only unfinished parts are requested."""
    settings = config.Settings(cleanup_enabled=True, cleanup_model='gpt-6-luna', cleanup_effort='none')
    first_attempts = []
    resumed_attempts = []
    successful_parts = []
    uploads = []
    cleanup_inputs = []

    def index_and_size(wav):
        assert len(wav) < 25_000_000
        with wave.open(io.BytesIO(wav), 'rb') as reader:
            assert (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) == (16000, 1, 2)
            frames = reader.getnframes()
            sample = int.from_bytes(reader.readframes(1), 'little', signed=True)
        assert frames == SAMPLE_RATE*180
        return (sample-1000)//3+1, frames, len(wav)

    def first_response(wav, *_args, **_kwargs):
        index, frames, size = index_and_size(wav)
        first_attempts.append(index)
        uploads.append(size)
        if index == 7:
            raise APIError('Synthetic connection failure at part seven')
        successful_parts.append(index)
        return part_text(index)

    with patch('dictation.pipeline.Transcriber') as provider:
        provider.return_value.transcribe.side_effect = first_response
        try:
            TranscriptionPipeline().run(record, 'synthetic-no-network-key', settings)
        except PipelineError as error:
            assert error.completed_parts == 6
            assert error.total_parts == EXPECTED_PARTS
            assert 'Checkpoint 06 ends.' in error.original_text
        else:
            raise AssertionError('Synthetic part failure was not reported')
    assert record.pcm_path.stat().st_size == AUDIO_BYTES
    assert len(record.read_text('raw')) > 20_000

    restarted = RecoveryStore(store.root).load(record.id)

    def resumed_response(wav, *_args, **_kwargs):
        index, frames, size = index_and_size(wav)
        resumed_attempts.append(index)
        uploads.append(size)
        successful_parts.append(index)
        return part_text(index)

    def clean(text, *_args, **_kwargs):
        assert len(text) <= 12_000
        cleanup_inputs.append(len(text))
        return text

    with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
        provider.return_value.transcribe.side_effect = resumed_response
        cleaner.return_value.clean.side_effect = clean
        output = TranscriptionPipeline().run(restarted, 'synthetic-no-network-key', settings)
    assert first_attempts == list(range(1, 8))
    assert resumed_attempts == list(range(7, EXPECTED_PARTS+1)), 'Already completed API parts were repeated'
    assert successful_parts == list(range(1, EXPECTED_PARTS+1))
    raw = restarted.read_text('raw')
    assert len(raw) > 120_000 and len(output) > 120_000
    for index in range(1, EXPECTED_PARTS+1):
        assert raw.count(f'Checkpoint {index:02d} begins.') == 1
        assert output.count(f'Checkpoint {index:02d} ends.') == 1
    assert raw.split() == output.split(), 'Identity cleanup lost/reordered source text'
    assert not restarted.completed
    with patch('dictation.pipeline.Transcriber') as provider, patch('dictation.pipeline.TextCleaner') as cleaner:
        provider.return_value.transcribe.side_effect = AssertionError('Unexpected API call on saved replay')
        cleaner.return_value.clean.side_effect = AssertionError('Unexpected editing call on saved replay')
        replay = TranscriptionPipeline().run(RecoveryStore(store.root).load(record.id), 'cache-only', settings)
        assert replay == output
        provider.return_value.transcribe.assert_not_called()
        cleaner.return_value.clean.assert_not_called()
    return {'first_attempted_parts': first_attempts, 'resumed_requested_parts': resumed_attempts,
            'successful_parts': successful_parts, 'max_upload_bytes': max(uploads),
            'raw_characters': len(raw), 'cleaned_characters': len(output),
            'cleanup_parts': len(cleanup_inputs), 'max_cleanup_input_characters': max(cleanup_inputs),
            'all_part_markers_once': True, 'cache_replay_no_api': True,
            'transcript_sha256': hashlib.sha256(output.encode('utf-8')).hexdigest()}


def qt_child(root, identifier):
    """This process must use Qt's virtual offscreen clipboard, never Windows'."""
    assert os.environ.get('QT_QPA_PLATFORM') == 'offscreen'
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPlainTextEdit, QDialog
    from dictation.app import DictationApp
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    fonts = Path(os.environ['WINDIR'])/'Fonts'
    for name in ('SegUIVar.ttf', 'segoeui.ttf'):
        if (fonts/name).exists():
            QFontDatabase.addApplicationFont(str(fonts/name))
    folder = root.parent/'qt-config'
    patches = [patch('dictation.app.native.WindowsService'),
               patch('dictation.app.native.capture_target', return_value=None),
               patch('dictation.app.native.credential_exists', return_value=True),
               patch('dictation.app.native.make_noactivate'),
               patch.object(DictationApp, '_schedule_retention'),
               patch.object(DictationApp, 'show'), patch.object(QDialog, 'open')]
    for item in patches:
        item.start()
    app = DictationApp(folder=folder, recovery_root=root)
    app.timer.stop()
    qt.processEvents()
    assert app.current_record and app.current_record.id == identifier
    text = app.text()
    assert len(text) > 120_000
    with patch('dictation.app.native.insert_text') as insert:
        app.insert()
        insert.assert_not_called()
    app.copy()
    assert qt.clipboard().text() == text
    editor = QPlainTextEdit()
    QTest.keyClick(editor, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert editor.toPlainText() == text, 'Owned Qt paste truncated or altered the long text'
    assert not app.current_record.completed
    actual_sha = hashlib.sha256(editor.toPlainText().encode('utf-8')).hexdigest()
    # Dispatch the exact same native hotkey event twice, with a fake microphone.
    app.clear_preview()
    app.overlay.show = MagicMock()
    instances = []
    class FakeRecorder:
        def __init__(self, max_seconds, recovery_path):
            assert max_seconds == DURATION_SECONDS
            self.path = Path(recovery_path)
            self.finished = False
            self.seconds = 1
            self.level = 0.1
            self.starts = self.stops = 0
            instances.append(self)
        def start(self, device_id=-1):
            self.path.write_bytes(b'\xe8\x03'*SAMPLE_RATE)
            self.starts += 1
        def stop(self, *, return_audio=False):
            assert return_audio is False
            self.stops += 1
            self.finished = True
        def cancel(self):
            self.finished = True
    def submitted(*_args, **_kwargs):
        app.state = 'ready'
    with patch('dictation.app.AudioRecorder', FakeRecorder), patch.object(app, '_submit', side_effect=submitted) as submit:
        app.events.put(('toggle', None))
        app.poll()
        assert app.state == 'recording' and instances[0].starts == 1
        app.events.put(('toggle', None))
        app.poll()
        assert instances[0].stops == 1
        submit.assert_called_once()
    result = {'restored_characters': len(text), 'pasted_characters': len(editor.toPlainText()),
              'clipboard_roundtrip_exact': True, 'owned_editor_ctrl_v_exact': True,
              'sha256': actual_sha, 'same_shortcut_start_stop': True,
              'clipboard_scope': 'Qt offscreen virtual clipboard; no OS/user clipboard access'}
    editor.close()
    app.quit()
    for item in reversed(patches):
        item.stop()
    print(json.dumps(result, ensure_ascii=False), flush=True)


def verify_hour(output):
    output = Path(output).resolve()
    allowed = Path.home()/'agent-files/trash/project-reviews/tools-dictation'
    if not output.is_relative_to(allowed.resolve()):
        raise ValueError('Two-hour QA belongs under the disposable Dictation review folder')
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    store = RecoveryStore(output/'recovery')
    record = store.create({'model': 'synthetic-provider', 'cleanup_model': 'synthetic-editor'})
    capture = capture_hour(record)
    with record.pcm_path.open('rb') as source:
        original_audio_sha = hashlib.file_digest(source, 'sha256').hexdigest()
    pipeline = process_hour(store, record)
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
    child = subprocess.run([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()),
                            '--qt-child', str(store.root), record.id],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    assert child.returncode == 0, child.stderr[-3000:]
    clipboard = json.loads(child.stdout.strip().splitlines()[-1])
    assert clipboard['sha256'] == pipeline['transcript_sha256']
    record = RecoveryStore(store.root).load(record.id)
    assert record.pcm_path.stat().st_size == AUDIO_BYTES
    with record.pcm_path.open('rb') as source:
        assert hashlib.file_digest(source, 'sha256').hexdigest() == original_audio_sha
    report = {'status': 'passed', 'scope': 'Accelerated synthetic two-hour recording; fake APIs; offscreen owned Qt paste, not T3/Codex.',
              'capture': capture, 'pipeline': pipeline, 'qt': clipboard,
              'audio_preserved_after_restart_copy_paste': True, 'audio_sha256': original_audio_sha,
              'elapsed_test_seconds': round(time.monotonic()-started, 2), 'record': str(record.folder),
              'limitations': ['Not a real-time two-hour microphone/device test.',
                              'External apps can impose their own input/context limits; saved audio/text remains available.']}
    (output/'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--qt-child':
        qt_child(Path(sys.argv[2]), sys.argv[3])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    print(json.dumps(verify_hour(args.output), ensure_ascii=False))


if __name__ == '__main__':
    main()
