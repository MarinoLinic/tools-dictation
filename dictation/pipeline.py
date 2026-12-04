"""Bounded, resumable transcription of a durable PCM recovery record.

The audio is never rewritten. Each successful API result is made durable before
the next part is attempted. Cache identity includes the exact PCM content,
transcription model and vocabulary hints; cleanup has its own explicit request.
"""
from __future__ import annotations

from array import array
import hashlib
import io
import json
import math
import os
from pathlib import Path
import wave

from .api import APIError, Transcriber, TranscriptionCancelled, sanitize_error
from .audio import SAMPLE_RATE, SAMPLE_WIDTH, pcm_file_to_wav, saved_pcm_format
from .cleanup import CleanupCancelled, TextCleaner
from .recovery import _atomic_write, _publish_temporary


CHUNK_SECONDS = 180
CHUNK_FRAMES = CHUNK_SECONDS*SAMPLE_RATE
MIN_FRAMES = math.ceil(.12*SAMPLE_RATE)
MAX_PART_PCM_BYTES = 24_000_000
CACHE_VERSION = 1
CLEANUP_CHARS = 12000
POST_MAX_CHARS = 120000


def _cleanup_snapshot(settings):
    """Resolve one profile before a request; later UI changes cannot mix it."""
    from types import SimpleNamespace
    from .config import cleanup_options
    selected = cleanup_options(settings)
    return SimpleNamespace(cleanup_enabled=selected.cleanup_enabled,
                           cleanup_mode=selected.cleanup_mode,
                           cleanup_model=selected.cleanup_model,
                           cleanup_effort=selected.cleanup_effort,
                           cleanup_prompt=selected.cleanup_prompt)


class PipelineError(APIError):
    def __init__(self, message, *, original_text='', completed_parts=0, total_parts=0):
        super().__init__(message)
        self.original_text = original_text
        self.raw = original_text
        self.completed_parts = completed_parts
        self.total_parts = total_parts


class CleanupFailure(PipelineError):
    def __init__(self, original_text, error, *, completed_parts=0, total_parts=0):
        super().__init__('Cleanup failed. The complete original transcript is saved. '+str(error),
                         original_text=original_text, completed_parts=completed_parts, total_parts=total_parts)
        self.error = str(error)


def frame_ranges(total_frames, *, chunk_frames=CHUNK_FRAMES, min_frames=MIN_FRAMES):
    """Contiguous ranges, each <=180s; avoid a tiny final rejected request."""
    if type(total_frames) is not int or total_frames < 0:
        raise ValueError('Invalid PCM frame count')
    ranges = []
    start = 0
    while total_frames-start > chunk_frames:
        end = start+chunk_frames
        if 0 < total_frames-end < min_frames:
            end = total_frames-min_frames
        ranges.append((start, end-start))
        start = end
    if start < total_frames:
        ranges.append((start, total_frames-start))
    return ranges


def _is_cancelled(cancel):
    return cancel is not None and cancel.is_set()


def _cancelled(original='', done=0, total=0):
    error = TranscriptionCancelled()
    error.original_text = original
    error.completed_parts, error.total_parts = done, total
    return error


def _audio_identity(info):
    return info.st_size, info.st_mtime_ns, info.st_ino


def _fingerprint(path, model, terms, cancel, sample_rate, channels):
    identity = _audio_identity(path.stat())
    size = identity[0]
    digest = hashlib.sha256()
    digest.update(json.dumps({'version': CACHE_VERSION, 'model': model, 'terms': terms,
                              'bytes': size, 'sample_rate': sample_rate, 'channels': channels,
                              'sample_width': SAMPLE_WIDTH, 'chunk_seconds': CHUNK_SECONDS},
                             sort_keys=True, ensure_ascii=False).encode('utf-8'))
    with path.open('rb') as source:
        remaining = size
        while remaining:
            if _is_cancelled(cancel):
                raise _cancelled()
            block = source.read(min(1024*1024, remaining))
            if not block:
                raise OSError('The local recording changed while it was being read.')
            digest.update(block)
            remaining -= len(block)
    if _audio_identity(path.stat()) != identity:
        raise OSError('The local recording is still changing. Stop recording before retrying.')
    return digest.hexdigest(), identity


