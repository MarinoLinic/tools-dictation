"""Isolated indicator geometry, lifetime, animation and focus policies; no mic/API."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from PySide6.QtCore import Qt, QPointF, QEvent
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from dictation import theme, native
from dictation.indicator import RecordingIndicator


class IndicatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        theme.apply(self.qt, 'light')
        self.stop, self.cancel = Mock(), Mock()
        self.widget = RecordingIndicator(self.stop, self.cancel)
        self.source = SimpleNamespace(seconds=3.5, level=.25)
        with patch('dictation.theme.allows_motion', return_value=True):
            self.widget.begin(self.source, self.qt.primaryScreen().availableGeometry())

    def tearDown(self):
        self.widget.end()
        self.widget.close()
        self.widget.deleteLater()
        self.qt.processEvents()

    def test_native_surface_has_transparent_rounded_corners_in_both_themes(self):
        self.assertTrue(self.widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        for mode in ('light', 'dark'):
            theme.apply(self.qt, mode)
            self.widget.update(); self.qt.processEvents()
            image = self.widget.grab().toImage()
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertGreater(image.pixelColor(image.width()//2, image.height()//2).alpha(), 240)

    def test_unexpected_hide_or_close_recovers_only_during_recording(self):
        self.widget.hide()
        self.widget.ensure_visible(force=True)
        self.assertTrue(self.widget.isVisible())
        self.widget.close()
        self.assertTrue(self.widget.isVisible())
        self.widget.end()
        self.widget.ensure_visible(force=True)
        self.assertFalse(self.widget.isVisible())
        self.assertFalse(self.widget.animation.isActive())

    def test_compact_mode_keeps_stop_and_restores_controls(self):
        old = self.widget.size()
        self.widget.toggle_compact()
        self.assertTrue(self.widget.stop_button.isVisible())
        self.assertFalse(self.widget.cancel_button.isVisible())
        self.assertFalse(self.widget.meter.isVisible())
        self.assertLess(self.widget.height(), old.height())
        self.widget.stop_button.click(); self.stop.assert_called_once()
        self.widget.toggle_compact()
        self.assertTrue(self.widget.cancel_button.isVisible())
        self.widget.cancel_button.click(); self.cancel.assert_called_once()

    def test_animation_is_smoothed_and_has_no_idle_timer(self):
        self.assertEqual(self.widget.animation.interval(), 16)
        self.widget._last_frame = time.monotonic()-.016
        self.widget.animate()
        self.assertGreater(self.widget.meter.value, 0)
        self.assertLess(self.widget.meter.value, .5)
        self.assertEqual(self.widget.clock.text(), '0:03')
        self.widget.end(); frames = self.widget.frames
        self.widget.animate()
        self.assertEqual(self.widget.frames, frames)

    def test_reduced_motion_uses_capture_rate_without_interpolation(self):
        self.widget.end()
        with patch('dictation.theme.allows_motion', return_value=False):
            self.widget.begin(self.source, self.qt.primaryScreen().availableGeometry())
        self.assertEqual(self.widget.animation.interval(), 100)
        self.widget.animate()
        self.assertEqual(self.widget.meter.value, 0.5)

    def test_meter_history_tracks_loudness_and_clears_on_compact(self):
        meter = self.widget.meter
        meter.advance(.7, meter.sample_period, smooth=True)
        meter.advance(.2, meter.sample_period, smooth=True)
        self.assertEqual(list(meter.samples)[-2:], [.7, .2])
        self.assertEqual(meter.value, .2)
        self.widget.toggle_compact()
        self.assertEqual(max(meter.samples), 0)
        self.assertEqual(self.widget.animation.interval(), 100)

    def test_dragged_position_survives_next_recording(self):
        widget = self.widget
        widget.move(40, 40)
        def send(kind, point, buttons):
            event = QMouseEvent(kind, QPointF(20, 10), QPointF(point), Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(widget.text, event)
        with patch.object(widget, 'grabMouse'), patch.object(widget, 'releaseMouse'):
            send(QEvent.Type.MouseButtonPress, widget.pos()+widget.text.pos(), Qt.MouseButton.LeftButton)
            send(QEvent.Type.MouseMove, widget.pos()+widget.text.pos()+widget.rect().center(), Qt.MouseButton.LeftButton)
            send(QEvent.Type.MouseButtonRelease, widget.pos(), Qt.MouseButton.NoButton)
        position = widget.pos()
        self.assertTrue(widget.user_positioned)
        self.assertNotEqual(position.x(), 40)
        widget.end(); widget.begin(self.source, self.qt.primaryScreen().availableGeometry())
        self.assertEqual(widget.pos(), position)

    def test_native_repair_never_activates_the_destination(self):
        functions = {'IsIconic': Mock(return_value=False), 'SetWindowPos': Mock(return_value=True),
                     'GetWindow': Mock(return_value=0),
                     'GetWindowRect': Mock(return_value=False)}
        with patch.object(native, 'make_noactivate', return_value=123), patch.object(native, '_set_style', return_value=0), patch.object(native, '_signature', side_effect=lambda dll, name, *args: functions[name]), patch.object(native._user32, 'SetForegroundWindow') as activate:
            native.keep_indicator_visible(123)
        activate.assert_not_called()
        self.assertEqual(functions['SetWindowPos'].call_args.args[-1], 0x253)

    def test_reported_visible_but_covered_surface_is_refreshed(self):
        with patch.object(QApplication, 'platformName', return_value='windows'), \
             patch('dictation.indicator.native.keep_indicator_visible', side_effect=[False, True]) as keep, \
             patch.object(self.widget, 'hide', wraps=self.widget.hide) as hide, \
             patch.object(self.widget, 'raise_'):
            self.widget.ensure_visible(force=True)
        hide.assert_called_once()
        self.assertEqual(keep.call_count, 2)
        self.assertTrue(self.widget.active)
        self.assertTrue(self.widget.isVisible())
