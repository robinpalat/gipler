"""GUI integration tests for the reconciliation resolution dialog.

Reuses the existing recovery scenario builders; adds only what is needed to
verify the graphical integration (listing, plan presentation, validation,
execution, block release, errors and restart persistence).
"""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QMessageBox

from gipler.gui.engine_operations import EngineOperationsController
from gipler.gui.reconciliation_dialog import ReconciliationDialog
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.errors import Blocked
from gipler_engine.contracts.results import RecoveryActionType

from tests.test_engine_recovery_planning import _cleanup_failure_scenario
from tests.test_gui_engine_operations import FakeFacade

app = QApplication.instance() or QApplication([])


# -- helpers ------------------------------------------------------------
def _dialog(container, view) -> ReconciliationDialog:
    return ReconciliationDialog(container.facade, view.workspace_id)


def _action_by_type(dialog, action_type):
    for row in range(dialog.action_list.count()):
        action = dialog.action_list.item(row).data(
            Qt.ItemDataRole.UserRole
        )
        if action.action_type is action_type:
            return row, action
    return -1, None


def _insert_active_execution(tmp_path: Path, view) -> str:
    """Simulates a crashed execution owned by another process."""
    execution_id = "exec-pending-gui-1"
    reference_id = view.references[0].reference_id
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn = sqlite3.connect(tmp_path / "evidence.sqlite")
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT OR IGNORE INTO process_instance "
            "(instance_id, process_id, started_at, heartbeat_at) "
            "VALUES (?, 0, ?, ?)",
            ("crashed-process-gui", now, now),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO file_execution (
                execution_id, process_instance_id, plan_id, workspace_id,
                reference_id, analysis_id, revision_id, state, message,
                result_json, result_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, '', '', 'ACTIVE', 'crashed mid-copy',
                      '[]', '', ?, ?)
            """,
            (
                execution_id, "crashed-process-gui", "plan-from-other-run",
                view.workspace_id, reference_id, now, now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return execution_id


# -- dialog integration --------------------------------------------------
def test_dialog_lists_incident_and_plan_actions(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        assert dialog.incident_list.count() >= 1
        assert dialog._plan is not None
        assert dialog.action_list.count() >= 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_validate_updates_plan_and_reports(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        dialog.validate_plan()
        assert "Plan validado" in dialog.result_label.text()
        assert dialog._plan.state is not None
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_execute_remove_staging_resolves_and_emits_cleared(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        spy = QSignalSpy(dialog.block_cleared)
        row, action = _action_by_type(
            dialog, RecoveryActionType.REMOVE_STAGING
        )
        assert action is not None and action.admissible
        dialog.action_list.setCurrentRow(row)
        with patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.execute_action()
        assert "bloqueo resuelto" in dialog.result_label.text()
        assert spy.count() == 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_resolution_persists_after_restart(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        row, _action = _action_by_type(
            dialog, RecoveryActionType.REMOVE_STAGING
        )
        dialog.action_list.setCurrentRow(row)
        with patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.execute_action()
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )
    try:
        dialog = ReconciliationDialog(restarted.facade, view.workspace_id)
        assert dialog.incident_list.count() == 0
        assert dialog._scoped_pending(
            restarted.facade.list_unresolved_executions()
        ) == ()
        _row, action = _action_by_type(
            dialog, RecoveryActionType.REMOVE_STAGING
        )
        assert action is None
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_planning_error_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        with patch.object(
            container.facade, "plan_recovery_actions",
            side_effect=RuntimeError("boom"),
        ):
            dialog.refresh()
        assert "boom" in dialog.result_label.text()
        assert "No se pudo planificar" in dialog.result_label.text()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_non_admissible_action_is_not_executed(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        dialog = _dialog(container, view)
        non_admissible_row = -1
        for row in range(dialog.action_list.count()):
            action = dialog.action_list.item(row).data(
                Qt.ItemDataRole.UserRole
            )
            if not action.admissible:
                non_admissible_row = row
                break
        assert non_admissible_row >= 0
        dialog.action_list.setCurrentRow(non_admissible_row)
        with patch.object(QMessageBox, "question") as question:
            dialog.execute_action()
            question.assert_not_called()
        assert "no es admisible" in dialog.result_label.text()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_pending_execution_is_listed_and_prevents_clear(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        _insert_active_execution(tmp_path, view)
        dialog = _dialog(container, view)
        dialog.refresh()
        assert dialog.pending_list.count() >= 1
        spy = QSignalSpy(dialog.block_cleared)
        row, _action = _action_by_type(
            dialog, RecoveryActionType.REMOVE_STAGING
        )
        dialog.action_list.setCurrentRow(row)
        with patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.execute_action()
        assert "aún quedan pendientes" in dialog.result_label.text()
        assert spy.count() == 0
    finally:
        container.shutdown(timeout_seconds=1.0)


# -- controller signal ---------------------------------------------------
class _BlockedFacade(FakeFacade):
    def start_operation(self, command):
        raise Blocked(
            "execution is unresolved", code="EXECUTION_UNRESOLVED"
        )


class _ErrorFacade(FakeFacade):
    def start_operation(self, command):
        raise RuntimeError("boom")


def _authorized_controller(facade):
    controller = EngineOperationsController(facade)
    assert controller.set_context("ws-1", "ref-1", "analysis-1")
    assert controller.prepare_plan(("a.txt",)) is not None
    assert controller.authorize_operation("op-1") is not None
    return controller


def test_controller_signals_reconciliation_on_unresolved_block() -> None:
    controller = _authorized_controller(_BlockedFacade())
    spy = QSignalSpy(controller.reconciliation_required)
    controller.start_execution()
    assert spy.count() == 1
    assert isinstance(spy.at(0)[0], Blocked)


def test_controller_does_not_signal_reconciliation_for_other_errors() -> None:
    controller = _authorized_controller(_ErrorFacade())
    spy = QSignalSpy(controller.reconciliation_required)
    controller.start_execution()
    assert spy.count() == 0
