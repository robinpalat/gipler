"""GUI tests for the three PSR comparison perspectives."""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.models.comparison_tree import (
    ABSENCE_INDICATOR_ROLE,
    TEMPORAL_INDICATOR_ROLE,
    TEMPORAL_TOOLTIP,
    color_for_row,
)
from gipler.gui.temporal_indicator import TemporalIndicatorDelegate
from gipler.report import Row
from gipler.gui.psr_perspective import (
    PERSPECTIVE_ACTUAL,
    PERSPECTIVE_LABELS,
    PERSPECTIVE_PSR_MASTER,
    PERSPECTIVE_PSR_REFERENCE,
    perspective_available,
    perspective_context_text,
    perspective_unavailable_message,
    rows_from_psr_relation,
)
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    CreateWorkspace,
    ReferenceDraft,
)
from gipler_engine.contracts.read_models import (
    PsrComparisonEntryView,
    PsrComparisonView,
    PsrRelationResultView,
)
from gipler_engine.contracts.results import Freshness, Validity
from gipler.gui.theme import semantic

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _entry(path: str, category: str, *, permissions: bool = False,
           snapshot_kind: str = "FILE", current_kind: str = "FILE",
           evidence: tuple[str, ...] = (),
           temporal_state: str = "",
           temporal_reason: str = "") -> PsrComparisonEntryView:
    return PsrComparisonEntryView(
        relative_path=path,
        category=category,
        permissions_different=permissions,
        snapshot_kind=snapshot_kind,
        current_kind=current_kind,
        evidence=evidence,
        temporal_state=temporal_state,
        temporal_reason=temporal_reason,
    )


def _relation(
    relation: str = "PSR_REFERENCE",
    status: str = "AVAILABLE",
    entries: tuple[PsrComparisonEntryView, ...] = (),
    causes: tuple[str, ...] = (),
) -> PsrRelationResultView:
    return PsrRelationResultView(
        relation=relation,
        status=status,
        snapshot_id="snapshot-1",
        entries=entries,
        causes=causes,
    )


def _view(
    reference: PsrRelationResultView | None = None,
    master: PsrRelationResultView | None = None,
    *,
    status: str = "AVAILABLE",
    freshness: Freshness = Freshness.CURRENT,
    validity: Validity = Validity.COMPLETE,
) -> PsrComparisonView:
    return PsrComparisonView(
        analysis_id="analysis-1",
        reference_id="reference-1",
        workspace_revision="rev-1",
        snapshot_id="snapshot-1",
        status=status,
        validity=validity,
        freshness=freshness,
        psr_reference=reference or _relation(),
        psr_master=master or _relation("PSR_MASTER"),
    )


def _window(tmp_path: Path):
    with patch(
        "gipler.profile.profiles_root",
        return_value=str(tmp_path / "profiles"),
    ):
        return make_profile_window(
            str(tmp_path),
            [],
            sources=[{
                "id": "principal",
                "name": "Principal",
                "files": {"a.txt": "alpha"},
                "git": False,
            }],
            work_files={"a.txt": "master"},
        )


def _container(tmp_path: Path, profile):
    container = build_engine(
        str(tmp_path / "engine-config"),
        str(tmp_path / "evidence.sqlite"),
        profile.id,
        str(tmp_path / "psr.sqlite"),
    )
    container.facade.executor = None
    source = profile.sources[0]
    WorkspaceContextAdapter(container.facade).create_workspace(
        CreateWorkspace(
            profile.name,
            profile.work_dir,
            ReferenceDraft(
                source.name,
                source.root,
                sync_destination=source.sync_destination or source.root,
                capabilities=("recognizer", "destination", "sync"),
                reference_id=source.id,
            ),
            workspace_id=profile.id,
        )
    )
    return container


