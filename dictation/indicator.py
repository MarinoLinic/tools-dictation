"""Nonactivating recording controls with transparent corners and bounded animation."""
from collections import deque
import math
import time

from PySide6.QtCore import Qt, QTimer, QRectF, QEvent
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame

from . import native, theme


class LevelMeter(QWidget):
    """Recent microphone levels, newest at the right edge."""

    columns = 32
    sample_period = .055

    def __init__(self, parent=None):
        super().__init__(parent)
        self.samples = deque(maxlen=self.columns)
        self.value = 0.0
        self.sample_time = 0.0
        self.smooth = True
        self.setFixedHeight(25)
        self.setMinimumWidth(200)
        self.setAccessibleName('Microphone level')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.reset()

    def reset(self):
        self.samples.clear()
        self.samples.extend([0.0] * self.columns)
        self.value = 0.0
        self.sample_time = 0.0
        self.update()

    def advance(self, value, dt, smooth):
        previous = self.value
        self.value = value
        self.smooth = smooth
        had_signal = smooth and max(self.samples) > .003
        if smooth:
            self.sample_time += dt
            while self.sample_time >= self.sample_period:
                self.samples.append(value)
                self.sample_time -= self.sample_period
        if abs(previous - value) > .0005 or had_signal:
            self.update()

    def paintEvent(self, event):
        strip = theme.STRIP
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(strip['meter']))
        painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
        phase = self.sample_time / self.sample_period
        samples = (*self.samples, self.value)
        inset = 9
        step = (self.width() - 2*inset) / self.columns
        width = min(3.2, step * .52)
        mid = self.height() / 2
        for index in range(self.columns):
            if self.smooth:
                level = samples[index] + (samples[index+1] - samples[index]) * phase
                if index == self.columns-1:
                    level = self.value
            else:
                level = max(0.0, min(1.0, self.value * self.columns - index))
            height = 2.5 + level * (self.height() - 8)
            color = QColor(strip['button'] if level > .009 else strip['track'])
            if self.smooth and level > .009:
                color.setAlphaF(.48 + .52 * index / (self.columns-1))
            painter.setBrush(color)
            x = inset + step * (index + .5) - width / 2
            painter.drawRoundedRect(QRectF(x, mid - height / 2, width, height), width/2, width/2)


