"""Embedded filter button inside the Vista combo, shared by both toolbars."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.filter_combo import FilterComboBox

from tests.test_gui_engine_main_flow import _window

app = QApplication.instance() or QApplication([])


def _window_pair(tmp_path: Path):
    return _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])


def test_filter_icon_is_inside_the_view_combo_on_both_pages(
    tmp_path: Path,
) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.show()
        window._show_inicio()
        app.processEvents()
        assert isinstance(window.inicio_panel.view_selector, FilterComboBox)
        home_combo = window.inicio_panel.view_selector
        home_button = home_combo.filter_button
        assert home_combo.rect().contains(home_button.geometry())
        assert home_button.geometry().left() > home_combo.width() // 2
        assert home_button.isVisible()
        home_position = (
            home_button.mapTo(window, QPoint(0, 0)),
            home_button.size(),
        )

        window._show_diferencias()
        app.processEvents()
        assert isinstance(window.axis_a_box, FilterComboBox)
        diff_combo = window.axis_a_box
        diff_button = diff_combo.filter_button
        assert diff_button.parent() is diff_combo
        assert diff_combo.rect().contains(diff_button.geometry())
        assert diff_button.geometry().left() > diff_combo.width() // 2
        assert diff_button.isVisible()
        diff_position = (
            diff_button.mapTo(window, QPoint(0, 0)),
            diff_button.size(),
        )
        assert home_position == diff_position
    finally:
        patcher.stop()
        window.close()


def test_filter_icon_size_matches_reference_refresh_icon(
    tmp_path: Path,
) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.show()
        window._show_inicio()
        app.processEvents()
        home = window.inicio_panel.view_selector.filter_button
        window._show_diferencias()
        app.processEvents()
        diff = window.axis_a_box.filter_button
        assert home.iconSize() == diff.iconSize()
        assert home.iconSize() == window.global_refresh_button.iconSize()
        assert home.iconSize().width() >= 18
        # La geometría del botón y del combo no cambia.
        assert home.size().width() <= window.inicio_panel.view_selector.width()
    finally:
        patcher.stop()
        window.close()


def test_icon_opens_filter_menu_without_opening_view_popup(
    tmp_path: Path,
) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.show()
        app.processEvents()
        combo = window.axis_a_box
        spy = QSignalSpy(window.filter_menu.aboutToShow)
        QTimer.singleShot(100, window.filter_menu.close)
        QTest.mouseClick(combo.filter_button, Qt.MouseButton.LeftButton)
        assert spy.count() == 1
        assert not combo.view().isVisible()
    finally:
        patcher.stop()
        window.close()


def test_combo_opens_view_popup_without_opening_filter_menu(
    tmp_path: Path,
) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window.show()
        app.processEvents()
        combo = window.axis_a_box
        spy = QSignalSpy(window.filter_menu.aboutToShow)
        QTest.mouseClick(
            combo,
            Qt.MouseButton.LeftButton,
            pos=QPoint(20, combo.height() // 2),
        )
        assert combo.view().isVisible()
        assert spy.count() == 0
        combo.hidePopup()
    finally:
        patcher.stop()
        window.close()


def test_filter_selection_applies_to_shared_state(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window._rebuild_filter_menu()
        actions = window.filter_menu.actions()
        target = next(
            action for action in actions if action.text() == "Archivos"
        )
        target.trigger()
        assert window.axis_b_box.currentData() == "archivos"

        window._rebuild_filter_menu()
        checked = [
            action.text() for action in window.filter_menu.actions()
            if action.isChecked()
        ]
        assert checked == ["Archivos"]
    finally:
        patcher.stop()
        window.close()


def test_both_buttons_share_one_menu(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        assert (
            window.inicio_panel.view_selector.filter_button.menu()
            is window.axis_a_box.filter_button.menu()
        )
    finally:
        patcher.stop()
        window.close()


def test_toggle_navigation_still_works(tmp_path: Path) -> None:
    window, patcher = _window_pair(tmp_path)
    try:
        window._show_inicio()
        window.inicio_panel.btn_inspection.click()
        app.processEvents()
        assert window.stacked.currentWidget() is window.compare_page
        window.inspection_back_button.click()
        app.processEvents()
        assert window.stacked.currentWidget() is window.inicio_panel
    finally:
        patcher.stop()
        window.close()