def _read_checkpoint(path):
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        pass
    # An ordinary process crash or a Windows sharing lock can interrupt the
    # final rename. Only promote staged files whose complete content verifies.
    prefix = f'.{path.name}.'
    for staged in path.parent.glob(prefix + '*.tmp'):
        checksum = staged.name.removeprefix(prefix).split('.', 1)[0]
        if len(checksum) != 64:
            continue  # Pre-checksum staging files cannot be trusted.
        try:
            with staged.open('r+b') as source:
                data = source.read()
                if hashlib.sha256(data).hexdigest() != checksum:
                    continue
                text = data.decode('utf-8')
                os.fsync(source.fileno())
        except FileNotFoundError:
            continue
        _publish_temporary(staged, path)
        return text
    return None


def _audible(wav):
    with wave.open(io.BytesIO(wav), 'rb') as source:
        pcm = source.readframes(source.getnframes())
    samples = array('h')
    samples.frombytes(pcm)
    return any(abs(sample) >= 16 for sample in samples)


def _notify(callback, stage, done, total):
    if callback is not None:
        try:
            callback(stage, done, total)
        except Exception:
            # An observer/UI disappearing must never invalidate saved speech.
            pass


def _combined(parts):
    return '\n\n'.join(text for text in parts if text.strip())


def text_chunks(text, limit=CLEANUP_CHARS):
    """Partition source text exactly once, preferring paragraph/word boundaries."""
    if not isinstance(text, str) or type(limit) is not int or limit < 1:
        raise ValueError('Invalid text chunk input')
    chunks = []
    start = 0
    while start < len(text):
        end = min(start+limit, len(text))
        if end < len(text):
            floor = start+limit//2
            for separator in ('\n\n', '\n', ' '):
                boundary = text.rfind(separator, floor, end)
                if boundary >= floor:
                    end = boundary+len(separator)
                    break
        chunks.append(text[start:end])
        start = end
    return chunks


