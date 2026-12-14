"""B1.2 durable guards and UNKNOWN reconciliation for file executions."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QSignalSpy, QTest

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    PreparePlan,
    ReferenceDraft,
    StartOperation,
)
from gipler_engine.contracts.dto import FileExecutionRecordDTO
from gipler_engine.contracts.errors import Blocked
from gipler_engine.contracts.results import ItemResultStatus, TaskState
from gipler_engine.domain.operations.execution import (
    OperationExecutionReport,
    OperationExecutionResult,
    OperationExecutionState,
)
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)
from gipler.gui.engine_operations import EngineOperationsController
from tests.test_engine_operations_execution import (
    _analyze,
    _authorize,
    _engine,
)

app = QCoreApplication.instance() or QCoreApplication([])


def _wait_until(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        QTest.qWait(10)
    return predicate()


def _start_uncertain(container, plan=None):
    controller = EngineOperationsController(container.facade)
    result = container.facade.get_analysis_result(
        plan.analysis_id if plan is not None else controller.analysis_id
    )
    controller.set_analysis_result(result)
    controller.prepare_plan(selection=())
    controller.authorize_plan(tuple(
        operation.operation_id for operation in controller.plan.operations
    ))
    uncertain = QSignalSpy(controller.execution_uncertain)
    failed = QSignalSpy(controller.execution_failed)
    finished = QSignalSpy(controller.execution_finished)
    with patch.object(
        container.evidence_store,
        "update_file_execution",
        side_effect=RuntimeError("simulated terminal persistence failure"),
    ):
        handle = controller.start_execution()
        assert handle is not None
        _wait_until(
            lambda: uncertain.count() or failed.count() or finished.count()
        )
    assert uncertain.count() == 1
    assert failed.count() == 0
    assert finished.count() == 0
    assert container.facade.get_operation_status(handle.operation_id).task_state is TaskState.UNKNOWN
    return controller, handle, controller.plan


def _report(plan, state=OperationExecutionState.SUCCEEDED):
    operation = plan.operations[0]
    return OperationExecutionReport(
        execution_id="fake-execution",
        plan_id=plan.plan_id,
        reference_id=plan.reference_id,
        revision_id=plan.revision_id,
        results=(OperationExecutionResult(
            operation_id=operation.operation_id,
            operation_kind=str(operation.kind),
            relative_path=operation.relative_path,
            state=state,
        ),),
        state=state,
    )


def _new_plan_for_second_service(container, view, reference_id):
    result = _analyze(container, view, reference_id)
    plan = container.facade.prepare_operation_plan(PreparePlan(
        reference_id, (), result.revision_id,
        workspace_id=view.workspace_id, analysis_id=result.analysis_id,
    ))
    _authorize(container, plan)
    return plan


def test_guard_blocks_same_plan_after_unknown(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _controller, handle, active_plan = _start_uncertain(container, plan)
        record = container.evidence_store.get_file_execution(handle.operation_id)
        assert record.state == "ACTIVE"

        with pytest.raises(Blocked) as blocked:
            container.facade.start_operation(StartOperation(active_plan.plan_id))
        assert blocked.value.code == "EXECUTION_UNRESOLVED"
        assert handle.operation_id in str(blocked.value)
        assert len(container.evidence_store.list_file_executions()) == 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_guard_survives_controller_reset_and_recreation(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    controller, _handle, _active_plan = _start_uncertain(container, plan)
    try:
        controller.reset()
        result = container.facade.get_analysis_result(plan.analysis_id)
        controller.set_analysis_result(result)
        controller.prepare_plan(selection=())
        controller.authorize_plan(tuple(
            operation.operation_id for operation in controller.plan.operations
        ))
        failed = QSignalSpy(controller.failed)
        assert controller.start_execution() is None
        assert failed.count() == 1
        assert "unresolved" in str(failed.at(0)[0]).casefold()

        second = EngineOperationsController(container.facade)
        second.set_analysis_result(result)
        second.prepare_plan(selection=())
        second.authorize_plan(tuple(
            operation.operation_id for operation in second.plan.operations
        ))
        second_failed = QSignalSpy(second.failed)
        assert second.start_execution() is None
        assert second_failed.count() == 1
        assert "unresolved" in str(second_failed.at(0)[0]).casefold()
        assert len(container.evidence_store.list_file_executions()) == 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_guard_survives_service_recreation(tmp_path: Path) -> None:
    container, view, reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    second = None
    try:
        _controller, _handle, active_plan = _start_uncertain(
            container, plan,
        )
        (_master / "later.txt").write_text("later", encoding="utf-8")
        second = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            str(view.workspace_id),
        )
        # The first plan is not present in the recreated service plan store;
        # a new plan with the same reference must still be guarded by the journal.
        assert active_plan is not None
        second_plan = _new_plan_for_second_service(second, view, reference_id)
        with pytest.raises(Blocked) as blocked:
            second.facade.start_operation(StartOperation(second_plan.plan_id))
        assert blocked.value.code == "EXECUTION_UNRESOLVED"
    finally:
        if second is not None:
            second.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_late_terminal_of_same_execution_reconciles(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _controller, handle, _active_plan = _start_uncertain(container, plan)
        run = container.facade._operation_runs[handle.operation_id]
        results = container.facade._result_payload(run.report)
        record = container.evidence_store.get_file_execution(handle.operation_id)
        container.evidence_store.update_file_execution(
            handle.operation_id,
            record.process_instance_id,
            "COMPLETED",
            message="late durable terminal",
            results=results,
            result_status="SUCCEEDED",
        )
        status = container.facade.get_operation_status(handle.operation_id)
        assert status.task_state is TaskState.COMPLETED
        assert status.code == "SUCCEEDED"
        result = container.facade.get_operation_result(handle.operation_id)
        assert result.status is ItemResultStatus.SUCCEEDED
        assert run.persistence_error == ""
        assert run.persistence_error_history
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_late_terminal_of_other_execution_does_not_clear_unknown(
    tmp_path: Path,
) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _controller, handle, _active_plan = _start_uncertain(container, plan)
        owner = container.evidence_store.get_file_execution(
            handle.operation_id
        ).process_instance_id
        container.evidence_store.create_file_execution(
            FileExecutionRecordDTO(
                execution_id="other-execution",
                process_instance_id=owner,
                plan_id="other-plan",
                workspace_id=str(plan.workspace_id),
                reference_id=str(plan.reference_id),
                analysis_id="other-analysis",
                revision_id="other-revision",
                state="COMPLETED",
                message="other execution",
                results=({"operation_id": "other", "state": "SUCCEEDED"},),
                result_status="SUCCEEDED",
            )
        )
        assert (
            container.facade.get_operation_status(handle.operation_id).task_state
            is TaskState.UNKNOWN
        )
        assert (
            container.evidence_store.get_file_execution(
                handle.operation_id
            ).state == "ACTIVE"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_guard_does_not_block_independent_workspace(tmp_path: Path) -> None:
    container, _view, _reference_id, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    second = None
    try:
        _controller, _handle, _active_plan = _start_uncertain(
            container, plan,
        )
        master2 = tmp_path / "master2"
        reference2 = tmp_path / "reference2"
        master2.mkdir()
        reference2.mkdir()
        (master2 / "other.txt").write_text("other", encoding="utf-8")
        store = FileWorkspaceRepository(str(tmp_path / "config"))
        view2 = WorkspaceService(store).create_workspace(CreateWorkspace(
            "WS2",
            str(master2),
            ReferenceDraft(
                "R2",
                str(reference2),
                sync_destination=str(reference2),
                capabilities=("destination", "sync"),
            ),
        ))
        second = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            str(view2.workspace_id),
        )
        second_view = view2
        second_reference = second_view.references[0].reference_id
        second_plan = _new_plan_for_second_service(
            second, second_view, second_reference,
        )
        handle = second.facade.start_operation(
            StartOperation(second_plan.plan_id)
        )
        _wait_until(
            lambda: second.facade.get_operation_status(
                handle.operation_id
            ).task_state in {
                TaskState.COMPLETED, TaskState.FAILED, TaskState.PARTIAL,
                TaskState.CANCELLED, TaskState.RECONCILIATION_REQUIRED,
                TaskState.UNKNOWN,
            }
        )
        assert (reference2 / "other.txt").read_text(encoding="utf-8") == "other"
    finally:
        if second is not None:
            second.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_unknown_without_report_emits_uncertain_not_failed(
    tmp_path: Path,
) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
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
        uncertain = QSignalSpy(controller.execution_uncertain)
        failed = QSignalSpy(controller.execution_failed)
        finished = QSignalSpy(controller.execution_finished)
        with patch.object(
            container.execution,
            "execute",
            side_effect=RuntimeError("simulated execution failure"),
        ), patch.object(
            container.evidence_store,
            "update_file_execution",
            side_effect=RuntimeError("simulated persistence failure"),
        ):
            handle = controller.start_execution()
            assert handle is not None
            _wait_until(
                lambda: uncertain.count() or failed.count() or finished.count()
            )
        assert uncertain.count() == 1
        assert failed.count() == 0
        assert finished.count() == 0
        assert controller.execution_result is None
        status = container.facade.get_operation_status(handle.operation_id)
        assert status.task_state is TaskState.UNKNOWN
        assert status.code == "EXECUTION_PERSISTENCE_UNCERTAIN"
        assert "failed before producing" in status.message
        assert (
            container.evidence_store.get_file_execution(
                handle.operation_id
            ).state == "ACTIVE"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_late_terminal_of_different_execution_is_not_used_for_reconciliation(
    tmp_path: Path,
) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _controller, handle, _active_plan = _start_uncertain(container, plan)
        run = container.facade._operation_runs[handle.operation_id]
        results = container.facade._result_payload(run.report)
        owner = container.evidence_store.get_file_execution(
            handle.operation_id
        ).process_instance_id
        container.evidence_store.create_file_execution(
            FileExecutionRecordDTO(
                execution_id="late-other",
                process_instance_id=owner,
                plan_id="other-plan",
                workspace_id=str(plan.workspace_id),
                reference_id=str(plan.reference_id),
                analysis_id="other-analysis",
                revision_id="other-revision",
                state="COMPLETED",
                results=results,
            )
        )
        assert (
            container.facade.get_operation_status(handle.operation_id).task_state
            is TaskState.UNKNOWN
        )
        assert (
            container.evidence_store.get_file_execution(
                handle.operation_id
            ).state == "ACTIVE"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_guard_persists_after_plan_refresh(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        controller, _handle, active_plan = _start_uncertain(container, plan)
        controller.refresh_plan()
        with pytest.raises(Blocked) as blocked:
            container.facade.start_operation(StartOperation(active_plan.plan_id))
        assert blocked.value.code == "EXECUTION_UNRESOLVED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_durable_terminal_releases_guard(tmp_path: Path) -> None:
    container, _view, _reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _controller, handle, active_plan = _start_uncertain(container, plan)
        run = container.facade._operation_runs[handle.operation_id]
        results = container.facade._result_payload(run.report)
        owner = container.evidence_store.get_file_execution(
            handle.operation_id
        ).process_instance_id
        container.evidence_store.update_file_execution(
            handle.operation_id,
            owner,
            "COMPLETED",
            message="durable resolution",
            results=results,
            result_status="SUCCEEDED",
        )
        assert (
            container.facade.get_operation_status(handle.operation_id).task_state
            is TaskState.COMPLETED
        )
        with patch.object(
            container.execution,
            "execute",
            return_value=_report(active_plan),
        ):
            second = container.facade.start_operation(
                StartOperation(active_plan.plan_id)
            )
        assert second.operation_id != handle.operation_id
        _wait_until(
            lambda: container.facade.get_operation_status(
                second.operation_id
            ).task_state in {TaskState.COMPLETED, TaskState.FAILED}
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_reconciled_terminal_is_visible_after_service_recreation(
    tmp_path: Path,
) -> None:
    container, view, reference_id, _master, _reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    second = None
    try:
        _controller, handle, _active_plan = _start_uncertain(container, plan)
        run = container.facade._operation_runs[handle.operation_id]
        results = container.facade._result_payload(run.report)
        owner = container.evidence_store.get_file_execution(
            handle.operation_id
        ).process_instance_id
        container.evidence_store.update_file_execution(
            handle.operation_id,
            owner,
            "COMPLETED",
            message="durable terminal before restart",
            results=results,
            result_status="SUCCEEDED",
        )
        second = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            str(view.workspace_id),
        )
        status = second.facade.get_operation_status(handle.operation_id)
        assert status.task_state is TaskState.COMPLETED
        result = second.facade.get_operation_result(handle.operation_id)
        assert result.status is ItemResultStatus.SUCCEEDED
        assert result.results[0]["operation_id"] == run.report.results[0].operation_id
        assert reference_id
    finally:
        if second is not None:
            second.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_guard_allows_disjoint_paths_when_old_plan_is_known(
    tmp_path: Path,
) -> None:
    container, view, reference_id, master, reference, plan = _engine(
        tmp_path, {"first.txt": "first"}, {},
    )
    try:
        _controller, _handle, _active_plan = _start_uncertain(container, plan)
        (master / "second.txt").write_text("second", encoding="utf-8")
        result = _analyze(container, view, reference_id)
        next_plan = container.facade.prepare_operation_plan(PreparePlan(
            reference_id, (), result.revision_id,
            workspace_id=view.workspace_id, analysis_id=result.analysis_id,
        ))
        _authorize(container, next_plan)
        handle = container.facade.start_operation(
            StartOperation(next_plan.plan_id)
        )
        _wait_until(
            lambda: container.facade.get_operation_status(
                handle.operation_id
            ).task_state in {TaskState.COMPLETED, TaskState.FAILED}
        )
        assert (reference / "second.txt").read_text(encoding="utf-8") == "second"
    finally:
        container.shutdown(timeout_seconds=1.0)
