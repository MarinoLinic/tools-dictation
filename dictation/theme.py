"""Complete Qt light/dark themes, including Windows captions and system mode."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import weakref

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QWidget
from PySide6 import QtSvg  # Load Qt's SVG image plugin for the vector checkbox mark.
from shiboken6 import isValid


MODES = ('system', 'light', 'dark')
STRIP = dict(background='#352434', text='#fcf1f8', muted='#e4cddc', button='#edbed6',
             button_hover='#f3cee2', button_text='#382537', track='#62475d', border='#594055', meter='#2a1c29')
COLORS = {
    'light': dict(window='#f7f4f5', card='#fffdfd', raised='#f1e9ee', text='#2a1f27',
                  muted='#655360', placeholder='#655360', status='#74345b', line='#e0d7dd',
                  hover='#f4ecf1', pressed='#ebdbe5', accent='#732c59', accent_hover='#62304f',
                  accent_text='#732c59', selected='#f4e3ee', selected_text='#63304f',
                  disabled='#73636e', disabled_bg='#f3edf0', primary_disabled='#8c607a',
                  warning='#873e16', scrollbar='#9e8a98'),
    'dark': dict(window='#19141b', card='#251d27', raised='#302531', text='#f6edf6',
                 muted='#c6b7c8', placeholder='#bdadbe', status='#e6bad5', line='#4a3c4c',
                 hover='#392b39', pressed='#493047', accent='#87416d', accent_hover='#74365e',
                 accent_text='#edadd1', selected='#442d40', selected_text='#f6e1ef',
                 disabled='#aa99a7', disabled_bg='#2b212d', primary_disabled='#5a4054',
                 warning='#f1c08f', scrollbar='#7f6a7d'),
}


def resolve_theme(mode, scheme=None):
    """Resolve System from Qt's OS hint, not a palette changed by our own theme."""
    if mode in ('light', 'dark'):
        return mode
    if scheme is None:
        application = QApplication.instance()
        scheme = application.styleHints().colorScheme() if application else Qt.ColorScheme.Unknown
    if scheme == Qt.ColorScheme.Dark:
        return 'dark'
    if scheme == Qt.ColorScheme.Light:
        return 'light'
    if os.name == 'nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
                return 'light' if winreg.QueryValueEx(key, 'AppsUseLightTheme')[0] else 'dark'
        except OSError:
            pass
    return 'light'


def allows_motion():
    """Follow Windows' Animation effects preference for short UI transitions."""
    if os.name != 'nt':
        return False
    enabled = ctypes.c_int()
    try:
        success = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    except (AttributeError, OSError):
        return False
    return bool(success and enabled.value)


