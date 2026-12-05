"""GUI controller tests for Operations planning and per-operation decisions."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.engine_operations import (
    EngineOperationsController,
    execution_status_message,
    operation_result_message,
    task_state_label,
)
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    CreateWorkspace,
    PreparePlan,
    ReferenceDraft,
    StartAnalysis,
)
from gipler_engine.contracts.handles import OperationHandle
from gipler_engine.contracts.read_models import (
    OperationAuthorizationView,
    OperationPlanView,
    OperationResultView,
    OperationStatusView,
    PlannedOperationView,
)
from gipler_engine.contracts.results import (
    CancelResult, ItemResultStatus, OperationState, TaskState,
)
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository

app = QApplication.instance() or QApplication([])


def _operation(operation_id: str, path: str, state: str = "PENDING") -> PlannedOperationView:
    return PlannedOperationView(
        operation_id=operation_id,
        kind="COPY_NEW",
        relative_path=path,
        source_root_id="master",
        destination_root_id="ref-1",
        authorization_state=state,
    )


def _plan(operations: tuple[PlannedOperationView, ...] | None = None, *,
          workspace_id: str = "ws-1", reference_id: str = "ref-1",
          analysis_id: str = "analysis-1") -> OperationPlanView:
    if operations is None:
        operations = (_operation("op-1", "a.txt"), _operation("op-2", "b.txt"))
    return OperationPlanView(
        plan_id="plan-1",
        workspace_id=workspace_id,
        reference_id=reference_id,
        analysis_id=analysis_id,
        revision_id="rev-1",
        rules_revision_id="rules-1",
        master_capture_id="master-cap",
        reference_capture_id="ref-cap",
        state=OperationState.DRAFT,
        operations=operations,
        pending_count=sum(op.authorization_state == "PENDING" for op in operations),
        authorized_count=sum(op.authorization_state == "AUTHORIZED" for op in operations),
        rejected_count=sum(op.authorization_state == "REJECTED" for op in operations),
    )


class FakeFacade:
    def __init__(self, plan: OperationPlanView | None = None) -> None:
        self.plan = plan or _plan()
        self.prepare_commands = []
        self.authorize_commands = []
        self.reject_commands = []
        self.start_commands = []
        self.cancel_commands = []
        self.prepare_error = None
        self.on_prepare = None
        self.statuses: list[OperationStatusView] = []
        self.execution_result: OperationResultView | None = None
        self.cancel_result: CancelResult | None = None

    def prepare_operation_plan(self, command: PreparePlan) -> OperationPlanView:
        self.prepare_commands.append(command)
        if self.on_prepare is not None:
            self.on_prepare()
        if self.prepare_error is not None:
            raise self.prepare_error
        return self.plan

    def get_operation_plan(self, plan_id: str) -> OperationPlanView:
        return self.plan

    def authorize_operation(self, command: AuthorizeOperation) -> OperationAuthorizationView:
        self.authorize_commands.append(command)
        operation = next(op for op in self.plan.operations if op.operation_id == command.operation_id)
        updated = replace(operation, authorization_state="AUTHORIZED")
        self.plan = replace(
            self.plan,
            operations=tuple(
                updated if op.operation_id == command.operation_id else op
                for op in self.plan.operations
            ),
            authorized_count=self.plan.authorized_count + 1,
            pending_count=self.plan.pending_count - 1,
        )
        return OperationAuthorizationView(
            plan_id=self.plan.plan_id,
            revision_id=self.plan.revision_id,
            operation_id=command.operation_id,
            workspace_id=self.plan.workspace_id,
            reference_id=self.plan.reference_id,
            operation_state="AUTHORIZED",
            plan_state=self.plan.state.value,
        )

    def reject_operation(self, command) -> OperationAuthorizationView:
        self.reject_commands.append(command)
        operation = next(op for op in self.plan.operations if op.operation_id == command.operation_id)
        updated = replace(operation, authorization_state="REJECTED")
        self.plan = replace(
            self.plan,
            operations=tuple(
                updated if op.operation_id == command.operation_id else op
                for op in self.plan.operations
            ),
            rejected_count=self.plan.rejected_count + 1,
            pending_count=self.plan.pending_count - 1,
        )
        return OperationAuthorizationView(
            plan_id=self.plan.plan_id,
            revision_id=self.plan.revision_id,
            operation_id=command.operation_id,
            workspace_id=self.plan.workspace_id,
            reference_id=self.plan.reference_id,
            operation_state="REJECTED",
            plan_state=self.plan.state.value,
        )

    def start_operation(self, command):
        self.start_commands.append(command)
        return OperationHandle("execution-1", command.plan_id)

    def get_operation_status(self, operation_id: str) -> OperationStatusView:
        if not self.statuses:
            return OperationStatusView(
                operation_id, self.plan.plan_id,
                OperationState.EXECUTING, TaskState.RUNNING,
            )
        if len(self.statuses) == 1:
            return self.statuses[0]
        return self.statuses.pop(0)

    def get_operation_result(self, operation_id: str) -> OperationResultView:
        if self.execution_result is None:
            raise RuntimeError("execution result is not ready")
        return self.execution_result

    def cancel_operation(self, operation_id: str) -> CancelResult:
        self.cancel_commands.append(operation_id)
        return self.cancel_result or CancelResult(
            operation_id, True, TaskState.CANCELLING
        )


def test_prepare_plan_associates_workspace_reference_and_analysis() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    ready = QSignalSpy(controller.plan_ready)
    assert controller.set_context("ws-1", "ref-1", "analysis-1", "rev-1") is True
    plan = controller.prepare_plan(("a.txt",))
    assert plan is facade.plan
    assert controller.plan is facade.plan
    assert controller.plan_id == "plan-1"
    assert controller.workspace_id == "ws-1"
    assert controller.reference_id == "ref-1"
    assert controller.analysis_id == "analysis-1"
    assert ready.count() == 1
    command = facade.prepare_commands[0]
    assert command.workspace_id == "ws-1"
    assert command.reference_id == "ref-1"
    assert command.analysis_id == "analysis-1"
    assert command.selection == ("a.txt",)


def test_authorize_and_reject_only_the_requested_operation() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    controller.set_context(
        facade.plan.workspace_id, "ref-1", "analysis-1", "rev-1"
    )
    controller.prepare_plan()
    authorized = QSignalSpy(controller.operation_authorized)
    rejected = QSignalSpy(controller.operation_rejected)

    response = controller.authorize_operation("op-1")
    assert response.operation_id == "op-1"
    assert authorized.count() == 1
    assert controller.plan.operations[0].authorization_state == "AUTHORIZED"
    assert controller.plan.operations[1].authorization_state == "PENDING"

    controller.reject_operation("op-2", reason="not wanted")
    assert rejected.count() == 1
    assert facade.reject_commands[0].reason == "not wanted"
    assert controller.plan.operations[1].authorization_state == "REJECTED"
    assert len(facade.authorize_commands) == 1


def test_foreign_operation_id_is_rejected_without_facade_call() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    controller.set_context("ws-1", "ref-1", "analysis-1")
    controller.prepare_plan()
    failed = QSignalSpy(controller.failed)
    assert controller.authorize_operation("op-from-another-plan") is None
    assert failed.count() == 1
    assert facade.authorize_commands == []


def test_reference_and_analysis_changes_invalidate_local_plan() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    controller.set_context("ws-1", "ref-1", "analysis-1")
    controller.prepare_plan()
    invalidated = QSignalSpy(controller.invalidated)
    controller.set_context("ws-1", "ref-2", "analysis-1")
    assert controller.plan is None
    assert controller.reference_id == "ref-2"
    assert invalidated.count() == 1

    controller.set_context("ws-1", "ref-2", "analysis-2")
    assert controller.plan is None
    assert invalidated.count() == 1  # no plan existed after the first change


def test_stale_plan_response_after_context_change_is_ignored() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)

    def change_context_during_call() -> None:
        controller.set_context("ws-1", "ref-2", "analysis-2")

    facade.on_prepare = change_context_during_call
    controller.set_context("ws-1", "ref-1", "analysis-1")
    invalidated = QSignalSpy(controller.invalidated)
    failed = QSignalSpy(controller.failed)
    assert controller.prepare_plan() is None
    assert controller.plan is None
    assert invalidated.count() >= 1
    assert failed.count() == 0


def test_facade_errors_are_reported_without_changing_plan() -> None:
    facade = FakeFacade()
    facade.prepare_error = RuntimeError("planning unavailable")
    controller = EngineOperationsController(facade)
    controller.set_context("ws-1", "ref-1", "analysis-1")
    failed = QSignalSpy(controller.failed)
    assert controller.prepare_plan() is None
    assert controller.plan is None
    assert failed.count() == 1
    assert "planning unavailable" in failed.at(0)[0]


def test_authorization_error_is_reported_without_inventing_other_states() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    controller.set_context("ws-1", "ref-1", "analysis-1")
    controller.prepare_plan()
    failed = QSignalSpy(controller.failed)
    # A foreign id is rejected before any facade authorization call.
    assert controller.authorize_operation("missing") is None
    assert failed.count() == 1
    assert all(op.authorization_state == "PENDING" for op in controller.plan.operations)


def test_clear_and_reset_release_local_plan_state() -> None:
    facade = FakeFacade()
    controller = EngineOperationsController(facade)
    controller.set_context("ws-1", "ref-1", "analysis-1")
    controller.prepare_plan()
    cleared = QSignalSpy(controller.cleared)
    controller.clear_plan()
    assert controller.plan is None
    assert cleared.count() == 1
    controller.set_context("ws-1", "ref-1", "analysis-1")
    controller.prepare_plan()
    controller.reset()
    assert controller.plan is None
    assert controller.context is None
    assert cleared.count() == 2


def test_real_gui_controller_executes_authorized_copy(tmp_path: Path) -> None:
    from gipler.gui.operation_plan_dialog import OperationPlanDialog

    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "new.txt").write_text("new", encoding="utf-8")
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "R",
            str(reference),
            sync_destination=str(reference),
            capabilities=("destination", "sync"),
        ),
    ))
    reference_id = view.references[0].reference_id
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle = container.facade.start_analysis(StartAnalysis(
            view.workspace_id, (reference_id,)
        ))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {TaskState.COMPLETED, TaskState.PARTIAL,
                                TaskState.FAILED, TaskState.CANCELLED}:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        controller = EngineOperationsController(container.facade, poll_interval_ms=10)
        controller.set_analysis_result(result)
        plan = controller.prepare_plan()
        assert plan is not None
        controller.authorize_operation(plan.operations[0].operation_id)
        dialog = OperationPlanDialog(controller.plan, controller)
        dialog.execute_btn.click()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        assert controller.execution_result is not None
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        assert dialog.cell_text(0, 7) == "SUCCEEDED"
        assert dialog.cell_text(0, 8) == "Sí"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_real_facade_planning_and_authorization_through_controller(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "new.txt").write_text("new", encoding="utf-8")
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "R",
            str(reference),
            sync_destination=str(reference),
            capabilities=("destination", "sync"),
        ),
    ))
    reference_id = view.references[0].reference_id
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle = container.facade.start_analysis(StartAnalysis(
            view.workspace_id, (reference_id,)
        ))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {TaskState.COMPLETED, TaskState.PARTIAL,
                                TaskState.FAILED, TaskState.CANCELLED}:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        controller = EngineOperationsController(container.facade)
        controller.set_analysis_result(result)
        plan = controller.prepare_plan()
        assert plan is not None
        assert plan.workspace_id == view.workspace_id
        assert plan.reference_id == reference_id
        assert plan.analysis_id == handle.analysis_id
        assert len(plan.operations) == 1
        response = controller.authorize_operation(plan.operations[0].operation_id)
        assert response is not None
        assert response.operation_state == "AUTHORIZED"
        assert controller.plan.operations[0].authorization_state == "AUTHORIZED"
    finally:
        container.shutdown(timeout_seconds=1.0)


# -- execution tracking -------------------------------------------------


def _status(task_state: TaskState, operation_state: OperationState = OperationState.EXECUTING) -> OperationStatusView:
    return OperationStatusView(
        "execution-1", "plan-1", operation_state, task_state, progress=1.0,
    )


def _execution_result(*states: str) -> OperationResultView:
    return OperationResultView(
        operation_id="execution-1",
        results=tuple(
            {
                "operation_id": f"op-{index + 1}",
                "kind": "COPY_NEW",
                "relative_path": f"{index}.txt",
                "state": state,
                "detail": "",
                "published": state == "SUCCEEDED",
                "journal_confirmed": state == "SUCCEEDED",
                "reconciliation_required": state == "RECONCILIATION_REQUIRED",
                "reconciliation_recorded": state == "RECONCILIATION_REQUIRED",
            }
            for index, state in enumerate(states)
        ),
        status=ItemResultStatus.PARTIAL,
    )


def _controller_for(plan: OperationPlanView):
    facade = FakeFacade(plan)
    controller = EngineOperationsController(facade)
    controller.set_context(
        plan.workspace_id, plan.reference_id, plan.analysis_id, plan.revision_id
    )
    assert controller.prepare_plan() is not None
    return controller, facade


def _authorized_controller(plan: OperationPlanView):
    controller, facade = _controller_for(plan)
    controller.authorize_operation(plan.operations[0].operation_id)
    if len(plan.operations) > 1:
        controller.authorize_operation(plan.operations[1].operation_id)
    return controller, facade


def test_execution_requires_authorized_operations() -> None:
    controller, facade = _controller_for(_plan((_operation("op-1", "a.txt"),)))
    failed = QSignalSpy(controller.failed)
    assert controller.start_execution() is None
    assert facade.start_commands == []
    assert failed.count() == 1


def test_execution_starts_and_finishes_through_qt_polling() -> None:
    controller, facade = _authorized_controller(_plan((
        _operation("op-1", "a.txt"), _operation("op-2", "b.txt"),
    )))
    facade.statuses = [_status(TaskState.RUNNING), _status(TaskState.COMPLETED, OperationState.COMPLETED)]
    facade.execution_result = _execution_result("SUCCEEDED", "SUCCEEDED")
    started = QSignalSpy(controller.execution_started)
    finished = QSignalSpy(controller.execution_finished)
    results = QSignalSpy(controller.operation_result_updated)
    handle = controller.start_execution()
    assert handle is not None
    assert len(facade.start_commands) == 1
    assert started.count() == 1
    QTest.qWait(120)
    assert finished.count() == 1
    assert results.count() == 1
    assert controller.execution_result is facade.execution_result
    assert controller.is_executing is False


def test_second_concurrent_execution_is_rejected() -> None:
    controller, facade = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade.statuses = [_status(TaskState.RUNNING)]
    failed = QSignalSpy(controller.failed)
    assert controller.start_execution() is not None
    assert controller.start_execution() is None
    assert len(facade.start_commands) == 1
    assert failed.count() == 1
    controller.reset()


def test_execution_cancellation_is_forwarded_and_reported() -> None:
    controller, facade = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade.statuses = [_status(TaskState.RUNNING), _status(TaskState.CANCELLED, OperationState.CANCELLED)]
    facade.execution_result = _execution_result("CANCELLED")
    cancelled = QSignalSpy(controller.execution_cancelled)
    assert controller.start_execution() is not None
    assert controller.cancel_execution() is not None
    assert facade.cancel_commands
    QTest.qWait(120)
    assert cancelled.count() == 1
    assert controller.is_executing is False


def test_stale_execution_result_is_not_emitted_after_context_change() -> None:
    controller, facade = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade.statuses = [_status(TaskState.RUNNING)]
    finished = QSignalSpy(controller.execution_finished)
    invalidated = QSignalSpy(controller.invalidated)
    assert controller.start_execution() is not None
    controller.set_context("ws-1", "ref-2", "analysis-2")
    QTest.qWait(120)
    assert finished.count() == 0
    assert invalidated.count() >= 1
    assert controller.is_executing is False


def test_dialog_executes_authorized_plan_and_reflects_individual_results() -> None:
    from gipler.gui.operation_plan_dialog import OperationPlanDialog
    controller, facade = _authorized_controller(_plan((
        _operation("op-1", "a.txt"), _operation("op-2", "b.txt"),
    )))
    facade.statuses = [_status(TaskState.RUNNING), _status(TaskState.PARTIAL, OperationState.PARTIAL)]
    facade.execution_result = _execution_result("SUCCEEDED", "FAILED")
    dialog = OperationPlanDialog(controller.plan, controller)
    assert dialog.execute_btn.isEnabled() is True
    dialog.execute_btn.click()
    assert dialog.execute_btn.isEnabled() is False
    assert dialog.cancel_execution_btn.isEnabled() is True
    QTest.qWait(120)
    assert dialog.cell_text(0, 7) == "SUCCEEDED"
    assert dialog.cell_text(1, 7) == "FAILED"
    assert dialog.cell_text(0, 8) == "Sí"
    assert dialog.cell_text(1, 8) == "No"
    assert dialog.execute_btn.isEnabled() is False


def test_dialog_cancellation_does_not_relabel_published_operation() -> None:
    from gipler.gui.operation_plan_dialog import OperationPlanDialog
    controller, facade = _authorized_controller(_plan((
        _operation("op-1", "a.txt"), _operation("op-2", "b.txt"),
    )))
    facade.statuses = [_status(TaskState.RUNNING), _status(TaskState.PARTIAL, OperationState.PARTIAL)]
    facade.execution_result = _execution_result("SUCCEEDED", "CANCELLED")
    dialog = OperationPlanDialog(controller.plan, controller)
    dialog.execute_btn.click()
    dialog.cancel_execution_btn.click()
    QTest.qWait(120)
    assert dialog.cell_text(0, 7) == "SUCCEEDED"
    assert dialog.cell_text(1, 7) == "CANCELLED"
    assert "parcial" in dialog.status_label.text().lower()
    assert "ejecución cancelada" not in dialog.status_label.text().lower()
    assert dialog.cancel_execution_btn.isEnabled() is False


def test_dialog_reconciliation_durability_is_visible() -> None:
    from gipler.gui.operation_plan_dialog import OperationPlanDialog
    controller, facade = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade.statuses = [_status(TaskState.RECONCILIATION_REQUIRED, OperationState.PARTIAL)]
    facade.execution_result = OperationResultView(
        operation_id="execution-1",
        results=({
            "operation_id": "op-1",
            "state": "RECONCILIATION_REQUIRED",
            "published": True,
            "reconciliation_required": True,
            "reconciliation_recorded": False,
            "journal_confirmed": False,
            "detail": "uncertain",
        },),
        status=ItemResultStatus.UNCONFIRMED,
    )
    dialog = OperationPlanDialog(controller.plan, controller)
    dialog.execute_btn.click()
    QTest.qWait(120)
    assert dialog.cell_text(0, 9) == "No confirmado"
    assert dialog.cell_text(0, 10) == "Pendiente (no durable)"
    assert "Reconciliación pendiente" in dialog.status_label.text()
    assert "No repita automáticamente" in dialog.status_label.text()


def test_dialog_reconciliation_durable_label_is_visible() -> None:
    from gipler.gui.operation_plan_dialog import OperationPlanDialog
    controller, facade = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade.statuses = [_status(TaskState.RECONCILIATION_REQUIRED, OperationState.PARTIAL)]
    facade.execution_result = OperationResultView(
        operation_id="execution-1",
        results=({
            "operation_id": "op-1",
            "state": "RECONCILIATION_REQUIRED",
            "published": True,
            "reconciliation_required": True,
            "reconciliation_recorded": True,
            "journal_confirmed": False,
            "detail": "uncertain",
        },),
        status=ItemResultStatus.UNCONFIRMED,
    )
    dialog = OperationPlanDialog(controller.plan, controller)
    dialog.execute_btn.click()
    QTest.qWait(120)
    assert dialog.cell_text(0, 10) == "Pendiente (durable)"


def test_operations_gui_modules_do_not_use_legacy_copy_engine() -> None:
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for path in (
        root / "gipler" / "gui" / "engine_operations.py",
        root / "gipler" / "gui" / "operation_plan_dialog.py",
    ):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
        assert "gipler.copy_engine" not in imports
        assert "gipler.gui.workers.copy_worker" not in imports
        assert "CopyWorker" not in imports


def test_operation_result_messages_distinguish_success_failure_and_reconciliation() -> None:
    assert "No se modificó Membership" in operation_result_message(
        _execution_result("SUCCEEDED", "SUCCEEDED")
    )
    assert "bloqueada antes de publicar" in operation_result_message(
        _execution_result("BLOCKED")
    )
    assert "fallida antes de publicar" in operation_result_message(
        _execution_result("FAILED")
    )
    assert "cancelada antes de publicar" in operation_result_message(
        _execution_result("CANCELLED")
    )
    assert "Ejecución parcial" in operation_result_message(
        _execution_result("SUCCEEDED", "CANCELLED")
    )
    reconciliation = operation_result_message(
        _execution_result("RECONCILIATION_REQUIRED")
    )
    assert "Reconciliación pendiente" in reconciliation
    assert "No repita automáticamente" in reconciliation


def test_execution_status_message_uses_spanish_labels() -> None:
    status = _status(TaskState.CANCELLING, OperationState.EXECUTING)
    message = execution_status_message(status)
    assert "Cancelando" in message
    assert "En ejecución" in message
    assert "CANCELLING" not in message
    assert task_state_label(TaskState.CANCELLED) == "Cancelado"


def test_worker_failure_message_is_not_replaced_by_missing_result_error() -> None:
    class MissingResultFacade(FakeFacade):
        def get_operation_result(self, operation_id):
            raise RuntimeError("result unavailable")

    controller, _ = _authorized_controller(_plan((_operation("op-1", "a.txt"),)))
    facade = MissingResultFacade(controller.plan)
    controller = EngineOperationsController(facade)
    controller.set_context(
        facade.plan.workspace_id,
        facade.plan.reference_id,
        facade.plan.analysis_id,
        facade.plan.revision_id,
    )
    assert controller.prepare_plan() is not None
    controller.authorize_operation(facade.plan.operations[0].operation_id)
    facade.statuses = [
        _status(TaskState.RUNNING),
        OperationStatusView(
            "execution-1", "plan-1", OperationState.FAILED,
            TaskState.FAILED, progress=1.0,
            message="RuntimeError: worker boom",
        ),
    ]
    failed = QSignalSpy(controller.execution_failed)
    assert controller.start_execution() is not None
    QTest.qWait(120)
    assert failed.count() == 1
    assert failed.at(0)[0] == "RuntimeError: worker boom"