def _wait_engine(window, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if window._engine_result is not None and not window._engine_busy:
            return window._engine_result
        QTest.qWait(20)
    raise AssertionError("engine analysis did not finish")


def _index_for_path(model, path: str):
    def walk(parent):
        for index in range(model.rowCount(parent)):
            current = model.index(index, 0, parent)
            node = model.node_at(current)
            if node.path == path:
                return current
            found = walk(current)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


def _proxy_index(window, proxy, path: str):
    def walk(parent):
        for row in range(proxy.rowCount(parent)):
            current = proxy.index(row, 0, parent)
            source = proxy.mapToSource(current)
            node = window.tree_model.node_at(source)
            if node.path == path:
                return current
            found = walk(current)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


def _mark_path(window, path: str) -> None:
    index = _index_for_path(window.tree_model, path)
    assert index.isValid(), path
    assert window.tree_model.flags(index) & Qt.ItemIsUserCheckable, path
    assert window.tree_model.setData(index, Qt.Checked, Qt.CheckStateRole)
    app.processEvents()


def _activate(tmp_path: Path, *, accept: bool = True,
              corrupt: bool = False, replace_root: bool = False):
    window, patcher = _window(tmp_path)
    container = _container(tmp_path, window.profile)
    source = window.profile.sources[0]
    reference = Path(source.root)
    accepted = None
    if accept:
        accepted = container.facade.accept_reference_snapshot(
            AcceptReferenceSnapshot(window.profile.id, source.id)
        )
    (reference / "a.txt").write_text("beta", encoding="utf-8")
    (reference / "reference-only.txt").write_text("ref", encoding="utf-8")
    (Path(window.profile.work_dir) / "master-only.txt").write_text(
        "master", encoding="utf-8"
    )
    if corrupt:
        with sqlite3.connect(str(tmp_path / "psr.sqlite")) as connection:
            connection.execute(
                "UPDATE psr_snapshot SET manifest_digest = ? WHERE snapshot_id = ?",
                ("0" * 64, accepted.snapshot.snapshot_id),
            )
            connection.commit()
    if replace_root:
        old = tmp_path / "reference-old"
        reference.rename(old)
        reference.mkdir()
        (reference / "a.txt").write_text("new-root", encoding="utf-8")
    window._activate_engine_container(container)
    _wait_engine(window)
    return window, patcher, container, accepted


def _select(window, perspective: str) -> None:
    menu = window._build_psr_menu()
    action = next(
        action for action in menu.actions()
        if action.text() == PERSPECTIVE_LABELS[perspective]
    )
    action.trigger()
    QTest.qWait(30)


def _close(window, patcher, container) -> None:
    if container is not None:
        container.shutdown(timeout_seconds=1.0)
    patcher.stop()
    window.close()


def test_rows_map_all_categories_and_permissions() -> None:
    entries = (
        _entry("same", "UNCHANGED", permissions=True),
        _entry("added", "ADDED", snapshot_kind="", current_kind="FILE"),
        _entry("removed", "REMOVED", snapshot_kind="FILE", current_kind=""),
        _entry("content", "CONTENT_DIFFERENT"),
        _entry("type", "TYPE_DIFFERENT", current_kind="DIRECTORY"),
        _entry("unknown", "NOT_COMPARABLE", evidence=("ERROR_ENTRY",)),
    )
    rows = rows_from_psr_relation(_relation(entries=entries), "reference-1")
    by_path = {row.path: row for row in rows}

    assert by_path["same"].axis_a == "identical"
    assert by_path["same"].perm == "PERMISSIONS"
    assert by_path["added"].axis_a == "new_in_dev"
    assert by_path["removed"].axis_a == "missing_in_dev"
    assert by_path["content"].axis_a == "modified_in_dev"
    assert by_path["type"].axis_a == "not_comparable"
    assert "TYPE_DIFFERENT" in by_path["type"].incidences
    assert by_path["unknown"].axis_a == "not_comparable"
    assert by_path["type"].axis_b == "TYPE_DIFFERENT"


def test_context_and_availability_helpers() -> None:
    available = _view()
    mixed = _view(
        _relation(entries=()),
        _relation("PSR_MASTER", status="NOT_EVALUATED",
                  causes=("MASTER_CAPTURE_NOT_COMPLETE",)),
        status="MIXED",
        freshness=Freshness.STALE,
        validity=Validity.PARTIAL,
    )
    root = _view(
        _relation(status="ROOT_IDENTITY_INCOMPATIBLE",
                  causes=("ROOT_IDENTITY_INCOMPATIBLE",)),
        _relation("PSR_MASTER", status="ROOT_IDENTITY_INCOMPATIBLE"),
        status="ROOT_IDENTITY_INCOMPATIBLE",
    )

    assert perspective_available(available, PERSPECTIVE_PSR_REFERENCE)
    assert perspective_available(mixed, PERSPECTIVE_PSR_REFERENCE)
    assert not perspective_available(mixed, PERSPECTIVE_PSR_MASTER)
    text = perspective_context_text(mixed, PERSPECTIVE_PSR_REFERENCE)
    assert "snapshot-1" in text
    assert "MIXED" in text
    assert "ref: AVAILABLE" in text
    assert "master: NOT_EVALUATED" in text
    assert "STALE" in text
    assert "PARTIAL" in text
    assert "MASTER_CAPTURE_NOT_COMPLETE" in perspective_context_text(
        mixed, PERSPECTIVE_PSR_MASTER
    )
    assert "raíz actual" in perspective_unavailable_message(
        root, PERSPECTIVE_PSR_REFERENCE
    )


def test_selector_defaults_to_actual_and_historical_rows_work(tmp_path: Path) -> None:
    window, patcher, container, accepted = _activate(tmp_path)
    try:
        assert window.perspective_box.count() == 3
        assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
        assert window.dev_panel.title_label.full_text() == "Dev"
        assert window.btn_plan_operations.isEnabled() is False

        window.axis_a_box.setCurrentText("Todos")
        window.search_edit.setText("reference")
        _mark_path(window, "a.txt")
        selected = set(window.selection_ctrl.keys)
        assert selected == {("principal", "a.txt")}
        assert window.btn_plan_operations.isEnabled() is True

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=AssertionError("perspective change must not capture"),
        ), patch.object(
            window._engine_controller,
            "start",
            side_effect=AssertionError("perspective change must not analyze"),
        ):
            _select(window, PERSPECTIVE_PSR_REFERENCE)

        assert window.axis_a_box.currentData() == "todos"
        assert window.search_edit.text() == "reference"
        assert window.selection_ctrl.keys == set()
        assert window.dev_panel.title_label.full_text() == "Snapshot"
        assert window._engine_psr_view.snapshot_id == accepted.snapshot.snapshot_id
        rows = {row.path: row for row in window.rows}
        assert rows["reference-only.txt"].axis_a == "new_in_dev"
        assert rows["reference-only.txt"].axis_b == "ADDED"
        assert rows["a.txt"].axis_a == "modified_in_dev"
        assert window.psr_context_label.isHidden()
        assert accepted.snapshot.snapshot_id[:6] in window.psr_context_label.toolTip()
        assert window.btn_plan_operations.isEnabled() is False
        assert window.btn_safe.isEnabled() is False
        assert window.btn_sync.isEnabled() is False
        assert window.btn_execute.isEnabled() is False
        assert window.dev_panel.operations_enabled is False
        assert window.dest_panel.operations_enabled is False
        for key in ("git", "formatos"):
            index = window.axis_a_box.findData(key)
            assert window.axis_a_box.model().item(index).isEnabled() is False
        window._prepare_engine_operations()
        assert window._operation_plan_dialog is None
        window._copy_row_to_destination(window.rows[0])
        assert "perspectiva histórica" in window.status.currentMessage()

        _select(window, PERSPECTIVE_PSR_MASTER)
        assert window.perspective_box.currentData() == PERSPECTIVE_PSR_MASTER, (
            window.status.currentMessage(), window._engine_psr_view,
            window.psr_context_label.text(),
        )
        assert window.dest_panel.title_label.full_text() == "Maestro", (
            window.perspective_box.currentData(),
            window.psr_context_label.text(),
            window.status.currentMessage(),
            window._engine_psr_view,
        )
        master_rows = {row.path: row for row in window.rows}
        assert master_rows["master-only.txt"].axis_b == "ADDED"
        assert master_rows["a.txt"].axis_b == "CONTENT_DIFFERENT"

        _select(window, PERSPECTIVE_ACTUAL)
        assert window.dev_panel.title_label.full_text() == "Dev"
        assert window.axis_a_box.itemText(window.axis_a_box.findData("new_in_dev")) == "Nuevo en maestro"
        assert window.btn_plan_operations.isEnabled() is False
        assert window.dev_panel.operations_enabled is True
        assert window.dest_panel.operations_enabled is True
        for key in ("git", "formatos"):
            index = window.axis_a_box.findData(key)
            assert window.axis_a_box.model().item(index).isEnabled() is True
        actual_rows = {row.path: row for row in window.rows}
        assert actual_rows["reference-only.txt"].axis_a == "missing_in_dev"
        assert actual_rows["master-only.txt"].axis_a == "new_in_dev"
    finally:
        _close(window, patcher, container)


