"""Bounded WinMM capture with optional crash-recoverable local PCM storage."""
from __future__ import annotations

from array import array
import ctypes
from ctypes import wintypes
import io
import json
import math
import os
from pathlib import Path
import threading
import time
import wave


SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
BUFFER_SECONDS = 0.10
BUFFER_COUNT = 8
WHDR_DONE = 0x00000001
WAVE_MAPPER = 0xFFFFFFFF
MAX_RECORDING_SECONDS = 120 * 60
DEFAULT_MAX_SECONDS = MAX_RECORDING_SECONDS


class AudioError(RuntimeError):
    pass


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ('wFormatTag', wintypes.WORD), ('nChannels', wintypes.WORD),
        ('nSamplesPerSec', wintypes.DWORD), ('nAvgBytesPerSec', wintypes.DWORD),
        ('nBlockAlign', wintypes.WORD), ('wBitsPerSample', wintypes.WORD),
        ('cbSize', wintypes.WORD),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ('lpData', ctypes.c_void_p), ('dwBufferLength', wintypes.DWORD),
        ('dwBytesRecorded', wintypes.DWORD), ('dwUser', ctypes.c_size_t),
        ('dwFlags', wintypes.DWORD), ('dwLoops', wintypes.DWORD),
        ('lpNext', ctypes.c_void_p), ('reserved', ctypes.c_size_t),
    ]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [
        ('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
        ('vDriverVersion', wintypes.DWORD), ('szPname', wintypes.WCHAR * 32),
        ('dwFormats', wintypes.DWORD), ('wChannels', wintypes.WORD),
        ('wReserved1', wintypes.WORD),
    ]


def _get_winmm():
    if os.name != 'nt':
        raise AudioError('Microphone capture requires Windows.')
    library = ctypes.WinDLL('winmm', use_last_error=True)
    handle = ctypes.c_void_p
    prototypes = {
        'waveInGetNumDevs': ([], wintypes.UINT),
        'waveInGetDevCapsW': ([ctypes.c_size_t, ctypes.POINTER(WAVEINCAPSW), wintypes.UINT], wintypes.UINT),
        'waveInGetErrorTextW': ([wintypes.UINT, wintypes.LPWSTR, wintypes.UINT], wintypes.UINT),
        'waveInOpen': ([ctypes.POINTER(handle), wintypes.UINT, ctypes.POINTER(WAVEFORMATEX), ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD], wintypes.UINT),
        'waveInPrepareHeader': ([handle, ctypes.POINTER(WAVEHDR), wintypes.UINT], wintypes.UINT),
        'waveInUnprepareHeader': ([handle, ctypes.POINTER(WAVEHDR), wintypes.UINT], wintypes.UINT),
        'waveInAddBuffer': ([handle, ctypes.POINTER(WAVEHDR), wintypes.UINT], wintypes.UINT),
        'waveInStart': ([handle], wintypes.UINT),
        'waveInStop': ([handle], wintypes.UINT),
        'waveInReset': ([handle], wintypes.UINT),
        'waveInClose': ([handle], wintypes.UINT),
    }
    for name, (arguments, result) in prototypes.items():
        function = getattr(library, name)
        function.argtypes, function.restype = arguments, result
    return library


def _check(library, result, operation):
    if not result:
        return
    message = ctypes.create_unicode_buffer(256)
    library.waveInGetErrorTextW(result, message, len(message))
    detail = message.value.strip() or f'Windows audio error {result}'
    if operation == 'open microphone':
        detail += '. Check the selected microphone and Windows microphone privacy access.'
    raise AudioError(f'Could not {operation}: {detail}')


def enumerate_devices() -> list[dict]:
    library = _get_winmm()
    devices = [{'id': -1, 'name': 'Default microphone'}]
    for identifier in range(library.waveInGetNumDevs()):
        capabilities = WAVEINCAPSW()
        if not library.waveInGetDevCapsW(identifier, ctypes.byref(capabilities), ctypes.sizeof(capabilities)):
            devices.append({'id': identifier, 'name': capabilities.szPname})
    return devices


def pcm_to_wav(pcm: bytes, sample_rate=SAMPLE_RATE, channels=CHANNELS) -> bytes:
    output = io.BytesIO()
    with wave.open(output, 'wb') as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(SAMPLE_WIDTH)
        writer.setframerate(sample_rate)
        writer.writeframes(pcm)
    return output.getvalue()


def pcm_peak(pcm: bytes) -> int:
    samples = array('h')
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    return max((abs(value) for value in samples), default=0)


def saved_pcm_format(path):
    """Read the PCM16 format of a backup, including interim Rust recordings."""
    metadata = Path(path).with_name('capture.json')
    try:
        if metadata.is_symlink() or metadata.is_junction():
            raise ValueError('Saved audio format must be in its backup folder.')
        fmt = json.loads(metadata.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return SAMPLE_RATE, CHANNELS
    if not isinstance(fmt, dict):
        raise ValueError('Saved audio format is invalid.')
    rate, channels = fmt.get('rate'), fmt.get('channels')
    if type(rate) is not int or not 8000 <= rate <= 192000 or type(channels) is not int or not 1 <= channels <= 8:
        raise ValueError('Saved audio format is unsupported.')
    return rate, channels


def pcm_file_to_wav(path, *, offset_frames=0, max_frames=None, sample_rate=SAMPLE_RATE, channels=CHANNELS) -> bytes:
    """Read complete PCM16 frames without changing the backup or padding a torn write."""
    if type(offset_frames) is not int or offset_frames < 0:
        raise ValueError('Audio frame offset must be a nonnegative integer.')
    if max_frames is not None and (type(max_frames) is not int or max_frames < 0):
        raise ValueError('Audio frame count must be a nonnegative integer.')
    frame_bytes = SAMPLE_WIDTH * channels
    with Path(path).open('rb') as source:
        source.seek(offset_frames * frame_bytes)
        pcm = source.read() if max_frames is None else source.read(max_frames * frame_bytes)
    return pcm_to_wav(pcm[:len(pcm) // frame_bytes * frame_bytes], sample_rate, channels)


class AudioRecorder:
    """One recording at a time; no microphone handle is kept while idle.

    `stop` returns a complete PCM WAV. With recovery_path, every captured buffer
    is written and fsynced before it is acknowledged, and Cancel/device errors
    never delete that file. In-memory-only mode retains its discard-on-Cancel
    behavior for callers which explicitly opt out of recovery.
    `finished` is also set when max_seconds is reached or the device fails.
    """

    def __init__(self, max_seconds: float = DEFAULT_MAX_SECONDS, recovery_path=None):
        if not math.isfinite(max_seconds) or not 0 < max_seconds <= MAX_RECORDING_SECONDS:
            raise ValueError(f'Recording limit must be greater than zero and at most {MAX_RECORDING_SECONDS} seconds.')
        self.max_seconds = float(max_seconds)
        self.recovery_path = Path(recovery_path) if recovery_path is not None else None
        self._recovery_file = None
        self._backup_write_failed = False
        self._recovery_lock = threading.RLock()
        self.level = 0.0
        self.seconds = 0.0
        self.error: str | None = None
        self.finished = False
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._chunks: list[bytes] = []
        self._frames = 0

    def start(self, device_id: int = -1) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise AudioError('A microphone recording is already running.')
        if not isinstance(device_id, int) or device_id < -1:
            raise ValueError('Microphone identifier must be -1 or a device number.')
        self._stop.clear()
        self._cancel.clear()
        self._ready.clear()
        self._chunks = []
        self._backup_write_failed = False
        self._frames = 0
        self.level = self.seconds = 0.0
        self.error = None
        self.finished = False
        # Refuse to overwrite a previous recording, and detect permission/disk
        # failures before opening the microphone.
        self._open_recovery()
        self._thread = threading.Thread(target=self._run, args=(device_id,), name='Dictation microphone', daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            self._stop.set()
            raise AudioError('The microphone did not respond. Check the selected device.')
        if self.error:
            raise AudioError(self.error)

    def _open_recovery(self):
        if self.recovery_path is None:
            return
        with self._recovery_lock:
            if self._recovery_file is None:
                try:
                    self.recovery_path.parent.mkdir(parents=True, exist_ok=True)
                    self._recovery_file = self.recovery_path.open('xb', buffering=0)
                except OSError as exc:
                    raise AudioError('Could not create a new local recording backup. Recording has not started. '
                                     'Check free disk space and folder access.') from exc

    def _save_pcm(self, pcm):
        self._open_recovery()
        with self._recovery_lock:
            try:
                remaining = memoryview(pcm)
                while remaining:
                    written = self._recovery_file.write(remaining)
                    if not written:
                        raise OSError('The recording backup stopped accepting data.')
                    remaining = remaining[written:]
                self._recovery_file.flush()
                os.fsync(self._recovery_file.fileno())
            except OSError as exc:
                self._backup_write_failed = True
                self._stop.set()
                raise AudioError('Recording stopped because its local backup could not be saved. '
                                 'Previously saved audio is retained. Check free disk space and folder access.') from exc

    def _close_recovery(self):
        with self._recovery_lock:
            if self._recovery_file is None:
                return
            stream, self._recovery_file = self._recovery_file, None
            try:
                stream.flush()
                os.fsync(stream.fileno())
            finally:
                stream.close()

    def _append(self, pcm: bytes) -> None:
        # Frame count, rather than wall-clock time, bounds the retained memory.
        remaining = max(0, int(self.max_seconds * SAMPLE_RATE) - self._frames)
        pcm = pcm[:remaining * SAMPLE_WIDTH]
        pcm = pcm[:len(pcm) // SAMPLE_WIDTH * SAMPLE_WIDTH]
        if not pcm:
            return
        if self.recovery_path is not None:
            self._save_pcm(pcm)
        else:
            self._chunks.append(pcm)
        samples = array('h')
        samples.frombytes(pcm)
        self.level = min(1.0, math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768)
        self._frames += len(samples)
        self.seconds = self._frames / SAMPLE_RATE
        if self._frames >= int(self.max_seconds * SAMPLE_RATE):
            self._stop.set()

    def _run(self, device_id):
        try:
            self._capture(device_id)
        except Exception as exc:
            self.error = str(exc)
        finally:
            try:
                self._close_recovery()
            except OSError:
                self.error = self.error or 'Could not finish flushing the local recording backup. Saved audio is retained.'
            self._ready.set()
            self.level = 0.0
            self.finished = True
            if self._cancel.is_set() and self.recovery_path is None:
                self._chunks.clear()
                self._frames = 0
                self.seconds = 0.0

    def _capture(self, device_id):
        library = _get_winmm()
        handle = ctypes.c_void_p()
        format_ = WAVEFORMATEX(1, CHANNELS, SAMPLE_RATE, SAMPLE_RATE * SAMPLE_WIDTH,
                              SAMPLE_WIDTH, SAMPLE_WIDTH * 8, 0)
        _check(library, library.waveInOpen(ctypes.byref(handle), WAVE_MAPPER if device_id == -1 else device_id,
                                         ctypes.byref(format_), 0, 0, 0), 'open microphone')
        buffers = []
        prepared = []
        next_buffer = 0
        size = int(SAMPLE_RATE * SAMPLE_WIDTH * BUFFER_SECONDS)
        try:
            for _ in range(BUFFER_COUNT):
                memory = ctypes.create_string_buffer(size)
                header = WAVEHDR(lpData=ctypes.addressof(memory), dwBufferLength=size)
                _check(library, library.waveInPrepareHeader(handle, ctypes.byref(header), ctypes.sizeof(header)), 'prepare microphone buffer')
                prepared.append(header)
                buffers.append((memory, header))
                _check(library, library.waveInAddBuffer(handle, ctypes.byref(header), ctypes.sizeof(header)), 'queue microphone buffer')
            _check(library, library.waveInStart(handle), 'start microphone')
            self._ready.set()
            last_audio = time.monotonic()
            started_at = last_audio
            while not self._stop.wait(0.01):
                # Follow capture queue order, including when it wraps around.
                while buffers[next_buffer][1].dwFlags & WHDR_DONE:
                    memory, header = buffers[next_buffer]
                    next_buffer = (next_buffer + 1) % len(buffers)
                    if header.dwBytesRecorded:
                        pcm = memory.raw[:header.dwBytesRecorded]
                        # The same returned buffer must not be replayed by the
                        # final reset/drain if saving it reports a disk error.
                        header.dwBytesRecorded = 0
                        self._append(pcm)
                        last_audio = time.monotonic()
                    if self._stop.is_set():
                        break
                    _check(library, library.waveInAddBuffer(handle, ctypes.byref(header), ctypes.sizeof(header)), 'continue microphone recording')
                if time.monotonic() - started_at >= self.max_seconds:
                    self._stop.set()
                if time.monotonic() - last_audio > 5:
                    raise AudioError('The microphone stopped returning audio. Check its connection and retry.')
        finally:
            # Reset returns partly filled buffers even on Cancel or a device
            # failure. Save them before unpreparing; no recovery file is erased.
            library.waveInStop(handle)
            reset_result = library.waveInReset(handle)
            append_error = None
            # A failed write may leave a torn sample. Never put later driver
            # buffers after that incomplete prefix. Device-only errors still drain.
            if not self._backup_write_failed and (not self._cancel.is_set() or self.recovery_path is not None):
                for index in range(len(buffers)):
                    memory, header = buffers[(next_buffer + index) % len(buffers)]
                    if header.dwFlags & WHDR_DONE and header.dwBytesRecorded:
                        try:
                            self._append(memory.raw[:header.dwBytesRecorded])
                        except Exception as exc:
                            append_error = exc
                            break
                        header.dwBytesRecorded = 0
            for header in prepared:
                library.waveInUnprepareHeader(handle, ctypes.byref(header), ctypes.sizeof(header))
            library.waveInClose(handle)
            if append_error is not None:
                raise append_error
            _check(library, reset_result, 'finish microphone recording')

    def stop(self, *, return_audio=True) -> bytes | None:
        """Stop and flush capture before returning.

        The durable segmented pipeline uses return_audio=False to validate the
        saved recording in bounded chunks without creating a full WAV in RAM.
        Any validation error leaves the original PCM recovery file intact.
        """
        if self._thread is None:
            raise AudioError('No recording has been started.')
        self._stop.set()
        self._thread.join(5)
        if self._thread.is_alive():
            raise AudioError('The microphone is still stopping. Wait before recording again.')
        if self._cancel.is_set():
            raise AudioError('Recording was cancelled.')
        if self.error:
            raise AudioError(self.error)
        if self.recovery_path is not None:
            frames = self.recovery_path.stat().st_size // (SAMPLE_WIDTH * CHANNELS)
            seconds = frames / SAMPLE_RATE
            peak = 0
            # A half-second block is enough to detect ordinary speech, while
            # entirely silent recordings can be checked without unbounded RAM.
            with self.recovery_path.open('rb') as source:
                while chunk := source.read(SAMPLE_RATE * SAMPLE_WIDTH // 2):
                    peak = max(peak, pcm_peak(chunk))
                    if peak >= 16:
                        break
        else:
            seconds = self.seconds
            peak = max((pcm_peak(chunk) for chunk in self._chunks), default=0)
        if seconds < 0.12:
            raise AudioError('The recording was too short. Speak briefly before stopping.')
        if peak < 16:
            raise AudioError('The recording is silent. Check the microphone and try again.')
        if not return_audio:
            return None
        return pcm_file_to_wav(self.recovery_path) if self.recovery_path is not None else pcm_to_wav(b''.join(self._chunks))

    def cancel(self) -> None:
        self._cancel.set()
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
        if self._thread is None or not self._thread.is_alive():
            self._close_recovery()
            self._chunks.clear()
            self.level = 0.0
            if self.recovery_path is None:
                self._frames = 0
                self.seconds = 0.0
