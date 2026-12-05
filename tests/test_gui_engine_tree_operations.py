"""GUI integration for public tree operation plans."""
from __future__ import annotations

import os
import time
from types import SimpleNamespace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest

from .test_gui_engine_main_flow import _container, _wait_engine, _window


class _FakeDeleteMessageBox:
    confirm = False

    class Icon:
        Warning = "warning"

    class ButtonRole:
        DestructiveRole = "destructive"

    class StandardButton:
        Cancel = "cancel"

    def __init__(self, _parent=None) -> None:
        self._confirm_button = None
        self._clicked = None

    def setWindowTitle(self, _title: str) -> None:
        pass

    def setIcon(self, _icon) -> None:
        pass

    def setText(self, _text: str) -> None:
        pass

    def setInformativeText(self, _text: str) -> None:
        pass

    def addButton(self, text, _role=None):
        button = object()
        if text == "Eliminar archivos":
            self._confirm_button = button
        return button

    def setDefaultButton(self, _button) -> None:
        pass

    def setEscapeButton(self, _button) -> None:
        pass

    def exec(self) -> None:
        self._clicked = self._confirm_button if self.confirm else None

    def clickedButton(self):
        return self._clicked


def test_gui_plans_authorizes_and_executes_new_tree(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree" / "empty").mkdir(parents=True)
        (master / "newtree" / "file.txt").write_text(
            "tree-content", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        assert window.dev_panel.tree_enabled is True
        assert window.dest_panel.tree_enabled is True

        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        assert dialog is not None
        assert "Master → Reference" in dialog.summary.text()
        assert dialog.plan.file_count == 1
        assert dialog.plan.empty_directory_count == 1
        assert dialog.authorize_btn.isEnabled()
        assert not dialog.execute_btn.isEnabled()

        controller = window._engine_tree_controller
        assert controller is not None
        assert controller.authorize() is not None
        assert dialog.authorize_btn.isEnabled() is False
        assert dialog.execute_btn.isEnabled()

        handle = controller.start_execution()
        assert handle is not None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "newtree" / "file.txt").read_text(
            encoding="utf-8"
        ) == "tree-content"
        assert (reference / "newtree" / "empty").is_dir()
        refreshed = _wait_engine(window, "principal")
        assert refreshed is not None
        assert refreshed.reference_id == "principal"
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_merges_into_existing_tree_without_overwriting(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree").mkdir(parents=True)
        (master / "newtree" / "file.txt").write_text("x", encoding="utf-8")
        (reference / "newtree").mkdir(parents=True)
        (reference / "newtree" / "keep.txt").write_text(
            "keep", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        assert dialog is not None
        assert dialog.plan.root_mode == "MERGE_EXISTING"
        assert dialog.plan.executable is True
        assert dialog.authorize_btn.isEnabled() is True
        assert dialog.execute_btn.isEnabled() is False
        controller = window._engine_tree_controller
        assert controller is not None
        assert controller.authorize() is not None
        assert dialog.execute_btn.isEnabled() is True
        controller.start_execution()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "newtree" / "file.txt").read_text() == "x"
        assert (reference / "newtree" / "keep.txt").read_text() == "keep"
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_incorporates_new_reference_tree_into_master(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (reference / "newtree" / "empty").mkdir(parents=True)
        (reference / "newtree" / "file.txt").write_text(
            "ref-tree", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "repo")
        dialog = window._tree_operation_dialog
        assert dialog is not None
        assert "Reference → Master" in dialog.summary.text()
        controller = window._engine_tree_controller
        assert controller is not None
        assert controller.authorize() is not None
        controller.start_execution()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (master / "newtree" / "file.txt").read_text() == "ref-tree"
        assert (master / "newtree" / "empty").is_dir()
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_merges_new_reference_branch_into_existing_master(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree").mkdir(parents=True)
        (master / "newtree" / "keep.txt").write_text("keep", encoding="utf-8")
        (reference / "newtree").mkdir(parents=True)
        (reference / "newtree" / "new.txt").write_text("new", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "repo")
        dialog = window._tree_operation_dialog
        assert dialog is not None
        assert dialog.plan.root_mode == "MERGE_EXISTING"
        assert "Reference → Master" in dialog.summary.text()
        controller = window._engine_tree_controller
        assert controller is not None
        assert controller.authorize() is not None
        controller.start_execution()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (master / "newtree" / "new.txt").read_text() == "new"
        assert (master / "newtree" / "keep.txt").read_text() == "keep"
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_partial_selection_and_hierarchical_selection(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree" / "sub" / "empty").mkdir(parents=True)
        (master / "newtree" / "a.txt").write_text("a", encoding="utf-8")
        (master / "newtree" / "sub" / "b.txt").write_text(
            "b", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        controller = window._engine_tree_controller
        assert dialog is not None and controller is not None

        controller.clear_selection()
        assert controller.selected_paths == ()
        assert dialog.authorize_btn.isEnabled() is False
        controller.set_element_selected("newtree/sub", True)
        assert "newtree/sub/b.txt" in controller.selected_paths
        assert "newtree/a.txt" not in controller.selected_paths
        assert dialog.authorize_btn.isEnabled() is True
        controller.set_element_selected("newtree/sub", False)
        assert "newtree/sub/b.txt" not in controller.selected_paths
        controller.select_all()
        assert "newtree/a.txt" in controller.selected_paths
        controller.clear_selection()
        controller.set_element_selected("newtree/sub", True)

        assert controller.authorize() is not None
        rows = {
            dialog.cell_text(index, 1): index
            for index in range(dialog.rows())
        }
        assert dialog.cell_text(rows["newtree"], 5) == "Dependencia"
        assert dialog.cell_text(rows["newtree/sub"], 5) == "Seleccionado"
        assert dialog.cell_text(rows["newtree/a.txt"], 5) == "Pendiente"
        assert dialog.execute_btn.isEnabled() is True
        controller.start_execution()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "newtree" / "sub" / "b.txt").read_text() == "b"
        assert (reference / "newtree" / "sub" / "empty").is_dir()
        assert not (reference / "newtree" / "a.txt").exists()
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_selection_change_invalidates_previous_authorization(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        (master / "newtree").mkdir(parents=True)
        (master / "newtree" / "a.txt").write_text("a", encoding="utf-8")
        (master / "newtree" / "b.txt").write_text("b", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        controller = window._engine_tree_controller
        assert dialog is not None and controller is not None
        assert controller.authorize() is not None
        assert dialog.execute_btn.isEnabled() is True
        controller.clear_selection()
        assert controller.plan.authorization_id == ""
        assert dialog.execute_btn.isEnabled() is False
        controller.set_element_selected("newtree/b.txt", True)
        assert controller.authorize() is not None
        assert dialog.execute_btn.isEnabled() is True
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_distinguishes_incorporation_update_and_identical(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree").mkdir(parents=True)
        (master / "newtree" / "new.txt").write_text("new", encoding="utf-8")
        (master / "newtree" / "update.txt").write_text(
            "updated", encoding="utf-8"
        )
        (master / "newtree" / "same.txt").write_text("same", encoding="utf-8")
        (reference / "newtree").mkdir(parents=True)
        (reference / "newtree" / "update.txt").write_text(
            "old", encoding="utf-8"
        )
        (reference / "newtree" / "same.txt").write_text(
            "same", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        controller = window._engine_tree_controller
        assert dialog is not None and controller is not None
        rows = {
            dialog.cell_text(index, 1): index
            for index in range(dialog.rows())
        }
        assert dialog.cell_text(rows["newtree/new.txt"], 9) == "Incorporar"
        assert dialog.cell_text(rows["newtree/update.txt"], 9) == "Actualizar"
        assert dialog.cell_text(rows["newtree/same.txt"], 9) == "Idéntico"
        assert dialog.cell_text(rows["newtree/same.txt"], 5) == "Idéntico"

        controller.clear_selection()
        controller.set_element_selected("newtree/update.txt", True)
        assert controller.selected_paths == ("newtree/update.txt",)
        assert controller.authorize() is not None
        controller.start_execution()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "newtree" / "update.txt").read_text() == "updated"
        assert not (reference / "newtree" / "new.txt").exists()
        assert (reference / "newtree" / "same.txt").read_text() == "same"
        result = controller.execution_result
        assert result.updated_files == ("newtree/update.txt",)
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_deletes_only_explicitly_selected_destination_file(
    tmp_path: Path, monkeypatch,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "newtree").mkdir(parents=True)
        (master / "newtree" / "keep.txt").write_text(
            "keep", encoding="utf-8"
        )
        (reference / "newtree").mkdir(parents=True)
        (reference / "newtree" / "keep.txt").write_text(
            "keep", encoding="utf-8"
        )
        (reference / "newtree" / "extra.txt").write_text(
            "extra", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._plan_tree_from_row(SimpleNamespace(path="newtree"), "dev")
        dialog = window._tree_operation_dialog
        controller = window._engine_tree_controller
        assert dialog is not None and controller is not None
        assert dialog.plan is not None
        assert dialog.plan.deletable_count == 1
        assert controller.is_selected("newtree/extra.txt") is False
        assert "Eliminaciones pendientes: 1" in (
            dialog.selection_label.text()
        )
        controller.select_all()
        assert controller.is_selected("newtree/extra.txt") is False
        controller.clear_selection()
        controller.set_element_selected("newtree", True)
        assert controller.is_selected("newtree/extra.txt") is False
        controller.clear_selection()
        assert controller.selected_paths == ()
        assert dialog.authorize_btn.isEnabled() is False

        controller.set_element_selected("newtree/extra.txt", True)
        assert controller.is_selected("newtree/extra.txt") is True
        assert dialog.authorize_btn.isEnabled() is True
        assert controller.authorize() is not None
        monkeypatch.setattr(
            "gipler.gui.tree_operation_dialog.QMessageBox",
            _FakeDeleteMessageBox,
        )
        _FakeDeleteMessageBox.confirm = False
        dialog._execute()
        assert controller.is_executing is False
        assert (reference / "newtree" / "extra.txt").read_text() == "extra"
        _FakeDeleteMessageBox.confirm = True
        dialog._execute()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert controller.execution_result.deleted_files == (
            "newtree/extra.txt",
        )
        assert not (reference / "newtree" / "extra.txt").exists()
        assert (reference / "newtree" / "keep.txt").read_text() == "keep"
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_gui_executes_new_update_and_delete_as_one_plan(
    tmp_path: Path, monkeypatch,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "mixed").mkdir(parents=True)
        (master / "mixed" / "new.txt").write_text(
            "new", encoding="utf-8"
        )
        (master / "mixed" / "update.txt").write_text(
            "source-update", encoding="utf-8"
        )
        (master / "mixed" / "same.txt").write_text(
            "same", encoding="utf-8"
        )
        (reference / "mixed").mkdir(parents=True)
        (reference / "mixed" / "update.txt").write_text(
            "destination-old", encoding="utf-8"
        )
        (reference / "mixed" / "same.txt").write_text(
            "same", encoding="utf-8"
        )
        (reference / "mixed" / "extra.txt").write_text(
            "delete-me", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._plan_tree_from_row(SimpleNamespace(path="mixed"), "dev")
        dialog = window._tree_operation_dialog
        controller = window._engine_tree_controller
        assert dialog is not None and controller is not None
        assert dialog.plan is not None
        assert dialog.plan.file_count == 2
        assert dialog.plan.update_count == 1
        assert dialog.plan.deletable_count == 1
        assert dialog.plan.unchanged_count == 1
        assert "1 incorporar, 1 actualizar, 0 eliminar" in (
            dialog.selection_label.text()
        )
        assert controller.is_selected("mixed/extra.txt") is False

        controller.set_element_selected("mixed/extra.txt", True)
        assert "1 incorporar, 1 actualizar, 1 eliminar" in (
            dialog.selection_label.text()
        )
        assert controller.authorize() is not None
        monkeypatch.setattr(
            "gipler.gui.tree_operation_dialog.QMessageBox",
            _FakeDeleteMessageBox,
        )
        _FakeDeleteMessageBox.confirm = True
        dialog._execute()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        result = controller.execution_result
        assert result is not None
        assert result.published_files == (
            "mixed/new.txt", "mixed/update.txt",
        )
        assert result.incorporated_files == ("mixed/new.txt",)
        assert result.updated_files == ("mixed/update.txt",)
        assert result.deleted_files == ("mixed/extra.txt",)
        assert (reference / "mixed" / "new.txt").read_text() == "new"
        assert (reference / "mixed" / "update.txt").read_text() == (
            "source-update"
        )
        assert (reference / "mixed" / "same.txt").read_text() == "same"
        assert not (reference / "mixed" / "extra.txt").exists()
        assert "incorporados: 1 · actualizados: 1 · eliminados: 1" in (
            dialog.status_label.text()
        )
        assert "directorios creados: 0 · reutilizados: 1" in (
            dialog.status_label.text()
        )
    finally:
        if window._tree_operation_dialog is not None:
            window._tree_operation_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()
