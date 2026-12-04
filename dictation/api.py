"""OpenAI file transcription. No disk writes, fallback providers or automatic retries."""
from __future__ import annotations

import http.client
import io
import json
import re
import socket
import threading
import uuid
import wave

from .audio import pcm_peak


MAX_UPLOAD_BYTES = 25_000_000
API_HOST = 'api.openai.com'
API_PATH = '/v1/audio/transcriptions'


class APIError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class TranscriptionCancelled(APIError):
    def __init__(self):
        super().__init__('Transcription was cancelled.', code='cancelled')


def sanitize_error(message: str, key: str = '') -> str:
    value = str(message)
    if key:
        value = value.replace(key, '[redacted]')
    value = re.sub(r'\bsk-[A-Za-z0-9_-]+', '[redacted]', value)
    value = re.sub(r'(?i)bearer\s+[^\s,;]+', 'Bearer [redacted]', value)
    return value[:500]


def validate_wav(data: bytes) -> None:
    if not isinstance(data, bytes) or not data:
        raise APIError('No recorded audio is available.')
    if len(data) > MAX_UPLOAD_BYTES:
        raise APIError('The recording exceeds the 25 MB upload limit. Use a shorter recording.')
    try:
        with wave.open(io.BytesIO(data), 'rb') as reader:
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            frames = reader.getnframes()
            rate = reader.getframerate()
            if reader.getcomptype() != 'NONE' or width != 2 or channels not in (1, 2) or not 8000 <= rate <= 96000:
                raise APIError('Recorded audio must be uncompressed 16-bit mono or stereo WAV.')
            pcm = reader.readframes(frames)
            if len(pcm) != frames * channels * width or frames / rate < 0.12:
                raise APIError('The recording is incomplete or too short.')
            if pcm_peak(pcm) < 16:
                raise APIError('The recording is silent. Check the microphone and try again.')
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        raise APIError('The recorded audio is not a valid WAV file.') from exc


def multipart(wav_bytes: bytes, model: str, terms: str = '') -> tuple[bytes, str]:
    boundary = 'dictation-' + uuid.uuid4().hex
    chunks = []
    fields = [('model', model), ('response_format', 'json')]
    if terms.strip():
        fields.append(('prompt', 'Names and terms that may occur: ' + terms.strip()[:4000]))
    for name, value in fields:
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode('utf-8'))
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="dictation.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode('ascii'))
    chunks.extend((wav_bytes, f'\r\n--{boundary}--\r\n'.encode('ascii')))
    return b''.join(chunks), boundary


def _error_from_response(status, payload, key):
    error = payload.get('error', {}) if isinstance(payload, dict) else {}
    if not isinstance(error, dict):
        error = {}
    code = error.get('code')
    if status == 401:
        message = 'OpenAI rejected this API key. Save a valid project API key in Settings.'
    elif status == 403:
        message = 'This API project cannot use transcription. Check its project and model permissions.'
    elif status == 429:
        if code in ('insufficient_quota', 'credit_balance_exhausted', 'billing_hard_limit_reached'):
            message = 'OpenAI API credits are exhausted or unavailable for this project.'
        else:
            message = 'OpenAI rate limit reached. Wait briefly, then choose Retry.'
    elif status >= 500:
        message = f'OpenAI transcription is temporarily unavailable (HTTP {status}). Choose Retry later.'
    else:
        detail = sanitize_error(error.get('message') or 'The transcription request was rejected.', key)
        message = f'OpenAI returned HTTP {status}: {detail}'
    return APIError(message, status=status, code=sanitize_error(code, key) if isinstance(code, str) else None)


class Transcriber:
    def __init__(self, timeout: float = 60):
        if not 0 < timeout <= 180:
            raise ValueError('Transcription timeout must be greater than zero and at most 180 seconds.')
        self.timeout = timeout

    def transcribe(self, wav_bytes: bytes, key: str, terms: str = '', model: str = 'gpt-transcribe', cancel_event=None) -> str:
        validate_wav(wav_bytes)
        key = key.strip() if isinstance(key, str) else ''
        if not key or '\n' in key or '\r' in key:
            raise APIError('Save an OpenAI API key in Settings before transcribing.')
        if not isinstance(model, str) or not re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,127}', model):
            raise APIError('The configured transcription model is invalid.')
        if cancel_event is not None and cancel_event.is_set():
            raise TranscriptionCancelled()
        body, boundary = multipart(wav_bytes, model, terms)
        connection = http.client.HTTPSConnection(API_HOST, timeout=self.timeout)
        done = threading.Event()

        def watch_cancel():
            while not done.wait(0.05):
                if cancel_event.is_set():
                    connection.close()
                    return

        watcher = None
        if cancel_event is not None:
            watcher = threading.Thread(target=watch_cancel, name='Dictation request cancellation', daemon=True)
            watcher.start()
        try:
            connection.connect()
            if cancel_event is not None and cancel_event.is_set():
                raise TranscriptionCancelled()
            connection.request('POST', API_PATH, body=body, headers={
                'Authorization': 'Bearer ' + key,
                'Content-Type': 'multipart/form-data; boundary=' + boundary,
                'Content-Length': str(len(body)),
                'Accept': 'application/json',
            })
            response = connection.getresponse()
            # Bound unexpected error pages and malformed service responses.
            raw = response.read(1_000_001)
            if cancel_event is not None and cancel_event.is_set():
                raise TranscriptionCancelled()
            if len(raw) > 1_000_000:
                raise APIError('OpenAI returned an unexpectedly large transcription response.')
            try:
                payload = json.loads(raw.decode('utf-8'))
            except (ValueError, UnicodeError):
                if response.status >= 400:
                    raise _error_from_response(response.status, {}, key)
                raise APIError('OpenAI returned an unreadable transcription response.')
            if not 200 <= response.status < 300:
                raise _error_from_response(response.status, payload, key)
            text = payload.get('text') if isinstance(payload, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise APIError('OpenAI returned no transcript. The recording is retained in memory for an explicit retry.')
            return text.strip()
        except APIError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise TranscriptionCancelled() from None
            raise APIError('Transcription timed out. The recording is retained in memory; choose Retry when ready.') from None
        except (OSError, http.client.HTTPException) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise TranscriptionCancelled() from None
            raise APIError('Could not reach OpenAI. Check your connection, then choose Retry.') from None
        finally:
            done.set()
            connection.close()
            if watcher is not None:
                watcher.join(0.2)
