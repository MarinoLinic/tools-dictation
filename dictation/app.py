"""DPI-aware Qt controls; capture, focus and network services own their threads."""
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize, QRectF, QPointF
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPalette
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QPlainTextEdit, QFrame, QDialog, QFormLayout,
    QComboBox, QLineEdit, QCheckBox, QDialogButtonBox, QMessageBox, QProgressBar, QTabWidget,
    QScrollArea, QLayout)

from . import config, native, theme
from .audio import AudioRecorder, CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH, enumerate_devices
from .api import Transcriber
from .brand import app_icon, mark
from .cleanup import TextCleaner, DEFAULT_PROMPT, POST_PROMPT
from .recovery import RecoveryStore
from .pipeline import TranscriptionPipeline, PipelineError, CleanupFailure
from .recovery_ui import RecoveryDialog
from .retention import prune_completed
from .indicator import RecordingIndicator

STYLE = theme.stylesheet('light')  # Compatibility for old isolated review fixtures.


def microphone_icon(size=64, color='#3468cf'):
    """Paint multiple device pixel ratios for crisp window/taskbar/toolbar icons."""
    icon = QIcon()
    for scale in (1, 1.5, 2, 3):
        pixmap = QPixmap(int(size*scale), int(size*scale))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size/64, size/64)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(23, 10, 18, 30), 9, 9)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(color), 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(QRectF(16, 19, 32, 29), 180*16, 180*16)
        painter.drawLine(32, 48, 32, 55)
        painter.drawLine(24, 55, 40, 55)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def label(text='', name=None):
    result = QLabel(text)
    if name:
        result.setObjectName(name)
    result.setWordWrap(True)
    return result


def button(text, action, name=None):
    result = QPushButton(text)
    if name:
        result.setObjectName(name)
    result.clicked.connect(action)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    return result


class Choice(QComboBox):
    """Vector dropdown indicator, independent of native theme and SVG plugins."""
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Text), 1.6, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        x, y = self.width()-16, self.height()/2
        painter.drawLine(QPointF(x-4, y-2), QPointF(x, y+2))
        painter.drawLine(QPointF(x, y+2), QPointF(x+4, y-2))
        painter.end()