class TranscriptionPipeline:
    def run(self, record, key, settings, cancel_event=None, progress=None):
        # Capture once; changing the settings panel cannot mix model outputs in
        # the same running transcription or cleanup request.
        model, terms = settings.model, settings.terms
        cleanup = _cleanup_snapshot(settings)
        path = Path(record.pcm_path)
        parts = []
        pending_text = None
        total = 0
        try:
            if _is_cancelled(cancel_event):
                raise _cancelled()
            sample_rate, channels = saved_pcm_format(path)
            frame_bytes = channels * SAMPLE_WIDTH
            min_frames = math.ceil(.12 * sample_rate)
            chunk_frames = min(CHUNK_SECONDS * sample_rate, MAX_PART_PCM_BYTES // frame_bytes)
            fingerprint, identity = _fingerprint(path, model, terms, cancel_event, sample_rate, channels)
            frames = identity[0] // frame_bytes
            ranges = frame_ranges(frames, chunk_frames=chunk_frames, min_frames=min_frames)
            total = len(ranges)
            if frames < min_frames:
                raise APIError('The saved recording is too short to transcribe. Its audio remains available.')
            cache = record.folder/'transcription'/fingerprint
            cache.mkdir(parents=True, exist_ok=True)
            record.set_state('transcribing', transcription_model=model, completed_parts=0, total_parts=total,
                             cleanup_enabled=cleanup.cleanup_enabled, cleanup_mode=cleanup.cleanup_mode,
                             cleanup_model=cleanup.cleanup_model, cleanup_effort=cleanup.cleanup_effort)
            _notify(progress, 'transcribing', 0, total)
            transcriber = Transcriber(timeout=180)
            for index, (offset, frames) in enumerate(ranges):
                if _is_cancelled(cancel_event):
                    raise _cancelled(_combined(parts), len(parts), total)
                checkpoint = cache/f'part-{index:06d}.txt'
                if _audio_identity(path.stat()) != identity:
                    raise OSError('The local recording changed while transcription was running.')
                text = _read_checkpoint(checkpoint)
                if text is None:
                    wav = pcm_file_to_wav(path, offset_frames=offset, max_frames=frames,
                                          sample_rate=sample_rate, channels=channels)
                    if _audio_identity(path.stat()) != identity:
                        raise OSError('The local recording changed while transcription was running.')
                    if _audible(wav):
                        text = transcriber.transcribe(wav, key, terms=terms, model=model, cancel_event=cancel_event)
                        if not isinstance(text, str) or not text.strip():
                            raise APIError('OpenAI returned no transcript for an audible recording segment.')
                    else:
                        text = ''  # Silence is a completed checkpoint, not an API failure.
                    pending_text = text
                    # Persist a result even if Cancel arrived just as it returned.
                    _atomic_write(checkpoint, text.encode('utf-8'), recoverable=True)
                parts.append(text)
                pending_text = None
                raw = _combined(parts)
                record.save_text('raw', raw)
                record.set_state('transcribing', completed_parts=len(parts), total_parts=total)
                _notify(progress, 'transcribing', len(parts), total)
                if _is_cancelled(cancel_event):
                    raise _cancelled(raw, len(parts), total)
            raw = _combined(parts)
            record.save_text('raw', raw, committed=True)
            if not raw.strip():
                raise APIError('The saved recording contains no audible speech. Its audio remains available.')
        except TranscriptionCancelled:
            try:
                record.set_state('cancelled', completed_parts=len(parts), total_parts=total)
            except OSError:
                pass
            raise _cancelled(_combined(parts), len(parts), total) from None
        except Exception as exc:
            message = sanitize_error(str(exc), key)
            original = _combined(parts+([pending_text] if pending_text is not None else []))
            if pending_text is not None:
                # A cache-directory write failure must not discard a response
                # already returned by the provider. Keep it in the exception
                # for the UI, and try the canonical original checkpoint too.
                try:
                    record.save_text('raw', original)
                except OSError:
                    pass
            try:
                record.set_state('transcription_failed', completed_parts=len(parts), total_parts=total, last_error=message)
            except OSError:
                pass
            raise PipelineError(message+' Your saved recording is available for Retry.',
                                original_text=original, completed_parts=len(parts), total_parts=total) from None
        if not cleanup.cleanup_enabled:
            try:
                record.set_state('ready', source_text_kind='raw', draft_edited=False, completed_parts=total, total_parts=total)
            except OSError as exc:
                raise PipelineError('The transcript is saved, but recovery status could not be updated: '+
                                    sanitize_error(str(exc), key), original_text=raw,
                                    completed_parts=total, total_parts=total) from None
            return raw
        return self.run_cleanup(record, key, cleanup, cancel_event=cancel_event, progress=progress)

    def run_cleanup(self, record, key, settings, cancel_event=None, progress=None):
        """Explicit cleanup retry reuses raw text and completed editing parts."""
        cleanup = _cleanup_snapshot(settings)
        mode = cleanup.cleanup_mode
        model, effort, prompt = cleanup.cleanup_model, cleanup.cleanup_effort, cleanup.cleanup_prompt
        try:
            raw = record.read_text('raw')
        except (OSError, UnicodeError) as exc:
            raise PipelineError('The saved original transcript could not be read: '+
                                sanitize_error(str(exc), key)) from None
        if not raw.strip():
            raise PipelineError('There is no saved original transcript to clean up. Retry transcription first.')
        metadata = record.metadata
        if metadata.get('completed_parts', 0) < metadata.get('total_parts', 0):
            raise PipelineError('Transcription is incomplete. Retry transcription before editing the saved text.',
                                original_text=raw, completed_parts=metadata.get('completed_parts', 0),
                                total_parts=metadata.get('total_parts', 0))
        if _is_cancelled(cancel_event):
            raise _cancelled(raw)
        # A written post needs the whole source to organize its argument. Do
        # not independently rewrite fragments and present their concatenation
        # as a coherent post. Oversized sources remain safely available raw.
        chunks = [raw] if mode == 'post' else text_chunks(raw)
        total = len(chunks)
        parts = []
        try:
            if mode == 'post' and len(raw) > POST_MAX_CHARS:
                raise APIError('Post mode supports up to 120,000 characters in one complete source. The full original remains saved; use Light cleanup or a shorter source.')
            cache_options = {'version': CACHE_VERSION, 'model': model, 'effort': effort,
                             'prompt': prompt, 'raw_sha256': hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                             'chunk_chars': POST_MAX_CHARS if mode == 'post' else CLEANUP_CHARS}
            digest = hashlib.sha256(json.dumps(dict(cache_options, cleanup_mode=mode), sort_keys=True,
                                              ensure_ascii=False).encode('utf-8')).hexdigest()
            cache = record.folder/'cleanup'/digest
            # Pre-profile releases had exactly one editing mode, using the
            # preserved Light fields. Reuse their exact matching checkpoints
            # only for Light; Post must never consume an old fragment edit.
            legacy_cache = None
            if mode == 'light':
                legacy_digest = hashlib.sha256(json.dumps(cache_options, sort_keys=True,
                                                         ensure_ascii=False).encode('utf-8')).hexdigest()
                legacy_cache = record.folder/'cleanup'/legacy_digest
            cache.mkdir(parents=True, exist_ok=True)
            record.set_state('cleaning', source_text_kind='raw', cleanup_completed_parts=0, cleanup_total_parts=total,
                             cleanup_mode=mode, cleanup_model=model, cleanup_effort=effort)
            _notify(progress, 'cleaning', 0, total)
            cleaner = TextCleaner(timeout=300 if mode == 'post' else 180)
            for index, chunk in enumerate(chunks):
                if _is_cancelled(cancel_event):
                    raise _cancelled(raw, len(parts), total)
                checkpoint = cache/f'part-{index:06d}.txt'
                text = _read_checkpoint(checkpoint)
                if text is None and legacy_cache is not None:
                    text = _read_checkpoint(legacy_cache/checkpoint.name)
                    if text is not None:
                        _atomic_write(checkpoint, text.encode('utf-8'), recoverable=True)
                if text is None:
                    text = cleaner.clean(chunk, key, model=model, effort=effort, prompt=prompt,
                                         cancel_event=cancel_event) if chunk.strip() else ''
                    if not isinstance(text, str) or chunk.strip() and not text.strip():
                        raise APIError('OpenAI returned no edited transcript for an editing segment.')
                    _atomic_write(checkpoint, text.encode('utf-8'), recoverable=True)
                parts.append(text)
                record.set_state('cleaning', cleanup_completed_parts=len(parts), cleanup_total_parts=total)
                _notify(progress, 'cleaning', len(parts), total)
                if _is_cancelled(cancel_event):
                    raise _cancelled(raw, len(parts), total)
            cleaned = _combined(parts)
            record.save_text('cleaned', cleaned, committed=True)
            if _is_cancelled(cancel_event):
                raise _cancelled(raw, len(parts), total)
            record.set_state('ready', source_text_kind='cleaned', cleanup_failed=False, draft_edited=False,
                             cleanup_mode=mode, cleanup_model=model, cleanup_effort=effort)
            return cleaned
        except (TranscriptionCancelled, CleanupCancelled):
            try:
                record.set_state('cancelled', source_text_kind='raw', cleanup_mode=mode,
                                 cleanup_model=model, cleanup_effort=effort)
            except OSError:
                pass
            raise _cancelled(raw, len(parts), total) from None
        except Exception as exc:
            if _is_cancelled(cancel_event):
                try:
                    record.set_state('cancelled', source_text_kind='raw', cleanup_mode=mode,
                                     cleanup_model=model, cleanup_effort=effort)
                except OSError:
                    pass
                raise _cancelled(raw, len(parts), total) from None
            error = sanitize_error(str(exc), key)
            try:
                record.set_state('cleanup_failed', source_text_kind='raw', cleanup_failed=True, last_error=error,
                                 cleanup_mode=mode, cleanup_model=model, cleanup_effort=effort)
            except OSError:
                pass
            raise CleanupFailure(raw, error, completed_parts=len(parts), total_parts=total) from None
