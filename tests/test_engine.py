from array import array
import ctypes
import io
import json
import math
import socket
import threading
import time
import unittest
from unittest.mock import patch
import wave

from dictation.audio import AudioError, AudioRecorder, SAMPLE_RATE, WAVEFORMATEX, WAVEHDR, pcm_to_wav
from dictation.api import APIError, Transcriber, TranscriptionCancelled, validate_wav


def spoken_fixture(seconds=0.25):
    samples = array('h', (int(4000 * math.sin(index / 8)) for index in range(int(SAMPLE_RATE * seconds))))
    return pcm_to_wav(samples.tobytes())


class Response:
    def __init__(self, status=200, payload=None):
        self.status = status
        self.payload = {'text': 'Hello Marino. T3 Code and Codex. Živjeli!'} if payload is None else payload

    def read(self, limit):
        return json.dumps(self.payload, ensure_ascii=False).encode()[:limit]


class Connection:
    def __init__(self, response=None, error=None):
        self.response = response or Response()
        self.error = error
        self.requests = []
        self.closed = False
        self.connected = False

    def connect(self):
        self.connected = True

    def request(self, method, path, body, headers):
        self.requests.append((method, path, body, headers))
        if self.error:
            raise self.error

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class TranscriptionTests(unittest.TestCase):
    def test_request_is_bounded_multipart_and_unicode_is_preserved(self):
        connection = Connection()
        with patch('dictation.api.http.client.HTTPSConnection', return_value=connection) as factory:
            text = Transcriber().transcribe(spoken_fixture(), 'sk-test-private', terms='Marino, T3 Code')
        self.assertEqual(text, 'Hello Marino. T3 Code and Codex. Živjeli!')
        factory.assert_called_once_with('api.openai.com', timeout=60)
        method, path, body, headers = connection.requests[0]
        self.assertEqual((method, path), ('POST', '/v1/audio/transcriptions'))
        self.assertIn(b'gpt-transcribe', body)
        self.assertIn(b'filename="dictation.wav"', body)
        self.assertIn(b'Content-Type: audio/wav', body)
        self.assertIn(b'Marino, T3 Code', body)
        self.assertNotIn(b'sk-test-private', body)
        self.assertEqual(int(headers['Content-Length']), len(body))
        self.assertTrue(connection.closed)

    def test_invalid_silent_and_too_short_audio_never_reaches_network(self):
        for data in (b'not wav', pcm_to_wav(b'\0' * SAMPLE_RATE), spoken_fixture(.01), b''):
            with self.subTest(length=len(data)), patch('dictation.api.http.client.HTTPSConnection') as connect:
                with self.assertRaises(APIError):
                    Transcriber().transcribe(data, 'sk-test-private')
                connect.assert_not_called()

    def test_truncated_wav_is_rejected(self):
        with self.assertRaises(APIError):
            validate_wav(spoken_fixture()[:-100])

    def test_missing_key_does_not_start_network(self):
        with patch('dictation.api.http.client.HTTPSConnection') as connect:
            with self.assertRaises(APIError):
                Transcriber().transcribe(spoken_fixture(), '')
            connect.assert_not_called()

    def test_http_errors_are_actionable_and_never_reveal_keys(self):
        key = 'sk-test-private-secret'
        for status, code in ((401, 'bad_key'), (403, 'forbidden'), (429, 'credit_balance_exhausted'), (429, 'rate_limit'), (500, 'server_error'), (400, key)):
            response = Response(status, {'error': {'message': f'Bad {key}; also sk-other-secret', 'code': code}})
            connection = Connection(response)
            with self.subTest(status=status), patch('dictation.api.http.client.HTTPSConnection', return_value=connection):
                with self.assertRaises(APIError) as raised:
                    Transcriber().transcribe(spoken_fixture(), key)
                self.assertNotIn(key, str(raised.exception))
                self.assertNotIn('sk-other-secret', str(raised.exception))
                self.assertNotIn(key, raised.exception.code or '')
                self.assertEqual(raised.exception.status, status)
                self.assertEqual(len(connection.requests), 1)

    def test_empty_transcript_is_not_success(self):
        for payload in ({}, {'text': ''}, {'text': None}, {'text': 1}):
            with patch('dictation.api.http.client.HTTPSConnection', return_value=Connection(Response(payload=payload))):
                with self.assertRaisesRegex(APIError, 'no transcript'):
                    Transcriber().transcribe(spoken_fixture(), 'key')

    def test_cancel_before_request_uses_no_network(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch('dictation.api.http.client.HTTPSConnection') as connect:
            with self.assertRaises(TranscriptionCancelled):
                Transcriber().transcribe(spoken_fixture(), 'key', cancel_event=cancelled)
            connect.assert_not_called()

    def test_cancelled_response_is_discarded(self):
        cancelled = threading.Event()
        class CancelDuringRead(Response):
            def read(self, limit):
                cancelled.set()
                return super().read(limit)
        connection = Connection(CancelDuringRead())
        with patch('dictation.api.http.client.HTTPSConnection', return_value=connection):
            with self.assertRaises(TranscriptionCancelled):
                Transcriber().transcribe(spoken_fixture(), 'key', cancel_event=cancelled)
        self.assertTrue(connection.closed)

    def test_timeout_has_no_automatic_retry(self):
        connection = Connection(error=socket.timeout())
        with patch('dictation.api.http.client.HTTPSConnection', return_value=connection):
            with self.assertRaisesRegex(APIError, 'timed out'):
                Transcriber().transcribe(spoken_fixture(), 'key')
        self.assertEqual(len(connection.requests), 1)


class AudioTests(unittest.TestCase):
    def test_winmm_structure_layout_and_wav_format(self):
        self.assertEqual(ctypes.sizeof(WAVEFORMATEX), 18)
        self.assertEqual(ctypes.sizeof(WAVEHDR), 48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 32)
        with wave.open(io.BytesIO(spoken_fixture()), 'rb') as reader:
            self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, SAMPLE_RATE))

    def test_recording_is_bounded_by_frames(self):
        recorder = AudioRecorder(max_seconds=.25)
        recorder._append(array('h', [2000] * SAMPLE_RATE).tobytes())
        self.assertEqual(recorder.seconds, .25)
        self.assertEqual(sum(len(chunk) for chunk in recorder._chunks), SAMPLE_RATE // 4 * 2)
        self.assertTrue(recorder._stop.is_set())
        recorder._append(b'\x01\x01' * SAMPLE_RATE)
        self.assertEqual(recorder.seconds, .25)

    def test_thread_stop_and_cancel_do_not_open_real_devices(self):
        def fake_capture(recorder, device):
            recorder._ready.set()
            recorder._append(array('h', [2000] * (SAMPLE_RATE // 4)).tobytes())
            recorder._stop.wait(2)
        with patch.object(AudioRecorder, '_capture', fake_capture):
            recorder = AudioRecorder()
            recorder.start()
            data = recorder.stop()
            validate_wav(data)
            self.assertTrue(recorder.finished)
            recorder.start()
            recorder.cancel()
            self.assertEqual(recorder._chunks, [])
            with self.assertRaisesRegex(AudioError, 'cancelled'):
                recorder.stop()

    def test_open_failure_is_reported_and_thread_finishes(self):
        with patch.object(AudioRecorder, '_capture', side_effect=AudioError('Device busy')):
            recorder = AudioRecorder()
            with self.assertRaisesRegex(AudioError, 'Device busy'):
                recorder.start()
            self.assertTrue(recorder.finished)

    def test_finished_limit_can_be_stopped(self):
        def fake_capture(recorder, device):
            recorder._ready.set()
            recorder._append(array('h', [2000] * SAMPLE_RATE).tobytes())
        with patch.object(AudioRecorder, '_capture', fake_capture):
            recorder = AudioRecorder(max_seconds=.25)
            recorder.start()
            recorder._thread.join(1)
            self.assertTrue(recorder.finished)
            self.assertEqual(recorder.seconds, .25)
            validate_wav(recorder.stop())


if __name__ == '__main__':
    unittest.main()
