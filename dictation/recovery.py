"""Durable local dictation recovery, independent of transient UI buffers.

Files are flushed and fsynced before an atomic replacement. This protects
against ordinary process crashes; power/storage hardware failures can still
lose writes despite an OS flush. No record is automatically deleted here.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import threading
import time
import uuid


SCHEMA_VERSION = 1
COMPLETED_STATES = frozenset(('completed', 'inserted', 'copied', 'discarded', 'resolved'))
_KINDS = re.compile(r'(?:raw|cleaned|draft|(?:raw|cleaned)-part-\d{1,6})\Z')
_IDS = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z')
_MODEL = re.compile(r'[a-z0-9][a-z0-9._:-]{0,127}\Z')
_SETTINGS = ('model', 'transcription_model', 'cleanup_mode', 'cleanup_model', 'cleanup_effort')
_INTEGER_PROGRESS = frozenset(('inserted_units', 'total_units', 'chunks_total', 'chunks_done',
                               'chunk_index', 'next_chunk', 'transcription_parts', 'audio_bytes',
                               'completed_parts', 'total_parts', 'accepted_units',
                               'cleanup_completed_parts', 'cleanup_total_parts'))
_BOOL_PROGRESS = frozenset(('partial_insertion', 'cleanup_enabled', 'insertion_uncertain',
                            'progress_uncertain', 'cleanup_failed', 'draft_edited'))
_TIME_PROGRESS = frozenset(('audio_seconds', 'duration_seconds'))
_TEXT_PROGRESS = frozenset(('stage', 'error', 'last_error', 'outcome', 'source_text_kind'))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def default_root():
    base = Path(os.environ.get('LOCALAPPDATA', Path.home()/'AppData/Local'))
    return base/'Marino/Dictation/recovery'


def _safe_text(value):
    # Errors come from sanitized clients, with a second defensive pass here.
    value = re.sub(r'\bsk-[A-Za-z0-9_-]+', '[redacted]', value)
    value = re.sub(r'(?i)bearer\s+[^\s,;]+', 'Bearer [redacted]', value)
    return value.replace('\0', '')[:500]


def _atomic_write(destination: Path, data: bytes, *, recoverable=False):
    """Leave failed temporary writes discoverable; never truncate the old file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest() + '.' if recoverable else ''
    temporary = destination.with_name(f'.{destination.name}.{digest}{uuid.uuid4().hex}.tmp')
    with temporary.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    _publish_temporary(temporary, destination)


def _publish_temporary(temporary, destination):
    for attempt in range(5):
        try:
            os.replace(temporary, destination)
            break
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 4:
                raise
            # Defender/indexers can briefly hold the destination. Keep both
            # the durable temporary file and previous version while waiting.
            time.sleep(.02 * 2**attempt)


def _settings_metadata(metadata):
    result = {}
    if isinstance(metadata, dict):
        for key in _SETTINGS:
            value = metadata.get(key)
            if isinstance(value, str) and _MODEL.fullmatch(value):
                result[key] = value
        if type(metadata.get('cleanup_enabled')) is bool:
            result['cleanup_enabled'] = metadata['cleanup_enabled']
    return result


def _progress(values):
    result = {}
    for key, value in values.items():
        if key in _INTEGER_PROGRESS and type(value) is int and value >= 0:
            result[key] = value
        elif key in _BOOL_PROGRESS and type(value) is bool:
            result[key] = value
        elif key in _TIME_PROGRESS and type(value) in (int, float) and math.isfinite(value) and value >= 0:
            result[key] = value
        elif key in _TEXT_PROGRESS and isinstance(value, str):
            result[key] = _safe_text(value)
    return result