class RecordingIndicator(QWidget):
    def __init__(self, stop, cancel):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle('Dictation recording')
        self.setObjectName('recordingIndicator')
        self.active = False
        self.user_positioned = False
        self.compact = False
        self._drag_offset = None
        self._source = None
        self._last_frame = None
        self._last_elapsed = None
        self._last_visibility_check = 0
        self.frames = 0
        self.smooth = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 11)
        layout.setSpacing(7)
        row = QHBoxLayout()
        row.setSpacing(7)
        live = QFrame()
        live.setObjectName('recordingDot')
        live.setFixedSize(6, 6)
        live.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(live)
        self.text = QLabel('Recording')
        self.text.setObjectName('recording')
        self.text.setCursor(Qt.CursorShape.SizeAllCursor)
        self.text.setToolTip('Drag to move')
        self.text.installEventFilter(self)
        row.addWidget(self.text)
        self.clock = QLabel('0:00')
        self.clock.setObjectName('recordingTime')
        self.clock.setAccessibleName('Elapsed recording time')
        self.clock.setMinimumWidth(52)
        self.clock.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.clock)
        row.addStretch()
        self.stop_button = self._button('Stop', stop, 'stopCapture')
        self.stop_button.setMinimumWidth(60)
        self.cancel_button = self._button('Cancel', cancel, 'indicatorCancel')
        self.compact_button = self._button('−', self.toggle_compact, 'indicatorCompact')
        self.compact_button.setFixedSize(30, 30)
        self.compact_button.setToolTip('Compact indicator')
        row.addWidget(self.stop_button)
        row.addWidget(self.cancel_button)
        row.addWidget(self.compact_button)
        layout.addLayout(row)
        self.meter = LevelMeter(self)
        layout.addWidget(self.meter)
        self.installEventFilter(self)
        self.animation = QTimer(self)
        self.animation.setTimerType(Qt.TimerType.PreciseTimer)
        self.animation.setInterval(16)
        self.animation.timeout.connect(self.animate)
        self.adjustSize()

    def _button(self, text, action, name):
        result = QPushButton(text, self)
        result.setObjectName(name)
        result.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        result.setCursor(Qt.CursorShape.PointingHandCursor)
        result.clicked.connect(action)
        return result

    def paintEvent(self, event):
        strip = theme.STRIP
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(strip['background']))
        painter.setPen(QPen(QColor(strip['border']), 1))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 16, 16)

    def begin(self, source, area):
        self._source = source
        self.active = True
        self._last_frame = time.monotonic()
        self._last_elapsed = None
        self.smooth = theme.allows_motion()
        self.animation.setInterval(16 if self.smooth and not self.compact else 100)
        self.meter.reset()
        self.clock.setText('0:00')
        if not self.user_positioned:
            self.move(area.center().x()-self.width()//2, area.bottom()-self.height()-24)
        self.clamp_position()
        self.show()
        self.ensure_visible(force=True)
        self.animation.start()

    def end(self):
        self.active = False
        self.animation.stop()
        self._source = None
        if self._drag_offset is not None:
            self.releaseMouse()
            self._drag_offset = None
        self.hide()

    def ensure_visible(self, force=False):
        if not self.active:
            return
        now = time.monotonic()
        if not force and now-self._last_visibility_check < .5:
            return
        self._last_visibility_check = now
        if not self.isVisible() or self.isMinimized():
            self.setWindowState(Qt.WindowState.WindowNoState)
            self.show()
        self.clamp_position()
        if QApplication.platformName() == 'windows':
            # Ownerless/topmost, without activating or moving focus from the draft.
            try:
                visible = native.keep_indicator_visible(int(self.winId()))
                if not visible and self._drag_offset is None:
                    # Refresh the layered surface as well as the native visible
                    # flag. This fixes windows that report visible while covered.
                    self.hide()
                    self.show()
                    native.keep_indicator_visible(int(self.winId()))
                self.raise_()
                self.update()
                if getattr(self, '_visibility_error', ''):
                    self.setToolTip('')
                self._visibility_error = ''
            except OSError as exc:
                # A transient desktop/window-manager failure must never stop
                # microphone capture. The next bounded check retries it.
                self.setToolTip('Windows could not restore the indicator; retrying.')
                self._visibility_error = str(exc)

    def animate(self):
        if not self.active or self._source is None:
            self.animation.stop()
            return
        now = time.monotonic()
        dt = min(.1, max(0, now-(self._last_frame or now)))
        self._last_frame = now
        seconds = int(self._source.seconds)
        if seconds != self._last_elapsed:
            self.clock.setText(f'{seconds//60}:{seconds%60:02d}')
            self._last_elapsed = seconds
        # Smooth 100 ms capture measurements at ~60 visual frames/s. Capture,
        # fsync, focus/UIA polling and network processing keep their own cadence.
        if not self.compact:
            target = min(1.0, math.sqrt(max(0, self._source.level)))
            tau = .045 if target > self.meter.value else .16
            level = self.meter.value + (target-self.meter.value) * (1-math.exp(-dt/tau))
            self.meter.advance(level if self.smooth else target, dt, self.smooth)
        self.frames += 1

    def toggle_compact(self):
        self.compact = not self.compact
        self.animation.setInterval(16 if self.smooth and not self.compact else 100)
        self.meter.reset()
        self.meter.setVisible(not self.compact)
        self.cancel_button.setVisible(not self.compact)
        self.compact_button.setText('+' if self.compact else '−')
        self.compact_button.setToolTip('Expand indicator' if self.compact else 'Compact indicator')
        self.layout().invalidate()
        self.layout().activate()
        self.setFixedSize(self.layout().sizeHint())
        self.clamp_position()

    def clamp_position(self):
        center = self.frameGeometry().center()
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(max(area.left(), min(self.x(), area.right()-self.width()+1)),
                  max(area.top(), min(self.y(), area.bottom()-self.height()+1)))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint()-self.pos()
            self.grabMouse()
            return True
        if event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
            self.move(event.globalPosition().toPoint()-self._drag_offset)
            self.user_positioned = True
            self.clamp_position()
            return True
        if event.type() == QEvent.Type.MouseButtonRelease and self._drag_offset is not None:
            self._drag_offset = None
            self.releaseMouse()
            return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        if self.active:
            event.ignore()
        else:
            self.animation.stop()
            event.accept()
