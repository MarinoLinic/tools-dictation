"""One clipboard paste with a bounded, format-preserving clipboard backup."""
import uuid

from PySide6.QtCore import QMimeData, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication
from . import native


TOKEN_FORMAT = 'application/x-marino-dictation-paste'
MAX_BACKUP_BYTES = 64*1024*1024


def snapshot(mime):
    copy = QMimeData()
    total = 0
    if mime is None:
        return copy
    for format_name in mime.formats():
        data = mime.data(format_name)
        total += data.size()
        if total > MAX_BACKUP_BYTES:
            raise OSError('Your clipboard is too large to back up safely. The transcript remains saved for Copy.')
        copy.setData(format_name, data)
    if mime.hasImage():
        image = mime.imageData()
        if image.width()*image.height()*4+total > MAX_BACKUP_BYTES:
            raise OSError('Your clipboard image is too large to back up safely. The transcript remains saved for Copy.')
        copy.setImageData(image)
    if mime.hasUrls():
        copy.setUrls(mime.urls())
    if mime.hasColor():
        copy.setColorData(mime.colorData())
    return copy


class ClipboardPaste(QObject):
    error = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.restore)
        self.original = None
        self.token = None
        self.restore_attempts = 0

    def owns_clipboard(self):
        mime = QApplication.clipboard().mimeData()
        return bool(self.token and mime and bytes(mime.data(TOKEN_FORMAT)) == self.token)

    def paste(self, target, text, activate=False):
        native.prepare_insertion(target, activate)
        clipboard = QApplication.clipboard()
        if not self.owns_clipboard():
            self.original = snapshot(clipboard.mimeData())
        self.restore_attempts = 0
        self.token = uuid.uuid4().bytes
        mime = QMimeData()
        mime.setText(text)
        mime.setData(TOKEN_FORMAT, self.token)
        # Windows flags suppress history and cloud synchronization for this transfer.
        for name in ('CanIncludeInClipboardHistory', 'CanUploadToCloudClipboard',
                     'ExcludeClipboardContentFromMonitorProcessing'):
            mime.setData(f'application/x-qt-windows-mime;value="{name}"', b'\0'*4)
        clipboard.setMimeData(mime)
        self.timer.start(2000)
        if not self.owns_clipboard():
            raise OSError('The clipboard changed before pasting. Your transcript remains saved.')
        native.paste_clipboard(target)

    def restore(self):
        self.timer.stop()
        if self.owns_clipboard():
            try:
                QApplication.clipboard().setMimeData(snapshot(self.original))
                if self.owns_clipboard():
                    raise OSError('Clipboard is busy')
            except Exception:
                self.restore_attempts += 1
                if self.restore_attempts < 3:
                    self.timer.start(500)
                else:
                    self.error.emit('Clipboard restoration is blocked. The previous clipboard is retained in Dictation. Quit again to retry.')
                return
        self.original = None
        self.token = None
