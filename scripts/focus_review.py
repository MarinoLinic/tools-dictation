"""Real Windows focus/insertion QA, restricted to a separate owned scratch app."""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PySide6.QtWidgets import QApplication
from dictation import config, native
from dictation.app import DictationApp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    out = args.output.resolve()
    allowed = Path.home()/'agent-files/trash/project-reviews/tools-dictation'
    if not out.is_relative_to(allowed.resolve()):
        parser.error('Use the Dictation project-review folder.')
    out.mkdir(parents=True, exist_ok=False)
    original_foreground = native._user32.GetForegroundWindow()
    process = subprocess.Popen([sys.executable, str(ROOT/'scripts/draft_target.py'), str(out), 'Dictation focus check'],
                               creationflags=0x08000000)
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    config.save(config.Settings(), out/'config')
    command_id = 0
    draft_pid = 0
    original_capture = native.capture_target
    last_target = None
    import comtypes.client
    interfaces = comtypes.client.GetModule(str(Path(native.os.environ['WINDIR'])/'System32/UIAutomationCore.dll'))
    automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)

    def scoped_capture():
        nonlocal last_target
        identity = native._identity(native._user32.GetForegroundWindow())
        if identity and identity[0] == draft_pid:
            last_target = original_capture()
            return last_target
        return None

    def editable_target():
        target = scoped_capture()
        return target if target and target.editable and target.runtime_id else None

    def wait_for(predicate, timeout=5):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            qt.processEvents()
            result = predicate()
            if result:
                return result
            time.sleep(.04)
        details = {'native_foreground_is_owned':bool(native._identity(native._user32.GetForegroundWindow()) and
                   native._identity(native._user32.GetForegroundWindow())[0] == draft_pid),
                   'runtime_id':list(last_target.runtime_id or ()) if last_target else None,
                   'element_pid':last_target.element_pid if last_target else None,
                   'editable':last_target.editable if last_target else None,
                   'password':last_target.password if last_target else None}
        raise AssertionError('Owned focus fixture did not reach the requested state. '+json.dumps(details))

    def report():
        try:
            return json.loads((out/'draft.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def command(action):
        nonlocal command_id
        command_id += 1
        if draft_pid:
            native._user32.AllowSetForegroundWindow(draft_pid)
        temporary = out/'command.tmp'
        temporary.write_text(json.dumps({'id':command_id, 'action':action}), encoding='utf-8')
        temporary.replace(out/'command.json')
        wait_for(lambda: report().get('command') == command_id)
        if action in ('first', 'second'):
            foreground(report()['hwnd'])
            root = automation.ElementFromHandle(report()['hwnd'])
            condition = automation.CreatePropertyCondition(30003, 50004)
            fields = root.FindAll(4, condition)
            if fields.Length >= 2:
                fields.GetElement(0 if action == 'first' else 1).SetFocus()

    def foreground(hwnd):
        identity = native._identity(hwnd)
        if not identity or identity[0] not in (draft_pid, native.os.getpid()):
            raise AssertionError('Focus QA can activate only its own windows.')
        switch = native._user32.SwitchToThisWindow
        switch.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        switch.restype = None
        switch(hwnd, True)

    def pause():
        deadline = time.monotonic()+1.1
        while time.monotonic() < deadline:
            qt.processEvents()
            time.sleep(.04)

    app = None
    with patch('dictation.app.native.WindowsService'), \
         patch('dictation.app.native.credential_exists', return_value=True), \
         patch.object(DictationApp, '_restore_latest'), \
         patch.object(DictationApp, '_schedule_retention'), \
         patch('dictation.app.native.capture_target', side_effect=scoped_capture):
        try:
            app = DictationApp(folder=out/'config')
            app.timer.stop()
            draft_pid = wait_for(lambda: report().get('pid'))
            command('first')
            first = wait_for(editable_target)
            assert first.editable and first.runtime_id
            command('record')
            pause()
            app.state = 'recording'
            app.target = first
            app._follow_focus = True
            app.show()
            foreground(int(app.winId()))
            wait_for(lambda: native._user32.GetForegroundWindow() == int(app.winId()))
            app._focus_changed(None)
            assert native.same_field(app.target, first)
            pause()
            command('first')
            returned = wait_for(editable_target)
            assert native.same_field(first, returned)
            app._focus_changed(returned)
            app._received('Returned to the original field. ')
            wait_for(lambda: report().get('first') == 'Returned to the original field. ')
            pause()
            app.clear_preview()
            app.state = 'cleaning'
            app.target = first
            app._follow_focus = True
            command('second')
            second = wait_for(editable_target)
            assert not native.same_field(first, second)
            app._focus_changed(second)
            app._received('The latest selected field receives this text.')
            wait_for(lambda: report().get('second') == 'The latest selected field receives this text.')
            pause()
            app.clear_preview()
            app.state = 'cleaning'
            app.target = second
            app._follow_focus = True
            app.show()
            foreground(int(app.winId()))
            wait_for(lambda: native._user32.GetForegroundWindow() == int(app.winId()))
            app._received('Finished while away, inserted on return.')
            assert app._pending_insert
            pause()
            command('first')
            current = wait_for(editable_target)
            app._focus_changed(current)
            app._focus_changed(current)
            expected_first = 'Returned to the original field. Finished while away, inserted on return.'
            wait_for(lambda: report().get('first') == expected_first)
            pause()
            # A long transcript must use the normal automatic path, with one
            # paste instead of thousands of simulated character events.
            app.clear_preview()
            app.state = 'transcribing'
            app.target = first
            app._follow_focus = True
            command('second')
            current = wait_for(editable_target)
            app._focus_changed(current)
            long_text = ('Long dictation with č and 😀.\n'*2500)
            app._received(long_text)
            expected_second = 'The latest selected field receives this text.'+long_text
            wait_for(lambda: report().get('second') == expected_second)
            wait_for(lambda: app.clipboard_paste.original is None)
            pause()
            command('stop_record')
            final = report()
            assert final['second'] == expected_second
            assert final['first'] == expected_first
            assert final['enter_key_events'] == 0
            assert not app.current_record.completed
            results = {'returned_to_original':True, 'latest_field_followed':True,
                       'pending_insert_once_on_return':True, 'enter_events':0,
                       'automatic_long_paste_characters':len(long_text),
                       'clipboard_restore_finished':app.clipboard_paste.original is None,
                       'source_saved':app.current_record.available_text() == long_text,
                       'scope':'Real UIA/native insertion into two owned Qt fields. Synthetic text, no microphone/API/user chats.',
                       'video':str(out/'focus-walkthrough.mp4')}
            (out/'verification.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
            print(json.dumps(results), flush=True)
        finally:
            if app is not None:
                app.quit()
            (out/'close-target').write_text('close', encoding='utf-8')
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(3)
            if native._user32.IsWindow(original_foreground):
                native._user32.SetForegroundWindow(original_foreground)
            native.focus_probe.close()


if __name__ == '__main__':
    main()
