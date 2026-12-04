"""Verify a fresh hidden Qt helper, optionally through synthetic recording and recovery."""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'windows'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dictate
from dictation import config, native
from dictation.app import DictationApp
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--recording-flow', action='store_true',
                        help='also exercise the visible indicator and durable synthetic audio')
    args = parser.parse_args()
    recording_flow = args.recording_flow
    output = args.output.resolve()
    review_root = Path.home()/'agent-files/trash/project-reviews/tools-dictation'
    if not output.is_relative_to(review_root.resolve()):
        parser.error('Use an isolated tools-dictation project-review folder.')
    output.mkdir(parents=True, exist_ok=True)
    folder = output/'config'
    shortcut = None
    for key in ('F12', 'F11', 'F10', 'F9'):
        candidate = 'Ctrl+Alt+Shift+'+key
        modifiers, vk, _ = native.parse_hotkey(candidate)
        if native._user32.RegisterHotKey(None, 0x55A2, modifiers | 0x4000, vk):
            native._user32.UnregisterHotKey(None, 0x55A2)
            shortcut = candidate
            break
    if shortcut is None:
        raise RuntimeError('No isolated QA shortcut was available; no existing registration was changed.')
    settings = config.Settings(shortcut=shortcut, auto_insert=False)
    config.save(settings, folder)
    results = {'shortcut': shortcut, 'microphone_opened': False, 'api_requests': 0,
               'keystrokes_generated': False, 'target_text_read': False}
    errors = []
    transcript = 'Synthetic dictation saved after stopping from the global shortcut.'

    class SyntheticRecorder:
        level = .25
        finished = False

        def __init__(self, *, recovery_path, **_):
            self.path = recovery_path

        @property
        def seconds(self):
            return time.monotonic() - self.started

        def start(self, **_):
            self.path.write_bytes(b'\xe8\x03' * 32000)
            self.started = time.monotonic()

        def stop(self, **_):
            self.finished = True

        cancel = stop

    watchdog = threading.Timer(12, lambda: os._exit(124))
    watchdog.daemon = True
    watchdog.start()

    class BackgroundFixture(DictationApp):
        def __init__(self, *args, **kwargs):
            self.delivered_toggles = 0
            super().__init__(*args, **kwargs)
            QTimer.singleShot(500, self.dispatch_owned_message)
            if recording_flow:
                QTimer.singleShot(1750, self.check_recording)
                QTimer.singleShot(3000, self.finish)
            else:
                QTimer.singleShot(1600, self.finish)

        def toggle(self, target=None):
            self.delivered_toggles += 1
            if recording_flow:
                super().toggle(target)

        def check_recording(self):
            try:
                assert self.state == 'recording' and self.overlay.isVisible(), self.status.text()
                assert self.overlay.animation.isActive() and self.overlay.meter.value > 0, 'Recording meter did not move'
                assert self.overlay.clock.text() != '0:00', 'Recording timer did not advance'
                screen = QApplication.screenAt(self.overlay.frameGeometry().center()) or QApplication.primaryScreen()
                area = screen.availableGeometry()
                center = self.overlay.frameGeometry().center()
                assert abs(center.x() - area.center().x()) <= 2, 'Indicator was not centered'
                bottom_gap = area.bottom() - self.overlay.frameGeometry().bottom()
                assert 0 <= bottom_gap <= 72, f'Indicator was not near the bottom (gap {bottom_gap}px)'
                self.overlay.toggle_compact()
                assert self.overlay.stop_button.isVisible() and not self.overlay.cancel_button.isVisible(), 'Compact controls are incorrect'
                self.overlay.toggle_compact()
                self.overlay.hide()
                self.overlay.ensure_visible(force=True)
                assert self.overlay.isVisible(), 'Recording controls did not recover from a hide'
                assert self.current_record.pcm_path.stat().st_size == 64000, 'PCM fixture was not written'
                results.update(timer_advanced=True, meter_updated=True, bottom_center=True,
                               compact_stop_visible=True, popup_recovers=True)
                self.dispatch_owned_message()
            except BaseException as exc:
                errors.append(str(exc))

        def dispatch_owned_message(self):
            try:
                assert self.service.hotkey == shortcut, 'Native hotkey registration failed'
                assert self.service._thread.is_alive(), 'Native message thread exited'
                assert not self.isVisible(), f'Background controls were shown: {self.status.text()}'
                assert native._user32.PostMessageW(self.service.hwnd, 0x0312,
                                                   self.service._hotkey_id, 0)
            except BaseException as exc:
                errors.append(str(exc))

        def finish(self):
            try:
                expected = 2 if recording_flow else 1
                assert self.delivered_toggles == expected, 'Native hotkey events did not reach Qt'
                if recording_flow:
                    assert self.state == 'ready' and self.text() == transcript, self.status.text()
                    assert self.transcript.isVisible(), 'The main transcript editor did not appear'
                    assert not self.overlay.isVisible() and not self.overlay.animation.isActive(), 'Indicator stayed open after stopping'
                    saved = self.recovery.load(self.current_record.id)
                    assert saved.read_text('raw') == transcript
                    assert saved.pcm_path.stat().st_size == 64000
                    results.update(popup_closed_after_stop=True, transcript_editor_visible=True,
                                   raw_transcript_saved=True, audio_bytes=64000)
                else:
                    assert not self.isVisible(), f'Background controls were shown: {self.status.text()}'
                assert self.service.hotkey == shortcut
                assert self.service._thread.is_alive()
                results.update(started_hidden=True, hidden=not self.isVisible(), native_hotkey_registered=True,
                               qt_hotkey_events=self.delivered_toggles,
                               native_thread_alive=True, fresh_background_event_loop=True)
            except BaseException as exc:
                errors.append(str(exc))
            self.quit()

    try:
        with patch('dictation.app.DictationApp', BackgroundFixture), \
             patch('dictation.app.native.credential_exists', return_value=recording_flow), \
             patch('dictation.app.native.credential_read', return_value='fixture-only'), \
             patch('dictation.app.native.capture_target', return_value=None), \
             patch.object(DictationApp, '_schedule_retention'), \
             patch('dictation.app.AudioRecorder', side_effect=SyntheticRecorder) as microphone, \
             patch('dictation.api.Transcriber.transcribe', return_value=transcript) as api:
            result = dictate.main(['--background', '--config-dir', str(folder),
                                   '--instance-name', 'Marino.ToolsDictation.QA.'+uuid.uuid4().hex,
                                   '--credential-target', 'Marino.ToolsDictation.QA.NoCredential'])
            assert result == 0
            if errors:
                raise AssertionError("; ".join(errors))
            if recording_flow:
                microphone.assert_called_once()
                api.assert_called_once()
            else:
                microphone.assert_not_called()
                api.assert_not_called()
        results['passed'] = True
        (output/'verification.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
        print(json.dumps(results))
        return 0
    finally:
        watchdog.cancel()


if __name__ == '__main__':
    raise SystemExit(main())