class RecoveryRecord:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.id = self.folder.name
        self._lock = threading.RLock()
        self._metadata = self._read_metadata()

    @property
    def pcm_path(self):
        return self.folder/'audio.pcm'

    @property
    def audio_path(self):
        return self.pcm_path

    @property
    def metadata_path(self):
        return self.folder/'metadata.json'

    @property
    def metadata(self):
        with self._lock:
            return dict(self._metadata)

    @property
    def meta(self):
        return self.metadata

    @property
    def state(self):
        return self._metadata.get('state', 'recovered')

    @property
    def completed(self):
        return self.state in COMPLETED_STATES

    def _read_metadata(self):
        try:
            data = json.loads(self.metadata_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or data.get('schema') != SCHEMA_VERSION:
                raise ValueError('Unsupported recovery metadata')
            # Load only the maintained contract; never echo unknown content.
            result = {'schema': SCHEMA_VERSION, 'id': self.id}
            for key in ('state', 'created_at', 'updated_at', 'completed_at'):
                if isinstance(data.get(key), str):
                    result[key] = data[key][:100]
            result.update(_settings_metadata(data))
            result.update(_progress(data))
            if 'state' not in result:
                result['state'] = 'recovered'
            return result
        except (OSError, ValueError, UnicodeError):
            # Audio/text remain valid even when a metadata update was interrupted.
            try:
                created = datetime.fromtimestamp(self.folder.stat().st_mtime, timezone.utc).isoformat()
            except OSError:
                created = _now()
            return {'schema': SCHEMA_VERSION, 'id': self.id, 'state': 'recovered',
                    'created_at': created, 'updated_at': created, 'metadata_recovered': True}

    def _save_metadata(self, metadata):
        _atomic_write(self.metadata_path, (json.dumps(metadata, ensure_ascii=False, indent=2)+'\n').encode('utf-8'))
        self._metadata = metadata

    def set_state(self, state, **progress):
        if not isinstance(state, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,49}', state):
            raise ValueError('Invalid recovery state')
        with self._lock:
            metadata = dict(self._metadata, state=state, updated_at=_now())
            metadata.update(_progress(progress))
            metadata.update(_settings_metadata(progress))
            self._save_metadata(metadata)
        return self

    def mark_completed(self, outcome='completed'):
        if outcome not in ('inserted', 'copied', 'discarded', 'saved', 'completed', 'confirmed'):
            raise ValueError('Invalid completed outcome')
        with self._lock:
            metadata = dict(self._metadata, state='completed', outcome=outcome,
                            completed_at=_now(), updated_at=_now())
            self._save_metadata(metadata)
        return self

    def _text_path(self, kind):
        if not isinstance(kind, str) or not _KINDS.fullmatch(kind):
            raise ValueError('Invalid recovery text kind')
        return self.folder/(kind+'.txt')

    def save_text(self, kind, text, *, committed=False):
        if not isinstance(text, str):
            raise TypeError('Recovery text must be a string')
        destination = self._text_path(kind)
        data = text.encode('utf-8')
        with self._lock:
            if destination.exists():
                previous = destination.read_bytes()
                if previous == data:
                    if committed:
                        # A resumed/cached pipeline has deliberately selected
                        # this canonical result again. Refresh its ordering
                        # without rewriting or archiving identical bytes.
                        os.utime(destination, None)
                    return destination
                if kind != 'draft':
                    revision = self.folder/'revisions'/f'{kind}-{uuid.uuid4().hex}.txt'
                    # Only replace the current original after its prior version
                    # is itself durable. A disk-full failure preserves it.
                    _atomic_write(revision, previous)
            _atomic_write(destination, data)
        return destination

    def read_text(self, kind):
        path = self._text_path(kind)
        with self._lock:
            try:
                return path.read_text(encoding='utf-8')
            except FileNotFoundError:
                return ''

    def available_text(self):
        """Newest durable text, so an older preview cannot hide a later result.

        Cancel/crash may happen after the worker saves a complete raw/cleaned
        transcript but before the GUI replaces its previous partial draft.
        An edited draft wins only while it is the newest persisted version.
        Older files and source revisions remain available in the folder.
        """
        candidates = []
        for rank, kind in enumerate(('draft', 'cleaned', 'raw')):
            path = self._text_path(kind)
            try:
                candidates.append((path.stat().st_mtime_ns, -rank, kind))
            except FileNotFoundError:
                pass
        for _, _, kind in sorted(candidates, reverse=True):
            value = self.read_text(kind)
            if value:
                return value
        parts = sorted(self.folder.glob('raw-part-*.txt'), key=lambda p: int(p.stem.rsplit('-', 1)[-1])
                       if p.stem.rsplit('-', 1)[-1].isdigit() else -1)
        return '\n'.join(path.read_text(encoding='utf-8') for path in parts)

    def save_part(self, index, text, *, cleaned=False):
        if type(index) is not int or not 0 <= index <= 999999:
            raise ValueError('Invalid recovery part index')
        return self.save_text(f'{"cleaned" if cleaned else "raw"}-part-{index:06d}', text)

    def parts(self, *, cleaned=False):
        prefix = 'cleaned' if cleaned else 'raw'
        result = {}
        for path in self.folder.glob(prefix+'-part-*.txt'):
            suffix = path.stem.rsplit('-', 1)[-1]
            if suffix.isdigit():
                result[int(suffix)] = path.read_text(encoding='utf-8')
        return dict(sorted(result.items()))


class RecoveryStore:
    def __init__(self, root=None):
        self.root = Path(root or default_root())

    def _folder(self, identifier):
        if not isinstance(identifier, str) or not _IDS.fullmatch(identifier) or identifier in ('.', '..'):
            raise ValueError('Invalid recovery identifier')
        folder = self.root/identifier
        if folder.resolve().parent != self.root.resolve():
            raise ValueError('Recovery record must be inside the recovery folder')
        return folder

    def create(self, settings_metadata=None):
        self.root.mkdir(parents=True, exist_ok=True)
        identifier = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'-'+uuid.uuid4().hex[:12]
        folder = self._folder(identifier)
        folder.mkdir()
        record = RecoveryRecord(folder)
        created = _now()
        metadata = {'schema': SCHEMA_VERSION, 'id': identifier, 'state': 'recording',
                    'created_at': created, 'updated_at': created}
        metadata.update(_settings_metadata(settings_metadata))
        record._save_metadata(metadata)
        return record

    def load(self, identifier):
        folder = self._folder(identifier)
        if not folder.is_dir():
            raise FileNotFoundError('Recovery record does not exist')
        return RecoveryRecord(folder)

    def list_records(self, include_completed=True, *, cancelled=None):
        records = []
        try:
            entries = os.scandir(self.root)
        except FileNotFoundError:
            return records
        with entries:
            for entry in entries:
                if cancelled is not None and cancelled.is_set():
                    return []
                if not _IDS.fullmatch(entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # A completed-only recycler may just have moved it.
                if not stat.S_ISDIR(info.st_mode) or (
                    getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    continue
                # scandir supplies the direct child's non-followed metadata.
                # Mutating actions still re-load and validate the exact folder.
                record = RecoveryRecord(entry.path)
                if include_completed or not record.completed:
                    records.append(record)
        return sorted(records, key=lambda item: (item.metadata.get('created_at', ''), item.id), reverse=True)

    def usage(self):
        records = self.list_records()
        total = unresolved_bytes = completed_bytes = unresolved = 0
        for record in records:
            size = 0
            for path in record.folder.rglob('*'):
                try:
                    if path.is_file():
                        size += path.stat().st_size
                except FileNotFoundError:
                    pass
            total += size
            if record.completed:
                completed_bytes += size
            else:
                unresolved += 1
                unresolved_bytes += size
        return {'total_bytes': total, 'records': len(records), 'unresolved': unresolved,
                'unresolved_count': unresolved, 'unresolved_bytes': unresolved_bytes,
                'completed_bytes': completed_bytes}

    def free_bytes(self):
        ancestor = self.root
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        return shutil.disk_usage(ancestor).free
