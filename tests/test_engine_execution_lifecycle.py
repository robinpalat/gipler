"""B1 durable ownership and lifecycle for file executions."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QTest

from gipler_engine.contracts.commands import StartOperation
from gipler_engine.contracts.dto import FileExecutionRecordDTO
from gipler_engine.contracts.errors import Conflict
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.results import ItemResultStatus, TaskState
from gipler_engine.domain.operations.execution import (
    OperationExecutionReport,
    OperationExecutionResult,
    OperationExecutionState,
)
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)
from PySide6.QtTest import QSignalSpy
from gipler.gui.engine_operations import EngineOperationsController
from tests.test_engine_operations_execution import _authorize, _engine

app = QCoreApplication.instance() or QCoreApplication([])


def _record(store, execution_id):
    return store.get_file_execution(execution_id)


def _wait_record(store, execution_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    record = None
    while time.monotonic() < deadline:
        record = _record(store, execution_id)
        if record.terminal:
            return record
        QTest.qWait(10)
    return record


def test_file_execution_is_owned_and_terminal_result_is_durable(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        handle = container.facade.start_operation(StartOperation(plan.plan_id))
        record = _wait_record(container.evidence_store, handle.operation_id)
        assert record is not None
        assert record.terminal is True
        assert record.state in {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}
        assert record.process_instance_id
        assert record.plan_id == plan.plan_id
        assert record.terminal_at
        assert record.results
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        result = container.facade.get_operation_result(handle.operation_id)
        assert result.results[0]["state"] == "SUCCEEDED"
        second = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            plan.workspace_id,
        )
        try:
            status = second.facade.get_operation_status(handle.operation_id)
            assert status.task_state is TaskState.COMPLETED
            persisted = second.facade.get_operation_result(handle.operation_id)
            assert persisted.results[0]["state"] == "SUCCEEDED"
        finally:
            second.shutdown(timeout_seconds=1.0)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_terminal_state_cannot_be_rewritten(tmp_path: Path) -> None:
    store = SqliteOperationEvidenceStore(str(tmp_path / "lifecycle.sqlite"))
    try:
        store.register_process_instance("owner-1")
        created = store.create_file_execution(FileExecutionRecordDTO(
            execution_id="exec-1",
            process_instance_id="owner-1",
            plan_id="plan-1",
            workspace_id="ws",
            reference_id="ref",
            analysis_id="analysis",
            revision_id="revision",
        ))
        assert created.state == "ACTIVE"
        completed = store.update_file_execution(
            "exec-1", "owner-1", "COMPLETED",
            message="done", results=({"operation_id": "op-1", "state": "SUCCEEDED"},),
            result_status="SUCCEEDED",
        )
        assert completed.state == "COMPLETED"
        assert completed.terminal_at
        with pytest.raises(Conflict):
            store.update_file_execution("exec-1", "owner-1", "FAILED")
        with pytest.raises(Conflict):
            store.update_file_execution("exec-1", "owner-2", "COMPLETED")
    finally:
        store.close()


def test_controller_reset_does_not_leave_silent_active_record(tmp_path: Path) -> None:
    container, view, reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    controller = EngineOperationsController(container.facade)
    try:
        result = container.facade.get_analysis_result(plan.analysis_id)
        controller.set_analysis_result(result)
        controller.prepare_plan(selection=())
        controller.authorize_plan(tuple(
            operation.operation_id for operation in controller.plan.operations
        ))
        handle = controller.start_execution()
        assert handle is not None
        controller.reset()
        record = _wait_record(container.evidence_store, handle.operation_id)
        assert record is not None
        assert record.terminal is True
        assert record.state in {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}
        assert record.process_instance_id
        assert container.facade.get_operation_status(handle.operation_id).task_state in {
            TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
            TaskState.CANCELLED, TaskState.RECONCILIATION_REQUIRED,
        }
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_and_failed_terminal_states_are_durable(tmp_path: Path) -> None:
    store = SqliteOperationEvidenceStore(str(tmp_path / "cancel.sqlite"))
    try:
        store.register_process_instance("owner-cancel")
        store.create_file_execution(FileExecutionRecordDTO(
            execution_id="exec-cancel",
            process_instance_id="owner-cancel",
            plan_id="plan-2",
            workspace_id="ws",
            reference_id="ref",
        ))
        cancelling = store.request_file_execution_cancellation(
            "exec-cancel", "owner-cancel"
        )
        assert cancelling.state == "CANCELLING"
        terminal = store.update_file_execution(
            "exec-cancel", "owner-cancel", "CANCELLED",
            message="cancelled",
            results=({"operation_id": "op-1", "state": "CANCELLED"},),
            result_status="SKIPPED",
        )
        assert terminal.state == "CANCELLED"
        assert terminal.terminal is True
        assert terminal.results[0]["state"] == "CANCELLED"
        with pytest.raises(Conflict):
            store.update_file_execution(
                "exec-cancel", "owner-cancel", "COMPLETED"
            )
    finally:
        store.close()


def test_unowned_active_record_is_reported_as_unknown(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        store = container.evidence_store
        store.register_process_instance("foreign-owner")
        store.create_file_execution(FileExecutionRecordDTO(
            execution_id="exec-foreign",
            process_instance_id="foreign-owner",
            plan_id=plan.plan_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
        ))
        status = container.facade.get_operation_status("exec-foreign")
        assert status.code == "EXECUTION_OWNER_UNKNOWN"
        assert status.task_state is TaskState.RUNNING
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shutdown_finalization_marks_only_own_unresolved_records(
    tmp_path: Path,
) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        owner = container.facade._ensure_execution_owner()
        store = container.evidence_store
        store.create_file_execution(FileExecutionRecordDTO(
            execution_id="exec-own",
            process_instance_id=owner,
            plan_id=plan.plan_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
        ))
        store.register_process_instance("foreign-owner")
        store.create_file_execution(FileExecutionRecordDTO(
            execution_id="exec-foreign",
            process_instance_id="foreign-owner",
            plan_id=plan.plan_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
        ))
        changed = container.facade.finalize_shutdown_file_executions("closing")
        assert [item.execution_id for item in changed] == ["exec-own"]
        # Shutdown records the uncertainty for reconciliation. The state is
        # terminal but non-blocking, so the reference is not locked out
        # forever after closing Gipler mid-operation.
        assert (
            store.get_file_execution("exec-own").state
            == "RECONCILIATION_REQUIRED"
        )
        assert store.get_file_execution("exec-foreign").state == "ACTIVE"
        assert (
            container.facade.get_operation_status("exec-own").code
            == "RECONCILIATION_REQUIRED"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)

def test_controller_reports_persistence_uncertainty_without_success(
    tmp_path: Path,
) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    controller = EngineOperationsController(container.facade)
    original = container.evidence_store.update_file_execution
    try:
        result = container.facade.get_analysis_result(plan.analysis_id)
        controller.set_analysis_result(result)
        controller.prepare_plan(selection=())
        controller.authorize_plan(tuple(
            operation.operation_id for operation in controller.plan.operations
        ))
        uncertain = QSignalSpy(controller.execution_uncertain)
        finished = QSignalSpy(controller.execution_finished)
        failed = QSignalSpy(controller.execution_failed)
        with patch.object(
            container.evidence_store,
            "update_file_execution",
            side_effect=RuntimeError("terminal persistence failed"),
        ):
            handle = controller.start_execution()
            assert handle is not None
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and uncertain.count() == 0:
                QTest.qWait(10)
        assert uncertain.count() == 1
        assert finished.count() == 0
        assert failed.count() == 0
        assert controller.execution_result is not None
        assert controller.execution_result.status is ItemResultStatus.UNCONFIRMED
        status = container.facade.get_operation_status(handle.operation_id)
        assert status.task_state is TaskState.UNKNOWN
        assert status.code == "EXECUTION_PERSISTENCE_UNCERTAIN"
        record = container.evidence_store.get_file_execution(handle.operation_id)
        assert record.state == "ACTIVE"
    finally:
        container.evidence_store.update_file_execution = original
        container.shutdown(timeout_seconds=1.0)


def test_persistence_uncertainty_for_failed_and_cancelled_terminals(
    tmp_path: Path,
) -> None:
    for terminal in (
        OperationExecutionState.FAILED,
        OperationExecutionState.CANCELLED,
    ):
        case = tmp_path / terminal.value
        case.mkdir()
        container, _view, _reference_id, _master, _reference, plan = _engine(
            case, {"new.txt": "new"}, {},
        )
        try:
            _authorize(container, plan)
            operation = plan.operations[0]
            report = OperationExecutionReport(
                execution_id="fake-execution",
                plan_id=plan.plan_id,
                reference_id=plan.reference_id,
                revision_id=plan.revision_id,
                results=(OperationExecutionResult(
                    operation_id=operation.operation_id,
                    operation_kind=str(operation.kind),
                    relative_path=operation.relative_path,
                    state=terminal,
                ),),
                state=terminal,
            )
            with patch.object(
                container.execution,
                "execute",
                return_value=report,
            ), patch.object(
                container.evidence_store,
                "update_file_execution",
                side_effect=RuntimeError("terminal persistence failed"),
            ):
                handle = container.facade.start_operation(
                    StartOperation(plan.plan_id)
                )
                deadline = time.monotonic() + 5.0
                status = container.facade.get_operation_status(handle.operation_id)
                while (
                    time.monotonic() < deadline
                    and status.task_state is not TaskState.UNKNOWN
                ):
                    QTest.qWait(10)
                    status = container.facade.get_operation_status(
                        handle.operation_id
                    )
            assert status.task_state is TaskState.UNKNOWN
            assert status.code == "EXECUTION_PERSISTENCE_UNCERTAIN"
            record = container.evidence_store.get_file_execution(
                handle.operation_id
            )
            assert record.state == "ACTIVE"
            physical = container.facade.get_operation_result(handle.operation_id)
            assert physical.status is ItemResultStatus.UNCONFIRMED
            assert physical.results[0]["state"] == terminal.value
        finally:
            container.shutdown(timeout_seconds=1.0)
