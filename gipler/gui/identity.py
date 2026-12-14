"""Identidad visual centralizada para ventanas y diálogos de Gipler.

Todas las ventanas de nivel superior resuelven su icono desde
`gipler.resources.master_icon()`, única fuente de verdad de la aplicación.
"""
from __future__ import annotations

import os
from functools import lru_cache

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

from gipler.resources import available_sizes, icon_path, ico_path, master_icon


@lru_cache(maxsize=1)
def application_icon() -> QIcon:
    """QIcon de la identidad principal con todos los tamaños empaquetados."""
    icon = QIcon()
    ico = ico_path()
    if os.path.isfile(ico):
        icon.addFile(ico)
    for size in available_sizes():
        candidate = icon_path(size)
        if os.path.isfile(candidate):
            icon.addFile(candidate, QSize(size, size))
    if icon.isNull():
        path = master_icon()
        if os.path.isfile(path):
            icon.addFile(path)
    return icon


def apply_window_icon(window: QWidget) -> None:
    """Aplica la identidad principal a una ventana o diálogo."""
    icon = application_icon()
    if not icon.isNull():
        window.setWindowIcon(icon)


def clear_cache() -> None:
    """Olvida el QIcon resuelto (por ejemplo, tras actualizar los recursos)."""
    application_icon.cache_clear()
