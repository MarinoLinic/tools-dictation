"""Two owned Qt draft fields for insertion QA; never targets user applications."""
import json
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QPlainTextEdit, QVBoxLayout, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dictation import native


def main():
    folder = Path(sys.argv[1])
    title = sys.argv[2]
    app = QApplication(sys.argv[:1])
    window = QMainWindow()
    window.setWindowTitle(title)
    window.setGeometry(800, 90, 500, 480)
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(20, 20, 20, 20)
    layout.addWidget(QLabel('Owned scratch drafts'))
    fields = {}
    enter_events = [0]

    class ReturnObserver(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                enter_events[0] += 1
            return False

    observer = ReturnObserver(window)
    for name in ('first', 'second'):
        layout.addWidget(QLabel(name.title() + ' field'))
        field = QPlainTextEdit()
        field.setAccessibleName('Owned ' + name + ' draft')
        field.setPlaceholderText(name.title() + ' draft')
        field.installEventFilter(observer)
        fields[name] = field
        layout.addWidget(field)
    window.setCentralWidget(panel)
    window.show()
    last_command = [None]
    recorder = None

    def publish():
        nonlocal recorder
        hwnd = int(window.winId())
        identity = native._identity(hwnd)
        report = {'hwnd': hwnd, 'pid': identity[0] if identity else 0,
                  'focus': identity[1] if identity else 0, 'title': title,
                  'first': fields['first'].toPlainText(), 'second': fields['second'].toPlainText(),
                  'enter_key_events': enter_events[0], 'command': last_command[0]}
        temporary = folder / 'draft.tmp'
        try:
            temporary.write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8')
            temporary.replace(folder / 'draft.json')
        except OSError:
            # Windows may briefly deny rename while the reader opens a report.
            return
        command_file = folder / 'command.json'
        if command_file.exists():
            try:
                command = json.loads(command_file.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return
            if command.get('id') != last_command[0]:
                last_command[0] = command.get('id')
                action = command.get('action')
                if action in fields:
                    window.raise_()
                    window.activateWindow()
                    native._user32.SetForegroundWindow(hwnd)
                    fields[action].setFocus(Qt.FocusReason.OtherFocusReason)
                elif action == 'clear':
                    for field in fields.values():
                        field.clear()
                elif action == 'record':
                    from smoke_ui import QtRecorder
                    recorder = QtRecorder(window)
                    recorder.start(folder/'focus-walkthrough.mp4')
                elif action == 'stop_record' and recorder is not None:
                    recorder.stop()
                    recorder = None
                    window.grab().save(str(folder/'final-fields.png'))
                elif action == 'close':
                    if recorder is not None:
                        recorder.stop()
                    app.quit()
        if (folder / 'close-target').exists():
            if recorder is not None:
                recorder.stop()
            app.quit()

    timer = QTimer(window)
    timer.timeout.connect(publish)
    timer.start(60)
    publish()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
