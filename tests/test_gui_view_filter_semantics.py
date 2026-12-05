"""GUI View/Filter semantic alignment tests."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QApplication

from gipler.gui.engine_analysis import rows_from_analysis_result
from gipler.report import Row, RowMeta
from gipler_engine.contracts.read_models import EntryView

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _window(tmp_path: Path, rows=(), *, write_files: bool = True):
    with patch(
        "gipler.profile.profiles_root",
        return_value=str(tmp_path / "profiles"),
    ):
        return make_profile_window(
            str(tmp_path),
            list(rows),
            sources=[{"id": "principal", "name": "Principal", "files": {}}],
            write_files=write_files,
        )


def _combo_keys(combo) -> list[str]:
    return [combo.itemData(index) for index in range(combo.count())]


def _combo_labels(combo) -> list[str]:
    return [combo.itemText(index) for index in range(combo.count())]


def _visible_paths(window) -> set[str]:
    proxy = window.proxy
    source_model = proxy.sourceModel()
    paths = set()

    def walk(parent=QModelIndex()):
        for index in range(proxy.rowCount(parent)):
            proxy_index = proxy.index(index, 0, parent)
            node = source_model.node_at(proxy.mapToSource(proxy_index))
            if node is not None and node.row is not None:
                paths.add(node.row.path)
            walk(proxy_index)

    walk()
    return paths


def _row(path: str, kind: str = "file", axis_a: str = "new_in_dev",
         *, perm: str = "", incidences=()) -> Row:
    present_master = kind != "missing"
    present_reference = kind == "missing"
    meta_kind = "file" if kind == "missing" else kind
    return Row(
        path,
        "principal",
        "principal",
        axis_a,
        "",
        list(incidences),
        perm=perm,
        meta_a=RowMeta(exists=present_master, kind=meta_kind),
        meta_b=RowMeta(exists=present_reference, kind=meta_kind),
    )


def test_axis_a_labels_are_localized(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        labels = _combo_labels(window.axis_a_box)
        keys = _combo_keys(window.axis_a_box)
        assert labels[:7] == [
            "Todos",
            "Nuevo en maestro",
            "Modificado en maestro",
            "Idéntico",
            "Faltante en maestro",
            "No comparable",
            "Diferencias",
        ]
        assert keys[:7] == [
            "todos", "new_in_dev", "modified_in_dev", "identical",
            "missing_in_dev", "not_comparable", "diferencias",
        ]
    finally:
        patcher.stop()
        window.close()


def test_normal_filter_options_change_with_view_and_reset_incompatible(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        assert _combo_keys(window.axis_b_box) == [
            "todos", "archivos", "directorios", "enlaces",
            "permisos", "incidencias",
        ]
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("permisos")
        )
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("new_in_dev")
        )
        assert "permisos" not in _combo_keys(window.axis_b_box)
        assert window.axis_b_box.currentData() == "todos"
    finally:
        patcher.stop()
        window.close()


def test_git_and_normal_filter_sets_do_not_mix(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        window._set_axis_b_options("git")
        assert set(_combo_keys(window.axis_b_box)) == {
            "todos", "unstaged_changes", "modified_unstaged", "staged",
            "untracked", "ignored", "conflicts", "tracked_clean",
        }
        window._set_axis_b_options("todos")
        assert set(_combo_keys(window.axis_b_box)) == {
            "todos", "archivos", "directorios", "enlaces",
            "permisos", "incidencias",
        }
    finally:
        patcher.stop()
        window.close()


def test_view_and_kind_filter_use_and(tmp_path: Path) -> None:
    rows = (
        _row("new.txt", "file"),
        _row("newdir", "directory"),
        _row("link", "symlink"),
        _row("modified.txt", "file", "modified_in_dev", perm="644→755"),
    )
    window, patcher = _window(tmp_path, rows)
    try:
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("new_in_dev")
        )
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("archivos")
        )
        assert _visible_paths(window) == {"new.txt"}
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("directorios")
        )
        assert _visible_paths(window) == {"newdir"}
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("enlaces")
        )
        assert _visible_paths(window) == {"link"}
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("modified_in_dev")
        )
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("permisos")
        )
        assert _visible_paths(window) == {"modified.txt"}
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("incidencias")
        )
        assert _visible_paths(window) == set()
    finally:
        patcher.stop()
        window.close()


def test_differences_excludes_identical_rows_even_with_auxiliary_differences(
    tmp_path: Path,
) -> None:
    rows = (
        _row("same.txt", "file", "identical"),
        _row("same-perm.txt", "file", "identical", perm="644→755"),
        _row("same-incidence.txt", "file", "identical", incidences=("note",)),
        _row("changed.txt", "file", "modified_in_dev"),
        _row("new.txt", "file", "new_in_dev"),
    )
    window, patcher = _window(tmp_path, rows)
    try:
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("todos")
        )
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("diferencias")
        )
        window.apply_filters()
        visible = _visible_paths(window)
        assert visible == {"changed.txt", "new.txt"}
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("todos")
        )
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("permisos")
        )
        assert "same-perm.txt" in _visible_paths(window)
        assert "same.txt" not in _visible_paths(window)
    finally:
        patcher.stop()
        window.close()


def test_new_files_under_identical_directories_remain_visible(
    tmp_path: Path,
) -> None:
    rows = (
        _row("ifs", "directory", "identical"),
        _row("ifs/grmr.sh", "file", "new_in_dev"),
        _row("ifs/notes.sh", "file", "new_in_dev"),
        _row("ifs/rename_txn.sh", "file", "new_in_dev"),
        _row("gui", "directory", "identical"),
        _row("gui/yad_list_touch.sh", "file", "new_in_dev"),
        _row("newdir", "directory", "new_in_dev"),
        _row("newdir/visible.sh", "file", "new_in_dev"),
    )
    window, patcher = _window(tmp_path, rows, write_files=False)
    try:
        expected = {
            "ifs/grmr.sh",
            "ifs/notes.sh",
            "ifs/rename_txn.sh",
            "gui/yad_list_touch.sh",
            "newdir/visible.sh",
        }
        assert expected <= _visible_paths(window)
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("new_in_dev")
        )
        assert expected <= _visible_paths(window)
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("diferencias")
        )
        assert expected <= _visible_paths(window)
    finally:
        patcher.stop()
        window.close()


def test_format_filter_options_are_dynamic_and_filter_rows(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        inventory = SimpleNamespace(
            included=(
                SimpleNamespace(path="a.py", kind="file", exists=True),
                SimpleNamespace(path="b.txt", kind="file", exists=True),
                SimpleNamespace(path="README", kind="file", exists=True),
            ),
            excluded=(),
        )
        references = (
            SimpleNamespace(path="c.py", kind="file", exists=True),
            SimpleNamespace(path="d.md", kind="file", exists=True),
        )
        window.profile_analysis = SimpleNamespace(
            inventory=inventory,
            reference_inventories={"principal": references},
            comparison_roots={"principal": str(tmp_path / "ref")},
            destination_roots={"principal": str(tmp_path / "ref")},
        )
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("formatos")
        )
        window._format_filter = "todos"
        window._set_axis_b_options("formatos")
        keys = _combo_keys(window.axis_b_box)
        assert keys[0] == "todos"
        assert set(keys[1:]) == {".py", ".txt", ".md", ""}
        window.axis_b_box.setCurrentIndex(window.axis_b_box.findData(".py"))
        assert window._format_filter == ".py"
        assert window.format_left_model.rows() == ((".py", 1),)
        assert window.format_right_model.rows() == ((".py", 1),)
    finally:
        patcher.stop()
        window.close()


def test_filter_change_does_not_start_analysis(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        with patch.object(window, "_start_engine_analysis") as start:
            window.axis_b_box.setCurrentIndex(
                window.axis_b_box.findData("archivos")
            )
            window.axis_a_box.setCurrentIndex(
                window.axis_a_box.findData("new_in_dev")
            )
        start.assert_not_called()
    finally:
        patcher.stop()
        window.close()



def test_engine_rows_preserve_public_entry_kinds_for_kind_filters() -> None:
    result = SimpleNamespace(entries=(
        EntryView(
            reference_id="principal",
            relative_path="file.txt",
            kind="FILE",
            present_in_master=True,
            present_in_reference=True,
            comparison="IDENTICAL",
            left_kind="FILE",
            right_kind="FILE",
        ),
        EntryView(
            reference_id="principal",
            relative_path="folder",
            kind="DIRECTORY",
            present_in_master=True,
            present_in_reference=True,
            comparison="IDENTICAL",
            left_kind="DIRECTORY",
            right_kind="DIRECTORY",
        ),
        EntryView(
            reference_id="principal",
            relative_path="link",
            kind="SYMLINK",
            present_in_master=True,
            present_in_reference=True,
            comparison="IDENTICAL",
            left_kind="SYMLINK",
            right_kind="SYMLINK",
        ),
    ))
    rows = {row.path: row for row in rows_from_analysis_result(result, "principal")}
    assert rows["file.txt"].meta_a.kind == "FILE"
    assert rows["folder"].meta_a.kind == "DIRECTORY"
    assert rows["link"].meta_a.kind == "SYMLINK"
