"""GUI regressions for the Reference absence dash of new Master files."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from gipler.gui.models.comparison_tree import ABSENCE_INDICATOR_ROLE
from gipler.gui.temporal_indicator import TemporalIndicatorDelegate
from gipler.gui.theme import semantic
from gipler.report import Row

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])

SOURCES = [{"id": "principal", "name": "Principal"}]


def _row(path, axis_a, axis_b="untracked", incidences=()):
    return Row(path, "núcleo", "principal", axis_a, axis_b, list(incidences))


def _proxy_index(window, proxy, path):
    def walk(parent):
        for row in range(proxy.rowCount(parent)):
            current = proxy.index(row, 0, parent)
            node = window.tree_model.node_at(proxy.mapToSource(current))
            if node.path == path:
                return current
            found = walk(current)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


def _visible_paths(window, proxy):
    paths = []

    def walk(parent):
        for row in range(proxy.rowCount(parent)):
            index = proxy.index(row, 0, parent)
            node = window.tree_model.node_at(proxy.mapToSource(index))
            paths.append(node.path)
            walk(index)

    walk(QModelIndex())
    return paths


def _window(tmp_path, rows, work_files=None):
    return make_profile_window(
        str(tmp_path),
        rows,
        sources=SOURCES,
        work_files=work_files or {},
        write_files=False,
    )


def test_absence_role_only_for_new_master_files_missing_in_reference(tmp_path):
    rows = [
        _row("dev-only.txt", "new_in_dev"),
        _row("ghost.txt", "new_in_dev"),
        _row("excluded.txt", "new_in_dev", incidences=("excluded",)),
        _row("modified.txt", "modified_in_dev"),
        _row("identical.txt", "identical"),
        _row("missing.txt", "missing_in_dev"),
        _row("folder/child.txt", "new_in_dev"),
    ]
    window, patcher = _window(
        tmp_path,
        rows,
        work_files={
            "dev-only.txt": "dev",
            "excluded.txt": "dev",
            "modified.txt": "dev",
            "identical.txt": "dev",
            "folder/child.txt": "dev",
        },
    )
    try:
        for theme in ("oscuro", "claro"):
            window.tree_model.semantic_theme = theme
            expected = semantic(theme, "new_in_dev").lower()
            index = _proxy_index(window, window.repo_proxy, "dev-only.txt")
            assert index.isValid()
            color = window.repo_proxy.data(index, ABSENCE_INDICATOR_ROLE)
            assert isinstance(color, QColor)
            assert color.name().lower() == expected
            assert window.repo_proxy.data(index, Qt.ForegroundRole).name().lower() == expected
        window.tree_model.semantic_theme = "oscuro"

        for path in (
            "ghost.txt",
            "excluded.txt",
            "modified.txt",
            "identical.txt",
            "missing.txt",
        ):
            index = _proxy_index(window, window.repo_proxy, path)
            assert index.isValid(), path
            assert window.repo_proxy.data(index, ABSENCE_INDICATOR_ROLE) is None, path
        folder_index = _proxy_index(window, window.repo_proxy, "folder")
        assert folder_index.isValid()
        assert window.repo_proxy.data(folder_index, ABSENCE_INDICATOR_ROLE) is None
    finally:
        window.close()
        patcher.stop()


def test_absence_dash_keeps_internal_name_path_tooltip_selection_and_menu(tmp_path):
    rows = [_row("dev-only.txt", "new_in_dev")]
    window, patcher = _window(
        tmp_path, rows, work_files={"dev-only.txt": "dev"}
    )
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        repo_index = _proxy_index(window, window.repo_proxy, "dev-only.txt")
        dev_index = _proxy_index(window, window.proxy, "dev-only.txt")
        assert repo_index.isValid() and dev_index.isValid()

        assert window.repo_proxy.data(repo_index, Qt.DisplayRole) == ""
        assert window.proxy.data(dev_index, Qt.DisplayRole) == "dev-only.txt"
        assert window.repo_proxy.data(repo_index, Qt.UserRole + 1) == "dev-only.txt"
        assert "dev-only.txt" in window.repo_proxy.data(repo_index, Qt.ToolTipRole)
        assert window.repo_proxy.data(repo_index, ABSENCE_INDICATOR_ROLE) is not None
        assert window.proxy.data(dev_index, ABSENCE_INDICATOR_ROLE) is None

        resolved = window.dest_panel._resolve(repo_index)
        assert resolved is not None
        assert resolved[0] == "dev-only.txt"
        menu = window.dest_panel._context_menu_for_index(repo_index)
        assert menu is not None
        assert any(
            action.text().startswith("Copiar a ")
            for action in menu.actions()
        )

        window.tree_model.eligible_keys = None
        source_index = window.repo_proxy.mapToSource(repo_index)
        assert window.tree_model.flags(source_index) & Qt.ItemIsUserCheckable
        assert window.tree_model.setData(
            source_index, Qt.Checked, Qt.CheckStateRole
        )
        assert window.selection_ctrl.keys == {("principal", "dev-only.txt")}
        assert window.repo_proxy.data(
            repo_index, Qt.CheckStateRole
        ) == Qt.Checked
        assert window.repo_proxy.data(repo_index, Qt.DisplayRole) == ""

        window.repo_proxy.set_criteria(search="dev-only")
        assert _visible_paths(window, window.repo_proxy) == ["dev-only.txt"]
        assert window.repo_proxy.data(repo_index, ABSENCE_INDICATOR_ROLE) is not None
        window.repo_proxy.set_criteria(search="")
    finally:
        window.close()
        patcher.stop()


def test_absence_dash_is_horizontal_and_vertically_centered(tmp_path):
    rows = [_row("dev-only.txt", "new_in_dev")]
    window, patcher = _window(
        tmp_path, rows, work_files={"dev-only.txt": "dev"}
    )
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        repo_index = _proxy_index(window, window.repo_proxy, "dev-only.txt")
        dev_index = _proxy_index(window, window.proxy, "dev-only.txt")
        view = window.dest_panel.tree
        repo_rect = view.visualRect(repo_index)
        assert window.dev_panel.tree.visualRect(dev_index).height() == repo_rect.height()

        image = view.viewport().grab().toImage()
        target = QColor(semantic("oscuro", "new_in_dev"))
        points = []
        for y in range(image.height()):
            for x in range(image.width()):
                color = image.pixelColor(x, y)
                if (
                    abs(color.red() - target.red()) <= 2
                    and abs(color.green() - target.green()) <= 2
                    and abs(color.blue() - target.blue()) <= 2
                ):
                    points.append((x, y))
        assert points
        xs = [x for x, _ in points]
        ys = [y for _, y in points]
        assert max(xs) - min(xs) + 1 == TemporalIndicatorDelegate.ABSENCE_DASH_WIDTH
        assert max(ys) - min(ys) + 1 == TemporalIndicatorDelegate.ABSENCE_DASH_THICKNESS
        dash_center_y = (min(ys) + max(ys)) / 2
        assert abs(dash_center_y - repo_rect.center().y()) <= 1

        text_rect = view.visualRect(repo_index)
        dash = TemporalIndicatorDelegate.absence_dash_rect(text_rect)
        assert abs(dash.center().y() - text_rect.center().y()) <= 0.5
        assert dash.width() == TemporalIndicatorDelegate.ABSENCE_DASH_WIDTH
        assert dash.height() == TemporalIndicatorDelegate.ABSENCE_DASH_THICKNESS
    finally:
        window.close()
        patcher.stop()
