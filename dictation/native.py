"""Small Windows adapters for credentials, Unicode insertion, shortcuts and tray.

No credential, clipboard or input operation happens merely by importing this module.
Unicode insertion deliberately never synthesizes Enter or changes the clipboard.
Some target applications can handle Unicode newlines differently; keep the transcript
available in the main window for correction/copy fallback.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass
import os
import queue
import threading
import time

from dictation import focus as focus_probe


CREDENTIAL_TARGET = "Marino.ToolsDictation.OpenAI"
ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
LONG_PTR = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD),
                ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND),
                ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
                ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
                ("rcCaret", wt.RECT)]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [("Flags", wt.DWORD), ("Type", wt.DWORD),
                ("TargetName", wt.LPWSTR), ("Comment", wt.LPWSTR),
                ("LastWritten", wt.FILETIME), ("CredentialBlobSize", wt.DWORD),
                ("CredentialBlob", ctypes.POINTER(wt.BYTE)), ("Persist", wt.DWORD),
                ("AttributeCount", wt.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wt.LPWSTR), ("UserName", wt.LPWSTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wt.DWORD), ("data", _INPUTUNION)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", wt.BYTE * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
                ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT),
                ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
                ("szInfo", wt.WCHAR * 256), ("uTimeoutOrVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def _signature(dll, name, restype, *argtypes):
    function = getattr(dll, name)
    function.restype = restype
    function.argtypes = list(argtypes)
    return function


_signature(_user32, "GetForegroundWindow", wt.HWND)
_signature(_user32, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_signature(_user32, "GetGUIThreadInfo", wt.BOOL, wt.DWORD, ctypes.POINTER(GUITHREADINFO))
_signature(_user32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
_signature(_user32, "IsWindow", wt.BOOL, wt.HWND)
_signature(_user32, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
_signature(_user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
_signature(_user32, "GetAsyncKeyState", wt.SHORT, ctypes.c_int)
_signature(_user32, "SendInput", wt.UINT, wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_signature(_user32, "RegisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
_signature(_user32, "UnregisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int)
_signature(_user32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_signature(_user32, "PostQuitMessage", None, ctypes.c_int)
_signature(_user32, "DefWindowProcW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_signature(_user32, "RegisterClassW", wt.ATOM, ctypes.POINTER(WNDCLASSW))
_signature(_user32, "UnregisterClassW", wt.BOOL, wt.LPCWSTR, wt.HINSTANCE)
_signature(_user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR,
           wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
           wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p)
_signature(_user32, "DestroyWindow", wt.BOOL, wt.HWND)
_signature(_user32, "GetMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_signature(_user32, "TranslateMessage", wt.BOOL, ctypes.POINTER(wt.MSG))
_signature(_user32, "DispatchMessageW", LRESULT, ctypes.POINTER(wt.MSG))
_signature(_user32, "LoadIconW", wt.HICON, wt.HINSTANCE, wt.LPCWSTR)
_signature(_user32, "CreatePopupMenu", wt.HMENU)
_signature(_user32, "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, ULONG_PTR, wt.LPCWSTR)
_signature(_user32, "TrackPopupMenu", wt.UINT, wt.HMENU, wt.UINT, ctypes.c_int,
           ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p)
_signature(_user32, "GetCursorPos", wt.BOOL, ctypes.POINTER(wt.POINT))
_signature(_user32, "DestroyMenu", wt.BOOL, wt.HMENU)
_signature(_user32, "SetTimer", ULONG_PTR, wt.HWND, ULONG_PTR, wt.UINT, ctypes.c_void_p)
_signature(_user32, "KillTimer", wt.BOOL, wt.HWND, ULONG_PTR)
_signature(_kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
_signature(_kernel32, "CreateMutexW", wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
_signature(_kernel32, "CreateEventW", wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)
_signature(_kernel32, "OpenEventW", wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)
_signature(_kernel32, "SetEvent", wt.BOOL, wt.HANDLE)
_signature(_kernel32, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
_signature(_kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
_signature(_advapi32, "CredReadW", wt.BOOL, wt.LPCWSTR, wt.DWORD, wt.DWORD,
           ctypes.POINTER(ctypes.POINTER(CREDENTIALW)))
_signature(_advapi32, "CredWriteW", wt.BOOL, ctypes.POINTER(CREDENTIALW), wt.DWORD)
_signature(_advapi32, "CredFree", None, ctypes.c_void_p)
_signature(_shell32, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))

_get_style = _signature(_user32, "GetWindowLongPtrW" if ctypes.sizeof(ctypes.c_void_p) == 8 else "GetWindowLongW",
                        LONG_PTR, wt.HWND, ctypes.c_int)
_set_style = _signature(_user32, "SetWindowLongPtrW" if ctypes.sizeof(ctypes.c_void_p) == 8 else "SetWindowLongW",
                        LONG_PTR, wt.HWND, ctypes.c_int, LONG_PTR)


def _credential(target, include_blob):
    pointer = ctypes.POINTER(CREDENTIALW)()
    if not _advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):
        error = ctypes.get_last_error()
        if error == 1168:
            return None
        raise ctypes.WinError(error)
    try:
        if not include_blob:
            return True
        value = pointer.contents
        return ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize).decode('utf-8')
    finally:
        _advapi32.CredFree(pointer)


def credential_exists(target=CREDENTIAL_TARGET):
    return bool(_credential(target, False))


def credential_read(target=CREDENTIAL_TARGET):
    return _credential(target, True)


def credential_write(key, target=CREDENTIAL_TARGET):
    key = key.strip()
    encoded = key.encode('utf-8')
    if not encoded or len(encoded) > 2560:
        raise ValueError('The API key is empty or exceeds the Windows credential size limit.')
    buffer = (wt.BYTE * len(encoded)).from_buffer_copy(encoded)
    value = CREDENTIALW()
    value.Type = 1  # CRED_TYPE_GENERIC
    value.TargetName = target
    value.CredentialBlobSize = len(encoded)
    value.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(wt.BYTE))
    value.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE: current user, persists across sign-ins.
    value.UserName = 'OpenAI API'
    if not _advapi32.CredWriteW(ctypes.byref(value), 0):
        raise ctypes.WinError(ctypes.get_last_error())


@dataclass(frozen=True)
class Target:
    hwnd: int
    pid: int
    focus: int
    title: str
    runtime_id: tuple[int, ...] | None = None
    element_pid: int = 0
    editable: bool = False
    password: bool = False


def _identity(hwnd):
    if not hwnd or not _user32.IsWindow(hwnd):
        return None
    pid = wt.DWORD()
    thread_id = _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if not thread_id or not _user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
        return None
    return int(pid.value), int(info.hwndFocus or 0)


def capture_target():
    hwnd = _user32.GetForegroundWindow()
    identity = _identity(hwnd)
    if not identity or not identity[1] or identity[0] == os.getpid():
        return None
    element = focus_probe.snapshot()
    # Focus may move while the provider is answering. Never associate one
    # control's RuntimeId with a different native window or input thread.
    if _user32.GetForegroundWindow() != hwnd or _identity(hwnd) != identity:
        return None
    title = ctypes.create_unicode_buffer(513)
    _user32.GetWindowTextW(hwnd, title, len(title))
    return Target(int(hwnd), identity[0], identity[1], title.value,
                  element.runtime_id if element else None,
                  element.pid if element else 0,
                  bool(element and element.editable), bool(element and element.password))


def same_field(first, second):
    """Compare destination metadata, excluding titles and all field contents."""
    return bool(first and second and first.hwnd == second.hwnd
                and first.pid == second.pid and first.focus == second.focus
                and first.runtime_id and second.runtime_id
                and tuple(first.runtime_id) == tuple(second.runtime_id)
                and first.element_pid == second.element_pid
                and first.editable and second.editable
                and not first.password and not second.password)


def _target_valid(target, require_focus=True):
    identity = _identity(target.hwnd) if target else None
    valid = bool(target and identity and identity[0] == target.pid
                and _user32.IsWindow(target.focus)
                and (not require_focus or identity[1] == target.focus))
    if not valid or not target.runtime_id or not target.element_pid or not target.editable or target.password:
        return False
    if not require_focus:
        return True  # Explicit activation still verifies the exact element below.
    element = focus_probe.snapshot()
    return bool(element and tuple(element.runtime_id) == tuple(target.runtime_id)
                and element.pid == target.element_pid and element.editable and not element.password
                and _identity(target.hwnd) == identity)


def same_target_current(target):
    return bool(_target_valid(target) and _user32.GetForegroundWindow() == target.hwnd)


def make_noactivate(hwnd):
    """Apply nonactivating/tool-window styles to a toplevel; return its HWND."""
    root = _user32.GetAncestor(hwnd, 2) or hwnd
    old = _get_style(root, -20)  # GWL_EXSTYLE
    ctypes.set_last_error(0)
    result = _set_style(root, -20, old | 0x08000000 | 0x00000080)
    if not result and ctypes.get_last_error():
        raise OSError('Recording window style: '+str(ctypes.WinError(ctypes.get_last_error())))
    return int(root)


def keep_indicator_visible(hwnd):
    """Repair only our recording HWND; never activate it or an external window."""
    root = make_noactivate(hwnd)
    # A tool window must not follow another window's minimize/close lifecycle.
    owner = _signature(_user32, 'GetWindow', wt.HWND, wt.HWND, wt.UINT)(root, 4)
    if owner:
        ctypes.set_last_error(0)
        previous = _set_style(root, -8, 0)  # GWLP_HWNDPARENT, top-level owner
        if not previous and ctypes.get_last_error():
            raise OSError('Recording window owner: '+str(ctypes.WinError(ctypes.get_last_error())))
    is_iconic = _signature(_user32, 'IsIconic', wt.BOOL, wt.HWND)
    if is_iconic(root):
        _signature(_user32, 'ShowWindow', wt.BOOL, wt.HWND, ctypes.c_int)(root, 4)  # SHOWNOACTIVATE
    set_position = _signature(_user32, 'SetWindowPos', wt.BOOL, wt.HWND, wt.HWND,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
    # TOPMOST; NOMOVE | NOSIZE | NOACTIVATE | SHOWWINDOW | NOOWNERZORDER.
    if not set_position(root, -1, 0, 0, 0, 0, 0x253):
        raise OSError('Recording window position: '+str(ctypes.WinError(ctypes.get_last_error())))
    bounds = wt.RECT()
    get_bounds = _signature(_user32, 'GetWindowRect', wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    if not get_bounds(root, ctypes.byref(bounds)):
        return False
    # A layered HWND can be marked visible while its surface is still hidden.
    # Hit-test the opaque left-middle interior, avoiding the rounded corners.
    hit = _signature(_user32, 'WindowFromPoint', wt.HWND, wt.POINT)(
        wt.POINT(bounds.left+5, (bounds.top+bounds.bottom)//2))
    return bool(hit and _user32.GetAncestor(hit, 2) == root)


class InsertionError(RuntimeError):
    def __init__(self, message, inserted_units=0, *, accepted_events=None,
                 progress_uncertain=False, reason=None):
        super().__init__(message)
        # SendInput reports queued events, not text committed by an editor.
        # Keep the historical name for callers, but expose that distinction.
        self.inserted_units = inserted_units
        self.accepted_units = inserted_units
        self.accepted_events = inserted_units * 2 if accepted_events is None else accepted_events
        self.progress_uncertain = progress_uncertain
        self.reason = reason


def unicode_units(text):
    data = text.encode('utf-16-le')
    return [int.from_bytes(data[i:i+2], 'little') for i in range(0, len(data), 2)]


def remaining_text(text, accepted_units):
    """Return an explicit recovery suffix at a safe UTF-16 boundary.

    This counts Windows-accepted input, not confirmed application text. A caller
    must ask the user to check the draft and must not call this after uncertain
    progress. The original full transcript must remain available.
    """
    units = unicode_units(text)
    if type(accepted_units) is not int or not 0 <= accepted_units <= len(units):
        raise ValueError('Invalid insertion progress.')
    if 0 < accepted_units < len(units) and 0xD800 <= units[accepted_units-1] <= 0xDBFF:
        raise ValueError('Insertion progress splits a Unicode character; use the saved full transcript.')
    return text.encode('utf-16-le')[accepted_units*2:].decode('utf-16-le')


def unicode_inputs(units):
    result = (INPUT * (len(units) * 2))()
    for index, unit in enumerate(units):
        for offset, flags in ((0, 0x0004), (1, 0x0004 | 0x0002)):
            result[index*2+offset].type = 1  # INPUT_KEYBOARD
            result[index*2+offset].ki = KEYBDINPUT(0, unit, flags, 0, 0)
    return result


def _modifiers_down():
    return any(_user32.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C))


def _current_target_status(target):
    """Distinguish unavailable UIA from a positive identity mismatch.

    Only an unavailable provider can be retried. A different field, window,
    password/read-only control or invalid native identity always fails closed.
    No control contents are read.
    """
    identity = _identity(target.hwnd) if target else None
    if not (target and identity and identity[0] == target.pid
            and _user32.IsWindow(target.focus) and target.runtime_id
            and target.element_pid and target.editable and not target.password):
        return 'invalid_target'
    if _user32.GetForegroundWindow() != target.hwnd:
        return 'window_changed'
    if identity[1] != target.focus:
        return 'field_changed'
    element = focus_probe.snapshot()
    if _user32.GetForegroundWindow() != target.hwnd:
        return 'window_changed'
    if _identity(target.hwnd) != identity:
        return 'field_changed'
    if element is None:
        return 'identity_unavailable'
    if not (tuple(element.runtime_id) == tuple(target.runtime_id)
            and element.pid == target.element_pid and element.editable and not element.password):
        return 'field_changed'
    return 'ready'


def _wait_for_target(target):
    """Retry temporary provider unavailability without ever sending input blind."""
    for attempt in range(3):
        status = _current_target_status(target)
        if status != 'identity_unavailable':
            return status
        if _modifiers_down():
            return 'modifiers'
        if attempt < 2:
            time.sleep(.025)
    return 'identity_unavailable'


_INSERTION_MESSAGES = {
    'invalid_target': 'The original text field is no longer available. Use the saved transcript.',
    'window_changed': 'Typing stopped because another window became active. The full transcript is retained.',
    'field_changed': 'Typing stopped because the original text field changed. The full transcript is retained.',
    'identity_unavailable': 'Typing paused because Windows could not verify the text field. The full transcript is retained.',
    'modifiers': 'Typing stopped because Ctrl, Alt, Shift or Windows was pressed. The full transcript is retained.',
}


def prepare_insertion(target, activate=False):
    # A background thread can report no focused HWND. Explicit insertion may
    # activate its original window first, then must recheck the exact field.
    if not _target_valid(target, require_focus=False):
        raise InsertionError(_INSERTION_MESSAGES['invalid_target'], reason='invalid_target')
    if activate and _user32.GetForegroundWindow() != target.hwnd:
        _user32.SetForegroundWindow(target.hwnd)
        deadline = time.monotonic() + .4
        while time.monotonic() < deadline and _user32.GetForegroundWindow() != target.hwnd:
            time.sleep(.02)
    status = _wait_for_target(target)
    if status != 'ready':
        raise InsertionError(_INSERTION_MESSAGES[status], reason=status)
    deadline = time.monotonic() + 1
    while _modifiers_down() and time.monotonic() < deadline:
        time.sleep(.02)
    if _modifiers_down():
        raise InsertionError('Release Ctrl, Alt, Shift and Windows keys before inserting.', reason='modifiers')


def paste_clipboard(target):
    """One guarded Ctrl+V. Keyboard acceptance cannot prove paste completion."""
    prepare_insertion(target)
    events = (INPUT * 4)()
    for event, (key, flags) in zip(events, ((0x11, 0), (0x56, 0), (0x56, 2), (0x11, 2))):
        event.type = 1
        event.ki = KEYBDINPUT(key, 0, flags, 0, 0)
    sent = _user32.SendInput(4, events, ctypes.sizeof(INPUT))
    if sent != 4:
        if sent:
            keys = (0x56, 0x11) if sent >= 2 else (0x11,)
            release = (INPUT * len(keys))()
            for event, key in zip(release, keys):
                event.type = 1
                event.ki = KEYBDINPUT(key, 0, 2, 0, 0)
            _user32.SendInput(len(release), release, ctypes.sizeof(INPUT))
        raise InsertionError('The paste request was interrupted. Full text remains saved.',
                             accepted_events=sent, progress_uncertain=bool(sent), reason='blocked')


def insert_text(target, text, activate=False):
    """Guarded short Unicode input. Accepted units are approximate progress."""
    if not isinstance(text, str) or len(text) > 30000:
        raise ValueError('A transcript must be text of at most 30,000 characters.')
    if not text:
        return 0
    prepare_insertion(target, activate)
    units = unicode_units(text)
    inserted = 0
    while inserted < len(units):
        status = _wait_for_target(target)
        if status != 'ready':
            raise InsertionError(_INSERTION_MESSAGES[status], inserted, reason=status)
        if _modifiers_down():
            raise InsertionError(_INSERTION_MESSAGES['modifiers'], inserted, reason='modifiers')
        end = min(inserted + 128, len(units))
        if end < len(units) and 0xD800 <= units[end-1] <= 0xDBFF:
            end -= 1
        events = unicode_inputs(units[inserted:end])
        sent = _user32.SendInput(len(events), events, ctypes.sizeof(INPUT))
        if sent != len(events):
            accepted = max(0, min(int(sent), len(events)))
            accepted_units = inserted + (accepted+1)//2
            uncertain = bool(accepted % 2 or (0 < accepted_units < len(units)
                             and 0xD800 <= units[accepted_units-1] <= 0xDBFF))
            raise InsertionError('Windows accepted only part of the typing request. The full transcript is retained.',
                                 accepted_units, accepted_events=inserted*2+accepted,
                                 progress_uncertain=uncertain, reason='blocked')
        inserted = end
    return len(text)


_MODIFIERS = {'ctrl': (0x0002, 'Ctrl'), 'control': (0x0002, 'Ctrl'),
              'alt': (0x0001, 'Alt'), 'shift': (0x0004, 'Shift'),
              'win': (0x0008, 'Win'), 'windows': (0x0008, 'Win')}


def parse_hotkey(value):
    parts = [p.strip().casefold() for p in value.split('+')]
    if len(parts) < 2 or any(not p for p in parts):
        raise ValueError('Use a modifier shortcut such as Ctrl+Alt+Space or Ctrl+Shift+F9.')
    modifiers = 0
    for part in parts[:-1]:
        if part not in _MODIFIERS:
            raise ValueError('Shortcut modifiers must be Ctrl, Alt, Shift or Win.')
        flag, _ = _MODIFIERS[part]
        if modifiers & flag:
            raise ValueError('Do not repeat a shortcut modifier.')
        modifiers |= flag
    if parts[-1] == 'space':
        key, label = 0x20, 'Space'
    elif parts[-1].startswith('f') and parts[-1][1:].isdigit() and 6 <= int(parts[-1][1:]) <= 12:
        number = int(parts[-1][1:])
        key, label = 0x70 + number-1, f'F{number}'
    else:
        raise ValueError('Use Space or F6 through F12 as the shortcut key.')
    if modifiers in (1, 4):
        raise ValueError('Include Ctrl or Win, or combine Alt and Shift, to avoid ordinary typing shortcuts.')
    labels = [label for flag, label in ((2, 'Ctrl'), (1, 'Alt'), (4, 'Shift'), (8, 'Win')) if modifiers & flag]
    return modifiers, key, '+'.join(labels + [label])


# UI-facing name retained alongside the explicit native name.
parse_shortcut = parse_hotkey


class WindowsService:
    """Owned message-thread and notification icon; events are plain queue tuples."""
    WM_TRAY = 0x8001
    WM_COMMANDS = 0x8002

    def __init__(self, events, hotkey='Ctrl+Alt+Space'):
        self.events = events
        self._requested_hotkey = parse_hotkey(hotkey)[2]
        self.hotkey = None
        self._hotkey_id = None
        self._commands = queue.Queue()
        self._ready = threading.Event()
        self._thread = None
        self.hwnd = None
        self._nid = None
        self._callback = None
        self._last_focus = object()
        self._class_name = f'Marino.Dictation.Message.{os.getpid()}.{id(self)}'
        self._taskbar_created = _signature(_user32, 'RegisterWindowMessageW', wt.UINT, wt.LPCWSTR)('TaskbarCreated')

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name='DictationWindows', daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            raise RuntimeError('Windows integration did not start in time.')

    def configure_hotkey(self, value):
        value = parse_hotkey(value)[2]
        self._commands.put(('hotkey', value))
        if self.hwnd:
            _user32.PostMessageW(self.hwnd, self.WM_COMMANDS, 0, 0)

    def set_tooltip(self, text):
        self._commands.put(('tooltip', str(text).replace('\0', '')[:127]))
        if self.hwnd:
            _user32.PostMessageW(self.hwnd, self.WM_COMMANDS, 0, 0)

    def _install_hotkey(self, value):
        modifiers, key, normalized = parse_hotkey(value)
        if normalized == self.hotkey:
            self.events.put(('hotkey_ready', normalized))
            return
        new_id = 2 if self._hotkey_id == 1 else 1
        if not _user32.RegisterHotKey(self.hwnd, new_id, modifiers | 0x4000, key):
            self.events.put(('error', f'{normalized} is already in use or unavailable. Choose another shortcut.'))
            return
        if self._hotkey_id is not None:
            _user32.UnregisterHotKey(self.hwnd, self._hotkey_id)
        self._hotkey_id = new_id
        self.hotkey = normalized
        self.events.put(('hotkey_ready', normalized))

    def _drain_commands(self):
        while True:
            try:
                command, value = self._commands.get_nowait()
            except queue.Empty:
                return
            if command == 'hotkey':
                self._install_hotkey(value)
            elif command == 'tooltip' and self._nid:
                self._nid.szTip = value
                _shell32.Shell_NotifyIconW(1, ctypes.byref(self._nid))

    def _menu(self):
        target = capture_target()
        menu = _user32.CreatePopupMenu()
        try:
            for command, label in ((101, 'Show Dictation'), (102, 'Record / stop'), (103, 'Cancel'), (104, 'Quit')):
                _user32.AppendMenuW(menu, 0, command, label)
            point = wt.POINT()
            _user32.GetCursorPos(ctypes.byref(point))
            _user32.SetForegroundWindow(self.hwnd)
            command = _user32.TrackPopupMenu(menu, 0x0100 | 0x0002, point.x, point.y, 0, self.hwnd, None)
            if command in (101, 102, 103, 104):
                self.events.put(({101:'show', 102:'toggle', 103:'cancel', 104:'quit'}[command],
                                 target if command == 102 else None))
            _user32.PostMessageW(self.hwnd, 0, 0, 0)
        finally:
            if menu:
                _user32.DestroyMenu(menu)

    def _poll_focus(self):
        hwnd = _user32.GetForegroundWindow()
        identity = _identity(hwnd)
        if identity and identity[0] == os.getpid():
            self._last_focus = object()
            return  # Opening our controls must not count as a new destination.
        target = capture_target()
        fingerprint = (target.hwnd, target.pid, target.focus, target.runtime_id,
                       target.element_pid, target.editable, target.password) if target else None
        if fingerprint != self._last_focus:
            self._last_focus = fingerprint
            self.events.put(('focus', target))

    def _wndproc(self, hwnd, message, wparam, lparam):
        try:
            if message == 0x0312 and wparam == self._hotkey_id:  # WM_HOTKEY
                self.events.put(('toggle', capture_target()))
                return 0
            if message == self.WM_COMMANDS:
                self._drain_commands()
                return 0
            if message == 0x0113 and wparam == 1:  # WM_TIMER
                self._poll_focus()
                return 0
            if message == self.WM_TRAY:
                if lparam in (0x0205, 0x007B):  # right up / context menu
                    self._menu()
                elif lparam == 0x0203:  # double left click
                    self.events.put(('show', None))
                return 0
            if message == self._taskbar_created and self._nid:
                _shell32.Shell_NotifyIconW(0, ctypes.byref(self._nid))
                return 0
            if message == 0x0010:  # WM_CLOSE
                _user32.DestroyWindow(hwnd)
                return 0
            if message == 0x0002:  # WM_DESTROY
                _user32.PostQuitMessage(0)
                return 0
        except Exception:
            # ctypes callbacks cannot propagate Python exceptions through Windows.
            self.events.put(('error', 'Windows integration encountered an error. Open Dictation to continue.'))
            return 0
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self):
        instance = _kernel32.GetModuleHandleW(None)
        registered = False
        try:
            self._callback = WNDPROC(self._wndproc)
            window_class = WNDCLASSW(lpfnWndProc=self._callback, hInstance=instance,
                                      lpszClassName=self._class_name)
            if not _user32.RegisterClassW(ctypes.byref(window_class)):
                raise ctypes.WinError(ctypes.get_last_error())
            registered = True
            self.hwnd = _user32.CreateWindowExW(0, self._class_name, 'Dictation integration',
                                               0, 0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd,
                                       uID=1, uFlags=1 | 2 | 4, uCallbackMessage=self.WM_TRAY,
                                       hIcon=_user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(32512), wt.LPCWSTR)),
                                       szTip='Dictation')
            if not _shell32.Shell_NotifyIconW(0, ctypes.byref(self._nid)):
                self.events.put(('error', 'The tray icon is unavailable. Keep the Dictation window open.'))
            self._install_hotkey(self._requested_hotkey)
            if not _user32.SetTimer(self.hwnd, 1, 350, None):
                self.events.put(('error', 'Destination monitoring is unavailable. Use Copy if the focus changes.'))
            self._drain_commands()
            self._ready.set()
            message = wt.MSG()
            while True:
                result = _user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    break
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                _user32.TranslateMessage(ctypes.byref(message))
                _user32.DispatchMessageW(ctypes.byref(message))
        except Exception as exc:
            self.events.put(('error', f'Windows integration could not start: {exc}'))
        finally:
            self._ready.set()
            if self.hwnd:
                _user32.KillTimer(self.hwnd, 1)
            if self.hwnd and self._hotkey_id is not None:
                _user32.UnregisterHotKey(self.hwnd, self._hotkey_id)
            if self._nid:
                _shell32.Shell_NotifyIconW(2, ctypes.byref(self._nid))
            if self.hwnd and _user32.IsWindow(self.hwnd):
                _user32.DestroyWindow(self.hwnd)
            self.hwnd = None
            if registered:
                _user32.UnregisterClassW(self._class_name, instance)

    def close(self):
        if self.hwnd:
            _user32.PostMessageW(self.hwnd, 0x0010, 0, 0)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)
        focus_probe.close()


class SingleInstance:
    """Named current-session objects. Closing handles does not stop other apps."""
    def __init__(self, name='Marino.ToolsDictation'):
        self.name = name
        self._mutex = None
        self._show = None
        self._quit = None

    def _object_name(self, suffix):
        return f'Local\\{self.name}.{suffix}'

    def acquire(self):
        if self._mutex:
            raise RuntimeError('Instance state is already acquired.')
        try:
            self._show = _kernel32.CreateEventW(None, False, False, self._object_name('Show'))
            self._quit = _kernel32.CreateEventW(None, False, False, self._object_name('Quit'))
            if not self._show or not self._quit:
                raise ctypes.WinError(ctypes.get_last_error())
            ctypes.set_last_error(0)
            self._mutex = _kernel32.CreateMutexW(None, False, self._object_name('Instance'))
            error = ctypes.get_last_error()
            if not self._mutex:
                raise ctypes.WinError(error)
            if error == 183:  # ERROR_ALREADY_EXISTS
                return False
            return True
        except BaseException:
            self.close()
            raise

    def _signal(self, suffix):
        handle = _kernel32.OpenEventW(0x0002, False, self._object_name(suffix))
        if not handle:
            return False
        try:
            return bool(_kernel32.SetEvent(handle))
        finally:
            _kernel32.CloseHandle(handle)

    def signal_show(self):
        return self._signal('Show')

    def signal_quit(self):
        return self._signal('Quit')

    def poll(self):
        if self.poll_quit():
            return 'quit'
        if self.poll_show():
            return 'show'
        return None

    def poll_show(self):
        return bool(self._show and _kernel32.WaitForSingleObject(self._show, 0) == 0)

    def poll_quit(self):
        return bool(self._quit and _kernel32.WaitForSingleObject(self._quit, 0) == 0)

    def close(self):
        for attr in ('_mutex', '_show', '_quit'):
            handle = getattr(self, attr)
            if handle:
                _kernel32.CloseHandle(handle)
                setattr(self, attr, None)
