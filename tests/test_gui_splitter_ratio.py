"""Proporción adaptativa del splitter de Diferencias."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from gipler.config import DIFFERENCES_SPLITTER_KEY, get_settings

from tests.test_gui_engine_main_flow import _window

app = QApplication.instance() or QApplication([])

SOURCES = [{"id": "principal", "name": "Principal", "files": {}}]


def _clear_preference() -> None:
    settings = get_settings()
    settings.remove(DIFFERENCES_SPLITTER_KEY)
    settings.sync()


def _new_window(tmp_path: Path):
    window, patcher = _window(tmp_path, SOURCES)
    window.resize(1280, 800)
    window.show()
    window._show_diferencias()
    app.processEvents()
    app.processEvents()
    return window, patcher


def _open_window(tmp_path: Path):
    _clear_preference()
    return _new_window(tmp_path)


def _ratio(window) -> float:
    sizes = window.splitter.sizes()
    total = sum(sizes)
    return sizes[0] / total if total else 0.0


def _drag(window, ratio: float) -> None:
    sizes = window.splitter.sizes()
    total = sum(sizes)
    first = int(total * ratio)
    window.splitter.setSizes([first, total - first])
    window.splitter.splitterMoved.emit(first, 1)
    app.processEvents()


def test_initial_distribution_is_half_and_half(tmp_path: Path) -> None:
    window, patcher = _open_window(tmp_path)
    try:
        sizes = window.splitter.sizes()
        assert abs(sizes[0] - sizes[1]) <= 1
        assert abs(_ratio(window) - 0.5) < 0.01
    finally:
        patcher.stop()
        window.close()
        _clear_preference()


def test_difference_handle_matches_home_visual_thickness(
    tmp_path: Path,
) -> None:
    window, patcher = _open_window(tmp_path)
    try:
        def rendered_thickness(
            image, left: int, y: int, width: int, color
        ) -> int:
            return sum(
                image.pixelColor(x, y) == color
                for x in range(left, left + width)
            )

        ratio_before = _ratio(window)
        window._show_inicio()
        app.processEvents()
        home_splitter = window.inicio_panel._panel_splitter
        home_handle = home_splitter.handle(1)
        home_position = home_handle.mapTo(window, QPoint(0, 0))
        home_image = window.grab().toImage()
        home_y = home_position.y() + home_handle.height() // 2
        home_center_x = home_position.x() + home_handle.width() // 2
        home_color = home_image.pixelColor(home_center_x, home_y)
        home_background = home_image.pixelColor(home_position.x() - 1, home_y)
        assert home_color != home_background
        home_thickness = rendered_thickness(
            home_image,
            home_position.x(),
            home_y,
            home_handle.width(),
            home_color,
        )
        assert home_thickness == 1

        window._show_diferencias()
        app.processEvents()
        difference_splitter = window.splitter
        difference_handle = difference_splitter.handle(1)
        difference_position = difference_handle.mapTo(window, QPoint(0, 0))
        difference_image = window.grab().toImage()
        difference_y = (
            difference_position.y() + difference_handle.height() // 2
        )
        difference_center_x = (
            difference_position.x() + difference_handle.width() // 2
        )
        difference_color = difference_image.pixelColor(
            difference_center_x, difference_y
        )
        difference_background = difference_image.pixelColor(
            difference_position.x() - 1, difference_y
        )
        assert difference_color != difference_background
        assert difference_color == home_color
        difference_thickness = rendered_thickness(
            difference_image,
            difference_position.x(),
            difference_y,
            difference_handle.width(),
            difference_color,
        )
        assert difference_thickness == home_thickness
        assert difference_splitter.handleWidth() == home_splitter.handleWidth()
        assert difference_handle.width() == home_handle.width()
        assert abs(_ratio(window) - ratio_before) < 0.01
    finally:
        patcher.stop()
        window.close()
        _clear_preference()


def test_resize_keeps_half_when_not_moved(tmp_path: Path) -> None:
    window, patcher = _open_window(tmp_path)
    try:
        for width in (1600, 1000, 1400):
            window.resize(width, 800)
            app.processEvents()
            app.processEvents()
            assert abs(_ratio(window) - 0.5) < 0.01, width
    finally:
        patcher.stop()
        window.close()
        _clear_preference()


@pytest.mark.parametrize("chosen", [0.6, 0.4])
def test_manual_ratio_survives_resize(
    tmp_path: Path, chosen: float
) -> None:
    window, patcher = _open_window(tmp_path)
    try:
        _drag(window, chosen)
        assert abs(_ratio(window) - chosen) < 0.02
        for width in (1500, 900, 1700):
            window.resize(width, 800)
            app.processEvents()
            app.processEvents()
            assert abs(_ratio(window) - chosen) < 0.02, width
    finally:
        patcher.stop()
        window.close()
        _clear_preference()


def test_ratio_is_restored_after_reopening(tmp_path: Path) -> None:
    _clear_preference()
    window, patcher = _new_window(tmp_path)
    try:
        _drag(window, 0.6)
        assert abs(_ratio(window) - 0.6) < 0.02
    finally:
        patcher.stop()
        window.close()  # persiste la proporción
        app.processEvents()

    second, patcher2 = _new_window(tmp_path)
    try:
        assert abs(second._splitter_ratio - 0.6) < 0.01
        assert abs(_ratio(second) - 0.6) < 0.02
    finally:
        patcher2.stop()
        second.close()
        _clear_preference()
