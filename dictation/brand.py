"""Shared Dictation wordmark and icon assets."""
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLabel


def app_icon():
    return QIcon(str(Path(__file__).resolve().parents[1] / 'assets' / 'dictation.svg'))


def mark(size):
    badge = QLabel()
    badge.setPixmap(app_icon().pixmap(QSize(size, size)))
    return badge
