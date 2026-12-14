"""Tree identity icons remain independent from expandability."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QApplication

from gipler.gui.models.comparison_tree import ComparisonTreeModel
from gipler.report import Row, RowMeta

APP = QApplication.instance() or QApplication([])


def _row(path: str, kind: str = "file", axis_a: str = "new_in_dev") -> Row:
    return Row(
        path,
        "principal",
        "principal",
        axis_a,
        "",
        [],
        meta_a=RowMeta(exists=True, kind=kind),
        meta_b=RowMeta(exists=False, kind=kind),
    )


def _index_for(model: ComparisonTreeModel, path: str):
    def visit(parent=QModelIndex()):
        for row in range(model.rowCount(parent)):
            index = model.index(row, 0, parent)
            node = model.node_at(index)
            if node.path == path:
                return index
            nested = visit(index)
            if nested is not None:
                return nested
        return None

    return visit()


def test_tree_uses_folder_icon_for_empty_and_populated_directories() -> None:
    model = ComparisonTreeModel(
        [
            _row("folder", "directory"),
            _row("folder/file.txt"),
            _row("empty", "directory"),
            _row("excluded-dir", "directory"),
            _row("root.txt"),
            _row("link", "symlink"),
        ],
        "principal",
    )
    populated = _index_for(model, "folder")
    empty = _index_for(model, "empty")
    excluded = _index_for(model, "excluded-dir")
    file_index = _index_for(model, "root.txt")
    link = _index_for(model, "link")
    assert populated is not None and empty is not None
    assert excluded is not None and file_index is not None
    assert model.data(populated, Qt.ItemDataRole.DecorationRole) is not None
    assert model.data(empty, Qt.ItemDataRole.DecorationRole) is not None
    assert model.data(excluded, Qt.ItemDataRole.DecorationRole) is not None
    assert model.rowCount(populated) == 1
    assert model.rowCount(empty) == 0
    assert model.rowCount(excluded) == 0
    assert model.data(file_index, Qt.ItemDataRole.DecorationRole) is None
    if link is not None:
        assert model.data(link, Qt.ItemDataRole.DecorationRole) is None
