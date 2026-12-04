"""Windows taskbar identity shared by the launcher, shortcuts and main window."""
import ctypes
from ctypes import wintypes
from pathlib import Path
from functools import lru_cache


APP_ID = 'Marino.ToolsDictation'
ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT/'assets'/'dictation.ico'


def set_process_identity():
    shell = ctypes.WinDLL('shell32')
    shell.SetCurrentProcessExplicitAppUserModelID.argtypes = [wintypes.LPCWSTR]
    shell.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
    result = shell.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    if result < 0:
        raise OSError('Could not set Dictation taskbar identity.')


@lru_cache(maxsize=1)
def _interfaces():
    # Load COM on the calling apartment. The focus probe owns its separate MTA.
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class PropertyKey(ctypes.Structure):
        _fields_ = [('fmtid', GUID), ('pid', wintypes.DWORD)]

    class ValueUnion(ctypes.Union):
        _fields_ = [('text', wintypes.LPWSTR), ('storage', ctypes.c_byte * 16)]

    class PropVariant(ctypes.Structure):
        _anonymous_ = ('value',)
        _fields_ = [('vt', ctypes.c_ushort), ('reserved', ctypes.c_ushort * 3), ('value', ValueUnion)]

    class PropertyStore(IUnknown):
        _iid_ = GUID('{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}')
        _methods_ = [
            COMMETHOD([], HRESULT, 'GetCount', (['out'], ctypes.POINTER(wintypes.DWORD), 'count')),
            COMMETHOD([], HRESULT, 'GetAt', (['in'], wintypes.DWORD, 'index'), (['out'], ctypes.POINTER(PropertyKey), 'key')),
            COMMETHOD([], HRESULT, 'GetValue', (['in'], ctypes.POINTER(PropertyKey), 'key'), (['out'], ctypes.POINTER(PropVariant), 'value')),
            COMMETHOD([], HRESULT, 'SetValue', (['in'], ctypes.POINTER(PropertyKey), 'key'), (['in'], ctypes.POINTER(PropVariant), 'value')),
            COMMETHOD([], HRESULT, 'Commit'),
        ]
    return comtypes, GUID, PropertyKey, PropVariant, PropertyStore


def _set_properties(store, properties, key_type, value_type, guid_type):
    for number, text in properties.items():
        key = key_type(guid_type('{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}'), number)
        value = value_type()
        if text is not None:
            value.vt = 31  # VT_LPWSTR. SetValue copies the caller-owned string.
            buffer = ctypes.create_unicode_buffer(text)
            value.text = ctypes.cast(buffer, wintypes.LPWSTR)
        store.SetValue(ctypes.byref(key), ctypes.byref(value))
    store.Commit()


def _window_properties(hwnd, properties):
    comtypes, guid_type, key_type, value_type, store_type = _interfaces()
    # The focus worker may have imported comtypes first on its own apartment.
    # Importing the cached module does not initialize this GUI thread's COM.
    comtypes.CoInitializeEx(2)
    store = None
    try:
        shell = ctypes.WinDLL('shell32')
        shell.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(guid_type), ctypes.POINTER(ctypes.POINTER(store_type))]
        shell.SHGetPropertyStoreForWindow.restype = ctypes.c_long
        store = ctypes.POINTER(store_type)()
        result = shell.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(store_type._iid_), ctypes.byref(store))
        if result < 0:
            raise OSError('Could not configure Dictation taskbar button.')
        _set_properties(store, properties, key_type, value_type, guid_type)
    finally:
        store = None
        comtypes.CoUninitialize()


def configure_window(hwnd):
    launcher = ROOT/'Dictation.exe'
    _window_properties(hwnd, {2:f'"{launcher}"', 3:f'{ICON},0', 4:'Dictation', 5:APP_ID})


def clear_window(hwnd):
    _window_properties(hwnd, {2:None, 3:None, 4:None, 5:None})


def configure_shortcut(path):
    comtypes, guid_type, key_type, value_type, store_type = _interfaces()
    import comtypes.client
    from comtypes.persist import IPersistFile
    store = comtypes.client.CreateObject('{00021401-0000-0000-C000-000000000046}', interface=store_type)
    file = store.QueryInterface(IPersistFile)
    shortcut = str(Path(path).resolve())
    file.Load(shortcut, 2)
    _set_properties(store, {5: APP_ID}, key_type, value_type, guid_type)
    file.Save(shortcut, True)
    notify = ctypes.WinDLL('shell32').SHChangeNotify
    notify.argtypes = [ctypes.c_long, wintypes.UINT, wintypes.LPCWSTR, wintypes.LPCWSTR]
    notify.restype = None
    notify(0x00002000, 0x2005, shortcut, None)  # UPDATEITEM, PATHW | FLUSHNOWAIT.


if __name__ == '__main__':
    import sys
    for shortcut in sys.argv[1:]:
        configure_shortcut(shortcut)
