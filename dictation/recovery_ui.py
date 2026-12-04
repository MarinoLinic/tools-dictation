"""Explicit recovery, export and Recycle Bin controls for local dictation backups."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import threading
import uuid
import wave

from PySide6.QtCore import (QAbstractTableModel, QEasingCurve, QItemSelectionModel, QModelIndex, QObject,
    QPropertyAnimation, QSignalBlocker, Signal, Qt, QUrl)
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFileDialog,
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QTreeView, QVBoxLayout)

from . import theme
from .brand import app_icon, mark
from .config import DEFAULT_BACKUP_COUNT
from .retention import RecycleError, eligible_for_retention
from .audio import SAMPLE_WIDTH, pcm_file_to_wav, saved_pcm_format


SOFT_BUDGET_BYTES = 512 * 1024 * 1024
_STATE_LABELS = {
    'recording': 'Recording / interrupted', 'recovered': 'Recovered',
    'saved': 'Saved', 'transcribing': 'Transcribing / interrupted',
    'transcribed': 'Transcript saved', 'cleaning': 'Editing / interrupted',
    'cleaned': 'Edited transcript saved', 'ready': 'Ready',
    'failed': 'Needs recovery', 'error': 'Needs recovery',
    'capture_error': 'Capture interrupted', 'transcription_failed': 'Transcription failed',
    'processing_failed': 'Needs recovery', 'insertion_failed': 'Insertion failed',
    'awaiting_key': 'Waiting for API key',
    'cancelled': 'Cancelled / saved', 'paused': 'Paused',
    'partial': 'Partly inserted', 'partial_insertion': 'Partly inserted',
    'insertion_interrupted': 'Insertion interrupted',
    'awaiting_confirmation': 'Awaiting confirmation',
    'completed': 'Done', 'inserted': 'Done', 'copied': 'Done',
    'discarded': 'Done', 'resolved': 'Done',
}


def _safe_record_folder(store, record):
    folder = Path(record.folder)
    root = Path(store.root).resolve()
    if folder.is_symlink() or folder.is_junction() or folder.resolve().parent != root:
        raise ValueError('A backup must be a direct, ordinary folder inside the recovery folder.')
    if not folder.is_dir():
        raise ValueError('The selected backup folder is unavailable.')
    return folder.resolve()


def _backup_sizes(folder):
    total = audio = 0
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
                        if current == folder and entry.name.casefold() == 'audio.pcm':
                            audio = info.st_size
        except OSError:
            if current == folder:
                raise
    return total, audio


def _folder_bytes(folder):
    return _backup_sizes(folder)[0]


def _date(record):
    try:
        value = datetime.fromisoformat(record.metadata.get('created_at', '').replace('Z', '+00:00'))
        return value.astimezone().strftime('%d %b %Y  %H:%M')
    except (ValueError, TypeError, OverflowError):
        return datetime.fromtimestamp(record.folder.stat().st_mtime).strftime('%d %b %Y  %H:%M')


def _audio_bytes(record):
    path = Path(record.pcm_path)
    if path.is_symlink() or path.resolve().parent != Path(record.folder).resolve():
        raise ValueError('The saved audio is outside its backup folder.')
    return path.stat().st_size if path.exists() else 0


def completed_backups(store):
    """Fresh completion metadata and strict containment precede every cleanup."""
    result = []
    for listed in store.list_records():
        record = store.load(listed.id)
        if record.completed:
            _safe_record_folder(store, record)
            result.append(record)
    return result


def _recycle_command(store, records, *, mode='completed', protected_ids=()):
    root = Path(store.root).resolve()
    paths = []
    for record in records:
        if record.id in protected_ids:
            continue
        try:
            fresh = store.load(record.id)
        except FileNotFoundError:
            continue
        if mode == 'completed' and not fresh.completed:
            continue
        if mode == 'rolling' and not eligible_for_retention(fresh):
            continue
        paths.append(str(_safe_record_folder(store, fresh)))
    if not paths:
        return [], b'', 0
    # Transmit the plan over stdin so large selections do not exceed Windows'
    # command-line limit. The shell validates every path before any move.
    payload = base64.b64encode(json.dumps({'root': str(root), 'paths': paths, 'mode': mode}).encode('utf-8'))
    script = Path(__file__).resolve().parents[1] / 'scripts' / 'recycle_backups.ps1'
    return ['powershell.exe', '-NoProfile', '-NoLogo', '-STA', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-WindowStyle', 'Hidden', '-File', str(script)], payload, len(paths)


def recycle_backups(store, records, *, mode='completed', protected_ids=()):
    command, payload, _ = _recycle_command(store, records, mode=mode, protected_ids=protected_ids)
    if not command:
        return 0
    result = subprocess.run(command, input=payload, capture_output=True, timeout=90,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    output = result.stdout.strip()
    confirmed = int(output) if output.isdigit() else 0
    if result.returncode or not output.isdigit():
        raise RecycleError('Windows did not confirm the complete recycle operation.', confirmed)
    return confirmed


def recycle_completed(store, records):
    return recycle_backups(store, records)

def export_audio(store, record, destination):
    """Publish a new complete WAV, without overwriting a user-selected file."""
    _safe_record_folder(store, record)
    sample_rate, channels = saved_pcm_format(record.pcm_path)
    frames = _audio_bytes(record) // (SAMPLE_WIDTH * channels)
    if not frames:
        raise ValueError('This backup has no saved audio.')
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError('Choose a new filename; existing files are not replaced.')
    temporary = destination.with_name('.'+destination.name+'.'+uuid.uuid4().hex+'.tmp')
    with temporary.open('xb') as stream:
        with wave.open(stream, 'wb') as writer:
            writer.setnchannels(channels)
            writer.setsampwidth(SAMPLE_WIDTH)
            writer.setframerate(sample_rate)
            writer.setnframes(frames)
            # Bounded one-minute conversions avoid loading an hour into RAM.
            for offset in range(0, frames, sample_rate * 60):
                data = pcm_file_to_wav(record.pcm_path, offset_frames=offset,
                                       max_frames=min(sample_rate*60, frames-offset),
                                       sample_rate=sample_rate, channels=channels)
                with wave.open(io.BytesIO(data), 'rb') as reader:
                    writer.writeframesraw(reader.readframes(reader.getnframes()))
        stream.flush()
        os.fsync(stream.fileno())
    # Windows rename is atomic and fails if the destination appeared meanwhile.
    # A failed publication leaves the complete temporary WAV recoverable.
    os.rename(temporary, destination)
    return destination


@dataclass(frozen=True, slots=True)
class BackupRow:
    identifier: str
    date: str
    state: str
    seconds: int
    has_audio: bool
    size: int
    completed: bool

    @property
    def duration(self):
        if not self.has_audio:
            return '—'
        if not self.seconds:
            return '<1 s'
        return f'{self.seconds//60}:{self.seconds%60:02d}'

    @property
    def status(self):
        return _STATE_LABELS.get(self.state, 'Needs review')

    @property
    def storage(self):
        if not self.size:
            return '0 B'
        if self.size < 1024:
            return f'{self.size} B'
        if self.size < 1024 * 1024:
            return f'{self.size/1024:.0f} KB'
        return f'{self.size/(1024*1024):.1f} MB'


class BackupModel(QAbstractTableModel):
    """Metadata rows with native viewport painting and stable record identities."""
    columns = ('Recorded', 'Status', 'Audio', 'Size')

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()
        self.indices = {}

    def replace_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.indices = {row.identifier: i for i, row in enumerate(rows)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return (row.date, row.status, row.duration, row.storage)[index.column()]
        if role == Qt.ItemDataRole.UserRole:
            return row.identifier


class _ScanResult(QObject):
    ready = Signal(object, bool)
    recycled = Signal(object, object, bool)


def _scan_backups(store, cancelled, signal):
    """Walk only metadata and file sizes. Opening or copying reads the transcript."""
    rows = []
    failed = False
    try:
        for record in store.list_records(cancelled=cancelled):
            if cancelled.is_set():
                return
            try:
                total, audio = _backup_sizes(record.folder)
                seconds = 0
                if audio:
                    try:
                        sample_rate, channels = saved_pcm_format(record.pcm_path)
                        seconds = audio // (SAMPLE_WIDTH * channels * sample_rate)
                    except (OSError, ValueError):
                        failed = True
                rows.append(BackupRow(record.id, _date(record), record.state,
                                      seconds, bool(audio), total, record.completed))
            except OSError:
                # A completed-only recycler can move a folder during enumeration.
                if record.folder.exists():
                    failed = True
            except ValueError:
                failed = True
    except (OSError, ValueError):
        failed = True
    if not cancelled.is_set():
        try:
            signal.ready.emit(tuple(rows), failed)
        except RuntimeError:
            pass  # The owning dialog closed and its Qt object was disposed.


class RecoveryDialog(QDialog):
    def __init__(self, parent, store, on_open, busy=False, on_completed=None,
                 keep_completed=DEFAULT_BACKUP_COUNT, protected_ids=None):
        super().__init__(parent)
        self.store, self.on_open, self.busy = store, on_open, busy
        self.on_completed = on_completed
        self.keep_completed = keep_completed
        self.protected_ids = protected_ids or tuple
        self.recycling = False
        self._rows = ()
        self._scope = 'all'
        self._selected_id = None
        self._completed_count = 0
        self._scan_cancel = None
        self._scan_again = False
        self.selection_animation = None
        self.selection_effect = None
        self._scan_result = _ScanResult(self)
        self._scan_result.ready.connect(self._apply_snapshot, Qt.ConnectionType.QueuedConnection)
        self._scan_result.recycled.connect(self._recycle_finished, Qt.ConnectionType.QueuedConnection)
        self.finished.connect(self._cancel_scan)
        self.setWindowTitle('Saved dictations')
        self.resize(725, 605)
        self.setMinimumSize(565, 515)
        box = QVBoxLayout(self)
        box.setContentsMargins(23, 18, 23, 17)
        box.setSpacing(10)
        self.setWindowIcon(app_icon())
        header = QHBoxLayout()
        header.setSpacing(11)
        header.addWidget(mark(34))
        title = QLabel('Saved dictations')
        title.setObjectName('title')
        header.addWidget(title, 1)
        box.addLayout(header)
        self.summary = QLabel('Reading backup metadata…')
        self.summary.setObjectName('muted')
        self.summary.setWordWrap(True)
        box.addWidget(self.summary)

        options = QHBoxLayout()
        options.setSpacing(6)
        self.filter_group = QButtonGroup(self)
        self.filters = {}
        for key, label in (('all', 'All backups'), ('unfinished', 'Unfinished'), ('done', 'Done')):
            control = self._button(label, lambda checked, scope=key: self._filter(scope), options)
            control.setObjectName('recoveryFilter')
            control.setCheckable(True)
            self.filter_group.addButton(control)
            self.filters[key] = control
        self.filters['all'].setChecked(True)
        options.addStretch()
        self._button('Refresh', self.refresh, options).setObjectName('quiet')
        box.addLayout(options)

        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setObjectName('warning')
        self.warning.hide()
        box.addWidget(self.warning)
        self.list = QTreeView()
        self.list.setObjectName('recoveryList')
        self.list.setAccessibleName('Saved dictations')
        self.model = BackupModel(self.list)
        self.list.setModel(self.model)
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setSelectionBehavior(QTreeView.SelectionBehavior.SelectRows)
        self.list.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self.list.selectionModel().selectionChanged.connect(self._selection_changed)
        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self.recycle_selected)
        header = self.list.header()
        header.setStretchLastSection(False)
        for column, width in ((0, 155), (2, 67), (3, 87)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(column, width)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.list.selectionModel().currentChanged.connect(self._selection_changed)
        self.list.activated.connect(lambda *_: self.open_selected())
        box.addWidget(self.list, 1)
        self.empty = QLabel()
        self.empty.setObjectName('muted')
        box.addWidget(self.empty)

        detail = QFrame()
        detail.setObjectName('card')
        detail_box = QVBoxLayout(detail)
        detail_box.setContentsMargins(14, 10, 14, 12)
        detail_box.setSpacing(6)
        self.selection = QLabel('Choose a backup')
        self.selection.setObjectName('sectionTitle')
        self.selection.setWordWrap(True)
        detail_box.addWidget(self.selection)
        row = QHBoxLayout()
        self.open_button = self._button('Restore', self.open_selected, row)
        self.open_button.setObjectName('primary')
        self.copy_button = self._button('Copy text', self.copy_selected, row)
        self.export_button = self._button('Export audio', self.export_selected, row)
        self.done_button = self._button('Mark done', self.mark_done, row)
        row.addStretch()
        detail_box.addLayout(row)
        box.addWidget(detail)

        self.status = QLabel()
        self.status.setObjectName('status')
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(22)
        box.addWidget(self.status)
        bottom = QHBoxLayout()
        self._button('Open folder', self.open_folder, bottom).setToolTip(
            'Open the local recovery folder in File Explorer.')
        self.clean_button = self._button('Clean completed…', self.clean_completed, bottom)
        self.clean_button.setObjectName('quiet')
        self.clean_button.setToolTip('Review completed backups before moving them to the Recycle Bin.')
        self.recycle_button = self._button('Recycle selected', self.recycle_selected, bottom)
        self.recycle_button.setToolTip('Move selected backups to the Windows Recycle Bin (Delete). Use Ctrl+A to select this view.')
        bottom.addStretch()
        self._button('Close', self.reject, bottom)
        box.addLayout(bottom)
        self.refresh()

    def _button(self, text, action, row):
        control = QPushButton(text)
        control.setAutoDefault(False)
        control.setCursor(Qt.CursorShape.PointingHandCursor)
        control.clicked.connect(action)
        row.addWidget(control)
        return control

    def _selected_ids(self):
        return tuple(index.data(Qt.ItemDataRole.UserRole)
                     for index in self.list.selectionModel().selectedRows())

    def _selected_row(self):
        identifiers = self._selected_ids()
        if len(identifiers) == 1:
            return self.model.rows[self.model.indices[identifiers[0]]]
        return None

    def select_record(self, identifier):
        position = self.model.indices.get(identifier)
        if position is None:
            return False
        index = self.model.index(position, 0)
        flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
        self.list.selectionModel().setCurrentIndex(index, flags)
        self.list.scrollTo(index)
        return True

    def selected(self):
        row = self._selected_row()
        if row is None:
            return None
        record = self.store.load(row.identifier)
        _safe_record_folder(self.store, record)
        return record

    def _cancel_scan(self, *_):
        if self._scan_cancel is not None:
            self._scan_cancel.set()
            self._scan_again = False
        if self.selection_animation is not None:
            self.selection_animation.stop()
            self.selection_effect.setEnabled(False)

    def refresh(self):
        if self._scan_cancel is not None:
            self._scan_again = True
            return
        self._scan_cancel = threading.Event()
        self._buttons()
        self.empty.setText('Reading backup metadata…')
        self.empty.setVisible(not self.model.rows)
        threading.Thread(target=_scan_backups, name='dictation-recovery-summary', daemon=True,
                         args=(self.store, self._scan_cancel, self._scan_result)).start()

    def _apply_snapshot(self, rows, failed):
        if self._scan_cancel is None or self._scan_cancel.is_set():
            return
        self._scan_cancel = None
        self._rows = rows
        total = sum(row.size for row in rows)
        self._completed_count = sum(row.completed for row in rows)
        policy = (f'Keep {self.keep_completed} recent saved backups + protected work'
                  if self.keep_completed else 'Automatic cleanup off')
        count = '1 backup' if len(rows) == 1 else f'{len(rows)} backups'
        self.summary.setText(f'{count} · {self._completed_count} marked Done · {total/(1024*1024):.1f} MB\n{policy}')
        warning = ('Some backup files are unavailable. Refresh to check again.' if failed else
                   'Above the 512 MB storage target. Clean completed backups to free space.' if total > SOFT_BUDGET_BYTES else '')
        self.warning.setText(warning)
        self.warning.setVisible(bool(warning))
        self._filter(self._scope)
        if self._scan_again:
            self._scan_again = False
            self.refresh()

    def _filter(self, scope):
        self._scope = scope
        rows = self._rows if scope == 'all' else tuple(
            row for row in self._rows if row.completed == (scope == 'done'))
        previous = self._selected_ids()
        selection = self.list.selectionModel()
        with QSignalBlocker(selection):
            self.model.replace_rows(rows)
            visible = [identifier for identifier in previous if identifier in self.model.indices]
            if visible:
                self.select_record(visible[0])
                for identifier in visible[1:]:
                    index = self.model.index(self.model.indices[identifier], 0)
                    selection.select(index, QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            elif rows:
                self.list.setCurrentIndex(self.model.index(0, 0))
        if self._scan_cancel is not None:
            self.empty.setText('Reading backup metadata…')
        elif scope == 'all':
            self.empty.setText('No saved dictations.')
        else:
            self.empty.setText('No backups in this view.')
        self.empty.setVisible(not rows)
        self._selection_changed()

    def _selection_changed(self, *_):
        row = self._selected_row()
        previous = self._selected_id
        self._selected_id = row.identifier if row else None
        if row is None:
            count = len(self._selected_ids())
            self.selection.setText(f'{count} backups selected' if count else 'Choose a backup')
        else:
            audio = 'No saved audio' if not row.has_audio else f'{row.duration} audio'
            self.selection.setText(f'{row.status} · {audio} · {row.storage}')
        if previous and row and previous != row.identifier and self.isVisible():
            self._selection_transition()
        self._buttons()

    def _selection_transition(self):
        if not theme.allows_motion():
            if self.selection_animation is not None:
                self.selection_animation.stop()
                self.selection_effect.setEnabled(False)
            return
        if self.selection_animation is None:
            self.selection_effect = QGraphicsOpacityEffect(self.selection)
            self.selection.setGraphicsEffect(self.selection_effect)
            self.selection_effect.setEnabled(False)
            self.selection_animation = QPropertyAnimation(self.selection_effect, b'opacity', self)
            self.selection_animation.setDuration(140)
            self.selection_animation.setEndValue(1.0)
            self.selection_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.selection_animation.finished.connect(lambda: self.selection_effect.setEnabled(False))
        start = self.selection_effect.opacity() if self.selection_effect.isEnabled() else 0.72
        self.selection_animation.stop()
        self.selection_effect.setEnabled(True)
        self.selection_animation.setStartValue(start)
        self.selection_animation.start()

    def _buttons(self):
        row = self._selected_row()
        can_mutate = not self.busy and not self.recycling and self._scan_cancel is None
        self.open_button.setEnabled(row is not None and can_mutate)
        self.copy_button.setEnabled(row is not None and not self.recycling)
        self.export_button.setEnabled(row is not None and row.has_audio and can_mutate)
        self.done_button.setEnabled(row is not None and not row.completed and can_mutate)
        self.clean_button.setEnabled(bool(self._completed_count) and can_mutate)
        self.recycle_button.setEnabled(bool(self._selected_ids()) and can_mutate)

    def open_selected(self):
        if not self.open_button.isEnabled():
            return
        try:
            record = self.selected()
            if record:
                self.accept()
                self.on_open(record)
        except Exception:
            QMessageBox.warning(self, 'Open backup', 'Could not open the selected backup. Its files have been kept.')

    def copy_selected(self):
        try:
            record = self.selected()
            text = record.available_text() if record else ''
            if not text:
                self.status.setText('No transcript is saved yet. Open the backup to retry its audio.')
                return
            QApplication.clipboard().setText(text)
            self.status.setText('Copied. Backup files and completion status are unchanged.')
        except Exception:
            QMessageBox.warning(self, 'Copy transcript', 'Could not read the transcript. Its files have been kept.')

    def export_selected(self):
        if self.busy:
            return
        try:
            record = self.selected()
            if record is None:
                return
            if not _audio_bytes(record):
                self.status.setText('This backup has no saved audio.')
                return
            default = Path.home()/'agent-files/files'/f'dictation-{record.id}.wav'
            filename, _ = QFileDialog.getSaveFileName(self, 'Export saved audio', str(default), 'WAV audio (*.wav)')
            if not filename:
                return
            result = export_audio(self.store, record, filename)
            self.status.setText('Audio exported to '+str(result))
        except Exception:
            QMessageBox.warning(self, 'Export audio', 'Could not export audio. The original backup is kept; choose a new filename and check folder access.')

    def mark_done(self):
        if self.busy:
            return
        try:
            record = self.selected()
            if record:
                record.mark_completed('confirmed')
                self.refresh()
                self.status.setText('Marked done. Recent backups are kept; older completed items can move to the Recycle Bin.')
                if self.on_completed is not None:
                    try:
                        self.on_completed()
                    except Exception:
                        self.status.setText('Marked done. Automatic cleanup could not start; the backup is retained.')
        except Exception:
            QMessageBox.warning(self, 'Mark done', 'Could not update this backup. Its files have been kept.')

    def reject(self):
        if not self.recycling:
            super().reject()

    def closeEvent(self, event):
        if self.recycling:
            event.ignore()
        else:
            super().closeEvent(event)

    def recycle_selected(self):
        if not self.recycle_button.isEnabled():
            return
        identifiers = self._selected_ids()
        protected = frozenset(self.protected_ids())
        candidates = tuple(identifier for identifier in identifiers if identifier not in protected)
        if not candidates:
            self.status.setText('Open or active backups were kept.')
            return
        self.recycling = True
        self.status.setText('Moving selected backups to the Recycle Bin…')
        self._buttons()
        store = self.store
        signal = self._scan_result

        def work():
            moved = 0
            failed = False
            records = []
            try:
                for identifier in candidates:
                    try:
                        records.append(store.load(identifier))
                    except FileNotFoundError:
                        continue
                moved = recycle_backups(store, records, mode='selected', protected_ids=protected)
            except RecycleError as exc:
                moved = exc.confirmed
                failed = True
            except (OSError, ValueError, subprocess.SubprocessError):
                failed = True
            finally:
                signal.recycled.emit(moved, len(identifiers) - len(candidates), failed or moved != len(records))

        threading.Thread(target=work, name='dictation-recycle-selection', daemon=True).start()

    def _recycle_finished(self, moved, protected_count, failed):
        self.recycling = False
        message = f'Moved {moved} backups to the Recycle Bin.'
        if protected_count:
            message += f' Kept {protected_count} open or active.'
        if failed:
            message += ' Windows did not confirm all requested moves. Check Recovery and the Recycle Bin.'
        self.status.setText(message)
        self.refresh()

    def open_folder(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.root.resolve())))

    def clean_completed(self):
        if self.busy:
            return
        try:
            records = completed_backups(self.store)
            if not records:
                self.refresh()
                return
            size = sum(_folder_bytes(record.folder) for record in records)
            answer = QMessageBox.question(self, 'Clean completed backups',
                f'Move {len(records)} completed backups ({size/(1024*1024):.1f} MB) to the Recycle Bin?\n\nUnfinished recordings will be kept.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                self.status.setText('Cleanup cancelled. All backups kept.')
                return
            count = recycle_completed(self.store, records)
            self.refresh()
            self.status.setText(f'Moved {count} completed backups to the Recycle Bin.')
        except Exception:
            try:
                self.refresh()
            except Exception:
                pass
            QMessageBox.warning(self, 'Clean backups', 'Cleanup did not finish. Unfinished backups were not selected; check the recovery folder and Recycle Bin.')
