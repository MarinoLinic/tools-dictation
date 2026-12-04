"""Capture the actual Qt UI and verify isolation using two owned draft fields.

Usage: .venv/Scripts/python scripts/smoke_ui.py OUTPUT TRANSCRIPTION.json
No microphone recording, user-app input or Computer Use session is started.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from unittest.mock import patch

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QMainWindow

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / 'tools-screen'))
from dictation import config, native
from dictation.app import DictationApp
import screen_tools


class QtRecorder:
    """Encode actual owned widgets without capturing other desktop windows."""
    def __init__(self, app):
        self.app = app
        self.process = None
        self.output = None
        self.timer = QTimer()
        self.timer.timeout.connect(self.frame)
        self.frames = 0

    def start(self, output, *_args, **_kwargs):
        self.output = output
        pixmap = self.app.grab()
        self.width, self.height = pixmap.width(), pixmap.height()
        self.dpr = pixmap.devicePixelRatio()
        command = [screen_tools.ffmpeg_executable(), '-hide_banner', '-loglevel', 'error', '-nostats', '-n',
                   '-f', 'rawvideo', '-pixel_format', 'rgba', '-video_size', f'{self.width}x{self.height}',
                   '-framerate', '15', '-i', 'pipe:0', '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
                   '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p',
                   '-movflags', '+faststart', '-an', str(output)]
        self.log = (output.parent / 'qt-capture.log').open('w+b')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=self.log, creationflags=screen_tools.HIDDEN)
        self.timer.start(67)
        self.frame()

    def frame(self):
        if self.process is None:
            return
        canvas = QImage(self.width, self.height, QImage.Format.Format_RGBA8888)
        painter = QPainter(canvas)
        base = self.app.grab().toImage()
        base.setDevicePixelRatio(1)
        painter.drawImage(0, 0, base)
        origin = self.app.mapToGlobal(QPoint(0, 0))
        # Modal dialogs and combo popups are separate Qt windows. Composite
        # only descendants of this owned window; never sample screen pixels.
        owned_windows = []
        for widget in QApplication.topLevelWidgets():
            if widget is self.app or not widget.isVisible():
                continue
            ancestor = widget.parentWidget()
            depth = 1
            while ancestor is not None and ancestor is not self.app:
                ancestor = ancestor.parentWidget()
                depth += 1
            if ancestor is not self.app:
                continue
            owned_windows.append((depth, widget))
        for _, widget in sorted(owned_windows, key=lambda pair: pair[0]):
            offset = widget.mapToGlobal(QPoint(0, 0)) - origin
            overlay = widget.grab().toImage()
            overlay.setDevicePixelRatio(1)
            painter.drawImage(round(offset.x() * self.dpr), round(offset.y() * self.dpr), overlay)
        painter.end()
        self.process.stdin.write(canvas.constBits().tobytes())
        self.frames += 1

    def stop(self):
        self.timer.stop()
        if self.process is None:
            return self.output, ''
        process = self.process
        self.process = None
        process.stdin.close()
        try:
            process.wait(15)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(4)
        self.log.seek(0)
        error = self.log.read().decode('utf-8', errors='replace')
        self.log.close()
        return self.output, error if process.returncode else ''


def visual_review(out, response):
    """UI evidence independent of another session's active desktop focus."""
    out.mkdir(parents=True, exist_ok=True)
    data = json.loads(response.read_text(encoding='utf-8-sig'))
    assert data['status'] == 'transcribed'
    qt = QApplication(sys.argv[:1])
    config.save(config.Settings(shortcut='Ctrl+Alt+Space', auto_insert=False), out / 'config')
    # The functional mode above tests the real native service. This rendering
    # mode has no registered hotkey or focus polling to contend with the user.
    with patch('dictation.app.native.WindowsService'):
        app = DictationApp(folder=out / 'config')
    app.move(70, 70)
    app.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    QMainWindow.show(app)
    recorder = QtRecorder(app)
    recorder.start(out / 'dictation-walkthrough.mp4')
    errors = []

    def guarded(action):
        def call():
            try:
                action()
            except Exception as exc:
                errors.append(str(exc))
                finish()
        return call

    def model_popup():
        selector = app.findChild(QComboBox, 'modelSelector')
        assert selector is not None
        selector.showPopup()

    def close_dialogs():
        for combo in app.findChildren(QComboBox):
            combo.hidePopup()
        for dialog in app.findChildren(QDialog):
            if dialog.isVisible():
                dialog.reject()

    def preview():
        close_dialogs()
        app._received(data['text'])
        assert app.grab().save(str(out / 'dictation-transcript.png'))

    def clear():
        app.clear_button.click()
        assert not app.text()
        assert app.grab().save(str(out / 'dictation.png'))

    def settings_still():
        dialog = app._settings_dialog
        assert dialog.grab().save(str(out / 'dictation-settings.png'))

    def finish():
        path, error = recorder.stop()
        if error:
            errors.append(error)
        report = {'status': 'failed' if errors else 'passed', 'errors': errors,
                  'video': str(path), 'screenshot': str(out / 'dictation.png'),
                  'media': screen_tools.probe(path), 'frames': recorder.frames,
                  'capture': 'Actual owned Qt widget renders at 15 fps; no desktop pixels or unrelated windows.',
                  'scope': 'Visual-only model/settings and preview/Clear demonstration using synthetic transcript. Native service disabled in this mode; functional insertion/isolation checks are separate.'}
        (out / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
        close_dialogs()
        app.quit()

    QTimer.singleShot(1000, guarded(app.settings_dialog))
    QTimer.singleShot(1500, guarded(model_popup))
    QTimer.singleShot(4000, guarded(preview))
    QTimer.singleShot(7500, guarded(clear))
    QTimer.singleShot(9500, guarded(app.settings_dialog))
    QTimer.singleShot(10500, guarded(settings_still))
    QTimer.singleShot(12500, guarded(close_dialogs))
    QTimer.singleShot(14000, finish)
    try:
        qt.exec()
    finally:
        if recorder.process is not None:
            recorder.stop()
        if not app.closed:
            app.quit()
    if errors:
        raise RuntimeError('; '.join(errors))


class Review:
    def __init__(self, output, response):
        self.out = output
        self.out.mkdir(parents=True, exist_ok=True)
        data = json.loads(response.read_text(encoding='utf-8-sig'))
        assert data['status'] == 'transcribed'
        self.phrase = data['text']
        self.title = 'Dictation scratch ' + uuid.uuid4().hex[:8]
        self.process = subprocess.Popen([sys.executable, str(ROOT / 'scripts/draft_target.py'), str(self.out), self.title],
                                        creationflags=screen_tools.HIDDEN)
        self.qt = QApplication.instance() or QApplication(sys.argv[:1])
        self.qt.setQuitOnLastWindowClosed(False)
        config.save(config.Settings(shortcut='Ctrl+Shift+F11', auto_insert=False), self.out / 'config')
        self.app = DictationApp(folder=self.out / 'config')
        self.app.setWindowTitle('Dictation review')
        self.app.move(70, 70)
        self.recorder = QtRecorder(self.app)
        self.first = None
        self.second = None
        self.draft_pid = None
        self.results = {}
        self.error = None
        self.stage = 0
        self.stage_started = time.monotonic()
        self.command_id = 0
        self.command_sent = False
        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(80)
        self.app.show()

    def report(self):
        path = self.out / 'draft.json'
        try:
            return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        except (OSError, ValueError):
            return None

    def command(self, action):
        self.command_id += 1
        # Only the two owned QA processes share foreground permission.
        if self.draft_pid:
            native._user32.AllowSetForegroundWindow(self.draft_pid)
        temporary = self.out / 'command.tmp'
        temporary.write_text(json.dumps({'id': self.command_id, 'action': action}), encoding='utf-8')
        temporary.replace(self.out / 'command.json')

    def next(self):
        self.stage += 1
        self.stage_started = time.monotonic()
        self.command_sent = False

    def elapsed(self):
        return time.monotonic() - self.stage_started

    def target(self):
        result = native.capture_target()
        if result and result.pid == self.draft_pid:
            return result
        return None

    def screenshot(self, name):
        self.app.grab().save(str(self.out / name))

    def start_recording(self):
        self.recorder.start(self.out / 'dictation-walkthrough.mp4')

    def tick(self):
        try:
            self.step()
        except Exception as exc:
            self.error = exc
            self.finish()

    def step(self):
        if self.elapsed() > 10:
            raise RuntimeError(f'Timed out in stage {self.stage}')
        if self.process.poll() is not None:
            raise RuntimeError('Owned draft process exited early')
        if self.stage == 0:
            if (report := self.report()) and report['pid']:
                self.draft_pid = report['pid']
                self.command('first')
                self.next()
        elif self.stage == 1:
            target = self.target()
            if target and target.editable and target.runtime_id:
                self.first = target
                self.app.target = target
                self.app.show()
                self.start_recording()
                self.next()
        elif self.stage == 2:
            if self.elapsed() > 1:
                self.next()
                QTimer.singleShot(0, self.app.settings_dialog)
        elif self.stage == 3:
            if self.elapsed() > .5 and not self.command_sent:
                model = self.app.findChild(QComboBox, 'modelSelector')
                assert model is not None, 'Settings has no model selector'
                model.showPopup()
                self.command_sent = True
            if self.elapsed() > 2.5:
                for combo in self.app.findChildren(QComboBox):
                    combo.hidePopup()
                for dialog in self.app.findChildren(QDialog):
                    if dialog.isVisible():
                        dialog.reject()
                self.app.target = self.first
                self.app._received(self.phrase)
                self.screenshot('dictation-transcript.png')
                self.next()
        elif self.stage == 4:
            if self.elapsed() > 2:
                self.app.insert()
                self.next()
        elif self.stage == 5:
            report = self.report()
            if report and report['first'] == self.phrase:
                assert report['second'] == '', 'Insertion leaked into second field'
                assert report['enter_key_events'] == 0, 'Insertion sent a Return key'
                assert self.app.text() == '', 'Inserted text remains in preview'
                self.results['exact_insertion'] = True
                self.results['successful_insert_clears_preview'] = True
                self.app.show()
                self.next()
            elif self.elapsed() > 3:
                raise AssertionError('Owned field did not receive the exact transcript')
        elif self.stage == 6:
            if self.elapsed() > 2:
                self.app.target = self.first
                self.app._received('Temporary preview from the first draft.')
                assert self.app.text()
                self.command('second')
                self.next()
        elif self.stage == 7:
            target = self.target()
            if target and target.editable and target.runtime_id != self.first.runtime_id:
                self.second = target
                assert self.second.hwnd == self.first.hwnd, 'Fixture must share its top-level window'
                assert not native.same_target_current(self.first), 'First field accepted second field focus'
                try:
                    native.insert_text(self.first, 'MUST NOT APPEAR', activate=False)
                except native.InsertionError:
                    self.results['different_field_refuses_insert'] = True
                else:
                    raise AssertionError('Old destination accepted text in a different field')
                self.next()
        elif self.stage == 8:
            if self.elapsed() > .5 and not self.app.text():
                report = self.report()
                assert report['first'] == self.phrase, 'Preview cleanup modified first draft'
                assert report['second'] == '', 'Preview cleanup wrote into second draft'
                self.results['destination_change_clears_preview'] = True
                self.results['two_fields_share_hwnd'] = True
                self.results['uia_runtime_ids_differ'] = True
                self.results['enter_key_events'] = report['enter_key_events']
                self.app.show()
                self.screenshot('dictation.png')
                self.next()
        elif self.stage == 9:
            if self.elapsed() > 2:
                self.next()
                QTimer.singleShot(0, self.app.settings_dialog)
        elif self.stage == 10:
            if self.elapsed() > 2:
                dialog = next((d for d in self.app.findChildren(QDialog) if d.isVisible()), None)
                if dialog:
                    dialog.grab().save(str(self.out / 'dictation-settings.png'))
                    dialog.reject()
                self.next()
        elif self.stage == 11:
            if self.elapsed() > 2:
                self.finish()

    def finish(self):
        self.timer.stop()
        path, error = self.recorder.stop()
        if error and self.error is None:
            self.error = RuntimeError(error)
        if self.error is None:
            self.results.update(status='passed', video=str(path), screenshot=str(self.out / 'dictation.png'),
                                media=screen_tools.probe(path),
                                capture='Actual owned Qt widget renders at 15 fps; no desktop pixels or unrelated windows.',
                                scope='Synthetic speech, actual Qt controls and two owned scratch fields; no user microphone or coding-session input.')
        else:
            self.results.update(status='failed', error=str(self.error), stage=self.stage)
        (self.out / 'verification.json').write_text(json.dumps(self.results, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(self.results, ensure_ascii=False), flush=True)
        self.app.quit()
        (self.out / 'close-target').write_text('close', encoding='utf-8')
        self.qt.quit()

    def run(self):
        try:
            self.qt.exec()
        finally:
            if self.recorder.process is not None:
                self.recorder.stop()
            if not self.app.closed:
                self.app.quit()
            (self.out / 'close-target').write_text('close', encoding='utf-8')
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(3)
        if self.error:
            raise self.error


def main():
    if sys.argv[1] == '--visual-only':
        visual_review(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve())
        return
    if sys.argv[1] == '--scale-probe':
        out = Path(sys.argv[2]).resolve()
        out.mkdir(parents=True, exist_ok=True)
        qt = QApplication(sys.argv[:1])
        # Windows' offscreen platform does not enumerate installed fonts.
        for name in ('SegUIVar.ttf', 'segoeui.ttf', 'seguisb.ttf', 'segoeuib.ttf'):
            QFontDatabase.addApplicationFont(str(Path(os.environ['WINDIR']) / 'Fonts' / name))
        config.save(config.Settings(shortcut='Ctrl+Shift+F10'), out / 'config')
        # Offscreen layout checks exercise actual Qt widgets without registering
        # a shortcut or applying Win32 styles to offscreen synthetic handles.
        with patch('dictation.app.native.WindowsService'), patch('dictation.app.native.make_noactivate'):
            window = DictationApp(folder=out / 'config')
        window.resize(470, 550)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        QMainWindow.show(window)
        def capture():
            pixmap = window.grab()
            assert pixmap.save(str(out / 'minimum-layout.png'))
            data = {'logical_size': [window.width(), window.height()],
                    'pixel_size': [pixmap.width(), pixmap.height()],
                    'device_pixel_ratio': pixmap.devicePixelRatio()}
            (out / 'scale.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
            print(json.dumps(data), flush=True)
            window.quit()
        QTimer.singleShot(700, capture)
        qt.exec()
        return
    Review(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()).run()


if __name__ == '__main__':
    main()
