"""AU-01: preserve individual terminal results in Plan mode."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gipler_engine.contracts.read_models import (
    OperationPlanView,
    PlannedOperationView,
)
from gipler_engine.contracts.results import OperationState, TaskState
from gipler.gui.home_modes import CONTEXT_ID_ROLE, CONTEXT_STATE_ROLE

app = QApplication.instance() or QApplication([])


def _operation(operation_id: str, path: str, kind: str = "COPY_NEW"):
    return PlannedOperationView(
        operation_id=operation_id,
        kind=kind,
        relative_path=path,
        source_root_id="master",
        destination_root_id="reference",
        authorization_state="AUTHORIZED",
    )


def _plan(*operations, plan_id: str = "plan-1", analysis_id: str = "analysis-1"):
    return OperationPlanView(
        plan_id=plan_id,
        workspace_id="workspace",
        reference_id="reference",
        analysis_id=analysis_id,
        revision_id="revision",
        state=OperationState.AUTHORIZED,
        operations=tuple(operations),
    )


def _entry(operation, state: str):
    kind = getattr(operation.kind, "value", operation.kind)
    return {
        "operation_id": operation.operation_id,
        "relative_path": operation.relative_path,
        "kind": kind,
        "state": state,
    }


def _result(*entries):
    return SimpleNamespace(results=tuple(entries))


def _row_states(window):
    panel = window.inicio_panel
    return [
        panel.list.item(index).data(CONTEXT_STATE_ROLE)
        for index in range(panel.list.count())
    ]


def _activate(tmp_path):
    from tests.test_gui_psr_perspectives import _activate as activate

    return activate(tmp_path)


def _close(window, patcher, container):
    from tests.test_gui_psr_perspectives import _close as close

    close(window, patcher, container)


def test_partial_cancellation_keeps_terminal_states_after_plan_refresh(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        first = _operation("op-1", "first.txt")
        second = _operation("op-2", "second.txt")
        third = _operation("op-3", "third.txt")
        plan = _plan(first, second, third)
        window.show()
        app.processEvents()
        window._enter_plan_mode(plan)
        panel = window.inicio_panel
        result = _result(
            _entry(first, "SUCCEEDED"),
            _entry(second, "SUCCEEDED"),
            _entry(third, "CANCELLED"),
        )
        panel.update_plan_results(result)
        expected = ["Publicada", "Publicada", "Cancelada"]
        assert _row_states(window) == expected
        window._on_engine_plan_updated(plan)
        app.processEvents()
        assert _row_states(window) == expected
        panel.update_plan_results(result)
        assert _row_states(window) == expected
    finally:
        _close(window, patcher, container)


def test_partial_failure_keeps_each_individual_result(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        first = _operation("op-1", "first.txt")
        second = _operation("op-2", "second.txt")
        third = _operation("op-3", "third.txt")
        window.show()
        app.processEvents()
        window._enter_plan_mode(_plan(first, second, third))
        panel = window.inicio_panel
        panel.update_plan_results(_result(
            _entry(first, "SUCCEEDED"),
            _entry(second, "FAILED_PUBLICATION"),
            _entry(third, "CANCELLED"),
        ))
        assert _row_states(window) == ["Publicada", "Fallida", "Cancelada"]
        window._on_engine_plan_updated(_plan(first, second, third))
        assert _row_states(window) == ["Publicada", "Fallida", "Cancelada"]
    finally:
        _close(window, patcher, container)


def test_reentry_keeps_results_for_the_same_operation_identity(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        first = _operation("op-1", "first.txt")
        second = _operation("op-2", "second.txt")
        third = _operation("op-3", "third.txt")
        window.show()
        app.processEvents()
        window._enter_plan_mode(_plan(first, second, third))
        panel = window.inicio_panel
        panel.update_plan_results(_result(
            _entry(first, "SUCCEEDED"),
            _entry(second, "SUCCEEDED"),
            _entry(third, "CANCELLED"),
        ))
        assert _row_states(window) == ["Publicada", "Publicada", "Cancelada"]
        assert window._exit_plan_mode() is True
        assert panel._home_mode == "HOME"
        replacement = _plan(
            _operation("new-1", "first.txt"),
            _operation("new-2", "second.txt"),
            _operation("new-3", "third.txt"),
            plan_id="plan-2",
            analysis_id="analysis-2",
        )
        window._enter_plan_mode(replacement)
        app.processEvents()
        assert _row_states(window) == ["Publicada", "Publicada", "Cancelada"]
    finally:
        _close(window, patcher, container)


def test_complete_execution_and_different_identity_isolation(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        first = _operation("op-1", "first.txt")
        second = _operation("op-2", "second.txt")
        window.show()
        app.processEvents()
        window._enter_plan_mode(_plan(first, second))
        panel = window.inicio_panel
        panel.update_plan_results(_result(
            _entry(first, "SUCCEEDED"),
            _entry(second, "SUCCEEDED"),
        ))
        assert _row_states(window) == ["Publicada", "Publicada"]
        panel.set_plan_finished(_result(
            _entry(first, "SUCCEEDED"),
            _entry(second, "SUCCEEDED"),
        ), "Plan completado")
        assert _row_states(window) == ["Publicada", "Publicada"]
        window._exit_plan_mode()
        other_operation = _operation("new-1", "first.txt")
        other_operation = PlannedOperationView(
            operation_id=other_operation.operation_id,
            kind="REPLACE_MODIFIED",
            relative_path=other_operation.relative_path,
            source_root_id=other_operation.source_root_id,
            destination_root_id=other_operation.destination_root_id,
            authorization_state="AUTHORIZED",
        )
        other_context = _plan(
            other_operation,
            _operation("new-2", "second.txt"),
            plan_id="plan-new",
            analysis_id="analysis-2",
        )
        window._enter_plan_mode(other_context)
        assert _row_states(window) == ["Autorizada", "Publicada"]
    finally:
        _close(window, patcher, container)


def test_cancel_signal_preserves_engine_operation_results(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        window.selection_ctrl.keys = set(window._engine_eligible_keys)
        window._sync_perspective_controls()
        window._prepare_engine_operations()
        app.processEvents()
        panel = window.inicio_panel
        panel.plan_select_button.click()
        panel.plan_authorize_button.click()
        app.processEvents()
        controller = window._engine_operations_controller
        plan = controller.plan

        class ControlledFacade:
            def __init__(self, real):
                self.real = real
                self.status = SimpleNamespace(
                    task_state=TaskState.RUNNING, message=""
                )
                self.result = None

            def __getattr__(self, name):
                return getattr(self.real, name)

            def start_operation(self, _command):
                return SimpleNamespace(operation_id="au01-execution")

            def get_operation_status(self, _operation_id):
                return self.status

            def cancel_operation(self, _operation_id):
                return SimpleNamespace(message="requested")

            def get_operation_result(self, _operation_id):
                return self.result

            def get_operation_plan(self, plan_id):
                return self.real.get_operation_plan(plan_id)

        facade = ControlledFacade(controller.facade)
        controller.facade = facade
        original_request = window._post_execution_refresh.request
        window._post_execution_refresh.request = lambda *args, **kwargs: True
        panel.plan_execute_button.click()
        app.processEvents()
        assert controller.is_executing
        panel.plan_exit_button.click()
        app.processEvents()
        facade.result = _result(
            _entry(plan.operations[0], "SUCCEEDED"),
            _entry(plan.operations[1], "CANCELLED"),
        )
        facade.status = SimpleNamespace(
            task_state=TaskState.CANCELLED, message="cancelled"
        )
        deadline = 300
        while controller.is_executing and deadline:
            QTest.qWait(10)
            deadline -= 1
        app.processEvents()
        assert _row_states(window) == ["Publicada", "Cancelada"]
        assert panel.mode_status_label.text().startswith("Ejecución cancelada")
        assert window._exit_plan_mode() is True
        window._post_execution_refresh.request = original_request
    finally:
        _close(window, patcher, container)


def test_sync_results_do_not_populate_plan_terminal_results(tmp_path):
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        window._on_sync_requested()
        app.processEvents()
        panel = window.inicio_panel
        operation_id = panel.list.item(0).data(CONTEXT_ID_ROLE)
        panel.update_sync_results(_result({
            "operation_id": operation_id,
            "relative_path": panel.list.item(0).text(),
            "kind": "COPY_NEW",
            "state": "SUCCEEDED",
        }))
        assert panel.list.item(0).data(CONTEXT_STATE_ROLE) == "Publicada"
        assert panel._plan_result_states == {}
        assert panel._plan_result_identities == {}
        assert window._exit_sync_mode() is True
    finally:
        _close(window, patcher, container)
