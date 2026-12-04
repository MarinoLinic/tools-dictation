"""Render and record owned Light/Dark/System controls; no mic or API access."""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'scripts'))

from PySide6.QtCore import QPoint, QTimer, QEvent
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QTabWidget, QScrollArea
from shiboken6 import isValid

from dictation import config
from dictation.app import DictationApp
from smoke_ui import QtRecorder, screen_tools


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--scale', type=float, default=1)
    parser.add_argument('--images-only', action='store_true')
    parser.add_argument('--minimum', action='store_true', help='Inspect the compact scrolling main window')
    parser.add_argument('--profiles-json', type=Path, help='Synthetic QA examples with raw/light/post text')
    args = parser.parse_args()
    out = args.output.resolve()
    expected = Path.home()/'agent-files/trash/project-reviews/tools-dictation'
    if not out.is_relative_to(expected.resolve()):
        parser.error('Use the tools-dictation project-review folder for isolated QA.')
    out.mkdir(parents=True, exist_ok=True)
    os.environ['QT_SCALE_FACTOR'] = str(args.scale)
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    for filename in ('SegUIVar.ttf','segoeui.ttf','seguisb.ttf','segoeuib.ttf'):
        path = Path(os.environ['WINDIR'])/'Fonts'/filename
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    folder = out/'config'
    settings = config.Settings(auto_insert=False)
    settings.theme = 'light'
    config.save(settings, folder)
    mocks = [patch('dictation.app.native.WindowsService'),
             patch('dictation.app.native.make_noactivate'),
             patch.object(DictationApp, '_schedule_retention'),
             patch('dictation.app.native.credential_exists', return_value=True)]
    for item in mocks:
        item.start()
    app = DictationApp(folder=folder)
    app.resize(470,480) if args.minimum else app.resize(530,740)
    app.timer.stop()
    app.show()
    app._received('This is a synthetic appearance review. The saved transcript stays available when the theme changes.', allow_auto=False)
    app.current_record.save_text('raw', app.text())
    app.current_record.set_state('ready')
    examples = {
        'raw': "Um, I think our little library needs later hours. The main thing is weekends. People work during the week, so maybe Saturday afternoons would help. Keep the current children's program. Also, I don't want higher membership fees.",
        'light': "I think our little library needs later hours. The main thing is weekends. People work during the week, so maybe Saturday afternoons would help. Keep the current children's program. I don't want higher membership fees.",
        'post': "I think our little library should offer later weekend hours, perhaps on Saturday afternoons, so people who work during the week can visit.\n\nThe current children's program should stay, and I don't want higher membership fees.",
    }
    if args.profiles_json:
        examples.update(json.loads(args.profiles_json.read_text(encoding='utf-8-sig')))
    assert all(isinstance(examples.get(key), str) for key in ('raw','light','post'))
    recorder = QtRecorder(app)
    errors = []
    shots = []
    layout_checks = []
    dialogs = []
    finished = False
    if not args.images_only:
        recorder.start(out/'theme-walkthrough.mp4')

    def screenshot(widget, name):
        widget.ensurePolished()
        if widget.layout() is not None:
            widget.layout().activate()
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        path = out/name
        if not widget.grab().save(str(path)):
            raise AssertionError('Could not save '+name)
        shots.append(str(path))

    def settings_dialog(tab=0):
        app.settings_dialog()
        dialog = app._settings_dialog
        tabs = dialog.findChild(QTabWidget)
        tabs.setCurrentIndex(tab)
        origin = app.mapToGlobal(QPoint(0,0))
        dialog.move(origin.x()+(app.width()-dialog.width())//2, origin.y()+max(24,(app.height()-dialog.height())//2))
        dialogs.append(dialog)
        return dialog

    def light_settings():
        screenshot(app, 'light-main.png')
        settings_dialog()

    def check_general():
        dialog = app._settings_dialog
        screenshot(dialog, 'light-settings.png')
        scroll = dialog.findChild(QTabWidget).currentWidget()
        reachable = {}
        for name in ('themeSelector','recordingLimit','backupCountSelector'):
            field = dialog.findChild(QComboBox, name)
            scroll.ensureWidgetVisible(field)
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            center = field.mapTo(scroll.viewport(), field.rect().center())
            reachable[name] = scroll.viewport().rect().contains(center)
        screenshot(dialog, 'light-settings-bottom.png')
        buttons = dialog.findChild(QDialogButtonBox)
        bottom = buttons.mapTo(dialog, QPoint(0,buttons.height())).y()
        layout_checks.append({'scale':args.scale,'dialog':[dialog.width(),dialog.height()],
                              'save_buttons_accessible':bottom <= dialog.height(),
                              'fields_reachable_by_scroll':reachable})
        assert bottom <= dialog.height() and all(reachable.values()), 'Settings controls are clipped'
        scroll.verticalScrollBar().setValue(0)

    def save_dark():
        dialog = app._settings_dialog
        selector = dialog.findChild(QComboBox, 'themeSelector')
        selector.setCurrentIndex(selector.findData('dark'))
        dialog.findChild(QDialogButtonBox).accepted.emit()
        screenshot(app, 'dark-main.png')

    def dark_recovery():
        app.recovery_dialog()
        dialog = app._recovery_dialog
        dialog.adjustSize()
        origin = app.mapToGlobal(QPoint(0,0))
        dialog.move(origin.x()+(app.width()-dialog.width())//2, origin.y()+100)
        dialogs.append(dialog)

    def dark_settings():
        screenshot(app._recovery_dialog, 'dark-recovery.png')
        app._recovery_dialog.reject()
        dialog = settings_dialog(1)
        model = dialog.findChild(QComboBox, 'cleanupModelSelector')
        model.showPopup()

    def dark_key():
        dialog = app._settings_dialog
        dialog.findChild(QComboBox, 'cleanupModelSelector').hidePopup()
        screenshot(dialog, 'dark-settings.png')
        dialog.reject()
        app.key_dialog()
        dialog = app._key_dialog
        origin = app.mapToGlobal(QPoint(0,0))
        dialog.move(origin.x()+60, origin.y()+240)
        dialogs.append(dialog)

    def post_settings():
        dialog = app._settings_dialog
        dialog.findChild(QComboBox, 'cleanupModelSelector').hidePopup()
        screenshot(dialog, 'dark-settings.png')
        selector = dialog.findChild(QComboBox, 'cleanupProfileSelector')
        selector.setCurrentIndex(selector.findData('post'))
        selector.showPopup()

    def save_post_settings():
        dialog = app._settings_dialog
        dialog.findChild(QComboBox, 'cleanupProfileSelector').hidePopup()
        screenshot(dialog, 'post-profile-settings.png')
        dialog.findChild(QDialogButtonBox).accepted.emit()

    def profile_preview(mode):
        app.clear_preview()
        app.cleanup_toggle.setChecked(True)
        app.cleanup_mode_selector.setCurrentIndex(app.cleanup_mode_selector.findData(mode))
        record = app._ensure_record()
        record.save_text('raw', examples['raw'])
        record.save_text('cleaned', examples[mode])
        record.set_state('ready', source_text_kind='cleaned')
        app._received(examples[mode], allow_auto=False)
        screenshot(app, mode+'-profile-preview.png')

    def profile_key():
        app.key_dialog()
        dialog = app._key_dialog
        dialog.move(app.mapToGlobal(QPoint(60,240)))
        dialogs.append(dialog)

    def dark_overlay():
        screenshot(app._key_dialog, 'dark-key-dialog.png')
        app._key_dialog.reject()
        app.overlay.setParent(app, app.overlay.windowFlags())
        app.overlay.move(app.mapToGlobal(QPoint(110,715)))
        app.overlay.show()

    def light_surfaces():
        screenshot(app.overlay, 'dark-indicator.png')
        app.overlay.hide()
        app.set_theme('light')
        app.recovery_dialog()
        dialog = app._recovery_dialog
        dialog.adjustSize()
        origin = app.mapToGlobal(QPoint(0,0))
        dialog.move(origin.x()+(app.width()-dialog.width())//2, origin.y()+100)
        dialogs.append(dialog)

    def capture_light_surfaces():
        dialog = app._recovery_dialog
        screenshot(dialog, 'light-recovery.png')
        dialog.reject()
        app.overlay.show()
        screenshot(app.overlay, 'light-indicator.png')
        app.overlay.hide()
        app.key_dialog()
        dialogs.append(app._key_dialog)

    def system_mode():
        screenshot(app._key_dialog, 'light-key-dialog.png')
        app._key_dialog.reject()
        app.set_theme('system')
        screenshot(app, 'system-main.png')

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        path, error = recorder.stop() if recorder.process is not None else (None,'')
        if error:
            errors.append(error)
        report = {'status':'passed' if not errors else 'failed', 'errors':errors,
                  'video':str(path) if path else None, 'screenshots':shots,
                  'layout_checks':layout_checks,
                  'system_resolved':app.resolved_theme,
                  'profile_example_source':str(args.profiles_json) if args.profiles_json else 'Fictional illustrative examples; no API call in this renderer.',
                  'scope':'Actual owned Qt widgets offscreen with Windows fonts; no microphone, user input, API key or network. Profile previews are supplied synthetic examples; the recording indicator is a layout demonstration only.'}
        if path:
            report['media'] = screen_tools.probe(path)
            import subprocess
            result = subprocess.run([screen_tools.ffmpeg_executable(), '-v','error','-i',str(path),'-f','null','-'],
                                    capture_output=True, creationflags=screen_tools.HIDDEN)
            report['full_decode_passed'] = result.returncode == 0
            if result.returncode:
                report['status'] = 'failed'
        (out/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False),flush=True)
        try:
            for dialog in dialogs:
                if isValid(dialog):
                    dialog.close()
            app.quit()
        finally:
            qt.exit(int(bool(errors)))

    def guarded(action):
        def execute():
            try:
                action()
            except Exception as exc:
                errors.append(str(exc))
                finish()
        return execute

    timeline = [(400,light_settings), (1400,check_general), (2800,save_dark), (4000,dark_recovery),
                (6000,dark_settings), (7600,post_settings), (9200,save_post_settings),
                (10200,lambda: profile_preview('light')), (12200,lambda: profile_preview('post')),
                (14200,profile_key), (15800,dark_overlay), (17500,light_surfaces),
                (18500,capture_light_surfaces), (20000,system_mode), (21800,finish)]
    def dispatch(index):
        if finished:
            return
        guarded(timeline[index][1])()
        if not finished and index+1 < len(timeline):
            delay = 120 if args.images_only else timeline[index+1][0]-timeline[index][0]
            QTimer.singleShot(delay, lambda: dispatch(index+1))
    QTimer.singleShot(120 if args.images_only else timeline[0][0], lambda: dispatch(0))
    watchdog = threading.Timer(45, lambda: os._exit(124))
    watchdog.daemon = True
    watchdog.start()
    try:
        code = qt.exec()
    finally:
        watchdog.cancel()
        for item in reversed(mocks):
            item.stop()
    if code or errors:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