def palette(mode):
    c = COLORS[mode]
    result = QPalette()
    roles = {
        QPalette.ColorRole.Window:c['window'], QPalette.ColorRole.WindowText:c['text'],
        QPalette.ColorRole.Base:c['card'], QPalette.ColorRole.AlternateBase:c['raised'],
        QPalette.ColorRole.ToolTipBase:c['card'], QPalette.ColorRole.ToolTipText:c['text'],
        QPalette.ColorRole.Text:c['text'], QPalette.ColorRole.Button:c['card'],
        QPalette.ColorRole.ButtonText:c['text'], QPalette.ColorRole.BrightText:'#ffffff',
        QPalette.ColorRole.Highlight:c['selected'], QPalette.ColorRole.HighlightedText:c['selected_text'],
        QPalette.ColorRole.Link:c['accent_text'], QPalette.ColorRole.LinkVisited:c['accent_text'],
        QPalette.ColorRole.PlaceholderText:c['placeholder'], QPalette.ColorRole.Accent:c['accent'],
    }
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        for role, value in roles.items():
            result.setColor(group, role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        result.setColor(QPalette.ColorGroup.Disabled, role, QColor(c['disabled']))
    return result


def stylesheet(mode):
    c = COLORS[mode]
    strip = STRIP
    check = (Path(__file__).resolve().parents[1]/'assets/check.svg').as_posix()
    return f'''
QWidget {{ font-family: "Ubuntu", "Segoe UI"; font-size: 14px; font-weight: 300; color: {c['text']}; }}
QMainWindow, QDialog, QMessageBox, QMenu {{ background: {c['window']}; }}
QScrollArea#contentScroll, QScrollArea#contentScroll > QWidget, QWidget#contentBody {{ background: {c['window']}; }}
QScrollArea#settingsPageScroll, QScrollArea#settingsPageScroll > QWidget, QWidget#settingsPageBody {{ background: {c['card']}; }}
QFrame#card {{ background: {c['card']}; border: 1px solid {c['line']}; border-radius: 10px; }}
QFrame#capturePanel {{ background: {strip['background']}; border: 1px solid {strip['border']}; border-radius: 12px; }}
QFrame#capturePanel QLabel#muted, QLabel#shortcut {{ color: {strip['muted']}; }}
QFrame#capturePanel QCheckBox {{ color: {strip['text']}; }}
QLabel#shortcut {{ font-size: 12px; }}
QFrame#recordingDot {{ background: {strip['button']}; border-radius: 3px; }}
QLabel#recordingTime {{ font-family: "Consolas"; color: {strip['muted']}; font-size: 13px; }}
QLabel {{ background: transparent; }}
QLabel#title {{ font-size: 24px; }}
QLabel#wordmark {{ font-size: 29px; }}
QLabel#panelHeading {{ font-size: 17px; }}
QLabel#sectionTitle {{ font-size: 14px; font-weight: 650; color: {c['status']}; }}
QLabel#muted {{ color: {c['muted']}; font-size: 12px; }}
QLabel#status {{ color: {c['status']}; font-weight: 600; }}
QLabel#warning {{ color: {c['warning']}; }}
QLabel#recording {{ color: {strip['text']}; font-size: 15px; }}
QPushButton {{ background: {c['card']}; border: 1px solid {c['line']}; border-radius: 7px; padding: 7px 10px; }}
QPushButton:hover {{ background: {c['hover']}; border-color: {c['scrollbar']}; }}
QPushButton:pressed {{ background: {c['pressed']}; }}
QPushButton:focus {{ border: 2px solid {c['accent_text']}; padding: 6px 9px; }}
QPushButton:disabled {{ color: {c['disabled']}; background: {c['disabled_bg']}; border-color: {c['line']}; }}
QPushButton#primary {{ color: white; background: {c['accent']}; border-color: {c['accent']}; }}
QPushButton#primary:hover {{ background: {c['accent_hover']}; }}
QPushButton#primary:disabled {{ background: {c['primary_disabled']}; border-color: {c['primary_disabled']}; color: {c['text'] if mode == 'dark' else '#ffffff'}; }}
QPushButton#record, QPushButton#stop, QPushButton#stopCapture {{
    color: {strip['button_text']}; background: {strip['button']}; border: 1px solid {strip['button']};
    border-radius: 7px; padding: 8px 13px; min-height: 16px;
}}
QPushButton#record:hover, QPushButton#stop:hover, QPushButton#stopCapture:hover {{ background: {strip['button_hover']}; }}
QPushButton#record:focus, QPushButton#stop:focus, QPushButton#stopCapture:focus {{ border: 2px solid {strip['text']}; padding: 7px 12px; }}
QPushButton#record:disabled {{ background: {strip['track']}; color: {strip['muted']}; border-color: {strip['track']}; }}
QFrame#capturePanel QPushButton#quiet {{ color: {strip['muted']}; }}
QFrame#capturePanel QPushButton#quiet:hover {{ background: {strip['track']}; }}
QPushButton#indicatorCancel {{ color: {strip['muted']}; background: transparent; border-color: transparent; }}
QPushButton#indicatorCancel:hover {{ background: {strip['track']}; color: {strip['text']}; }}
QPushButton#quiet {{ background: transparent; border: none; color: {c['muted']}; padding: 7px 9px; }}
QPushButton#quiet:hover {{ background: {c['raised']}; }}
QPushButton#quiet:disabled {{ color: {c['disabled']}; }}
QPushButton#recoveryFilter {{ color: {c['text']}; background: transparent; border-color: transparent; padding: 7px 10px; }}
QPushButton#recoveryFilter:hover {{ background: {c['hover']}; }}
QPushButton#recoveryFilter:checked {{ background: {c['selected']}; color: {c['selected_text']}; border-color: {c['selected']}; }}
QPushButton#recoveryFilter:focus {{ border-color: {c['accent_text']}; padding: 6px 9px; }}
QPlainTextEdit {{ background: {c['card']}; color: {c['text']}; border: none; padding: 3px; selection-background-color: {c['selected']}; selection-color: {c['selected_text']}; font-size: 16px; }}
QPlainTextEdit#cleanupPrompt {{ border: 1px solid {c['line']}; border-radius: 7px; padding: 8px; font-size: 14px; }}
QComboBox, QLineEdit {{ background: {c['card']}; color: {c['text']}; border: 1px solid {c['line']}; border-radius: 7px; padding: 9px; min-height: 20px; selection-background-color: {c['selected']}; selection-color: {c['selected_text']}; }}
QComboBox:hover {{ border-color: {c['scrollbar']}; }}
QComboBox:focus, QLineEdit:focus {{ border-color: {c['accent_text']}; }}
QComboBox:disabled, QLineEdit:disabled {{ color: {c['disabled']}; background: {c['disabled_bg']}; }}
QComboBox::drop-down {{ border: none; width: 25px; }}
QComboBox::down-arrow {{ width: 0; height: 0; }}
QComboBox QAbstractItemView {{ background: {c['card']}; color: {c['text']}; selection-background-color: {c['selected']}; selection-color: {c['selected_text']}; border: 1px solid {c['line']}; padding: 5px; }}
QCheckBox {{ spacing: 9px; background: transparent; }}
QCheckBox:disabled {{ color: {c['disabled']}; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {c['muted']}; border-radius: 4px; background: {c['card']}; }}
QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {c['accent_text']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; image: url("{check}"); }}
QCheckBox::indicator:disabled {{ border-color: {c['disabled']}; background: {c['disabled_bg']}; }}
QCheckBox::indicator:checked:disabled {{ background: {c['primary_disabled']}; }}
QTabWidget::pane {{ border: 1px solid {c['line']}; border-radius: 8px; background: {c['card']}; }}
QTabBar::tab {{ padding: 8px 14px; background: {c['window']}; color: {c['text']}; border: 1px solid transparent; border-radius: 7px; margin-right: 3px; margin-bottom: 6px; }}
QTabBar::tab:hover {{ background: {c['hover']}; }}
QTabBar::tab:selected {{ background: {c['selected']}; color: {c['selected_text']}; border-color: {c['line']}; }}
QProgressBar {{ border: none; background: {c['raised']}; border-radius: 3px; max-height: 5px; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 3px; }}
QWidget#recordingIndicator {{ background: transparent; border: none; }}
QPushButton#indicatorCompact {{ border: none; background: transparent; color: {strip['muted']}; padding: 0; font-size: 19px; }}
QPushButton#indicatorCompact:hover {{ background: {strip['track']}; color: {strip['text']}; }}
QTreeView, QListView, QTableView {{ background: {c['card']}; alternate-background-color: {c['raised']}; color: {c['text']}; border: 1px solid {c['line']}; border-radius: 8px; padding: 6px; }}
QTreeView::item {{ padding: 7px 3px; }}
QTreeView::item:selected {{ background: {c['selected']}; color: {c['selected_text']}; }}
QTreeView::item:hover {{ background: {c['hover']}; }}
QHeaderView::section {{ background: {c['raised']}; border: none; padding: 7px 3px; color: {c['muted']}; }}
QScrollBar:vertical {{ background: {c['window']}; width: 12px; margin: 0; }}
QScrollBar:horizontal {{ background: {c['window']}; height: 12px; margin: 0; }}
QScrollBar::handle {{ background: {c['scrollbar']}; border-radius: 5px; min-height: 28px; min-width: 28px; margin: 2px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QToolTip {{ color: {c['text']}; background: {c['card']}; border: 1px solid {c['line']}; padding: 6px; }}
QMenu::item:selected {{ background: {c['selected']}; color: {c['selected_text']}; }}
'''


def native_caption(widget, dark):
    """Match owned Windows title bars; no capture, activation or external apps."""
    application = QApplication.instance()
    if os.name != 'nt' or application is None or not isValid(application) or application.platformName() != 'windows':
        return
    try:
        if not isValid(widget):
            return
        window = widget.windowHandle()
        if window is None or not isValid(window):
            return  # Never create handles during style/lifecycle events.
        enabled = ctypes.c_int(bool(dark))
        dwm = ctypes.WinDLL('dwmapi', use_last_error=True)
        function = dwm.DwmSetWindowAttribute
        function.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        function.restype = ctypes.c_long
        handle = int(window.winId())
        if not handle:
            return
        if function(handle, 20, ctypes.byref(enabled), ctypes.sizeof(enabled)):
            function(handle, 19, ctypes.byref(enabled), ctypes.sizeof(enabled))
    except (OSError, AttributeError, RuntimeError):
        pass  # Older Windows/Qt backends keep their supported native caption.


class CaptionFilter(QObject):
    """Theme captions of helper-owned dialogs when their native handles exist."""
    def __init__(self, application):
        super().__init__(application)
        self.dark = False

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show and isinstance(watched, QWidget) and isValid(watched):
            try:
                top_level = watched.isWindow()
            except RuntimeError:
                return False
            if top_level:
                reference = weakref.ref(watched)
                def update_caption():
                    widget = reference()
                    if widget is not None and isValid(widget) and isValid(self):
                        native_caption(widget, self.dark)
                QTimer.singleShot(0, update_caption)
        return False


def caption_filter(application):
    """One process-owned filter, never parented to an expendable main window."""
    result = getattr(application, '_dictation_caption_filter', None)
    if result is None or not isValid(result):
        result = CaptionFilter(application)
        application._dictation_caption_filter = result
    application.installEventFilter(result)
    return result


def apply(application, mode):
    """Set the helper process's complete palette/style, independent of OS theme."""
    resolved = resolve_theme(mode)
    # QStyleSheetStyle can hide the base style's objectName. Do not infer that
    # Fusion needs reinstalling from that name: repeated setStyle during widget
    # destruction can invalidate Qt's native style wrappers on Windows.
    if not getattr(application, '_dictation_fusion_installed', False):
        font_path = Path(__file__).resolve().parents[1] / 'assets' / 'Ubuntu-Light.ttf'
        QFontDatabase.addApplicationFont(str(font_path))
        application.setStyle('Fusion')
        application._dictation_fusion_installed = True
    application.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    if getattr(application, '_dictation_resolved_theme', None) != resolved:
        application.setPalette(palette(resolved))
        application.setStyleSheet(stylesheet(resolved))
        application._dictation_resolved_theme = resolved
    caption_filter(application).dark = resolved == 'dark'
    return resolved
