"""Durable capture fault tests. Synthetic PCM only; never opens a microphone."""
from array import array
import ctypes
import io
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
import uuid
import wave

from dictation.audio import (AudioError, AudioRecorder, DEFAULT_MAX_SECONDS,
    MAX_RECORDING_SECONDS, SAMPLE_RATE, SAMPLE_WIDTH, pcm_file_to_wav)


ROOT = Path(__file__).resolve().parents[1]


class AudioRecovery(unittest.TestCase):
    def setUp(self):
        self.folder = Path.home()/'agent-files/trash/project-reviews/tools-dictation/.work/audio-recovery-tests'/uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.path = self.folder/'audio.pcm'
        self.second = array('h', [2000]*SAMPLE_RATE).tobytes()

    def wav_frames(self, path=None):
        with wave.open(io.BytesIO(pcm_file_to_wav(path or self.path)), 'rb') as reader:
            self.assertEqual((reader.getframerate(), reader.getsampwidth(), reader.getnchannels()), (16000, 2, 1))
            return reader.getnframes()

    def test_ten_minutes_are_fully_saved_without_a_five_minute_cutoff(self):
        recorder = AudioRecorder(recovery_path=self.path)
        with patch('dictation.audio.os.fsync') as sync:
            for _ in range(600):
                recorder._append(self.second)
            self.assertEqual(sync.call_count, 600)
        self.assertEqual(recorder.seconds, 600)
        self.assertFalse(recorder._stop.is_set())
        self.assertEqual(recorder._chunks, [])
        self.assertEqual(self.path.stat().st_size, 600*SAMPLE_RATE*SAMPLE_WIDTH)
        recorder.cancel()
        self.assertEqual(self.wav_frames(), 600*SAMPLE_RATE)

    def test_fifteen_minutes_survive_an_abrupt_process_exit(self):
        # The child deliberately skips stop/cancel/finalizers. A fresh process
        # restores the file using only its fixed PCM format and complete bytes.
        code = """
import os, sys
from array import array
from dictation.audio import AudioRecorder, SAMPLE_RATE
recorder = AudioRecorder(recovery_path=sys.argv[1])
chunk = array('h', [1234]*SAMPLE_RATE).tobytes()
for _ in range(900):
    recorder._append(chunk)
os._exit(23)
"""
        result = subprocess.run([sys.executable, '-c', code, str(self.path)], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
        self.assertEqual(result.returncode, 23, result.stderr.decode(errors='replace'))
        self.assertEqual(self.wav_frames(), 900*SAMPLE_RATE)
        self.assertEqual(self.path.stat().st_size, 900*SAMPLE_RATE*SAMPLE_WIDTH)

    def test_device_failure_keeps_all_pcm_for_recovery_after_stop_raises(self):
        saved = threading.Event()
        fail = threading.Event()
        def fake_capture(recorder, device):
            recorder._ready.set()
            recorder._append(self.second)
            saved.set()
            fail.wait(2)
            raise AudioError('Microphone disconnected')
        with patch.object(AudioRecorder, '_capture', fake_capture):
            recorder = AudioRecorder(recovery_path=self.path)
            recorder.start()
            self.assertTrue(saved.wait(2))
            fail.set()
            recorder._thread.join(2)
            with self.assertRaisesRegex(AudioError, 'Microphone disconnected'):
                recorder.stop()
        self.assertEqual(self.wav_frames(), SAMPLE_RATE)

    def test_cancel_and_validation_failure_do_not_erase_recovery_file(self):
        def fake_capture(recorder, device):
            recorder._append(self.second)
            recorder._ready.set()
            recorder._stop.wait(2)
        with patch.object(AudioRecorder, '_capture', fake_capture):
            recorder = AudioRecorder(recovery_path=self.path)
            recorder.start()
            recorder.cancel()
            with self.assertRaisesRegex(AudioError, 'cancelled'):
                recorder.stop()
        self.assertEqual(recorder.seconds, 1)
        self.assertEqual(self.wav_frames(), SAMPLE_RATE)

    def test_file_only_stop_does_not_build_or_read_a_full_wav(self):
        def fake_capture(recorder, device):
            recorder._append(self.second)
            recorder._ready.set()
            recorder._stop.wait(2)
        with patch.object(AudioRecorder, '_capture', fake_capture), \
             patch('dictation.audio.pcm_file_to_wav', side_effect=AssertionError('Whole WAV must not be loaded')):
            recorder = AudioRecorder(recovery_path=self.path)
            recorder.start()
            self.assertIsNone(recorder.stop(return_audio=False))
        self.assertEqual(self.wav_frames(), SAMPLE_RATE)

    def test_silent_file_only_validation_failure_retains_pcm(self):
        def fake_capture(recorder, device):
            recorder._append(b'\0' * SAMPLE_RATE * SAMPLE_WIDTH)
            recorder._ready.set()
        with patch.object(AudioRecorder, '_capture', fake_capture):
            recorder = AudioRecorder(recovery_path=self.path)
            recorder.start()
            with self.assertRaisesRegex(AudioError, 'silent'):
                recorder.stop(return_audio=False)
        self.assertEqual(self.path.stat().st_size, SAMPLE_RATE*SAMPLE_WIDTH)

    def test_device_error_drains_returned_native_buffers_once_and_in_order(self):
        # The fake driver returns A, then fails while requeuing. Reset returns
        # the pending B buffer. Recovery must retain A+B exactly once.
        first, second = array('h', [2000]*1600).tobytes(), array('h', [3000]*1600).tobytes()
        class Driver:
            def __init__(self):
                self.headers = []
                self.adds = 0
                self.closed = False
            def waveInOpen(self, *args): return 0
            def waveInPrepareHeader(self, handle, header, size):
                self.headers.append(header._obj)
                return 0
            def waveInAddBuffer(self, *args):
                self.adds += 1
                return 1 if self.adds > 8 else 0
            def waveInStart(self, handle):
                ctypes.memmove(self.headers[0].lpData, first, len(first))
                self.headers[0].dwBytesRecorded = len(first)
                self.headers[0].dwFlags = 1
                return 0
            def waveInStop(self, handle): return 0
            def waveInReset(self, handle):
                ctypes.memmove(self.headers[1].lpData, second, len(second))
                self.headers[1].dwBytesRecorded = len(second)
                self.headers[1].dwFlags = 1
                return 0
            def waveInUnprepareHeader(self, *args): return 0
            def waveInClose(self, handle):
                self.closed = True
                return 0
            def waveInGetErrorTextW(self, result, message, length):
                message.value = 'Device disconnected'
                return 0
        driver = Driver()
        with patch('dictation.audio._get_winmm', return_value=driver):
            recorder = AudioRecorder(recovery_path=self.path)
            recorder.start()
            recorder._thread.join(2)
            with self.assertRaisesRegex(AudioError, 'Device disconnected'):
                recorder.stop(return_audio=False)
        self.assertTrue(driver.closed)
        self.assertEqual(self.path.read_bytes(), first+second)

        interrupted_path = self.path.with_name('torn-audio.pcm')
        recorder = AudioRecorder(recovery_path=interrupted_path)
        recorder._open_recovery()
        original = recorder._recovery_file
        driver = Driver()

        class TornWrite:
            def __init__(self):
                self.calls = 0
            def write(self, block):
                self.calls += 1
                if self.calls == 1:
                    return original.write(block[:1])
                if self.calls == 2:
                    raise OSError('Synthetic write failure in the middle of a sample')
                return original.write(block)
            def __getattr__(self, name):
                return getattr(original, name)

        recorder._recovery_file = TornWrite()
        with patch('dictation.audio._get_winmm', return_value=driver):
            # Run the actual driver loop in this fixture. Reset supplies a later
            # buffer, which must never follow a torn sample on disk.
            recorder._run(-1)
        self.assertTrue(driver.closed)
        self.assertIn('local backup could not be saved', recorder.error)
        self.assertEqual(interrupted_path.read_bytes(), first[:1])

    def test_existing_recovery_recording_is_never_overwritten(self):
        self.path.write_bytes(self.second)
        recorder = AudioRecorder(recovery_path=self.path)
        with patch.object(AudioRecorder, '_capture') as capture:
            with self.assertRaisesRegex(AudioError, 'new local recording backup'):
                recorder.start()
            capture.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.second)

    def test_disk_failure_stops_capture_and_preserves_written_prefix(self):
        recorder = AudioRecorder(recovery_path=self.path)
        recorder._append(self.second)
        with patch('dictation.audio.os.fsync', side_effect=OSError('Disk unavailable')):
            with self.assertRaisesRegex(AudioError, 'local backup could not be saved'):
                recorder._append(self.second)
        self.assertTrue(recorder._stop.is_set())
        recorder.cancel()
        self.assertGreaterEqual(self.wav_frames(), SAMPLE_RATE)

    def test_short_writes_are_finished_before_buffer_is_acknowledged(self):
        recorder = AudioRecorder(recovery_path=self.path)
        recorder._open_recovery()
        real = recorder._recovery_file
        class ShortWrites:
            def write(self, data):
                return real.write(data[:1000])
            def flush(self):
                real.flush()
            def fileno(self):
                return real.fileno()
            def close(self):
                real.close()
        recorder._recovery_file = ShortWrites()
        recorder._append(self.second)
        recorder.cancel()
        self.assertEqual(self.path.read_bytes(), self.second)

    def test_crash_with_odd_trailing_byte_keeps_all_complete_samples(self):
        self.path.write_bytes(self.second+b'\x01')
        self.assertEqual(self.wav_frames(), SAMPLE_RATE)
        self.assertEqual(self.path.stat().st_size, len(self.second)+1)

    def test_bounded_frame_ranges_make_exact_ordered_uploads(self):
        samples = array('h', range(1000)).tobytes()
        self.path.write_bytes(samples)
        chunks = []
        for start in (0, 400, 800):
            data = pcm_file_to_wav(self.path, offset_frames=start, max_frames=400)
            with wave.open(io.BytesIO(data), 'rb') as reader:
                chunks.append(reader.readframes(reader.getnframes()))
        self.assertEqual(b''.join(chunks), samples)
        self.assertEqual(self.path.read_bytes(), samples)

    def test_default_and_maximum_limit_are_two_hours(self):
        self.assertEqual(AudioRecorder().max_seconds, 7200)
        self.assertEqual(DEFAULT_MAX_SECONDS, 7200)
        self.assertEqual(MAX_RECORDING_SECONDS, 7200)
        for invalid in (0, -1, 7201, 14400, float('inf')):
            with self.assertRaises(ValueError):
                AudioRecorder(max_seconds=invalid)


if __name__ == '__main__':
    unittest.main()
