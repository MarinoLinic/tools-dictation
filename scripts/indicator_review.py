"""Isolated indicator review. Synthetic mic, no credentials/API/user-field input.

Default: offscreen Light/Dark PNGs. --native briefly opens/closes an owned
image viewer, records only an owned backdrop region and restores prior focus.
"""
import argparse
import ctypes
import json
import math
import os
from pathlib import Path
import sys
import subprocess
import time
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output', type=Path)
parser.add_argument('--native', action='store_true')
parser.add_argument('--scale', type=float, default=1)
args = parser.parse_args()
if args.native and os.environ.get('DICTATION_INDICATOR_REVIEW_CHILD') != '1':
    # A parent watchdog owns this entire QA process tree, including the venv's
    # runtime child. Even a stuck Qt shutdown cannot leave test controls open.
    env = dict(os.environ, DICTATION_INDICATOR_REVIEW_CHILD='1')
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
    try:
        raise SystemExit(child.wait(timeout=30))
    except subprocess.TimeoutExpired:
        subprocess.run(['taskkill','/PID',str(child.pid),'/T','/F'],capture_output=True,timeout=10)
        child.wait(timeout=5)
        raise SystemExit('Native indicator QA timed out; its owned process tree was stopped.')
if not args.native:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_SCALE_FACTOR'] = str(args.scale)
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
sys.path.insert(0, str(root.parent/'tools-screen'))

from PySide6.QtCore import Qt, QTimer, QRectF, QPoint, QPointF, QEvent
from PySide6.QtGui import QPainter, QColor, QMouseEvent, QFontDatabase
from PySide6.QtWidgets import QApplication, QWidget, QDialog, QVBoxLayout, QLabel
from dictation.app import DictationApp
from dictation import config, native
import screen_tools

out = args.output.resolve()
expected = Path.home()/'agent-files/trash/project-reviews/tools-dictation'
if not out.is_relative_to(expected.resolve()):
    parser.error('Use the tools-dictation project-review folder.')
out.mkdir(parents=True, exist_ok=False)
qt = QApplication([])
qt.setQuitOnLastWindowClosed(False)
for filename in ('SegUIVar.ttf', 'segoeui.ttf', 'seguisb.ttf', 'segoeuib.ttf'):
    path = Path(os.environ['WINDIR'])/'Fonts'/filename
    if path.exists(): QFontDatabase.addApplicationFont(str(path))
mocks = [patch('dictation.app.native.WindowsService'),
         patch('dictation.app.native.credential_exists', return_value=True),
         patch.object(DictationApp, '_restore_latest'),
         patch.object(DictationApp, '_schedule_retention'),
         patch.object(DictationApp, '_submit'),
         patch('dictation.app.native.capture_target', return_value=None),
         patch('dictation.app.native.credential_read', side_effect=AssertionError('QA cannot read a key'))]
for item in mocks: item.start()
config.save(config.Settings(auto_insert=False, theme='light'), out/'config')
app = DictationApp(folder=out/'config')
app.timer.stop()
app.overlay.stop_button.clicked.connect(qt.quit)
app.overlay.cancel_button.clicked.connect(qt.quit)
errors, results = [], {}
recorder = None
viewer = None
original_foreground = native._user32.GetForegroundWindow() if args.native else None


class SyntheticRecorder:
    seconds = level = 0.0
    finished = False
    def __init__(self, **kwargs): self.path = kwargs['recovery_path']
    def start(self, **kwargs): self.path.write_bytes(b'\0\0'*1600)
    def cancel(self): self.finished = True
    def stop(self, **kwargs): self.finished = True