class DictationApp(QMainWindow):
    def __init__(self, folder=None, credential_target='Marino.ToolsDictation.OpenAI', instance=None, recovery_root=None):
        super().__init__()
        self.folder, self.credential_target, self.instance = folder, credential_target, instance
        self.settings = config.load(folder)
        try:
            native.parse_shortcut(self.settings.shortcut)
        except ValueError:
            self.settings.shortcut = config.Settings().shortcut
        self.events = queue.Queue()
        self._active_jobs = set()
        self._retention_running = False
        self._retention_again = False
        self._quit_after_retention = False
        self.service = native.WindowsService(self.events, self.settings.shortcut)
        self.state = 'ready'
        self.recorder = self.target = self.last_audio = self.cancel_event = None
        self._follow_focus = False
        self._pending_insert = False
        self.clipboard_paste = None
        self._shell_hwnd = None
        self._shell_timer = QTimer(self)
        self._shell_timer.setSingleShot(True)
        self._shell_timer.timeout.connect(self._configure_taskbar)
        self.generation = 0
        self.closed = False
        self.expires_at = None
        self.recovery = RecoveryStore(recovery_root or (Path(folder)/'recovery' if folder else None))
        self.current_record = None
        self.partial_units = 0
        self.progress_uncertain = False
        self.insertion_blocked = False
        self.preview_protected = False
        self._draft_save_failed = False
        self._credential_checked = 0
        self.key_ready = native.credential_exists(self.credential_target)
        self.setWindowTitle('Dictation')
        self.setWindowIcon(app_icon())
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(530, min(740, max(480, available.height()-64)))
        self.setMinimumSize(470, 480)
        self._build()
        self._overlay()
        self._caption_filter = theme.caption_filter(QApplication.instance())
        QApplication.instance().styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        self.apply_theme()
        self.service.start()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)
        self._buttons()
        QTimer.singleShot(0, self._restore_latest)
        QTimer.singleShot(0, self._schedule_retention)

    def _build(self):
        body = QWidget()
        body.setObjectName('contentBody')
        self.content_scroll = QScrollArea()
        self.content_scroll.setObjectName('contentScroll')
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setWidget(body)
        self.setCentralWidget(self.content_scroll)
        layout = QVBoxLayout(body)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(28, 26, 28, 22)
        layout.setSpacing(18)
        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(mark(43))
        header.addWidget(label('Dictation', 'wordmark'))
        header.addStretch()
        self.settings_button = button('Settings', self.settings_dialog, 'quiet')
        header.addWidget(self.settings_button)
        layout.addLayout(header)
        self.status = label('Ready' if self.key_ready else 'Add your OpenAI API key in Settings.', 'status')
        layout.addWidget(self.status)
        controls = QFrame()
        controls.setObjectName('capturePanel')
        control_layout = QVBoxLayout(controls)
        control_layout.setContentsMargins(20, 20, 20, 18)
        control_layout.setSpacing(12)
        row = QHBoxLayout()
        self.record_button = button('Record', lambda: self.toggle(), 'record')
        self.record_button.setIcon(microphone_icon(24, theme.STRIP['button_text']))
        self.record_button.setIconSize(QSize(24, 24))
        self.record_button.setMinimumHeight(54)
        row.addWidget(self.record_button)
        row.addStretch()
        self.shortcut_label = label(self.settings.shortcut, 'shortcut')
        self.shortcut_label.setFixedHeight(30)
        row.addWidget(self.shortcut_label)
        control_layout.addLayout(row)
        self.destination = label('Focus a text field and use the shortcut to insert there.', 'muted')
        control_layout.addWidget(self.destination)
        cleanup_row = QHBoxLayout()
        self.cleanup_toggle = QCheckBox('AI cleanup')
        self.cleanup_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cleanup_toggle.setChecked(self.settings.cleanup_enabled)
        self.cleanup_toggle.setToolTip('Lightly edit subsequent transcripts before insertion. Uses an additional API request.')
        self.cleanup_toggle.toggled.connect(self._set_cleanup_enabled)
        cleanup_row.addWidget(self.cleanup_toggle)
        cleanup_row.addStretch()
        self.cleanup_mode_selector = Choice()
        self.cleanup_mode_selector.setObjectName('cleanupModeSelector')
        self.cleanup_mode_selector.addItem('Light edit', 'light')
        self.cleanup_mode_selector.addItem('Shape into a post', 'post')
        self.cleanup_mode_selector.setCurrentIndex(max(0, self.cleanup_mode_selector.findData(self.settings.cleanup_mode)))
        self.cleanup_mode_selector.setMaximumWidth(220)
        self.cleanup_mode_selector.currentIndexChanged.connect(self._set_cleanup_mode)
        cleanup_row.addWidget(self.cleanup_mode_selector)
        control_layout.addLayout(cleanup_row)
        self.cleanup_model_label = label('', 'muted')
        control_layout.addWidget(self.cleanup_model_label)
        self._cleanup_labels()
        self.cancel_button = button('Cancel recording', self.cancel, 'quiet')
        self.cancel_button.hide()
        control_layout.addWidget(self.cancel_button)
        layout.addWidget(controls)
        card = QFrame()
        card.setObjectName('card')
        preview_layout = QVBoxLayout(card)
        preview_layout.setContentsMargins(18, 14, 18, 16)
        top = QHBoxLayout()
        title = label('Transcript', 'panelHeading')
        top.addWidget(title)
        top.addStretch()
        self.clear_button = button('Dismiss', self.clear_preview, 'quiet')
        self.clear_button.setToolTip('Hide this preview. Saved audio and text remain in Recovery.')
        top.addWidget(self.clear_button)
        preview_layout.addLayout(top)
        self.transcript = QPlainTextEdit()
        self.transcript.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript.setPlaceholderText('Your transcript appears here when it needs review.')
        self.transcript.setMinimumHeight(110)
        self.transcript.setUndoRedoEnabled(False)
        self.transcript.textChanged.connect(self._edited)
        preview_layout.addWidget(self.transcript, 1)
        actions = QHBoxLayout()
        self.insert_button = button('Insert', lambda: self.insert(), 'primary')
        self.copy_button = button('Copy', self.copy)
        self.retry_button = button('Retry', self.retry, 'quiet')
        actions.addWidget(self.insert_button)
        actions.addWidget(self.copy_button)
        self.remaining_button = button('Copy rest', self.copy_remaining)
        actions.addWidget(self.remaining_button)
        self.done_button = button('Done', self.complete_current, 'quiet')
        actions.addWidget(self.done_button)
        actions.addStretch()
        preview_layout.addLayout(actions)
        retries = QHBoxLayout()
        self.retry_button.setText('Retry audio')
        retries.addWidget(self.retry_button)
        self.cleanup_retry_button = button('Apply edit', self.retry_cleanup, 'quiet')
        retries.addWidget(self.cleanup_retry_button)
        retries.addStretch()
        preview_layout.addLayout(retries)
        layout.addWidget(card, 1)
        self.result_hint = label('Audio and text are saved locally. Open Recovery to restore them.', 'muted')
        layout.addWidget(self.result_hint)
        footer = QHBoxLayout()
        self.model_label = label(self.settings.model, 'muted')
        footer.addWidget(self.model_label)
        footer.addStretch()
        self.recovery_button = button('Recovery', self.recovery_dialog, 'quiet')
        footer.addWidget(self.recovery_button)
        self.key_button = button('API key', self.key_dialog, 'quiet')
        footer.addWidget(self.key_button)
        footer.addWidget(button('Quit', self.quit, 'quiet'))
        layout.addLayout(footer)

    def _overlay(self):
        self.overlay = RecordingIndicator(self.stop, self.cancel)
        self.overlay_text = self.overlay.text
        self.meter = self.overlay.meter

    def apply_theme(self):
        self.resolved_theme = theme.apply(QApplication.instance(), getattr(self.settings, 'theme', 'system'))
        self.setStyleSheet('')
        self.overlay.setStyleSheet('')
        for window in (self, self.overlay, *self.findChildren(QDialog)):
            theme.native_caption(window, self.resolved_theme == 'dark')
        self.update()

    def set_theme(self, mode, persist=True):
        if mode not in theme.MODES:
            raise ValueError('Choose System, Light or Dark appearance.')
        self.settings.theme = mode
        if persist:
            config.save(self.settings, self.folder)
        self.apply_theme()

    def _system_theme_changed(self, *_):
        if getattr(self.settings, 'theme', 'system') == 'system':
            self.apply_theme()

    def _buttons(self):
        stopping = self.recorder is not None and not self.recorder.finished and self.state != 'recording'
        self._controls_stopping = stopping
        busy = self.state in ('recording', 'transcribing', 'cleaning') or stopping
        self.record_button.setText('Stop' if self.state == 'recording' else 'Record')
        name = 'stop' if self.state == 'recording' else 'record'
        if self.record_button.objectName() != name:
            self.record_button.setObjectName(name)
            self.record_button.style().unpolish(self.record_button)
            self.record_button.style().polish(self.record_button)
        self.record_button.setEnabled(not stopping and self.state not in ('transcribing', 'cleaning') and self.key_ready)
        self.cancel_button.setVisible(busy)
        self.cancel_button.setText('Cancel request' if self.state in ('transcribing', 'cleaning') else 'Cancel recording')
        self.cleanup_toggle.setEnabled(not busy)
        self.cleanup_mode_selector.setEnabled(not busy)
        self.key_button.setEnabled(not busy)
        self.settings_button.setEnabled(not busy and not self._retention_running)
        has_text = bool(self.text().strip())
        self.insert_button.setEnabled(has_text and self.target is not None and not busy and not self.insertion_blocked)
        self.copy_button.setEnabled(has_text and not busy)
        self.clear_button.setEnabled(not busy and self.current_record is not None)
        has_audio = bool(self.current_record and self.current_record.pcm_path.exists() and self.current_record.pcm_path.stat().st_size)
        self.retry_button.setVisible(has_audio and not busy)
        complete_raw = bool(self.current_record and self.current_record.metadata.get('completed_parts', 0) >= self.current_record.metadata.get('total_parts', 0))
        self.cleanup_retry_button.setVisible(bool(self.current_record and (self.current_record.folder/'raw.txt').exists()) and complete_raw and not busy)
        self.remaining_button.setVisible(bool(self.partial_units) and not busy)
        self.remaining_button.setEnabled(not self.progress_uncertain)
        self.done_button.setEnabled(self.current_record is not None and not busy)
        self.recovery_button.setEnabled(not busy)
        self.transcript.setReadOnly(busy)
        recovery = getattr(self, '_recovery_dialog', None)
        if recovery is not None:
            recovery_busy = busy or bool(self._active_jobs) or self._retention_running
            if recovery.busy != recovery_busy:
                recovery.busy = recovery_busy
                recovery._buttons()

    def closeEvent(self, event):
        if self.closed:
            event.accept()
        else:
            event.ignore()
            self.hide()

    def show(self):
        super().show()
        self.raise_()
        self.activateWindow()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == 'windows':
            # Qt finishes native window creation after showEvent returns.
            self._shell_timer.start(0)

    def _configure_taskbar(self):
        if self.closed:
            return
        from .shell import configure_window
        try:
            self._shell_hwnd = int(self.winId())
            configure_window(self._shell_hwnd)
        except Exception:
            self.status.setText('Run Setup.cmd to refresh the taskbar launcher.')

    def hide(self):
        if self.state not in ('recording', 'transcribing', 'cleaning'):
            if not self.clear_preview():
                return
        super().hide()

    def text(self):
        return self.transcript.toPlainText()

    def _ensure_record(self):
        if self.current_record is None:
            selected = config.cleanup_options(self.settings)
            self.current_record = self.recovery.create({
                'model': self.settings.model, 'cleanup_enabled': self.settings.cleanup_enabled,
                'cleanup_mode':selected.cleanup_mode, 'cleanup_model':selected.cleanup_model,
                'cleanup_effort':selected.cleanup_effort})
        return self.current_record

    def _save_draft(self):
        try:
            if self.text():
                record = self._ensure_record()
                if record.completed and record.available_text() != self.text():
                    record.set_state('ready', source_text_kind='draft')
                record.save_text('draft', self.text())
            self._draft_save_failed = False
            return True
        except OSError:
            self._draft_save_failed = True
            self.preview_protected = True
            self.status.setText('Could not save edited text. Keep this window open and Copy it. Existing audio backup is retained.')
            return False

    def _record_state(self, state, **metadata):
        try:
            if self.current_record:
                self.current_record.set_state(state, **metadata)
            return True
        except OSError:
            self.status.setText('Could not update recovery status. Existing audio and text are retained.')
            return False

    def _edited(self):
        self._follow_focus = self._pending_insert = False
        if self._save_draft() and self.current_record:
            self._record_state(self.current_record.state, draft_edited=True)
        if self.partial_units:
            self.progress_uncertain = True
            self.insertion_blocked = True
            self._record_state('partial_insertion', accepted_units=self.partial_units, progress_uncertain=True)
        self.expires_at = time.monotonic()+self.settings.preview_timeout if self.text() else None
        self._buttons()

    def _set_text(self, text):
        self.transcript.blockSignals(True)
        self.transcript.setPlainText(text)
        self.transcript.blockSignals(False)

    def clear_preview(self, message=None):
        if not self._save_draft():
            return False
        self._follow_focus = self._pending_insert = False
        self.current_record = None
        self._set_text('')
        self.last_audio = None
        self.target = None
        self.expires_at = None
        self.partial_units = 0
        self.progress_uncertain = False
        self.insertion_blocked = False
        self.preview_protected = False
        if isinstance(message, str) and message:
            self.status.setText(message)
        self.destination.setText('Focus a text field and use the shortcut to insert there.')
        self._buttons()
        return True

    def _restore_latest(self):
        if self.closed or self.current_record is not None or self.text() or self.state != 'ready':
            return
        for listed in self.recovery.list_records(include_completed=False):
            try:
                record = self.recovery.load(listed.id)
            except (FileNotFoundError, ValueError):
                continue
            if not record.completed:
                self.load_record(record)
                return

    def load_record(self, record):
        if self.state in ('recording', 'transcribing', 'cleaning'):
            return
        if not self.clear_preview():
            return
        self.current_record = record
        self.target = None
        self.partial_units = int(record.metadata.get('accepted_units', 0)) if record.state in ('partial_insertion', 'inserting') else 0
        self.progress_uncertain = bool(record.metadata.get('progress_uncertain', False))
        self.insertion_blocked = record.state in ('partial_insertion', 'inserting', 'awaiting_confirmation')
        if record.state == 'inserting':
            self.progress_uncertain = True
        self._set_text(record.available_text())
        self.preview_protected = True
        self.expires_at = None
        self.status.setText('Saved dictation restored. Copy text or Retry audio; nothing will be inserted automatically.')
        self.result_hint.setText('Audio and text are saved in Recovery. Rolling backups are managed in Settings.')
        self._buttons()

    def recovery_dialog(self):
        if self.state in ('recording', 'transcribing', 'cleaning'):
            return
        existing = getattr(self, '_recovery_dialog', None)
        if existing is not None and existing.isVisible():
            return
        self._save_draft()
        self._recovery_dialog = RecoveryDialog(self, self.recovery, self.load_record,
            busy=bool(self._active_jobs) or self._retention_running, on_completed=self._schedule_retention,
            keep_completed=self.settings.backup_count, protected_ids=self._protected_record_ids)
        dialog = self._recovery_dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        def release_dialog(*_):
            if self._recovery_dialog is dialog:
                self._recovery_dialog = None
        dialog.finished.connect(release_dialog)
        dialog.open()

    def toggle(self, target=None):
        if self._recovery_dialog_recycling():
            return
        if self._quit_after_retention:
            self.status.setText('Finishing backup cleanup before quitting. Recording has not started.')
            return
        if self.state == 'recording':
            self._focus_changed(target)
            self.stop()
            return
        if self.state in ('transcribing', 'cleaning'):
            return
        if self.recorder is not None and not self.recorder.finished:
            self.status.setText('The microphone is still stopping. Saved audio is retained; wait before recording again.')
            return
        if not self.key_ready:
            self.key_dialog()
            return
        if not self.clear_preview():
            return
        self.generation += 1
        try:
            needed = self.settings.recording_minutes * 60 * SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS + 64 * 1024 * 1024
            if self.recovery.free_bytes() < needed:
                raise OSError('Not enough free disk space for the selected recording limit. Free space or choose a shorter limit in Settings.')
            record = self._ensure_record()
            record.set_state('recording')
            self.recorder = AudioRecorder(max_seconds=self.settings.recording_minutes*60,
                                          recovery_path=record.pcm_path)
            self.recorder.start(device_id=self.settings.device_id)
        except Exception as exc:
            if self.recorder is not None and self.recorder.finished:
                self.recorder = None
            self.state = 'error'
            self.preview_protected = True
            self.status.setText(str(exc))
            self.show()
            self._buttons()
            return
        self.target = target if native.same_field(target, target) else None
        self._follow_focus = True
        self.destination.setText('Follows your latest text field')
        self.state = 'recording'
        self.status.setText(f'Recording and saving locally. Limit: {self.settings.recording_minutes} minutes.')
        self.result_hint.setText('Stop transcribes saved audio. Cancel stops capture and keeps the backup.')
        screen = QApplication.screenAt(self.cursor().pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.overlay.begin(self.recorder, area)
        self.service.set_tooltip('Dictation: recording and saving')
        self._buttons()
        self._schedule_retention()

    def stop(self):
        if self.state != 'recording':
            return
        if self._follow_focus:
            self._focus_changed(native.capture_target())
        self.overlay.end()
        try:
            self.recorder.stop(return_audio=False)
            self.current_record.set_state('captured')
        except Exception as exc:
            self.state = 'error'
            self.preview_protected = True
            if self.current_record:
                self._record_state('capture_error', last_error=str(exc))
            self.status.setText('Capture stopped. Saved audio is in Recovery. '+str(exc))
            self.show()
            self._buttons()
            return
        finally:
            if self.recorder is not None and self.recorder.finished:
                self.recorder = None
        self._submit()

    def _submit(self, audio=None, cleanup_only=False):
        if self._quit_after_retention:
            return
        if self.recorder is not None and not self.recorder.finished:
            self.status.setText('The microphone is still saving its final buffers. Wait before retrying.')
            return
        record = self.current_record
        if record is None:
            self.status.setText('Open a saved recording in Recovery first.')
            return
        if not self._save_draft():
            return
        self.partial_units = 0
        self.progress_uncertain = False
        self.insertion_blocked = False
        if not self._record_state('cleaning' if cleanup_only else 'transcribing', accepted_units=0, progress_uncertain=False):
            return
        try:
            key = native.credential_read(self.credential_target)
        except OSError:
            key = None
        if not key:
            self.state = 'error'
            self.key_ready = False
            self.preview_protected = True
            self._record_state('awaiting_key')
            self.status.setText('API key is missing. Audio is saved; add a key, then Retry.')
            self.show()
            self._buttons()
            return
        self.state = 'cleaning' if cleanup_only else 'transcribing'
        self.status.setText('Editing saved transcript…' if cleanup_only else 'Transcribing saved audio…')
        self.service.set_tooltip('Dictation: '+self.state)
        self.generation += 1
        generation = self.generation
        self.cancel_event = threading.Event()
        cancel = self.cancel_event
        settings = replace(self.settings)
        self._active_jobs.add(record.id)
        self._buttons()
        def progress(stage, done, total):
            self.events.put(('job_stage', (generation, stage, done, total)))
        def work():
            try:
                pipeline = TranscriptionPipeline()
                method = pipeline.run_cleanup if cleanup_only else pipeline.run
                text = method(record, key, settings, cancel_event=cancel, progress=progress)
                if not cancel.is_set():
                    self.events.put(('transcript', (generation, text)))
            except Exception as exc:
                original = getattr(exc, 'original_text', '')
                if not original:
                    try:
                        original = record.read_text('raw')
                    except (OSError, UnicodeError):
                        original = ''
                if not cancel.is_set():
                    self.events.put(('job_error', (generation, original, str(exc))))
            finally:
                self.events.put(('job_finished', record.id))
        threading.Thread(target=work, daemon=True, name='dictation-transcription').start()

    def retry(self):
        if self.state not in ('recording', 'transcribing', 'cleaning'):
            self._follow_focus = self._pending_insert = False
            self.target = None
            self._submit()

    def retry_cleanup(self):
        if self.state not in ('recording', 'transcribing', 'cleaning'):
            self._follow_focus = self._pending_insert = False
            self.target = None
            self._submit(cleanup_only=True)

    def cancel(self):
        self._follow_focus = self._pending_insert = False
        busy = self.state in ('recording', 'transcribing', 'cleaning')
        if self.recorder is not None:
            self.recorder.cancel()
            if self.recorder.finished:
                self.recorder = None
        if self.cancel_event is not None:
            self.cancel_event.set()
        self.generation += 1
        self.state = 'ready'
        self.overlay.end()
        self._save_draft()
        if busy and self.current_record:
            self._record_state('cancelled')
        self.target = None
        self.preview_protected = True
        self.status.setText('Stopped. Audio and text are kept in Recovery.')
        self.service.set_tooltip('Dictation')
        self._buttons()

    def _focus_changed(self, current):
        if not self._follow_focus or not native.same_field(current, current):
            return
        if self.state in ('recording', 'transcribing', 'cleaning'):
            self.target = current
            self.destination.setText('Follows your latest text field')
        elif self._pending_insert:
            if self.expires_at is None or time.monotonic() >= self.expires_at:
                self._follow_focus = self._pending_insert = False
                return
            if self.settings.auto_insert and native.same_target_current(current):
                self.target = current
                self.insert(automatic=True)
        self._buttons()

    def _received(self, text, allow_auto=True):
        if not allow_auto:
            self._follow_focus = self._pending_insert = False
        if self._follow_focus:
            self._focus_changed(native.capture_target())
        self.state = 'ready'
        self.last_audio = None
        self._set_text(text)
        self.expires_at = time.monotonic()+self.settings.preview_timeout
        if not self._save_draft():
            self.show()
            self._buttons()
            return
        self.status.setText('Transcript saved')
        self.result_hint.setText('Audio and text are backed up. Check your draft, then Done.')
        self.service.set_tooltip('Dictation')
        self._buttons()
        if (allow_auto and self.settings.auto_insert and self.target and
                not self.insertion_blocked and
                native.same_target_current(self.target)):
            self.insert(automatic=True)
        elif (allow_auto and self.settings.auto_insert and self._follow_focus and
              text.strip() and not self.insertion_blocked):
            self._pending_insert = True
            self.status.setText('Transcript saved. Focus a text field to insert it.')
            self.service.set_tooltip('Dictation: focus a text field to insert')
        else:
            self._follow_focus = self._pending_insert = False
            self.show()
            if self.target:
                self.status.setText('Transcript saved. Use Insert or Copy.')

    def _cleanup_labels(self):
        selected = config.cleanup_options(self.settings)
        self.cleanup_model_label.setText(f'{selected.cleanup_model} · {selected.cleanup_effort}')
        self.cleanup_model_label.setVisible(self.settings.cleanup_enabled)
        self.cleanup_mode_selector.blockSignals(True)
        self.cleanup_mode_selector.setCurrentIndex(self.cleanup_mode_selector.findData(selected.cleanup_mode))
        self.cleanup_mode_selector.blockSignals(False)

    def _set_cleanup_mode(self, *_):
        self.settings.cleanup_mode = self.cleanup_mode_selector.currentData()
        config.save(self.settings, self.folder)
        self._cleanup_labels()
        has_source = bool(self.current_record and (self.current_record.folder/'raw.txt').exists())
        suffix = '. Use Apply edit to reshape the saved transcript.' if has_source else ' selected for subsequent recordings'
        self.status.setText(self.cleanup_mode_selector.currentText()+suffix)

    def _set_cleanup_enabled(self, enabled):
        self.settings.cleanup_enabled = enabled
        config.save(self.settings, self.folder)
        self._cleanup_labels()
        self.status.setText('AI cleanup on for subsequent recordings' if enabled else 'AI cleanup off')

    def insert(self, automatic=False):
        text = self.text()
        if not text.strip() or not self.target or self.insertion_blocked:
            return
        self._follow_focus = self._pending_insert = False
        if not self._save_draft():
            return
        record = self._ensure_record()
        if not self._record_state('inserting', accepted_units=0, progress_uncertain=True):
            return
        try:
            long_text = len(text) > config.DIRECT_INPUT_LIMIT
            if long_text:
                if self.clipboard_paste is None:
                    from .paste import ClipboardPaste
                    self.clipboard_paste = ClipboardPaste(self)
                    self.clipboard_paste.error.connect(self.status.setText)
                self.clipboard_paste.paste(self.target, text, activate=not automatic)
            else:
                native.insert_text(self.target, text, activate=not automatic)
            self.insertion_blocked = True
            self.preview_protected = True
            self._record_state('awaiting_confirmation', accepted_units=0 if long_text else len(native.unicode_units(text)),
                             progress_uncertain=long_text)
            self.status.setText('Text queued to your draft. Check it, then Done. Full backup retained.')
        except Exception as exc:
            self.partial_units = getattr(exc, 'accepted_units', getattr(exc, 'inserted_units', 0))
            self.progress_uncertain = bool(getattr(exc, 'progress_uncertain', False)) or not isinstance(exc, native.InsertionError)
            self.insertion_blocked = bool(self.partial_units) or self.progress_uncertain
            self.preview_protected = True
            self._record_state('partial_insertion' if self.insertion_blocked else 'insertion_failed',
                             accepted_units=self.partial_units, progress_uncertain=self.progress_uncertain,
                             last_error=str(exc))
            self.status.setText('Insertion interrupted. Full text and audio are saved. '+str(exc))
            self.show()
        self._buttons()

    def copy(self):
        self._follow_focus = self._pending_insert = False
        text = self.text()
        if text:
            saved = self._save_draft()
            QApplication.clipboard().setText(text)
            self.insertion_blocked = True
            self.preview_protected = True
            if saved:
                self._record_state('awaiting_confirmation')
                self.status.setText('Copied. Paste into your field, check it, then Done. Backup retained.')
            else:
                self.status.setText('Copied. Disk save failed: paste somewhere safe and keep this window open.')
            self.result_hint.setText('Full text stays available in Recovery. Clipboard text remains until replaced.')
            self._buttons()

    def copy_remaining(self):
        self._follow_focus = self._pending_insert = False
        if self.progress_uncertain or not self.partial_units:
            return
        try:
            remaining = native.remaining_text(self.text(), self.partial_units)
        except ValueError:
            self.status.setText('Cannot identify a safe remainder. Copy the full text and check your draft.')
            return
        QApplication.clipboard().setText(remaining)
        self.status.setText('Remainder copied. Check the existing prefix before pasting. Full backup retained.')

    def complete_current(self):
        if self.current_record and self.state not in ('recording', 'transcribing', 'cleaning'):
            if not self._save_draft():
                return
            try:
                self.current_record.mark_completed('confirmed')
            except OSError:
                self.status.setText('Could not mark this backup done. It remains in Recovery.')
                return
            self.clear_preview('Marked done. This backup follows the rolling limit in Settings.')
            self._schedule_retention()

    def _protected_record_ids(self):
        protected = set(self._active_jobs)
        if self.current_record:
            protected.add(self.current_record.id)
        return protected

    def _schedule_retention(self):
        if not self.settings.backup_count:
            self._retention_again = False
            return
        if self.closed or self._quit_after_retention:
            return
        if self._recovery_dialog_recycling():
            return
        if self.state in ('recording', 'transcribing', 'cleaning') or self._active_jobs or (self.recorder is not None and not self.recorder.finished):
            self._retention_again = True
            return
        if self._retention_running:
            self._retention_again = True
            return
        self._retention_running = True
        self._retention_again = False
        self._buttons()
        keep = self.settings.backup_count
        protected = self._protected_record_ids()
        def work():
            try:
                result = prune_completed(self.recovery, keep, protect_ids=protected)
            except Exception:
                result = {'error':'Automatic cleanup could not finish. Backups were retained for review.'}
            self.events.put(('retention_finished', result))
        threading.Thread(target=work, daemon=True, name='dictation-retention').start()

    def key_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('OpenAI API key')
        dialog.setMinimumWidth(430)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(24, 24, 24, 24)
        box.setSpacing(16)
        box.addWidget(label('OpenAI API key', 'title'))
        box.addWidget(label('Stored in Windows Credential Manager.', 'muted'))
        entry = QLineEdit()
        entry.setEchoMode(QLineEdit.EchoMode.Password)
        entry.setPlaceholderText('Paste your API key')
        box.addWidget(entry)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        box.addWidget(buttons)
        def save():
            key = entry.text().strip()
            if not key or any(c.isspace() for c in key):
                QMessageBox.warning(dialog, 'API key', 'Enter the API key without spaces.')
                return
            try:
                native.credential_write(key, self.credential_target)
            except Exception:
                QMessageBox.warning(dialog, 'API key', 'Windows could not save the credential.')
                return
            entry.clear()
            self.key_ready = True
            self.status.setText('API key saved. Ready to record.')
            self._buttons()
            dialog.accept()
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        dialog.finished.connect(lambda _: entry.clear())
        dialog.open()
        self._key_dialog = dialog

    def settings_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Dictation settings')
        dialog.setMinimumWidth(500)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(24, 22, 24, 22)
        box.setSpacing(16)
        box.addWidget(label('Settings', 'title'))
        tabs = QTabWidget()
        tabs.setUsesScrollButtons(False)
        general = QWidget()
        general.setObjectName('settingsPageBody')
        general_box = QVBoxLayout(general)
        general_box.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        general_box.setContentsMargins(16, 18, 16, 18)
        general_box.setSpacing(16)
        form = QFormLayout()
        form.setVerticalSpacing(14)
        appearance = Choice()
        appearance.setObjectName('themeSelector')
        for mode in theme.MODES:
            appearance.addItem(mode.capitalize(), mode)
        appearance.setCurrentIndex(max(0, appearance.findData(getattr(self.settings, 'theme', 'system'))))
        form.addRow('Appearance', appearance)
        shortcut = QLineEdit(self.settings.shortcut)
        form.addRow('Shortcut', shortcut)
        devices = Choice()
        devices.addItem('System default', -1)
        try:
            for device in enumerate_devices():
                if device['id'] != -1:
                    devices.addItem(device['name'], device['id'])
        except Exception:
            pass
        devices.setCurrentIndex(max(0, devices.findData(self.settings.device_id)))
        form.addRow('Microphone', devices)
        model = Choice()
        model.setObjectName('modelSelector')
        model.setEditable(True)
        for model_id, title in config.MODELS:
            model.addItem(model_id)
            model.setItemData(model.count()-1, title, Qt.ItemDataRole.ToolTipRole)
        model.setCurrentText(self.settings.model)
        model.setToolTip('Supported OpenAI file transcription model ID. No automatic fallback.')
        form.addRow('Transcription model', model)
        terms = QLineEdit(self.settings.terms)
        terms.setMaxLength(2000)
        terms.setPlaceholderText('Names or specialist vocabulary')
        form.addRow('Vocabulary hints', terms)
        timeout = Choice()
        for seconds in config.PREVIEW_TIMEOUTS:
            title = f'{seconds} seconds' if seconds < 60 else f'{seconds//60} minute'+('s' if seconds > 60 else '')
            timeout.addItem(title, seconds)
        timeout.setCurrentIndex(timeout.findData(self.settings.preview_timeout))
        form.addRow('Hide saved preview', timeout)
        recording_limit = Choice()
        recording_limit.setObjectName('recordingLimit')
        for minutes in config.RECORDING_LIMITS:
            recording_limit.addItem(f'{minutes} minutes', minutes)
        recording_limit.setCurrentIndex(recording_limit.findData(self.settings.recording_minutes))
        form.addRow('Recording limit', recording_limit)
        backup_count = Choice()
        backup_count.setObjectName('backupCountSelector')
        for count in config.BACKUP_COUNTS:
            backup_count.addItem('Keep all' if count == 0 else f'Last {count} saved backups', count)
        backup_count.setCurrentIndex(backup_count.findData(self.settings.backup_count))
        backup_count.setToolTip('Older saved backups move to the Recycle Bin. Active, failed, interrupted, and uncertain work is kept.')
        form.addRow('Rolling backups', backup_count)
        general_box.addLayout(form)
        auto = QCheckBox('Insert into the latest focused text field')
        auto.setCursor(Qt.CursorShape.PointingHandCursor)
        auto.setToolTip('Switch windows freely. Select the text field that should receive this dictation.')
        auto.setChecked(self.settings.auto_insert)
        general_box.addWidget(auto)
        general_box.addWidget(label('Audio and text are saved in Recovery. Long transcripts paste automatically into the selected field.', 'muted'))
        general_box.addStretch()
        def scroll_page(page):
            scroll = QScrollArea()
            scroll.setObjectName('settingsPageScroll')
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setMinimumHeight(180)
            scroll.setWidget(page)
            return scroll
        tabs.addTab(scroll_page(general), 'General')
        cleanup_page = QWidget()
        cleanup_page.setObjectName('settingsPageBody')
        cleanup_box = QVBoxLayout(cleanup_page)
        cleanup_box.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        cleanup_box.setContentsMargins(16, 18, 16, 18)
        cleanup_box.setSpacing(14)
        enabled = QCheckBox('Clean up after transcription')
        enabled.setCursor(Qt.CursorShape.PointingHandCursor)
        enabled.setObjectName('cleanupEnabled')
        enabled.setChecked(self.settings.cleanup_enabled)
        cleanup_box.addWidget(enabled)
        profile_help = label('', 'muted')
        cleanup_box.addWidget(profile_help)
        profiles = {
            'light': {'model':self.settings.cleanup_model, 'effort':self.settings.cleanup_effort,
                      'prompt':self.settings.cleanup_prompt},
            'post': {'model':self.settings.post_model, 'effort':self.settings.post_effort,
                     'prompt':self.settings.post_prompt},
        }
        active_profile = [self.settings.cleanup_mode]
        defaults = {'light':DEFAULT_PROMPT, 'post':POST_PROMPT}
        cleanup_form = QFormLayout()
        cleanup_form.setVerticalSpacing(14)
        profile = Choice()
        profile.setObjectName('cleanupProfileSelector')
        profile.addItem('Light edit', 'light')
        profile.addItem('Shape into a post', 'post')
        profile.setCurrentIndex(max(0, profile.findData(active_profile[0])))
        cleanup_form.addRow('Profile', profile)
        cleanup_model = Choice()
        cleanup_model.setObjectName('cleanupModelSelector')
        cleanup_model.setEditable(True)
        cleanup_model.addItems(config.CLEANUP_MODELS)
        cleanup_model.setToolTip('OpenAI Responses text model for this profile.')
        cleanup_form.addRow('Editing model', cleanup_model)
        effort = Choice()
        effort.setObjectName('cleanupEffortSelector')
        def update_efforts(preferred=None):
            selected = preferred or effort.currentData() or profiles[active_profile[0]]['effort']
            effort.clear()
            for value in config.cleanup_efforts(cleanup_model.currentText().strip()):
                effort.addItem({'none':'None (fastest)', 'default':'Model default', 'xhigh':'Extra high'}.get(value, value.capitalize()), value)
            index = effort.findData(selected)
            effort.setCurrentIndex(index if index >= 0 else 0)
        cleanup_model.currentTextChanged.connect(lambda _: update_efforts())
        effort.setToolTip('For custom models without reasoning support, choose Model default.')
        cleanup_form.addRow('Reasoning', effort)
        cleanup_box.addLayout(cleanup_form)
        prompt_row = QHBoxLayout()
        prompt_row.addWidget(label('Editing instructions'))
        prompt_row.addStretch()
        prompt = QPlainTextEdit()
        prompt.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        prompt.setObjectName('cleanupPrompt')
        prompt.setMinimumHeight(160)
        reset = button('Reset', lambda: prompt.setPlainText(defaults[active_profile[0]]), 'quiet')
        prompt_row.addWidget(reset)
        cleanup_box.addLayout(prompt_row)
        cleanup_box.addWidget(prompt, 1)
        def stash_profile():
            profiles[active_profile[0]] = {'model':cleanup_model.currentText().strip(),
                                           'effort':effort.currentData(),
                                           'prompt':prompt.toPlainText()}
        def load_profile(mode):
            active_profile[0] = mode
            value = profiles[mode]
            cleanup_model.blockSignals(True)
            cleanup_model.setCurrentText(value['model'])
            cleanup_model.blockSignals(False)
            update_efforts(value['effort'])
            prompt.setPlainText(value['prompt'])
            profile_help.setText('Minimal edits that preserve your wording.' if mode == 'light'
                                 else 'Organize your speech into a readable post.')
        def switch_profile():
            stash_profile()
            load_profile(profile.currentData())
        profile.currentIndexChanged.connect(switch_profile)
        load_profile(active_profile[0])
        tabs.addTab(scroll_page(cleanup_page), 'AI cleanup')
        box.addWidget(tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        box.addWidget(buttons)
        def save():
            try:
                _, _, canonical = native.parse_shortcut(shortcut.text().strip())
                model_id = model.currentText().strip()
                stash_profile()
                if not config.valid_model(model_id):
                    raise ValueError('Enter a valid model ID.')
                for mode, values in profiles.items():
                    title = 'Light edit' if mode == 'light' else 'Shape into a post'
                    if not config.valid_model(values['model']):
                        raise ValueError('Enter a valid editing model ID for '+title+'.')
                    if len(values['prompt']) > 6000:
                        raise ValueError('Keep editing instructions under 6,000 characters for '+title+'.')
                    if values['effort'] not in config.cleanup_efforts(values['model']):
                        raise ValueError('Choose supported reasoning for '+title+'.')
            except ValueError as exc:
                QMessageBox.warning(dialog, 'Settings', str(exc))
                return
            self.settings.terms = terms.text().strip()
            self.settings.auto_insert = auto.isChecked()
            self.settings.device_id = devices.currentData()
            self.settings.model = model_id
            self.settings.preview_timeout = timeout.currentData()
            self.settings.recording_minutes = recording_limit.currentData()
            self.settings.backup_count = backup_count.currentData()
            self.settings.theme = appearance.currentData()
            self.settings.cleanup_enabled = enabled.isChecked()
            self.settings.cleanup_mode = profile.currentData()
            self.settings.cleanup_model = profiles['light']['model']
            self.settings.cleanup_effort = profiles['light']['effort']
            self.settings.cleanup_prompt = profiles['light']['prompt'].strip() or DEFAULT_PROMPT
            self.settings.post_model = profiles['post']['model']
            self.settings.post_effort = profiles['post']['effort']
            self.settings.post_prompt = profiles['post']['prompt'].strip() or POST_PROMPT
            config.save(self.settings, self.folder)
            self.apply_theme()
            self.service.configure_hotkey(canonical)
            self.model_label.setText(model_id)
            self.cleanup_toggle.blockSignals(True)
            self.cleanup_toggle.setChecked(self.settings.cleanup_enabled)
            self.cleanup_toggle.blockSignals(False)
            self._cleanup_labels()
            self._edited()
            self.status.setText('Settings saved')
            self._schedule_retention()
            dialog.accept()
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        available = (dialog.screen() or QApplication.primaryScreen()).availableGeometry()
        dialog.resize(540, min(720, max(420, available.height()-64)))
        dialog.open()
        self._settings_dialog = dialog

    def poll(self):
        if self.closed:
            return
        controls_dirty = False
        try:
            while True:
                kind, value = self.events.get_nowait()
                controls_dirty = True
                if kind == 'toggle':
                    self.toggle(value)
                elif kind == 'focus':
                    self._focus_changed(value)
                elif kind == 'cancel':
                    self.cancel()
                elif kind == 'show':
                    self.show()
                elif kind == 'quit':
                    self.quit()
                    return
                elif kind == 'hotkey_ready':
                    self.settings.shortcut = value
                    self.shortcut_label.setText(value)
                    config.save(self.settings, self.folder)
                elif kind == 'error':
                    self.status.setText(value)
                    self.show()
                elif kind == 'job_finished':
                    self._active_jobs.discard(value)
                    self._schedule_retention()
                elif kind == 'retention_finished':
                    self._retention_running = False
                    self.recovery_button.setToolTip(value.get('error') or f'Keeping {self.settings.backup_count} recent saved backups plus protected work.')
                    if self._quit_after_retention:
                        self.quit()
                        return
                    if self._retention_again:
                        self._retention_again = False
                        self._schedule_retention()
                elif kind == 'job_stage':
                    generation, stage, done, total = value
                    if generation == self.generation:
                        self.state = stage
                        self.status.setText(f'{"Editing" if stage == "cleaning" else "Transcribing"} saved audio/text: {done}/{total} parts complete.')
                elif kind == 'job_error':
                    generation, original, error = value
                    if generation == self.generation:
                        if original:
                            self._received(original, allow_auto=False)
                        self.state = 'error'
                        self.preview_protected = True
                        self.expires_at = None
                        self._record_state('processing_failed', last_error=error)
                        self.status.setText('Processing stopped. Audio and completed text are saved. '+error)
                        self.service.set_tooltip('Dictation: saved recovery available')
                        self.show()
                elif kind == 'cleaning':
                    if value == self.generation:
                        self.state = 'cleaning'
                        self.last_audio = None
                        self.status.setText('Cleaning up transcript…')
                        self.service.set_tooltip('Dictation: cleaning up')
                elif kind == 'cleanup_error':
                    generation, original, error = value
                    if generation == self.generation:
                        self._received(original, allow_auto=False)
                        self.preview_protected = True
                        self.expires_at = None
                        self.status.setText('Cleanup failed. Original transcript kept. '+error)
                elif kind in ('transcript', 'transcription_error'):
                    generation, result = value
                    if generation == self.generation:
                        if kind == 'transcript':
                            self._received(result)
                        else:
                            self.state = 'error'
                            self.preview_protected = True
                            self.expires_at = None
                            self.status.setText('Audio retained in Recovery. '+result)
                            self.service.set_tooltip('Dictation: request failed')
                            self.show()
        except queue.Empty:
            pass
        if self.instance:
            if self.instance.poll_quit():
                self.quit()
                return
            if self.instance.poll_show():
                self.show()
        if self.recorder is not None and self.state == 'recording':
            self.overlay.ensure_visible()
            if self.recorder.finished:
                self.stop()
        now = time.monotonic()
        if self.expires_at is not None and now >= self.expires_at and not self.preview_protected and self.state not in ('recording', 'transcribing', 'cleaning'):
            self.clear_preview('Preview hidden. Audio and text remain in Recovery.')
        if now-self._credential_checked > 2 and self.state not in ('recording', 'transcribing', 'cleaning'):
            self._credential_checked = now
            self.key_ready = native.credential_exists(self.credential_target)
            controls_dirty = True  # Also recheck local retry files on the slower cadence.
        if self._retention_again and not self._retention_running:
            self._schedule_retention()
            controls_dirty = True
        stopping = self.recorder is not None and not self.recorder.finished and self.state != 'recording'
        if controls_dirty or stopping != self._controls_stopping:
            self._buttons()

    def _recovery_dialog_recycling(self):
        dialog = getattr(self, '_recovery_dialog', None)
        return dialog is not None and dialog.recycling

    def quit(self):
        if self._recovery_dialog_recycling():
            return
        if self.closed:
            return
        self.cancel()
        if self.clipboard_paste is not None:
            if self.clipboard_paste.timer.isActive():
                self.status.setText('Finishing the clipboard transfer before quitting.')
                QTimer.singleShot(600, self.quit)
                return
            if self.clipboard_paste.original is not None and self.clipboard_paste.owns_clipboard():
                self.clipboard_paste.restore()
                if self.clipboard_paste.original is not None:
                    return
        if self.recorder is not None and not self.recorder.finished:
            self.status.setText('The microphone is still stopping. Saved audio is retained; wait before quitting.')
            self.show()
            return
        if not self._save_draft():
            self.show()
            return
        if self._retention_running:
            self._quit_after_retention = True
            self.status.setText('Finishing backup cleanup before quitting. Saved recordings are retained.')
            return
        self.closed = True
        if self._shell_hwnd:
            from .shell import clear_window
            try:
                clear_window(self._shell_hwnd)
            except Exception:
                pass
        self.timer.stop()
        self.service.close()
        self.overlay.close()
        if self.instance:
            self.instance.close()
        self.close()
        QApplication.instance().quit()
