"""End-to-end GUI integration using the engine as comparison source."""
from __future__ import annotations

import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from pathlib import Path

import pytest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.temporal_indicator import CheckableItemDelegate
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    ReferenceChanges,
    ReferenceDraft,
)
from gipler_engine.contracts.results import Freshness, Validity
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _window(tmp_path: Path, sources):
    with patch(
        "gipler.profile.profiles_root",
        return_value=str(tmp_path / "profiles"),
    ):
        return make_profile_window(str(tmp_path), [], sources=sources)


def _container(tmp_path: Path, profile):
    container = build_engine(
        str(tmp_path / "engine-config"),
        str(tmp_path / "evidence.sqlite"),
        profile.id,
    )
    container.facade.executor = None
    first = profile.sources[0]
    adapter = WorkspaceContextAdapter(container.facade)
    adapter.create_workspace(
        CreateWorkspace(
            profile.name,
            profile.work_dir,
            ReferenceDraft(
                first.name,
                first.root,
                sync_destination=first.sync_destination,
                capabilities=("recognizer", "destination", "sync"),
                reference_id=first.id,
            ),
            workspace_id=profile.id,
        ),
        tuple(
            ReferenceDraft(
                source.name,
                source.root,
                sync_destination=source.sync_destination,
                capabilities=("recognizer", "destination", "sync"),
                reference_id=source.id,
            )
            for source in profile.sources[1:]
        ),
    )
    return container


def _mark_path(window, path: str) -> None:
    def walk(parent):
        for row in range(window.tree_model.rowCount(parent)):
            index = window.tree_model.index(row, 0, parent)
            if window.tree_model.node_at(index).path == path:
                return index
            found = walk(index)
            if found.isValid():
                return found
        return QModelIndex()

    index = walk(QModelIndex())
    assert index.isValid(), path
    assert window.tree_model.flags(index) & Qt.ItemIsUserCheckable, path
    assert window.tree_model.setData(index, Qt.Checked, Qt.CheckStateRole)
    QTest.qWait(10)


def _source_index(window, path: str):
    def walk(parent):
        for row in range(window.tree_model.rowCount(parent)):
            index = window.tree_model.index(row, 0, parent)
            if window.tree_model.node_at(index).path == path:
                return index
            found = walk(index)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


def _proxy_index(window, panel, path: str):
    source = _source_index(window, path)
    if not source.isValid():
        return QModelIndex()
    return panel.tree.model().mapFromSource(source)


