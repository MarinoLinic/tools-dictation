"""Taskbar properties on one hidden owned window, including worker-first COM."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class ShellIdentity(unittest.TestCase):
    def test_window_properties_survive_worker_first_com_import_and_clear(self):
        script = r'''
import ctypes,sys,threading
def worker():
    sys.coinit_flags=0
    import comtypes
    del sys.coinit_flags
    comtypes.CoUninitialize()
t=threading.Thread(target=worker); t.start(); t.join()
from PySide6.QtWidgets import QApplication,QWidget
from dictation import shell
q=QApplication([]); w=QWidget(); hwnd=int(w.winId())
shell.configure_window(hwnd)
com,guid,key,value,store_type=shell._interfaces()
com.CoInitializeEx(2)
try:
    lib=ctypes.WinDLL('shell32')
    lib.SHGetPropertyStoreForWindow.argtypes=[ctypes.c_void_p,ctypes.POINTER(guid),ctypes.POINTER(ctypes.POINTER(store_type))]
    lib.SHGetPropertyStoreForWindow.restype=ctypes.c_long
    store=ctypes.POINTER(store_type)()
    assert lib.SHGetPropertyStoreForWindow(hwnd,ctypes.byref(store_type._iid_),ctypes.byref(store))==0
    def read(number):
        result=store.GetValue(ctypes.byref(key(guid('{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}'),number)))
        text=result.text
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(result))
        return text
    assert read(5)==shell.APP_ID
    assert read(2).endswith('Dictation.exe"')
    assert read(3)==f'{shell.ICON},0' and shell.ICON.is_file()
    assert read(4)=='Dictation'
    shell.clear_window(hwnd)
    assert all(read(number) is None for number in (2,3,4,5))
    store=None
finally:
    com.CoUninitialize()
w.close()
print('Taskbar properties passed')
'''
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', script],
                                cwd=Path(__file__).resolve().parents[1],
                                env=dict(os.environ, QT_QPA_PLATFORM='windows'),
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Taskbar properties passed', result.stdout)
