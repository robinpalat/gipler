"""Hover-visible checkboxes for comparison trees and home."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem

from gipler.gui.psr_perspective import (
    PERSPECTIVE_ACTUAL,
    PERSPECTIVE_PSR_MASTER,
    PERSPECTIVE_PSR_REFERENCE,
)
from tests.test_gui_psr_perspectives import (
    _activate,
    _close,
    _index_for_path,
    _proxy_index,
    _select,
)

app = QApplication.instance() or QApplication([])


def _option(state=QStyle.StateFlag.State_Enabled):
    option = QStyleOptionViewItem()
    option.state = state
    return option


def _hover(widget, point):
    """Deliver a hover move even when a previous window was active."""
    window = widget.window()
    window.raise_()
    window.activateWindow()
    widget.setFocus()
    QTest.qWait(20)
    app.processEvents()
    QTest.mouseMove(widget, QPoint(1, 1))
    app.processEvents()
    QTest.mouseMove(widget, point)
    app.processEvents()


def test_hover_is_per_panel_and_does_not_change_selection(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        source = _index_for_path(window.tree_model, "a.txt")
        dev_index = window.proxy.mapFromSource(source)
        ref_index = window.repo_proxy.mapFromSource(source)
        dev_rect = window.dev_panel.tree.visualRect(dev_index)
        ref_rect = window.dest_panel.tree.visualRect(ref_index)
        dev_rect_before = window.dev_panel.tree.visualRect(dev_index)
        delegate = window.dev_panel.checkable_delegate
        reference_delegate = window.dest_panel.temporal_indicator_delegate

        assert delegate.hovered_path == ""
        assert not delegate._is_visible(_option(), dev_index)
        assert window.selection_ctrl.keys == set()

        _hover(window.dev_panel.tree.viewport(), dev_rect.center())
        assert delegate.hovered_path == "a.txt"
        assert delegate._is_visible(_option(), dev_index)
        assert window.dev_panel.tree.visualRect(dev_index) == dev_rect_before
        assert reference_delegate.hovered_path == ""
        assert not reference_delegate._is_visible(_option(), ref_index)
        assert window.selection_ctrl.keys == set()

        _hover(window.dest_panel.tree.viewport(), ref_rect.center())
        assert reference_delegate.hovered_path == "a.txt"
        assert delegate.hovered_path == ""
        assert reference_delegate._is_visible(_option(), ref_index)

        _hover(window.dest_panel.tree.viewport(), QPoint(1, 1))
    finally:
        _close(window, patcher, container)


def test_checked_checkbox_persists_and_unchecked_hides(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        source = _index_for_path(window.tree_model, "a.txt")
        dev_index = window.proxy.mapFromSource(source)
        delegate = window.dev_panel.checkable_delegate
        rect = window.dev_panel.tree.visualRect(dev_index)
        option = _option()

        _hover(window.dev_panel.tree.viewport(), rect.center())
        assert window.tree_model.setData(
            source, Qt.Checked, Qt.CheckStateRole
        )
        assert delegate._is_visible(option, dev_index)
        _hover(window.dest_panel.tree.viewport(), QPoint(1, 1))
        assert delegate.hovered_path == ""
        assert delegate._is_visible(option, dev_index)
        assert window.selection_ctrl.keys == {("principal", "a.txt")}

        assert window.tree_model.setData(
            source, Qt.Unchecked, Qt.CheckStateRole
        )
        assert not delegate._is_visible(option, dev_index)
        assert window.selection_ctrl.keys == set()
    finally:
        _close(window, patcher, container)


def test_hover_uses_column_and_clears_on_filter_and_sort(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        source = _index_for_path(window.tree_model, "a.txt")
        dev_index = window.proxy.mapFromSource(source)
        ref_index = window.repo_proxy.mapFromSource(source)
        column_one = window.repo_proxy.index(
            ref_index.row(), 1, ref_index.parent()
        )
        delegate = window.dest_panel.temporal_indicator_delegate
        reference_delegate = window.dev_panel.checkable_delegate

        _hover(
            window.dest_panel.tree.viewport(),
            window.dest_panel.tree.visualRect(column_one).center(),
        )
        assert delegate.hovered_path == "a.txt"
        assert reference_delegate.hovered_path == ""

        _hover(
            window.dev_panel.tree.viewport(),
            window.dev_panel.tree.visualRect(dev_index).center(),
        )
        assert reference_delegate.hovered_path == "a.txt"

        window.search_edit.setText("a")
        window.apply_filters()
        app.processEvents()
        assert reference_delegate.hovered_path == ""

        window.search_edit.setText("")
        window.apply_filters()
        window.proxy.sort(0, Qt.DescendingOrder)
        app.processEvents()
        assert reference_delegate.hovered_path == ""
    finally:
        _close(window, patcher, container)


def test_home_hover_and_focus_visibility(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_inicio()
        app.processEvents()
        delegate = window.inicio_panel.checkable_delegate
        assert delegate.hovered_path == ""
        item = next(
            window.inicio_panel.list.item(i)
            for i in range(window.inicio_panel.list.count())
            if getattr(
                window.inicio_panel.list.item(i).data(Qt.UserRole),
                "path", "",
            ) == "a.txt"
        )
        rect = window.inicio_panel.list.visualItemRect(item)
        _hover(window.inicio_panel.list.viewport(), rect.center())
        assert delegate.hovered_path == "a.txt"

        source = _index_for_path(window.tree_model, "a.txt")
        dev_index = window.proxy.mapFromSource(source)
        focused = _option(
            QStyle.StateFlag.State_Enabled
            | QStyle.StateFlag.State_HasFocus
        )
        assert delegate._is_visible(focused, dev_index)

        _hover(
            window.inicio_panel.list.viewport(),
            QPoint(1, 1),
        )
    finally:
        _close(window, patcher, container)


def test_historical_perspectives_have_no_hover_checkboxes(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        for perspective in (
            PERSPECTIVE_PSR_REFERENCE,
            PERSPECTIVE_PSR_MASTER,
        ):
            _select(window, perspective)
            app.processEvents()
            for row in window.rows:
                source = _index_for_path(window.tree_model, row.path)
                assert not (
                    window.tree_model.flags(source)
                    & Qt.ItemIsUserCheckable
                )
        _select(window, PERSPECTIVE_ACTUAL)
        app.processEvents()
    finally:
        _close(window, patcher, container)


def test_keyboard_current_row_shows_checkbox_and_space_toggles(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        source = _index_for_path(window.tree_model, "a.txt")
        dev_index = window.proxy.mapFromSource(source)
        tree = window.dev_panel.tree
        tree.setCurrentIndex(dev_index)
        tree.setFocus()
        app.processEvents()
        assert window.dev_panel.checkable_delegate._is_visible(
            _option(
                QStyle.StateFlag.State_Enabled
                | QStyle.StateFlag.State_HasFocus
            ),
            dev_index,
        )
        QTest.keyClick(tree.viewport(), Qt.Key_Space)
        QTest.qWait(20)
        assert window.selection_ctrl.keys == {("principal", "a.txt")}
        QTest.keyClick(tree.viewport(), Qt.Key_Space)
        QTest.qWait(20)
        assert window.selection_ctrl.keys == set()
    finally:
        _close(window, patcher, container)