def test_no_accepted_snapshot_reverts_to_actual(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path, accept=False)
    try:
        _select(window, PERSPECTIVE_PSR_REFERENCE)
        assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
        assert not window.psr_context_label.isVisible()
        assert "No hay un snapshot aceptado" in window.status.currentMessage()
        assert window.rows
    finally:
        _close(window, patcher, container)


def test_corrupt_snapshot_reverts_to_actual(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path, corrupt=True)
    try:
        _select(window, PERSPECTIVE_PSR_REFERENCE)
        assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
        assert "snapshot activo no está disponible" in window.status.currentMessage()
        assert window.rows
    finally:
        _close(window, patcher, container)


def test_incompatible_root_reverts_to_actual(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(
        tmp_path, replace_root=True
    )
    try:
        _select(window, PERSPECTIVE_PSR_MASTER)
        assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
        assert "raíz actual" in window.status.currentMessage()
        assert window.rows
    finally:
        _close(window, patcher, container)


def test_actual_perspective_does_not_query_psr(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        with patch.object(
            container.facade,
            "get_psr_comparison",
            side_effect=AssertionError("Actual must not query PSR"),
        ):
            window._apply_current_perspective()
        assert window.rows
    finally:
        _close(window, patcher, container)


def test_new_analysis_updates_selected_historical_perspective(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        _select(window, PERSPECTIVE_PSR_REFERENCE)
        assert any(row.axis_b == "CONTENT_DIFFERENT" for row in window.rows)
        (Path(window.profile.sources[0].root) / "a.txt").write_text(
            "gamma", encoding="utf-8"
        )
        window._start_engine_analysis()
        _wait_engine(window)
        assert window.perspective_box.currentData() == PERSPECTIVE_PSR_REFERENCE, (
            window.status.currentMessage(), window._engine_psr_view,
            window.psr_context_label.text(), window.psr_context_label.isVisible(),
        )
        assert window.psr_context_label.isHidden(), (
            window.status.currentMessage(), window._engine_psr_view,
            window.psr_context_label.text(), window.psr_context_label.isHidden(),
        )
        assert any(row.axis_b == "CONTENT_DIFFERENT" for row in window.rows)
    finally:
        _close(window, patcher, container)



def test_mixed_and_stale_partial_states_are_visible(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        mixed = _view(
            _relation(entries=(
                _entry("reference-only.txt", "ADDED", snapshot_kind=""),
            )),
            _relation("PSR_MASTER", status="NOT_EVALUATED",
                      causes=("MASTER_CAPTURE_NOT_COMPLETE",)),
            status="MIXED",
            freshness=Freshness.STALE,
            validity=Validity.PARTIAL,
        )
        with patch.object(
            container.facade,
            "get_psr_comparison",
            return_value=mixed,
        ):
            _select(window, PERSPECTIVE_PSR_REFERENCE)
            assert window.perspective_box.currentData() == PERSPECTIVE_PSR_REFERENCE
            assert "MIXED" in window.psr_context_label.toolTip()
            assert "STALE" in window.psr_context_label.toolTip()
            assert "PARTIAL" in window.psr_context_label.toolTip()
            assert any(row.path == "reference-only.txt" for row in window.rows)
            assert window.btn_plan_operations.isEnabled() is False

            _select(window, PERSPECTIVE_PSR_MASTER)
            assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
            assert "no pudo evaluarse" in window.status.currentMessage()
    finally:
        _close(window, patcher, container)


def test_absence_indicator_is_actual_perspective_only(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        for perspective in (
            PERSPECTIVE_PSR_REFERENCE,
            PERSPECTIVE_PSR_MASTER,
        ):
            _select(window, perspective)
            assert window.repo_proxy.absence_indicator_enabled is False
            for row in window.rows:
                index = _proxy_index(window, window.repo_proxy, row.path)
                if index.isValid():
                    assert window.repo_proxy.data(
                        index, ABSENCE_INDICATOR_ROLE
                    ) is None

        _select(window, PERSPECTIVE_ACTUAL)
        assert window.repo_proxy.absence_indicator_enabled is True
        index = _proxy_index(window, window.repo_proxy, "master-only.txt")
        assert index.isValid()
        color = window.repo_proxy.data(index, ABSENCE_INDICATOR_ROLE)
        assert color is not None
        assert color.name().lower() == semantic(
            window.tree_model.semantic_theme, "new_in_dev"
        ).lower()
        assert window.repo_proxy.data(index, Qt.DisplayRole) == ""
    finally:
        _close(window, patcher, container)


def test_temporal_state_only_styles_modified_rows_in_psr_master(tmp_path: Path) -> None:
    window, patcher, container, accepted = _activate(tmp_path)
    try:
        accepted_epoch = datetime.fromisoformat(
            accepted.snapshot.accepted_at.replace("Z", "+00:00")
        ).timestamp()
        master_file = Path(window.profile.work_dir) / "a.txt"
        os.utime(master_file, (accepted_epoch + 10, accepted_epoch + 10))
        window._start_engine_analysis()
        _wait_engine(window)
        _select(window, PERSPECTIVE_PSR_MASTER)

        rows = {row.path: row for row in window.rows}
        assert rows["a.txt"].temporal_state == "MASTER_APPARENTLY_NEWER"
        assert rows["a.txt"].axis_a == "modified_in_dev"
        assert rows["master-only.txt"].temporal_state == ""
        assert rows["master-only.txt"].axis_a == "new_in_dev"

        theme = window.tree_model.semantic_theme
        for current_theme in ("oscuro", "claro"):
            assert color_for_row(
                rows["a.txt"], current_theme
            ).lower() == semantic(
                current_theme, "modified_in_dev"
            ).lower()
            assert color_for_row(
                rows["master-only.txt"], current_theme
            ).lower() == semantic(current_theme, "new_in_dev").lower()
        modified_index = _index_for_path(window.tree_model, "a.txt")
        new_index = _index_for_path(window.tree_model, "master-only.txt")
        assert modified_index.isValid()
        assert new_index.isValid()
        assert window.tree_model.data(
            modified_index, Qt.ForegroundRole
        ).name().lower() == semantic(theme, "modified_in_dev").lower()
        assert window.tree_model.data(
            new_index, Qt.ForegroundRole
        ).name().lower() == semantic(theme, "new_in_dev").lower()
        assert window.dev_panel.temporal_indicator_delegate is None
        assert isinstance(
            window.dest_panel.temporal_indicator_delegate,
            TemporalIndicatorDelegate,
        )
        indicator = window.tree_model.data(
            modified_index, TEMPORAL_INDICATOR_ROLE
        )
        assert indicator.name().lower() == semantic(
            theme, "modified_in_dev"
        ).lower()
        assert window.tree_model.data(
            new_index, TEMPORAL_INDICATOR_ROLE
        ) is None
        tooltip = window.tree_model.data(modified_index, Qt.ToolTipRole)
        assert TEMPORAL_TOOLTIP in tooltip
        assert "a.txt" in tooltip
        left_index = _proxy_index(window, window.proxy, "a.txt")
        right_index = _proxy_index(window, window.repo_proxy, "a.txt")
        assert left_index.isValid() and right_index.isValid()
        assert window.proxy.data(
            left_index, TEMPORAL_INDICATOR_ROLE
        ) is None
        assert window.repo_proxy.data(
            right_index, TEMPORAL_INDICATOR_ROLE
        ).name().lower() == semantic(theme, "modified_in_dev").lower()
        assert TEMPORAL_TOOLTIP not in window.proxy.data(
            left_index, Qt.ToolTipRole
        )
        assert TEMPORAL_TOOLTIP in window.repo_proxy.data(
            right_index, Qt.ToolTipRole
        )
    finally:
        _close(window, patcher, container)


def test_temporal_state_is_empty_in_psr_reference_and_actual(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        _select(window, PERSPECTIVE_PSR_REFERENCE)
        assert all(not row.temporal_state for row in window.rows)
        for row in window.rows:
            index = _index_for_path(window.tree_model, row.path)
            assert window.tree_model.data(
                index, TEMPORAL_INDICATOR_ROLE
            ) is None
        _select(window, PERSPECTIVE_ACTUAL)
        assert all(not row.temporal_state for row in window.rows)
        for row in window.rows:
            index = _index_for_path(window.tree_model, row.path)
            assert window.tree_model.data(
                index, TEMPORAL_INDICATOR_ROLE
            ) is None
    finally:
        _close(window, patcher, container)


def test_undetermined_temporal_state_and_new_rows_keep_their_colors() -> None:
    undetermined = Row(
        "b.txt", "núcleo", "principal", "modified_in_dev", "CONTENT_DIFFERENT",
        [], temporal_state="UNDETERMINED",
    )
    newer_but_new = Row(
        "new.txt", "núcleo", "principal", "new_in_dev", "ADDED", [],
        temporal_state="MASTER_APPARENTLY_NEWER",
    )
    for theme in ("oscuro", "claro"):
        assert color_for_row(undetermined, theme) == semantic(
            theme, "modified_in_dev"
        )
        assert color_for_row(newer_but_new, theme) == semantic(
            theme, "new_in_dev"
        )


def test_engine_checkboxes_are_actual_only_and_not_reused_in_history(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        _mark_path(window, "a.txt")
        assert window.selection_ctrl.keys == {("principal", "a.txt")}
        assert window.btn_plan_operations.isEnabled() is True
        actual_rows = {row.path: row for row in window.rows}
        assert actual_rows["a.txt"].selection_key == ("principal", "a.txt")
        assert actual_rows["master-only.txt"].selection_key == (
            "principal", "master-only.txt"
        )
        assert actual_rows["reference-only.txt"].selection_key == (
            "principal", "reference-only.txt"
        )

        _select(window, PERSPECTIVE_PSR_REFERENCE)
        assert window.selection_ctrl.keys == set()
        assert window.btn_plan_operations.isEnabled() is False
        assert all(row.selection_key is None for row in window.rows)
        for row in window.rows:
            index = _index_for_path(window.tree_model, row.path)
            assert not (
                window.tree_model.flags(index) & Qt.ItemIsUserCheckable
            )

        _select(window, PERSPECTIVE_PSR_MASTER)
        assert window.selection_ctrl.keys == set()
        assert window.btn_plan_operations.isEnabled() is False
        assert all(row.selection_key is None for row in window.rows)

        _select(window, PERSPECTIVE_ACTUAL)
        assert window.selection_ctrl.keys == set()
        assert window.btn_plan_operations.isEnabled() is False
        assert all(row.selection_key is not None for row in window.rows)
    finally:
        _close(window, patcher, container)


def test_actual_checkbox_click_toggles_shared_selection(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        source = _index_for_path(window.tree_model, "a.txt")
        proxy = window.proxy.mapFromSource(source)
        assert proxy.isValid()
        assert window.tree_model.flags(source) & Qt.ItemIsUserCheckable
        position = window.dev_panel.tree.visualRect(proxy).topLeft() + QPoint(8, 5)
        QTest.mouseClick(
            window.dev_panel.tree.viewport(),
            Qt.LeftButton,
            Qt.NoModifier,
            position,
        )
        QTest.qWait(20)
        assert window.selection_ctrl.keys == {("principal", "a.txt")}
        assert window.proxy.data(proxy, Qt.CheckStateRole) == Qt.Checked
    finally:
        _close(window, patcher, container)


def test_engine_context_copy_is_actual_only_with_dynamic_targets(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        window._show_diferencias()
        app.processEvents()
        master_index = _proxy_index(window, window.proxy, "a.txt")
        reference_index = _proxy_index(
            window, window.repo_proxy, "reference-only.txt"
        )
        assert master_index.isValid() and reference_index.isValid()

        master_menu = window.dev_panel._context_menu_for_index(master_index)
        reference_menu = window.dest_panel._context_menu_for_index(
            reference_index
        )
        master_copy = next(
            action for action in master_menu.actions()
            if action.text().startswith("Copiar a ")
        )
        reference_copy = next(
            action for action in reference_menu.actions()
            if action.text().startswith("Copiar a ")
        )
        assert master_copy.text().startswith("Copiar a ")
        assert reference_copy.text().startswith("Copiar a ")
        assert master_copy.text() != reference_copy.text()

        _select(window, PERSPECTIVE_PSR_REFERENCE)
        for panel, proxy, path in (
            (window.dev_panel, window.proxy, "a.txt"),
            (window.dest_panel, window.repo_proxy, "reference-only.txt"),
        ):
            index = _proxy_index(window, proxy, path)
            menu = panel._context_menu_for_index(index)
            assert not any(
                action.text().startswith("Copiar a ")
                for action in menu.actions()
            )

        _select(window, PERSPECTIVE_PSR_MASTER)
        for panel, proxy, path in (
            (window.dev_panel, window.proxy, "a.txt"),
        ):
            index = _proxy_index(window, proxy, path)
            menu = panel._context_menu_for_index(index)
            assert not any(
                action.text().startswith("Copiar a ")
                for action in menu.actions()
            )
    finally:
        _close(window, patcher, container)


def test_home_relevant_uses_actual_analysis_across_psr_perspectives(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window._show_inicio()
        app.processEvents()
        actual_paths = {
            window.inicio_panel.list.item(i).text()
            for i in range(window.inicio_panel.list.count())
        }
        assert actual_paths == {
            "a.txt",
            "master-only.txt",
            "reference-only.txt",
        }
        for perspective in (
            PERSPECTIVE_PSR_REFERENCE,
            PERSPECTIVE_PSR_MASTER,
            PERSPECTIVE_ACTUAL,
        ):
            _select(window, perspective)
            window._show_inicio()
            app.processEvents()
            paths = {
                window.inicio_panel.list.item(i).text()
                for i in range(window.inicio_panel.list.count())
            }
            assert paths == actual_paths
    finally:
        _close(window, patcher, container)
