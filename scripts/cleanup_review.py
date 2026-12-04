"""Record actual cleanup controls offscreen, without touching desktop focus.

Usage: .venv/Scripts/python scripts/cleanup_review.py OUTPUT LIVE_QA.json
Input JSON: {"raw": "synthetic spoken text", "cleaned": "API result", "model": "..."}.
No microphone, user input, credentials or API access occurs in this renderer.
"""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QDialogButtonBox, QTabWidget

from dictation import config
from dictation.app import DictationApp
from smoke_ui import QtRecorder, screen_tools


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = Path(sys.argv[2]).resolve()
    data = json.loads(source.read_text(encoding='utf-8-sig'))
    assert isinstance(data.get('raw'), str) and isinstance(data.get('cleaned'), str)
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    fonts = Path(os.environ['WINDIR']) / 'Fonts'
    for name in ('SegUIVar.ttf', 'segoeui.ttf', 'seguisb.ttf', 'segoeuib.ttf'):
        if (fonts / name).exists():
            QFontDatabase.addApplicationFont(str(fonts / name))
    config.save(config.Settings(auto_insert=False), out / 'config')
    mocks = [patch('dictation.app.native.WindowsService'),
             patch('dictation.app.DictationApp._schedule_retention'),
             patch('dictation.app.native.make_noactivate'),
             patch('dictation.app.native.credential_exists', return_value=True)]
    for mock in mocks:
        mock.start()
    app = DictationApp(folder=out / 'config')
    app.resize(680, 800)
    app.show()
    recorder = QtRecorder(app)
    recorder.start(out / 'cleanup-walkthrough.mp4')
    errors = []
    finished = False

    def guarded(action):
        def call():
            try:
                action()
            except Exception as exc:
                errors.append(str(exc))
                finish()
        return call

    def close_dialogs():
        for combo in app.findChildren(QComboBox):
            combo.hidePopup()
        for dialog in app.findChildren(QDialog):
            if dialog.isVisible():
                dialog.reject()

    def enable():
        assert not app.cleanup_toggle.isChecked()
        app.cleanup_toggle.click()
        assert app.settings.cleanup_enabled
        app.grab().save(str(out / 'cleanup-enabled.png'))

    def model_list():
        dialog = app._settings_dialog
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        assert model is not None
        model.showPopup()

    def cleanup_settings():
        app.settings_dialog()
        tabs = app._settings_dialog.findChild(QTabWidget)
        assert tabs is not None
        index = next((i for i in range(tabs.count()) if 'cleanup' in tabs.tabText(i).lower()), None)
        assert index is not None
        tabs.setCurrentIndex(index)

    def select_terra():
        dialog = app._settings_dialog
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        model.hidePopup()
        model.setCurrentText('gpt-6.1-terra')
        effort = dialog.findChild(QComboBox, 'cleanupEffortSelector')
        index = effort.findData('medium')
        assert index >= 0
        effort.setCurrentIndex(index)
        dialog.grab().save(str(out / 'cleanup-settings.png'))

    def use_light_model():
        dialog = app._settings_dialog
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        model.setCurrentText(data.get('model', 'gpt-6-luna'))
        effort = dialog.findChild(QComboBox, 'cleanupEffortSelector')
        index = effort.findData('none')
        assert index >= 0
        effort.setCurrentIndex(index)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()

    def cleaned_preview():
        app.generation += 1
        app.state = 'cleaning'
        app.events.put(('transcript', (app.generation, data['cleaned'])))
        app.poll()
        assert app.text() == data['cleaned']
        app.grab().save(str(out / 'cleaned-preview.png'))

    def failure_preview():
        app.clear_preview()
        app.generation += 1
        app.state = 'cleaning'
        app.events.put(('cleanup_error', (app.generation, data['raw'], 'Synthetic cleanup unavailable.')))
        app.poll()
        assert app.text() == data['raw']
        assert app.last_audio is None
        app.grab().save(str(out / 'original-preview.png'))

    def disable():
        app.clear_preview()
        app.cleanup_toggle.click()
        assert not app.settings.cleanup_enabled
        app.grab().save(str(out / 'cleanup-off.png'))

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        video, error = recorder.stop()
        if error:
            errors.append(error)
        report = {
            'status': 'failed' if errors else 'passed',
            'errors': errors,
            'video': str(video),
            'frames': recorder.frames,
            'media': screen_tools.probe(video),
            'source': str(source),
            'scope': 'Actual Qt widgets rendered offscreen with Windows Segoe fonts. Demonstrates cleanup toggle, model/effort settings, cleaned synthetic preview and cleanup-failure recovery. API results supplied by separate synthetic QA; no live recording or API calls in this renderer.',
        }
        (out / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
        close_dialogs()
        app.quit()

    QTimer.singleShot(800, guarded(enable))
    QTimer.singleShot(1800, guarded(cleanup_settings))
    QTimer.singleShot(2600, guarded(model_list))
    QTimer.singleShot(4400, guarded(select_terra))
    QTimer.singleShot(6500, guarded(use_light_model))
    QTimer.singleShot(7500, guarded(cleaned_preview))
    QTimer.singleShot(11000, guarded(failure_preview))
    QTimer.singleShot(14500, guarded(disable))
    QTimer.singleShot(17000, finish)
    try:
        qt.exec()
    finally:
        if recorder.process is not None:
            recorder.stop()
        if not app.closed:
            app.quit()
        for mock in reversed(mocks):
            mock.stop()
    if errors:
        raise RuntimeError('; '.join(errors))


if __name__ == '__main__':
    main()
