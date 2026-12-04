"""Read only the focused control's identity on an isolated COM MTA thread.

No accessible names, values or text ranges are requested. Unsupported controls
and inaccessible UI Automation providers fail closed for keyboard insertion.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import threading
import time
import sys


@dataclass(frozen=True)
class FocusIdentity:
    runtime_id: tuple[int, ...]
    pid: int
    editable: bool
    password: bool


def read_identity(automation, interfaces):
    """Called exclusively on the worker's COM apartment; returns plain data."""
    element = automation.GetFocusedElement()
    if not element:
        return None
    runtime_id = tuple(int(part) for part in element.GetRuntimeId())
    pid = int(element.CurrentProcessId)
    password = bool(element.CurrentIsPassword)
    enabled = bool(element.CurrentIsEnabled)
    focusable = bool(element.CurrentIsKeyboardFocusable)
    control_type = int(element.CurrentControlType)
    editable = False
    if not password and enabled and focusable and control_type in (50004, 50030):
        # Edit or Document. ValuePattern exposes read-only metadata separately
        # from its value; never ask for CurrentValue. Documents may instead
        # expose TextEditPattern (a plain TextPattern can be read-only).
        has_value_pattern = False
        try:
            value = element.GetCurrentPattern(10002)
            if value:
                has_value_pattern = True
                editable = not bool(value.QueryInterface(interfaces.IUIAutomationValuePattern).CurrentIsReadOnly)
        except Exception:
            pass
        if not has_value_pattern:
            try:
                editable = bool(element.GetCurrentPattern(10032))  # TextEditPattern
            except Exception:
                pass
    return FocusIdentity(runtime_id, pid, editable, password) if runtime_id and pid else None


class FocusProbe:
    """Bounded requests: an unresponsive provider cannot block the Qt thread."""
    def __init__(self):
        self.requests = queue.Queue(maxsize=4)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name='DictationFocus', daemon=True)
        self.thread.start()

    def snapshot(self, timeout=.45):
        if self.stopped.is_set():
            return None
        reply = queue.Queue(maxsize=1)
        deadline = time.monotonic() + timeout
        try:
            self.requests.put_nowait((deadline, reply))
            return reply.get(timeout=timeout)
        except (queue.Empty, queue.Full):
            return None

    def close(self):
        self.stopped.set()
        try:
            self.requests.put_nowait(None)
        except queue.Full:
            pass
        self.thread.join(timeout=.6)

    def _run(self):
        initialized = False
        automation = interfaces = bounded = None
        try:
            # comtypes initializes the importing thread once. Select MTA for
            # that initial import, then restore the caller's process setting.
            first_import = 'comtypes' not in sys.modules
            previous = getattr(sys, 'coinit_flags', None)
            sys.coinit_flags = 0
            try:
                import comtypes
            finally:
                if previous is None:
                    del sys.coinit_flags
                else:
                    sys.coinit_flags = previous
            if not first_import:
                comtypes.CoInitializeEx(0)
            initialized = True
            import comtypes.client
            interfaces = comtypes.client.GetModule(str(Path(os.environ['WINDIR'])/'System32/UIAutomationCore.dll'))
            automation = comtypes.client.CreateObject(interfaces.CUIAutomation, interface=interfaces.IUIAutomation)
            try:
                bounded = automation.QueryInterface(interfaces.IUIAutomation2)
                bounded.ConnectionTimeout = 250
                bounded.TransactionTimeout = 250
            except Exception:
                pass
        except Exception:
            # Missing dependency, inaccessible provider, or unavailable COM:
            # keep preview/copy functional and refuse unverifiable insertion.
            pass
        try:
            while not self.stopped.is_set():
                try:
                    request = self.requests.get(timeout=.2)
                except queue.Empty:
                    continue
                if request is None:
                    break
                deadline, reply = request
                result = None
                if automation is not None and time.monotonic() <= deadline:
                    try:
                        result = read_identity(automation, interfaces)
                    except Exception:
                        pass
                reply.put_nowait(result)
        finally:
            automation = interfaces = bounded = None
            if initialized:
                comtypes.CoUninitialize()


_probe = None
_lock = threading.Lock()


def snapshot():
    global _probe
    with _lock:
        if _probe is None:
            _probe = FocusProbe()
        probe = _probe
    return probe.snapshot()


def close():
    global _probe
    with _lock:
        probe, _probe = _probe, None
    if probe is not None:
        probe.close()
