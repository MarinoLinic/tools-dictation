"""Inspect/record real recovery UI with isolated synthetic backups, never user input.

Usage: .venv/Scripts/python scripts/recovery_review.py OUTPUT
Layout: ... OUTPUT --layout-only --scale 1.5 --fixture-root PREVIOUS_OUTPUT/recovery
All outputs must be under agent-files/trash/project-reviews/tools-dictation.
No microphone, credentials, live API, user-window input or deletion is used.
"""
import argparse
from array import array
import json
import os
from pathlib import Path
import time
import subprocess
import sys
import traceback
from unittest.mock import MagicMock, patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'scripts'))

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QTabWidget

from dictation import config, native
from dictation.app import DictationApp
from dictation.recovery import RecoveryStore
from smoke_ui import QtRecorder, screen_tools


REVIEW_ROOT = Path.home()/'agent-files/trash/project-reviews/tools-dictation'


def contained(path):
    path = Path(path).resolve()
    if not path.is_relative_to(REVIEW_ROOT.resolve()):
        raise ValueError('Use the tools-dictation project review folder for isolated QA.')
    return path


def fixtures(folder):
    store = RecoveryStore(folder)
    records = store.list_records()
    if records:
        records.sort(key=lambda record: record.pcm_path.stat().st_size)
        assert len(records) == 2
        return store, records[0], records[1]
    raw = '\n\n'.join(
        f'Section {index}. This is fictional review text for the recovery demonstration. '
        'The complete transcript must remain available after insertion stops. '
        'No message should be submitted automatically.' for index in range(1, 10))
    created = []
    block = array('h', [2000]*16000).tobytes()
    for seconds in (600, 900):
        record = store.create({'model':'gpt-transcribe'})
        with record.pcm_path.open('xb') as audio:
            for _ in range(seconds):
                audio.write(block)
            audio.flush()
            os.fsync(audio.fileno())
        record.save_text('raw', raw+f'\n\nThis fictional backup has {seconds//60} minutes of synthetic PCM data.')
        record.set_state('transcribed')
        created.append(record)
    return store, *created


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--layout-only', action='store_true')
    parser.add_argument('--scale', type=float, default=1)
    parser.add_argument('--fixture-root', type=Path)
    args = parser.parse_args()
    out = contained(args.output)
    out.mkdir(parents=True, exist_ok=False)
    os.environ['QT_SCALE_FACTOR'] = str(args.scale)
    fixture_root = contained(args.fixture_root) if args.fixture_root else out/'recovery'
    store, first, second = fixtures(fixture_root)
    first.set_state('transcribed')
    second.set_state('transcribed')
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)
    fonts = Path(os.environ['WINDIR'])/'Fonts'
    for name in ('SegUIVar.ttf', 'segoeui.ttf', 'seguisb.ttf', 'segoeuib.ttf'):
        if (fonts/name).exists():
            QFontDatabase.addApplicationFont(str(fonts/name))
    config.save(config.Settings(auto_insert=False), out/'config')
    mocks = [patch('dictation.app.native.WindowsService'),
             patch('dictation.app.DictationApp._schedule_retention'),
             patch('dictation.app.native.make_noactivate'),
             patch('dictation.app.native.credential_exists', return_value=True),
             patch.object(QApplication, 'clipboard', return_value=MagicMock())]
    for mock in mocks:
        mock.start()
    app = DictationApp(folder=out/'config', recovery_root=store.root)
    app.load_record(first)
    app.resize(680, 820)
    app.show()
    results = {'scope': 'Actual offscreen Qt widgets, synthetic PCM durations and fictional text. '
                'Native insertion interruption is simulated; no microphone, API, credentials, user fields or deletion.',
               'fixture_root':str(store.root), 'scale':args.scale}

    def close_dialogs():
        for combo in app.findChildren(QComboBox):
            combo.hidePopup()
        for dialog in app.findChildren(QDialog):
            if dialog.isVisible():
                dialog.reject()

    def wait_for_recovery(dialog):
        for _ in range(150):
            if dialog._scan_cancel is None:
                return
            QApplication.processEvents()
            time.sleep(.02)
        raise AssertionError('Synthetic recovery metadata did not finish loading.')

    def select_record(dialog, identifier):
        wait_for_recovery(dialog)
        assert dialog.select_record(identifier), 'Synthetic backup is missing from Recovery.'

    def interrupt():
        app.load_record(first)
        raw = first.available_text()
        app.target = native.Target(111, 222, 333, 'Owned synthetic destination', (42,1), 222, True)
        error = native.InsertionError('Synthetic focus interruption.', inserted_units=80,
                                      accepted_events=160, progress_uncertain=True, reason='focus')
        synthetic_paste = MagicMock()
        synthetic_paste.paste.side_effect = error
        with patch('dictation.app.native.insert_text', side_effect=error), \
             patch.object(app, 'clipboard_paste', synthetic_paste):
            app.insert()
        assert app.text() == raw
        assert app.insertion_blocked and app.progress_uncertain
        assert not app.remaining_button.isEnabled()
        assert first.pcm_path.stat().st_size == 600*16000*2
        results['interrupted_preview_retained'] = True
        app.grab().save(str(out/'interrupted-preview.png'))

    def settings_cleanup():
        app.settings_dialog()
        dialog = app._settings_dialog
        tabs = dialog.findChild(QTabWidget)
        tabs.setCurrentIndex(next(i for i in range(tabs.count()) if 'cleanup' in tabs.tabText(i).lower()))
        return dialog

    def validate_main_layout():
        def span(widget):
            point = widget.mapTo(app, QPoint(0,0))
            return point.y(), point.y()+widget.height()
        assert span(app.record_button)[1] <= span(app.destination)[0], 'Record controls overlap their destination text.'
        assert span(app.transcript)[1] <= span(app.insert_button)[0], 'Preview overlaps insertion controls.'
        assert app.insert_button.height() >= 30, 'Insertion controls were compressed.'

    if args.layout_only:
        def layouts():
            try:
                interrupt()
                app.resize(470,550)
                qt.processEvents()
                pixmap = app.grab()
                pixmap.save(str(out/'main-minimum.png'))
                results['main_logical_size'] = [app.width(),app.height()]
                results['dpr'] = pixmap.devicePixelRatio()
                validate_main_layout()
                app.recovery_dialog()
                dialog = app._recovery_dialog
                wait_for_recovery(dialog)
                dialog.resize(600,520)
                qt.processEvents()
                dialog.grab().save(str(out/'recovery-minimum.png'))
                results['recovery_logical_size'] = [dialog.width(),dialog.height()]
                dialog.reject()
                dialog = settings_cleanup()
                qt.processEvents()
                dialog.grab().save(str(out/'settings-minimum.png'))
                results['settings_logical_size'] = [dialog.width(),dialog.height()]
                results['status'] = 'passed'
            except Exception as exc:
                results.update(status='failed', error=str(exc) or traceback.format_exc())
            (out/'verification.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
            print(json.dumps(results),flush=True)
            close_dialogs()
            app.quit()
        QTimer.singleShot(100, layouts)
        try:
            qt.exec()
        finally:
            if not app.closed:
                app.quit()
            for mock in reversed(mocks):
                mock.stop()
        if results.get('status') != 'passed':
            raise RuntimeError(results.get('error','Layout checks failed'))
        return

    recorder = QtRecorder(app)
    recorder.start(out/'recovery-walkthrough.mp4')
    errors = []
    finished = False

    def guarded(action):
        def call():
            if finished:
                return
            try:
                action()
            except Exception as exc:
                errors.append(str(exc) or traceback.format_exc())
                finish()
        return call

    def hide_preview():
        assert app.clear_preview('Preview hidden. Saved audio and text remain in Recovery.')
        assert not app.text()
        assert first.available_text()

    def open_recovery():
        app.recovery_dialog()
        wait_for_recovery(app._recovery_dialog)
        app._recovery_dialog.grab().save(str(out/'recovery-list.png'))

    def restore():
        dialog = app._recovery_dialog
        select_record(dialog,first.id)
        dialog.open_selected()
        assert app.text() == first.available_text()
        assert app.progress_uncertain and app.insertion_blocked
        results['dismissed_preview_restored'] = True
        app.grab().save(str(out/'restored-preview.png'))

    def limits():
        app.settings_dialog()
        dialog = app._settings_dialog
        choice = dialog.findChild(QComboBox,'recordingLimit')
        assert [choice.itemData(i) for i in range(choice.count())] == list(config.RECORDING_LIMITS)
        choice.showPopup()

    def models():
        close_dialogs()
        dialog = settings_cleanup()
        choice = dialog.findChild(QComboBox,'cleanupModelSelector')
        assert choice.count() >= 5
        choice.showPopup()

    def efforts():
        dialog = app._settings_dialog
        choice = dialog.findChild(QComboBox,'cleanupModelSelector')
        choice.hidePopup()
        choice.setCurrentText('gpt-6.1-sol')
        effort = dialog.findChild(QComboBox,'cleanupEffortSelector')
        assert effort.findData('none') < 0
        effort.showPopup()
        dialog.grab().save(str(out/'model-settings.png'))

    def done():
        close_dialogs()
        app.recovery_dialog()
        dialog = app._recovery_dialog
        select_record(dialog,first.id)
        dialog.mark_done()
        assert store.load(first.id).completed
        assert first.pcm_path.exists() and second.pcm_path.exists()
        results['mark_done_keeps_files'] = True
        dialog.grab().save(str(out/'completed-backup.png'))

    def long_copy():
        close_dialogs()
        app.load_record(second)
        app._received(second.available_text(),allow_auto=False)
        raw = app.text()
        assert len(raw) > config.DIRECT_INPUT_LIMIT
        app.copy()
        assert app.text() == raw
        assert not store.load(second.id).completed
        results['long_copy_keeps_full_preview_and_backup'] = True
        app.grab().save(str(out/'long-copy-preview.png'))

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        video,error = recorder.stop()
        if error:
            errors.append(error)
        results.update(status='failed' if errors else 'passed', errors=errors,
                       video=str(video), frames=recorder.frames, media=screen_tools.probe(video))
        (out/'verification.json').write_text(json.dumps(results,indent=2),encoding='utf-8')
        print(json.dumps(results),flush=True)
        close_dialogs()
        app.quit()

    for milliseconds,action in ((800,interrupt),(4800,hide_preview),(5800,open_recovery),
                                (8500,restore),(10500,limits),(13000,models),(15000,efforts),
                                (17500,done),(20000,long_copy)):
        QTimer.singleShot(milliseconds,guarded(action))
    QTimer.singleShot(23000,finish)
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
