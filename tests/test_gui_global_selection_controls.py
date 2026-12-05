"""Global selection controls for the Home file list."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gipler.classification import HomeView
from gipler.report import Row, RowMeta

from .test_gui_quick_sync import _window as _quick_window

app = QApplication.instance() or QApplication([])


def _row(path, axis="new_in_dev", destination="principal", *, kind="file",
         incidences=()):
    meta = RowMeta(exists=True, kind=kind)
    return Row(
        path,
        "núcleo",
        destination,
        axis,
        "untracked" if axis == "new_in_dev" else "tracked_clean",
        list(incidences),
        meta_a=meta,
        meta_b=RowMeta(exists=axis in ("identical", "modified_in_dev")),
        selection_key=(destination, path),
    )


def _setup(tmp_path):
    window, patcher, controller = _quick_window(tmp_path)
    rows = [
        _row("new.txt"),
        _row("mod.txt", "modified_in_dev"),
        _row("bad.txt", "modified_in_dev"),
        _row("folder", "new_in_dev", kind="directory"),
        _row("addons.txt", "new_in_dev", destination="addons"),
    ]
    eligible = {
        ("principal", "new.txt"),
        ("principal", "mod.txt"),
        ("principal", "folder"),
    }
    window._engine_eligible_keys = set(eligible)
    window.inicio_panel.update_from(rows, [], set(), eligible)
    window._sync_perspective_controls()
    return window, patcher, controller, rows, eligible


def _close(window, patcher):
    patcher.stop()
    window.close()


def _checked_paths(window):
    panel = window.inicio_panel
    checked = []
    for index in range(panel.list.count()):
        item = panel.list.item(index)
        row = item.data(Qt.UserRole)
        if row is not None and item.checkState() == Qt.Checked:
            checked.append(row.path)
    return set(checked)


def test_select_all_uses_visible_eligible_regular_files_only(tmp_path):
    window, patcher, _controller, _rows, _eligible = _setup(tmp_path)
    try:
        window.inicio_panel.btn_select_all.click()
        app.processEvents()
        assert set(window.selection_ctrl.keys) == {
            ("principal", "new.txt"),
            ("principal", "mod.txt"),
        }
        assert _checked_paths(window) == {"new.txt", "mod.txt"}
        assert "folder" not in _checked_paths(window)
        assert "bad.txt" not in _checked_paths(window)
        assert "addons.txt" not in _checked_paths(window)
        assert window.btn_sync.isEnabled()
        assert window.btn_plan_operations.isEnabled()
    finally:
        _close(window, patcher)


def test_select_all_respects_current_view_and_preserves_hidden_selection(tmp_path):
    window, patcher, _controller, _rows, eligible = _setup(tmp_path)
    try:
        panel = window.inicio_panel
        window.selection_ctrl.keys = {("principal", "mod.txt")}
        panel.sync_operational_state(
            window.selection_ctrl.keys, eligible, []
        )
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData(str(HomeView.MISSING_IN_REFERENCE))
        )
        panel.btn_select_all.click()
        app.processEvents()
        assert window.selection_ctrl.keys == {
            ("principal", "mod.txt"),
            ("principal", "new.txt"),
        }
        assert "mod.txt" not in _checked_paths(window)
        assert _checked_paths(window) == {"new.txt"}
    finally:
        _close(window, patcher)


def test_deselect_all_only_visible_eligible_and_keeps_other_references(tmp_path):
    window, patcher, _controller, _rows, eligible = _setup(tmp_path)
    try:
        panel = window.inicio_panel
        window.selection_ctrl.keys = {
            ("principal", "new.txt"),
            ("principal", "mod.txt"),
            ("addons", "addons.txt"),
        }
        panel.sync_operational_state(
            window.selection_ctrl.keys, eligible, []
        )
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData(str(HomeView.MISSING_IN_REFERENCE))
        )
        assert panel.btn_deselect_all.isEnabled()
        panel.btn_deselect_all.click()
        app.processEvents()
        assert window.selection_ctrl.keys == {
            ("principal", "mod.txt"),
            ("addons", "addons.txt"),
        }
        assert _checked_paths(window) == set()
    finally:
        _close(window, patcher)


def test_controls_disable_without_visible_eligible_or_visible_selection(tmp_path):
    window, patcher, _controller, _rows, eligible = _setup(tmp_path)
    try:
        panel = window.inicio_panel
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData(str(HomeView.MISSING_IN_MASTER))
        )
        app.processEvents()
        assert panel.btn_select_all.isEnabled() is False
        assert panel.btn_deselect_all.isEnabled() is False

        window.selection_ctrl.keys = {("principal", "mod.txt")}
        panel.sync_operational_state(
            window.selection_ctrl.keys, eligible, []
        )
        assert panel.btn_deselect_all.isEnabled() is False

        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData(str(HomeView.MISSING_IN_REFERENCE))
        )
        app.processEvents()
        assert panel.btn_select_all.isEnabled() is True
        assert panel.btn_deselect_all.isEnabled() is False
    finally:
        _close(window, patcher)


def test_selection_tools_hide_when_context_or_list_is_not_available(tmp_path):
    window, patcher, _controller, _rows, _eligible = _setup(tmp_path)
    try:
        panel = window.inicio_panel
        panel.set_selection_tools_available(False)
        assert panel.selection_tools.isHidden()
        panel.set_selection_tools_available(True)
        assert not panel.selection_tools.isHidden()
        panel.set_empty_state(True)
        assert panel.selection_tools.isHidden()
        panel.set_empty_state(False)
        assert not panel.selection_tools.isHidden()
    finally:
        _close(window, patcher)