def _wait_engine(window, reference_id: str | None = None, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = window._engine_result
        if (
            result is not None
            and (reference_id is None or result.reference_id == reference_id)
            and not window._engine_busy
        ):
            return result
        QTest.qWait(20)
    raise AssertionError(
        f"engine analysis did not finish; busy={window._engine_busy}"
    )


def test_main_flow_analysis_comparison_plan_authorize_execute(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "new.txt").write_text("new", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        result = _wait_engine(window, "principal")
        assert result.workspace_id == window.profile.id
        assert any(row.path == "new.txt" for row in window.rows)
        assert window.btn_safe.isEnabled() is False
        assert window.btn_sync.isEnabled() is True
        assert window.btn_plan_operations.isEnabled() is False
        _mark_path(window, "new.txt")
        assert window.btn_plan_operations.isEnabled() is True

        window._prepare_engine_operations()
        assert window._plan_mode_active is True
        assert window._operation_plan_dialog is None
        assert window._plan_mode_view.direction == "MASTER_TO_REFERENCE"
        panel = window.inicio_panel
        controller = window._engine_operations_controller
        panel.plan_select_button.click()
        panel.plan_authorize_button.click()
        panel.plan_execute_button.click()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        assert "Membership" in window.status.currentMessage()
        assert "PSR" in window.status.currentMessage()
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_membership_rules_affect_visible_engine_comparison_and_restart(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
        {"id": "addons", "name": "Addons", "files": {}},
    ])
    workspace_id = window.profile.id
    container = None
    try:
        master = Path(window.profile.work_dir)
        (master / "vendor").mkdir()
        (master / "vendor" / "lib.txt").write_text("vendor", encoding="utf-8")
        (master / "excluded.txt").write_text("same", encoding="utf-8")
        for source in window.profile.sources:
            Path(source.root, "excluded.txt").write_text("same", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._engine_container = container
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        paths = {row.path for row in window.rows}
        assert "vendor/lib.txt" in paths
        assert "excluded.txt" in paths

        window._add_engine_membership_rule("MASTER", "vendor")
        _wait_engine(window, "principal")
        assert "vendor/lib.txt" not in {row.path for row in window.rows}

        window._add_engine_membership_rule("REFERENCE", "excluded.txt")
        _wait_engine(window, "principal")
        assert "excluded.txt" not in {row.path for row in window.rows}

        window.set_destination("addons")
        result = _wait_engine(window, "addons")
        assert result.reference_id == "addons"
        addon_rows = {row.path: row for row in window.rows}
        assert "vendor/lib.txt" in addon_rows
        assert addon_rows["excluded.txt"].axis_a == "identical"
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()

    restarted_container = build_engine(
        str(tmp_path / "engine-config"),
        str(tmp_path / "evidence.sqlite"),
        workspace_id,
    )
    try:
        adapter = WorkspaceContextAdapter(restarted_container.facade)
        view = adapter.open(workspace_id)
        rules = {
            (item.domain, item.relative_path)
            for item in view.rules
            if item.reference_id == "principal"
        }
        assert ("MASTER", "vendor") in rules
        assert ("REFERENCE", "excluded.txt") in rules
        assert {item.reference_id for item in view.references} == {
            "principal", "addons"
        }
    finally:
        restarted_container.shutdown(timeout_seconds=1.0)



def test_reference_root_change_reanalyzes_engine_without_stale_rows(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {"old.txt": "old"}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "only-master.txt").write_text("master", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._engine_container = container
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        relocated = tmp_path / "relocated"
        relocated.mkdir()
        (relocated / "fresh.txt").write_text("fresh", encoding="utf-8")
        window._workspace_adapter.update_reference(
            "principal",
            ReferenceChanges(analysis_root=str(relocated)),
        )
        window._invalidate_after_reference_change()
        result = _wait_engine(window, "principal")
        paths = {row.path for row in window.rows}
        assert result.reference_id == "principal"
        assert "only-master.txt" in paths
        assert "fresh.txt" in paths
        assert "old.txt" not in paths
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_unavailable_reference_does_not_show_legacy_rows(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {"legacy.txt": "legacy"}},
    ])
    container = None
    try:
        reference = Path(window.profile.sources[0].root)
        container = _container(tmp_path, window.profile)
        shutil.rmtree(reference)
        window._engine_container = container
        window._activate_engine_container(container)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and window._engine_busy:
            QTest.qWait(20)
        if window._engine_result is not None:
            assert window._engine_result.validity is not Validity.COMPLETE
        assert "legacy.txt" not in {row.path for row in window.rows}
        status = window.status.currentMessage().lower()
        assert (
            "no válido" in status
            or "no está disponible" in status
            or "fallido" in status
        )
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_engine_mode_disables_legacy_context_actions(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        assert window._engine_analysis_supported()
        assert window.dev_panel.legacy_actions_enabled is False
        assert window.dest_panel.legacy_actions_enabled is False
        assert window.inicio_panel.legacy_actions_enabled is False

        window.exclude_path("new.txt", False)
        assert "Pertenencia actualizada" in window.status.currentMessage()
        window._copy_row_to_destination(
            SimpleNamespace(path="new.txt", destination="principal"),
            "to_reference",
        )
        assert "modo motor" in window.status.currentMessage()
        window._delete_row(
            SimpleNamespace(path="new.txt", destination="principal"),
            "dev",
        )
        assert "modo motor" in window.status.currentMessage()
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


@pytest.mark.parametrize("context", ["differences", "master", "reference"])
def test_engine_directory_exclusion_uses_membership_from_all_contexts(
    tmp_path: Path, context: str
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "scope").mkdir()
        (master / "scope" / "file.txt").write_text("master", encoding="utf-8")
        (reference / "scope").mkdir()
        (reference / "scope" / "file.txt").write_text(
            "reference", encoding="utf-8"
        )
        (master / "keep.txt").write_text("master-keep", encoding="utf-8")
        (reference / "keep.txt").write_text("reference-keep", encoding="utf-8")
        before_master = (master / "scope" / "file.txt").read_text()
        before_reference = (reference / "scope" / "file.txt").read_text()
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        previous_analysis_id = window._engine_result.analysis_id
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("archivos")
        )
        assert window.axis_a_box.currentData() == "todos"
        assert window.axis_b_box.currentData() == "archivos"

        if context == "differences":
            window.dev_panel.exclude_requested.emit("scope")
        elif context == "reference":
            window.dest_panel.exclude_requested.emit("scope")
        else:
            window.inicio_panel.view_selector.setCurrentIndex(
                window.inicio_panel.view_selector.findData("todo")
            )
            item = next(
                window.inicio_panel.list.item(index)
                for index in range(window.inicio_panel.list.count())
                if window.inicio_panel.list.item(index).data(Qt.UserRole)
                is not None
                and window.inicio_panel.list.item(index).data(Qt.UserRole).path
                == "scope"
            )
            menu = window.inicio_panel.context_menu_for(item)
            assert menu is not None
            texts = {action.text() for action in menu.actions()}
            # Contenido presente en ambos dominios: sin exclusión ambigua ni
            # indeterminación implícita.
            assert "Excluir" not in texts
            assert "Marcar como indeterminado" not in texts
            rules = window._workspace_adapter.membership_rules("principal")
            assert ("REFERENCE", "scope") not in rules
            assert ("MASTER", "scope") not in rules
            assert (master / "scope" / "file.txt").read_text() == before_master
            assert (reference / "scope" / "file.txt").read_text() == before_reference
            return

        _wait_engine(window, "principal")
        assert window._engine_result is not None
        assert window._engine_result.analysis_id != previous_analysis_id
        assert window._engine_result.validity is Validity.COMPLETE
        assert window._engine_result.freshness is Freshness.CURRENT
        assert window.axis_a_box.currentData() == "todos"
        assert window.axis_b_box.currentData() == "archivos"
        scope_rows = {
            row.path for row in window.rows if row.path.startswith("scope")
        }
        assert scope_rows == set()
        assert "keep.txt" in {row.path for row in window.rows}
        adapter = window._workspace_adapter
        rules = adapter.membership_rules("principal")
        assert ("REFERENCE", "scope") in rules
        assert ("MASTER", "scope") not in rules
        assert rules.count(("REFERENCE", "scope")) == 1
        assert "scope" in {
            entry.path for entry in window._engine_rule_entries("REFERENCE")
        }
        assert "scope" not in {
            entry.path for entry in window._engine_rule_entries("MASTER")
        }
        assert "Pertenencia actualizada" in window.status.currentMessage()
        window.exclude_path("scope", True)
        rules_after_repeat = adapter.membership_rules("principal")
        assert rules_after_repeat.count(("REFERENCE", "scope")) == 1
        assert ("MASTER", "scope") not in rules_after_repeat
        persisted = FileWorkspaceRepository(
            str(tmp_path / "engine-config")
        ).load(window.profile.id)
        persisted_rules = {
            (rule.domain, rule.relative_path)
            for rule in persisted.rules
            if rule.reference_id == "principal"
        }
        assert ("REFERENCE", "scope") in persisted_rules
        assert ("MASTER", "scope") not in persisted_rules
        assert (master / "scope" / "file.txt").read_text() == before_master
        assert (reference / "scope" / "file.txt").read_text() == before_reference
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_engine_file_exclusion_still_uses_membership(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "scope").mkdir()
        (master / "scope" / "file.txt").write_text("master", encoding="utf-8")
        (reference / "scope").mkdir()
        (reference / "scope" / "file.txt").write_text(
            "reference", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        window.exclude_path("scope/file.txt", False)
        _wait_engine(window, "principal")
        assert "scope/file.txt" not in {row.path for row in window.rows}
        rules = window._workspace_adapter.membership_rules("principal")
        assert ("REFERENCE", "scope/file.txt") in rules
        assert ("MASTER", "scope/file.txt") not in rules
        assert (master / "scope" / "file.txt").read_text() == "master"
        assert (reference / "scope" / "file.txt").read_text() == "reference"
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_engine_directory_exclusion_propagates_to_descendants(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "scope").mkdir()
        (master / "scope" / "nested").mkdir()
        (master / "scope" / "nested" / "file.txt").write_text(
            "master", encoding="utf-8"
        )
        (reference / "scope").mkdir()
        (reference / "scope" / "nested").mkdir()
        (reference / "scope" / "nested" / "file.txt").write_text(
            "reference", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        window.exclude_path("scope", True)
        _wait_engine(window, "principal")
        rules = window._workspace_adapter.membership_rules("principal")
        assert ("REFERENCE", "scope") in rules
        assert ("MASTER", "scope") not in rules
        assert "scope/nested/file.txt" not in {
            row.path for row in window.rows
        }
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_legacy_mode_keeps_context_actions(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    try:
        assert window._engine_analysis_supported() is False
        assert window.dev_panel.legacy_actions_enabled is True
        assert window.dest_panel.legacy_actions_enabled is True
        assert window.inicio_panel.legacy_actions_enabled is True
    finally:
        patcher.stop()
        window.close()


def test_gui_incorporates_reference_file_into_master(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {
            "id": "principal",
            "name": "Principal",
            "files": {"new-ref.txt": "from-reference"},
        },
    ])
    container = None
    try:
        reference = Path(window.profile.sources[0].root)
        master = Path(window.profile.work_dir)
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        row = next(
            item for item in window.rows
            if item.path == "new-ref.txt" and item.axis_a == "missing_in_dev"
        )
        assert window.dest_panel.incorporate_enabled is True
        with patch.object(
            window, "_confirm_incorporation_to_master", return_value=True
        ):
            window._incorporate_reference_to_master(row)
        dialog = window._operation_plan_dialog
        assert dialog is not None
        assert dialog.plan.direction == "REFERENCE_TO_MASTER"
        assert dialog.plan.operations[0].kind == "INCORPORATE_NEW"
        assert "Reference → Master" in dialog.plan_info.text()
        assert "Origen (Reference)" in dialog.plan_info.text()
        assert "Destino (Master)" in dialog.plan_info.text()
        controller = window._engine_operations_controller
        controller.authorize_operation(dialog.plan.operations[0].operation_id)
        dialog.execute_btn.click()
        deadline = time.monotonic() + 5.0
        while (
            time.monotonic() < deadline
            and controller.execution_result is None
        ):
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (master / "new-ref.txt").read_text(encoding="utf-8") == "from-reference"
        assert (reference / "new-ref.txt").read_text(encoding="utf-8") == "from-reference"
        assert dialog.cell_text(0, 7) == "SUCCEEDED"
        assert "Membership" in window.status.currentMessage()
        assert "PSR" in window.status.currentMessage()
    finally:
        if window._operation_plan_dialog is not None:
            window._operation_plan_dialog.close()
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def _home_item(window, path: str):
    for index in range(window.inicio_panel.list.count()):
        item = window.inicio_panel.list.item(index)
        row = item.data(Qt.UserRole)
        if row is not None and getattr(row, "path", None) == path:
            return item
    raise AssertionError(f"home item not found: {path}")


def test_engine_checkboxes_sync_panels_and_home_and_plan_only_marked(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "a.txt").write_text("a", encoding="utf-8")
        (master / "b.txt").write_text("b", encoding="utf-8")
        (reference / "reference-only.txt").write_text(
            "ref", encoding="utf-8"
        )
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        source = window.tree_model
        a_index = next(
            source.index(row, 0)
            for row in range(source.rowCount())
            if source.node_at(source.index(row, 0)).path == "a.txt"
        )
        a_key = ("principal", "a.txt")
        assert a_key in window._engine_eligible_keys
        assert source.flags(a_index) & Qt.ItemIsUserCheckable
        assert source.data(a_index, Qt.CheckStateRole) == Qt.Unchecked
        assert isinstance(
            window.dev_panel.checkable_delegate, CheckableItemDelegate
        )
        assert isinstance(
            window.inicio_panel.list.itemDelegate(), CheckableItemDelegate
        )
        reference_index = next(
            source.index(row, 0)
            for row in range(source.rowCount())
            if source.node_at(source.index(row, 0)).path == "reference-only.txt"
        )
        assert not (source.flags(reference_index) & Qt.ItemIsUserCheckable)
        assert source.data(reference_index, Qt.CheckStateRole) is None
        assert window.btn_plan_operations.isEnabled() is False

        assert source.setData(a_index, Qt.Checked, Qt.CheckStateRole)
        QTest.qWait(10)
        assert window.selection_ctrl.keys == {a_key}
        assert window.btn_plan_operations.isEnabled() is True

        dev_index = window.proxy.mapFromSource(a_index)
        repo_index = window.repo_proxy.mapFromSource(a_index)
        assert window.proxy.data(dev_index, Qt.CheckStateRole) == Qt.Checked
        assert window.repo_proxy.data(repo_index, Qt.CheckStateRole) == Qt.Checked
        assert _home_item(window, "a.txt").checkState() == Qt.Checked

        window.repo_proxy.setData(repo_index, Qt.Unchecked, Qt.CheckStateRole)
        QTest.qWait(10)
        assert window.selection_ctrl.keys == set()
        assert window.proxy.data(dev_index, Qt.CheckStateRole) == Qt.Unchecked
        assert _home_item(window, "a.txt").checkState() == Qt.Unchecked

        window.proxy.setData(dev_index, Qt.Checked, Qt.CheckStateRole)
        QTest.qWait(10)
        assert window.selection_ctrl.keys == {a_key}
        home_item = _home_item(window, "a.txt")
        home_item.setCheckState(Qt.Unchecked)
        QTest.qWait(10)
        assert window.selection_ctrl.keys == set()
        assert window.proxy.data(dev_index, Qt.CheckStateRole) == Qt.Unchecked
        window.proxy.setData(dev_index, Qt.Checked, Qt.CheckStateRole)
        QTest.qWait(10)
        assert window.selection_ctrl.keys == {a_key}
        window.search_edit.setText("a")
        window.apply_filters()
        assert window.selection_ctrl.keys == {a_key}
        window.search_edit.setText("")
        window.apply_filters()
        window.proxy.sort(0, Qt.DescendingOrder)
        assert window.selection_ctrl.keys == {a_key}
        for theme in ("claro", "oscuro"):
            window.apply_theme(theme)
            dev_index = window.proxy.mapFromSource(a_index)
            repo_index = window.repo_proxy.mapFromSource(a_index)
            assert window.proxy.data(dev_index, Qt.CheckStateRole) == Qt.Checked
            assert window.repo_proxy.data(repo_index, Qt.CheckStateRole) == Qt.Checked
            assert window.tree_model.flags(a_index) & Qt.ItemIsUserCheckable

        window._prepare_engine_operations()
        assert window._plan_mode_active is True
        assert window._operation_plan_dialog is None
        assert {
            operation.relative_path for operation in window._plan_mode_view.operations
        } == {"a.txt"}
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_engine_planning_requires_a_selection_and_ignores_stale_keys(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        (master / "a.txt").write_text("a", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        window._prepare_engine_operations()
        assert window._operation_plan_dialog is None
        assert "Marque al menos un archivo elegible" in window.status.currentMessage()

        _mark_path(window, "a.txt")
        window.selection_ctrl.keys.add(("principal", "stale.txt"))
        window._sync_perspective_controls()
        window._prepare_engine_operations()
        assert window._plan_mode_active is True
        assert window._operation_plan_dialog is None
        assert {
            operation.relative_path for operation in window._plan_mode_view.operations
        } == {"a.txt"}
        assert "1 marcados no elegibles ignorados" in window.status.currentMessage()
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_engine_context_copy_prepares_only_the_clicked_row(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "a.txt").write_text("a", encoding="utf-8")
        (master / "b.txt").write_text("b", encoding="utf-8")
        (reference / "ref-only.txt").write_text("r", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")
        _mark_path(window, "b.txt")
        window._show_diferencias()
        window.search_edit.setText("a")
        window.apply_filters()

        master_index = _proxy_index(window, window.dev_panel, "a.txt")
        assert master_index.isValid()
        master_menu = window.dev_panel._context_menu_for_index(master_index)
        master_actions = [action.text() for action in master_menu.actions()]
        master_copy = next(
            action for action in master_menu.actions()
            if action.text().startswith("Copiar a ")
        )
        assert master_copy.isEnabled()
        assert not any(
            text.startswith("Copiar a ") for text in master_actions
            if text != master_copy.text()
        )
        master_copy.trigger()
        QTest.qWait(10)
        dialog = window._operation_plan_dialog
        assert dialog is not None
        assert dialog.plan.direction == "MASTER_TO_REFERENCE"
        assert {op.relative_path for op in dialog.plan.operations} == {"a.txt"}
        assert window.selection_ctrl.keys == {("principal", "b.txt")}
        dialog.reject()
        QTest.qWait(10)
        window.search_edit.setText("")
        window.apply_filters()

        reference_index = _proxy_index(
            window, window.dest_panel, "ref-only.txt"
        )
        assert reference_index.isValid()
        reference_menu = window.dest_panel._context_menu_for_index(
            reference_index
        )
        reference_actions = [action.text() for action in reference_menu.actions()]
        reference_copy = next(
            action for action in reference_menu.actions()
            if action.text().startswith("Copiar a ")
        )
        assert reference_copy.isEnabled()
        reference_copy.trigger()
        QTest.qWait(10)
        dialog = window._operation_plan_dialog
        assert dialog is not None
        assert dialog.plan.direction == "REFERENCE_TO_MASTER"
        assert {op.relative_path for op in dialog.plan.operations} == {
            "ref-only.txt"
        }
        assert window.selection_ctrl.keys == {("principal", "b.txt")}

        # Files that are not valid for the clicked direction do not offer copy.
        missing_in_master = _proxy_index(
            window, window.dev_panel, "ref-only.txt"
        )
        assert missing_in_master.isValid()
        missing_menu = window.dev_panel._context_menu_for_index(
            missing_in_master
        )
        assert not any(
            action.text().startswith("Copiar a ")
            for action in missing_menu.actions()
        )
        existing_in_reference = _proxy_index(
            window, window.dest_panel, "a.txt"
        )
        assert existing_in_reference.isValid()
        existing_menu = window.dest_panel._context_menu_for_index(
            existing_in_reference
        )
        assert not any(
            action.text().startswith("Copiar a ")
            for action in existing_menu.actions()
        )
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()
