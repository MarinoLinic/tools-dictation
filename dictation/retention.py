"""Recycle older eligible recordings while preserving work that needs recovery."""
from __future__ import annotations

from pathlib import Path
import stat
import threading

from .config import BACKUP_COUNTS, DEFAULT_BACKUP_COUNT


_SAVED_STATES = frozenset(('ready', 'awaiting_confirmation', 'saved', 'transcribed', 'cleaned'))
_RISK_FLAGS = ('progress_uncertain', 'insertion_uncertain', 'partial_insertion', 'cleanup_failed', 'draft_edited')
_locks = {}
_locks_guard = threading.Lock()


class RecycleError(OSError):
    def __init__(self, message, confirmed):
        super().__init__(message)
        self.confirmed = confirmed


def _keep_count(value):
    if type(value) is not int or value not in BACKUP_COUNTS:
        raise ValueError('Rolling backup count must be 0, 10, 15 or 20.')
    return value


def _protected_ids(values):
    if values is None:
        return frozenset()
    if isinstance(values, str):
        values = (values,)
    result = frozenset(values)
    if any(not isinstance(value, str) for value in result):
        raise ValueError('Protected backup identifiers must be strings.')
    return result


def _root_lock(store):
    key = str(Path(store.root).resolve()).casefold()
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def _recycle(store, records):
    # Lazy import keeps planning independent of a GUI/application instance.
    from .recovery_ui import recycle_backups
    return recycle_backups(store, records, mode='rolling')


def eligible_for_retention(record):
    if record.completed:
        return True
    metadata = record.metadata
    if record.state not in _SAVED_STATES or any(metadata.get(flag) for flag in _RISK_FLAGS):
        return False
    if metadata.get('source_text_kind') == 'draft' or metadata.get('completed_parts', 0) < metadata.get('total_parts', 0):
        return False
    texts = {}
    for kind in ('raw', 'cleaned', 'draft'):
        path = record.folder / f'{kind}.txt'
        try:
            info = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False  # An unusual text path cannot make a backup eligible.
        if info.st_size:
            texts[kind] = path
    draft = texts.pop('draft', None)
    if draft is None:
        return bool(texts)
    # Older versions wrote edited drafts without the metadata flag. Only a
    # preview that exactly matches a saved source is eligible automatically.
    draft_bytes = draft.read_bytes()
    return any(source.read_bytes() == draft_bytes for source in texts.values())


def plan_completed(store, keep=DEFAULT_BACKUP_COUNT, protect_ids=()):
    """Return older eligible backups after metadata and containment checks."""
    keep = _keep_count(keep)
    protected = _protected_ids(protect_ids)
    if keep == 0:
        return []
    from .recovery_ui import _safe_record_folder

    records = []
    for listed in store.list_records():
        try:
            fresh = store.load(listed.id)
        except FileNotFoundError:
            continue
        if eligible_for_retention(fresh):
            _safe_record_folder(store, fresh)
            records.append(fresh)
    records.sort(key=lambda record: (record.metadata.get('created_at', ''), record.id), reverse=True)
    return [record for record in records[keep:] if record.id not in protected]


def _summary(store, result):
    records = store.list_records()
    result['unfinished'] = sum(not record.completed for record in records)
    result['remaining_completed'] = sum(record.completed for record in records)


def prune_completed(store, keep=DEFAULT_BACKUP_COUNT, protect_ids=()):
    """Apply saved rolling retention and return observed results.

    Does not prompt: choosing the rolling setting is the user's authorization.
    The existing recycler rechecks eligibility and containment in Python and in
    PowerShell immediately before its Recycle Bin operation. Concurrent calls
    for the same root are serialized. Failures preserve remaining folders and
    report an error; no automatic retry or permanent fallback is attempted.
    """
    keep = _keep_count(keep)
    protected = _protected_ids(protect_ids)
    result = {'enabled': bool(keep), 'keep': keep, 'planned': 0, 'eligible': 0,
              'recycled': 0, 'skipped': 0, 'unfinished': None,
              'remaining_completed': None, 'error': None}
    with _root_lock(store):
        candidates = []
        try:
            candidates = plan_completed(store, keep, protected)
            result['planned'] = len(candidates)
            eligible = []
            for record in candidates:
                # A user can reopen or reclassify an item after planning.
                try:
                    fresh = store.load(record.id)
                except FileNotFoundError:
                    continue
                if eligible_for_retention(fresh) and fresh.id not in protected:
                    eligible.append(fresh)
            result['eligible'] = len(eligible)
            result['skipped'] = len(candidates)-len(eligible)
            candidates = eligible
            confirmed = _recycle(store, candidates) if candidates else 0
            # A Shell receipt and an absent source must agree.
            result['recycled'] = min(confirmed, sum(not record.folder.exists() for record in candidates))
            still_eligible = []
            for record in candidates:
                try:
                    if eligible_for_retention(store.load(record.id)):
                        still_eligible.append(record.id)
                except FileNotFoundError:
                    pass
            if still_eligible:
                result['error'] = 'Some eligible backups remain in Recovery.'
            _summary(store, result)
        except Exception as exc:
            # Preserve receipts for earlier items if a later item failed.
            if isinstance(exc, RecycleError):
                result['recycled'] = min(exc.confirmed, sum(not record.folder.exists() for record in candidates))
            result['error'] = f'Rolling backup cleanup did not finish ({type(exc).__name__}). Remaining backups were kept.'
            try:
                _summary(store, result)
            except Exception:
                pass
    return result
