"""Read-only OperationPlanDialog presentation tests."""
from __future__ import annotations

import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.gui.operation_plan_dialog import OperationPlanDialog
from gipler_engine.contracts.read_models import (
    OperationPlanView,
    PlannedOperationView,
)
from gipler_engine.contracts.results import OperationState

app = QApplication.instance() or QApplication([])


def _operation(operation_id: str, path: str, kind: str = "COPY_NEW",
               state: str = "PENDING", blockers: tuple[str, ...] = (),
               source_hash: str = "source-hash",
               destination_hash: str = "") -> PlannedOperationView:
    return PlannedOperationView(
        operation_id=operation_id,
        kind=kind,
        relative_path=path,
        source_root_id="master",
        destination_root_id="reference",
        source_hash=source_hash,
        destination_absent=not destination_hash,
        destination_hash=destination_hash,
        authorization_state=state,
        blockers=blockers,
    )


def _plan(operations=()) -> OperationPlanView:
    return OperationPlanView(
        plan_id="plan-1",
        workspace_id="workspace-1",
        reference_id="reference-1",
        analysis_id="analysis-1",
        revision_id="revision-1",
        rules_revision_id="rules-1",
        master_capture_id="master-capture",
        reference_capture_id="reference-capture",
        state=OperationState.DRAFT,
        operations=tuple(operations),
        pending_count=sum(op.authorization_state == "PENDING" for op in operations),
        authorized_count=sum(op.authorization_state == "AUTHORIZED" for op in operations),
        rejected_count=sum(op.authorization_state == "REJECTED" for op in operations),
        stale_count=sum(op.authorization_state == "STALE" for op in operations),
    )


def test_copy_new_and_replace_modified_are_identified() -> None:
    dialog = OperationPlanDialog(_plan((
        _operation("op-new", "new.txt"),
        _operation(
            "op-replace", "modified.txt", kind="REPLACE_MODIFIED",
            destination_hash="old-hash",
        ),
    )))
    assert dialog.rows() == 2
    assert dialog.cell_text(0, 0) == "new.txt"
    assert dialog.cell_text(0, 1) == "COPY_NEW"
    assert dialog.cell_text(1, 0) == "modified.txt"
    assert dialog.cell_text(1, 1) == "REPLACE_MODIFIED"
    assert dialog.cell_text(0, 3) == "master"
    assert dialog.cell_text(0, 4) == "reference"
    assert dialog.cell_text(0, 5) == "op-new"


def test_authorization_states_are_not_execution_states() -> None:
    dialog = OperationPlanDialog(_plan((
        _operation("op-pending", "pending.txt"),
        _operation("op-authorized", "authorized.txt", state="AUTHORIZED"),
        _operation("op-rejected", "rejected.txt", state="REJECTED"),
        _operation("op-stale", "stale.txt", state="STALE"),
    )))
    assert dialog.cell_text(0, 2) == "Pendiente de autorización"
    assert dialog.cell_text(1, 2) == "Autorizada (no ejecutada)"
    assert dialog.cell_text(2, 2) == "Rechazada"
    assert dialog.cell_text(3, 2) == "Obsoleta"
    assert "ejecutada" in dialog.cell_text(1, 2).lower()
    assert not hasattr(dialog, "exec_btn")


def test_blocked_operation_and_blockers_are_visible() -> None:
    plan = replace(
        _plan((
            _operation("op-blocked", "blocked.txt", blockers=("parent missing",)),
        )),
        blockers=("plan requires review",),
    )
    dialog = OperationPlanDialog(plan)
    assert "BLOQUEADA" in dialog.cell_text(0, 6)
    assert "parent missing" in dialog.cell_text(0, 6)
    assert "plan requires review" in dialog.plan_info.text()