class Backdrop(QWidget):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor('#dce5ef'))
        p.setPen(QColor('#23364d'))
        font = p.font(); font.setPointSize(21); font.setBold(True); p.setFont(font)
        p.drawText(38, 65, 'Dictation')
        font.setPointSize(12); font.setBold(False); p.setFont(font)
        p.setPen(QColor('#52687f'))
        p.drawText(38, 100, 'Recording indicator')
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#adc6cf')); p.drawRoundedRect(QRectF(38, 135, self.width()-76, self.height()-185), 16, 16)
        p.setBrush(QColor('#6c99a6')); p.drawEllipse(QRectF(140, 185, 200, 200))
        p.setBrush(QColor('#dfb480')); p.drawEllipse(QRectF(self.width()-300, 240, 150, 150))


stage = Backdrop(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
stage.setWindowTitle('Dictation indicator review')
area = qt.primaryScreen().availableGeometry()
stage.resize(min(880, area.width()-60), min(560, area.height()-80))
stage.move(area.left()+30, area.top()+30)


def screenshot(name):
    assert app.overlay.grab().save(str(out/name))


def cleanup():
    if recorder and recorder.process is not None:
        _, error = recorder.stop()
        if error: errors.append(error)
    if viewer: viewer.close()
    app.cancel(); app.closed = True; app.overlay.close(); app.timer.stop()
    app._shell_timer.stop(); app.service.close(); app.close(); stage.close()
    if original_foreground and native._user32.IsWindow(original_foreground):
        native._user32.SetForegroundWindow(original_foreground)
    for item in reversed(mocks): item.stop()


try:
    with patch('dictation.app.AudioRecorder', SyntheticRecorder):
        app.toggle()
    app.overlay.animation.stop()
    if not args.native:
        for mode in ('light', 'dark'):
            app.set_theme(mode, persist=False)
            app.recorder.level = .36
            app.overlay._last_frame = time.monotonic()-.1
            app.overlay.animate()
            qt.processEvents()
            screenshot(f'{mode}-expanded.png')
            app.overlay.toggle_compact(); qt.processEvents()
            screenshot(f'{mode}-compact.png')
            app.overlay.toggle_compact()
    if args.native:
        app.set_theme('light', persist=False)
        stage.show(); stage.raise_(); stage.activateWindow(); qt.processEvents()
        pos = stage.mapToGlobal(stage.rect().topLeft())
        app.overlay.move(pos.x()+stage.width()//2-app.overlay.width()//2, pos.y()+stage.height()-app.overlay.height()-30)
        app.overlay.ensure_visible(force=True)
        qt.processEvents()
        # Get physical client coordinates, independent of Windows DPI scaling.
        from ctypes import wintypes as wt
        rect = wt.RECT(); point = wt.POINT(0, 0)
        native._signature(native._user32, 'GetClientRect', wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))(int(stage.winId()), ctypes.byref(rect))
        native._signature(native._user32, 'ClientToScreen', wt.BOOL, wt.HWND, ctypes.POINTER(wt.POINT))(int(stage.winId()), ctypes.byref(point))
        recorder = screen_tools.Recorder()
        recorder.start(out/'indicator-walkthrough.mp4', 'desktop', 60, 13, [point.x, point.y, rect.right, rect.bottom])
        started = time.monotonic()
        app.overlay.animation.start()
        ticks = QTimer()
        ticks.setInterval(40)
        def signal():
            elapsed = time.monotonic()-started
            app.recorder.seconds = elapsed
            app.recorder.level = (.12+.35*math.sin(elapsed*5))**2
            app.overlay.ensure_visible()
        ticks.timeout.connect(signal); ticks.start()
        def guard(action):
            def call():
                try: action()
                except Exception as exc: errors.append(str(exc))
            return call
        def open_viewer():
            global viewer
            viewer = QDialog(stage)
            viewer.setWindowTitle('Owned image viewer')
            viewer.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
            box = QVBoxLayout(viewer)
            image = QLabel('Synthetic image')
            image.setStyleSheet('background:#f4deb9;color:#493725;padding:75px;font-size:24px;')
            box.addWidget(image)
            viewer.move(stage.x()+120, stage.y()+110)
            viewer.show(); viewer.activateWindow()
        def check_topmost(key):
            # IsWindowVisible alone does not prove that another topmost window
            # isn't covering the controls. Hit-test a nontransparent interior.
            bounds = wt.RECT()
            native._signature(native._user32, 'GetWindowRect', wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))(int(app.overlay.winId()), ctypes.byref(bounds))
            hit = native._signature(native._user32, 'WindowFromPoint', wt.HWND, wt.POINT)(wt.POINT(bounds.left+5, (bounds.top+bounds.bottom)//2))
            top = native._user32.GetAncestor(hit, 2) if hit else None
            results[key] = top == int(app.overlay.winId())
            if not results[key]:
                results[key+'_geometry'] = dict(indicator_hwnd=int(app.overlay.winId()), hit_root=top,
                    stage_hwnd=int(stage.winId()), bounds=[bounds.left,bounds.top,bounds.right,bounds.bottom],
                    native_error=getattr(app.overlay,'_visibility_error',''), platform=QApplication.platformName())
            assert results[key], 'Indicator is covered: '+key
        def close_viewer():
            viewer.close()
            app.overlay.ensure_visible(force=True)
            visible = native._signature(native._user32, 'IsWindowVisible', wt.BOOL, wt.HWND)(int(app.overlay.winId()))
            owner = native._signature(native._user32, 'GetWindow', wt.HWND, wt.HWND, wt.UINT)(int(app.overlay.winId()), 4)
            results['visible_after_viewer_closed'] = bool(visible)
            results['native_owner_is_empty'] = not owner
            assert visible and not owner
        def hide_restore():
            app.overlay.hide()
            app.overlay.ensure_visible(force=True)
            before = native._user32.GetForegroundWindow()
            app.overlay.ensure_visible(force=True)
            results['forced_hide_restored_without_focus_change'] = app.overlay.isVisible() and before == native._user32.GetForegroundWindow()
            assert results['forced_hide_restored_without_focus_change']
        drag_start = None
        def drag(step):
            global drag_start
            w = app.overlay
            if step == 0:
                drag_start = w.pos()
                kind = QEvent.Type.MouseButtonPress
            elif step == 10: kind = QEvent.Type.MouseButtonRelease
            else: kind = QEvent.Type.MouseMove
            point = drag_start+w.text.pos()+w.text.rect().center()+QPoint(-step*10, -step*6)
            event = QMouseEvent(kind, QPointF(20, 10), QPointF(point), Qt.MouseButton.LeftButton,
                                Qt.MouseButton.NoButton if step == 10 else Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(w.text, event)
            if step == 10: results['drag_moved_indicator'] = w.pos() != drag_start
        def finish():
            ticks.stop()
            results['animation_frames'] = app.overlay.frames
            results['approx_animation_fps'] = round(app.overlay.frames/(time.monotonic()-started),1)
            app.cancel()
            results['cancel_stopped_animation_and_hid_indicator'] = not app.overlay.animation.isActive() and not app.overlay.isVisible()
            qt.quit()
        for ms, action in ((800,lambda: check_topmost('above_backdrop_initially')),
                           (1500,open_viewer),(2300,lambda: check_topmost('above_image_viewer')),
                           (3000,close_viewer),(3500,lambda: check_topmost('above_backdrop_after_viewer_close')),(4000,hide_restore),
                           (5200,app.overlay.toggle_compact),(6700,app.overlay.toggle_compact),
                           (9000,lambda: app.set_theme('dark',persist=False)),(11800,finish)):
            QTimer.singleShot(ms,guard(action))
        for step in range(11): QTimer.singleShot(7500+step*40,guard(lambda i=step: drag(i)))
        QTimer.singleShot(14000, qt.quit)
        qt.exec()
    results.update(status='failed' if errors else 'passed', errors=errors, scale=args.scale, native=args.native)
finally:
    cleanup()
(out/'verification.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
print(json.dumps(results))
if errors: raise RuntimeError('; '.join(errors))
