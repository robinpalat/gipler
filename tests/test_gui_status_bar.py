"""Focused tests for the padded status bar message layout."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtWidgets import QApplication

from gipler.gui.status_bar import PaddedStatusBar

from tests.test_gui_engine_main_flow import _window

app = QApplication.instance() or QApplication([])


def _window_pair(tmp_path: Path):
    return _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])


def _ink_bounds(window) -> tuple[int, int, int, int]:
    """(left, top, bottom) margins of the message ink inside the bar."""
    status = window.status
    geo = status.mapTo(window, status.rect().topLeft())
    image = window.grab().toImage()
    background = image.pixelColor(geo.x() + 2, geo.y() + 2)
    minx = miny = 10 ** 9
    maxx = maxy = -1
    for y in range(geo.y(), geo.y() + status.height()):
        for x in range(geo.x(), geo.x() + 320):
            color = image.pixelColor(x, y)
            if (color.red(), color.green(), color.blue()) != (
                background.red(), background.green(), background.blue()
            ):
                minx = min(minx, x)
                maxx = max(maxx, x)
                miny = min(miny, y)
                maxy = max(maxy, y)
    return (
        minx - geo.x(),
        miny - geo.y(),
        geo.y() + status.height() - 1 - maxy,
    )


def test_status_bar_keeps_message_and_height(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.resize(1280, 800)
        window.show()
        window._show_inicio()
        app.processEvents()
        assert isinstance(window.status, PaddedStatusBar)
        assert (
            window.status.currentMessage()
            == "Inicio: resumen global (solo lectura, sin cambios)"
        )
        # La franja conserva la altura nativa (no se modifica el pie).
        assert window.status.height() == 22
    finally:
        patcher.stop()
        window.close()


def test_message_is_centered_with_left_inset(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.resize(1280, 800)
        window.show()
        window._show_inicio()
        app.processEvents()
        left, top, bottom = _ink_bounds(window)
        assert left == PaddedStatusBar.LEFT_PADDING
        assert abs(top - bottom) <= 1
    finally:
        patcher.stop()
        window.close()


def test_other_messages_reuse_the_same_layout(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.resize(1280, 800)
        window.show()
        window._show_inicio()
        app.processEvents()
        window.status.showMessage("Otra franja de prueba")
        app.processEvents()
        assert window.status.currentMessage() == "Otra franja de prueba"
        left, top, bottom = _ink_bounds(window)
        assert left == PaddedStatusBar.LEFT_PADDING
        assert abs(top - bottom) <= 1
    finally:
        patcher.stop()
        window.close()