def test_plan_summary_identifies_context_and_counts() -> None:
    dialog = OperationPlanDialog(_plan((
        _operation("op-a", "a.txt", state="AUTHORIZED"),
        _operation("op-b", "b.txt", state="REJECTED"),
    )))
    summary = dialog.summary.text()
    assert "plan-1" in summary
    assert "DRAFT" in summary
    info = dialog.plan_info.text()
    assert "workspace-1" in info
    assert "reference-1" in info
    assert "analysis-1" in info
    assert "revision-1" in info
    assert "Autorizadas: 1" in summary
    assert "Rechazadas: 1" in summary


def test_empty_plan_has_explicit_empty_state() -> None:
    dialog = OperationPlanDialog(_plan())
    assert dialog.rows() == 0
    assert "No hay operaciones" in dialog.empty_label.text()


def test_view_updates_when_receiving_a_new_plan() -> None:
    dialog = OperationPlanDialog(_plan((_operation("op-a", "a.txt"),)))
    assert dialog.rows() == 1
    dialog.set_plan(_plan((
        _operation("op-b", "b.txt", state="AUTHORIZED"),
        _operation("op-c", "c.txt", kind="REPLACE_MODIFIED"),
    )))
    assert dialog.rows() == 2
    assert dialog.cell_text(0, 0) == "b.txt"
    assert dialog.cell_text(0, 2) == "Autorizada (no ejecutada)"
    assert dialog.cell_text(1, 1) == "REPLACE_MODIFIED"


# -- controller integration --------------------------------------------


class _FakeFacade:
    def __init__(self, plan: OperationPlanView):
        self.plan = plan
        self.authorize_error = None
        self.authorize_calls = []
        self.reject_calls = []

    def prepare_operation_plan(self, command):
        return self.plan

    def get_operation_plan(self, plan_id: str):
        return self.plan

    def authorize_operation(self, command):
        from gipler_engine.contracts.read_models import OperationAuthorizationView
        if self.authorize_error is not None:
            raise self.authorize_error
        self.authorize_calls.append(command)
        target = next(op for op in self.plan.operations if op.operation_id == command.operation_id)
        updated = replace(target, authorization_state="AUTHORIZED")
        self.plan = replace(
            self.plan,
            operations=tuple(
                updated if op.operation_id == command.operation_id else op
                for op in self.plan.operations
            ),
            pending_count=sum(op.authorization_state == "PENDING" for op in self._ops(updated, target)),
            authorized_count=sum(op.authorization_state == "AUTHORIZED" for op in self._ops(updated, target)),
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

    def reject_operation(self, command):
        from gipler_engine.contracts.read_models import OperationAuthorizationView
        self.reject_calls.append(command)
        target = next(op for op in self.plan.operations if op.operation_id == command.operation_id)
        updated = replace(target, authorization_state="REJECTED")
        self.plan = replace(
            self.plan,
            operations=tuple(
                updated if op.operation_id == command.operation_id else op
                for op in self.plan.operations
            ),
            pending_count=sum(op.authorization_state == "PENDING" for op in self._ops(updated, target)),
            rejected_count=sum(op.authorization_state == "REJECTED" for op in self._ops(updated, target)),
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

    def _ops(self, updated, target):
        return tuple(
            updated if op.operation_id == target.operation_id else op
            for op in self.plan.operations
        )


def _controller_for(plan: OperationPlanView):
    from gipler.gui.engine_operations import EngineOperationsController
    facade = _FakeFacade(plan)
    controller = EngineOperationsController(facade)
    controller.set_context("workspace-1", "reference-1", "analysis-1", "revision-1")
    assert controller.prepare_plan() is not None
    return controller, facade


def test_authorize_button_updates_only_the_selected_operation() -> None:
    controller, facade = _controller_for(_plan((
        _operation("op-a", "a.txt"),
        _operation("op-b", "b.txt"),
    )))
    dialog = OperationPlanDialog(controller.plan, controller)
    buttons = dialog.action_buttons(0)
    assert buttons is not None
    authorize, _reject = buttons
    assert authorize.isEnabled()
    authorize.click()
    assert len(facade.authorize_calls) == 1
    assert facade.authorize_calls[0].operation_id == "op-a"
    assert dialog.cell_text(0, 2) == "Autorizada (no ejecutada)"
    assert dialog.cell_text(1, 2) == "Pendiente de autorización"
    assert "no se ha ejecutado" in dialog.status_label.text().lower()


def test_reject_button_updates_only_the_selected_operation() -> None:
    controller, facade = _controller_for(_plan((
        _operation("op-a", "a.txt"),
        _operation("op-b", "b.txt"),
    )))
    dialog = OperationPlanDialog(controller.plan, controller)
    buttons = dialog.action_buttons(1)
    assert buttons is not None
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "gipler.gui.operation_plan_dialog.QInputDialog.getText",
        return_value=("not needed", True),
    ):
        buttons[1].click()
    assert len(facade.reject_calls) == 1
    assert facade.reject_calls[0].operation_id == "op-b"
    assert facade.reject_calls[0].reason == "not needed"
    assert dialog.cell_text(0, 2) == "Pendiente de autorización"
    assert dialog.cell_text(1, 2) == "Rechazada"


def test_blocked_operation_cannot_be_authorized_but_can_be_rejected() -> None:
    controller, _ = _controller_for(_plan((
        _operation("op-a", "a.txt", blockers=("parent missing",)),
    )))
    dialog = OperationPlanDialog(controller.plan, controller)
    buttons = dialog.action_buttons(0)
    assert buttons is not None
    authorize, reject = buttons
    assert authorize.isEnabled() is False
    assert reject.isEnabled() is True


def test_stale_plan_disables_all_actions() -> None:
    plan = replace(_plan((_operation("op-a", "a.txt"),)), state=OperationState.STALE)
    controller, _ = _controller_for(plan)
    dialog = OperationPlanDialog(controller.plan, controller)
    buttons = dialog.action_buttons(0)
    assert buttons is not None
    assert buttons[0].isEnabled() is False
    assert buttons[1].isEnabled() is False
    assert "obsoleto" in dialog.status_label.text().lower()


def test_context_invalidation_clears_visible_plan() -> None:
    controller, _ = _controller_for(_plan((_operation("op-a", "a.txt"),)))
    dialog = OperationPlanDialog(controller.plan, controller)
    assert dialog.rows() == 1
    controller.set_context("workspace-1", "reference-2", "analysis-1", "revision-1")
    assert dialog.rows() == 0
    assert dialog.plan is None
    assert "invalidado" in dialog.status_label.text().lower()


def test_controller_error_does_not_simulate_authorization() -> None:
    controller, facade = _controller_for(_plan((_operation("op-a", "a.txt"),)))
    facade.authorize_error = RuntimeError("authorization unavailable")
    dialog = OperationPlanDialog(controller.plan, controller)
    buttons = dialog.action_buttons(0)
    assert buttons is not None
    buttons[0].click()
    assert dialog.cell_text(0, 2) == "Pendiente de autorización"
    assert "authorization unavailable" in dialog.status_label.text()


def test_planned_parent_directories_are_visible_before_execution() -> None:
    operation = replace(
        _operation("op-nested", "nested/deep/new.txt"),
        create_parent_directories=True,
        parent_directories=("nested", "nested/deep"),
    )
    dialog = OperationPlanDialog(_plan((operation,)))
    assert dialog.cell_text(0, 11) == "nested → nested/deep"


def test_plan_explains_direction_roots_and_psr_scope() -> None:
    plan = replace(
        _plan((_operation("op-nested", "nested/new.txt"),)),
        direction="REFERENCE_TO_MASTER",
        source_root_path="/refs/principal",
        destination_root_path="/master",
    )
    dialog = OperationPlanDialog(plan)
    info = dialog.plan_info.text()
    assert "Reference → Master" in info
    assert "Origen (Reference): /refs/principal" in info
    assert "Destino (Master): /master" in info
    assert "no modifica Membership" in info
    assert "ni acepta un snapshot PSR" in info
    assert "Master global" in info
