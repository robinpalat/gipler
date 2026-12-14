"""Acceptance-oriented tests for the vertical operation-plan review UI."""
from __future__ import annotations

import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gipler.gui.engine_operations import EngineOperationsController
from gipler.gui.operation_plan_dialog import OperationPlanDialog
from tests.test_gui_operation_plan_dialog import _operation, _plan

app = QApplication.instance() or QApplication([])


class _BatchFacade:
    def __init__(self, plan):
        self.plan = plan
        self.batch_entries = []

    def prepare_operation_plan(self, _command):
        return self.plan

    def get_operation_plan(self, _plan_id):
        return self.plan

    def authorize_plan(self, command):
        self.batch_entries.append(tuple(command.entries))
        selected = set(command.entries)
        self.plan = replace(
            self.plan,
            operations=tuple(
                replace(operation, authorization_state="AUTHORIZED")
                if operation.operation_id in selected else operation
                for operation in self.plan.operations
            ),
            pending_count=sum(
                operation.authorization_state == "PENDING"
                and operation.operation_id not in selected
                for operation in self.plan.operations
            ),
            authorized_count=sum(
                operation.authorization_state == "AUTHORIZED"
                or operation.operation_id in selected
                for operation in self.plan.operations
            ),
        )
        return object()

    def authorize_operation(self, _command):
        raise AssertionError("batch tests must not use individual authorization")

    def reject_operation(self, _command):
        raise AssertionError("batch tests must not reject")


def _dialog_with_controller():
    plan = _plan((
        _operation("op-copy", "src/deep/long/path/very-long-name.txt"),
        _operation("op-update", "config/app.ini", kind="REPLACE_MODIFIED",
                   destination_hash="old"),
        _operation("op-blocked", "blocked.txt", blockers=("destination changed",)),
    ))
    facade = _BatchFacade(plan)
    controller = EngineOperationsController(facade)
    controller.set_context("workspace-1", "reference-1", "analysis-1", "revision-1")
    assert controller.prepare_plan() is not None
    return OperationPlanDialog(controller.plan, controller), controller, facade


def test_vertical_plan_has_no_horizontal_scroll_and_fixed_controls():
    dialog, _controller, _facade = _dialog_with_controller()
    try:
        for width, height in ((1240, 560), (1024, 700), (900, 600), (800, 600)):
            dialog.resize(width, height)
            dialog.show()
            app.processEvents()
            assert dialog.scroll.horizontalScrollBar().maximum() == 0
            assert not hasattr(dialog, "table")
            assert dialog.authorize_selected_btn.isVisible()
            assert dialog.execute_btn.isVisible()
            assert dialog.action_buttons(0) is not None
            assert dialog._rows["op-copy"].path_label.toolTip() == (
                "src/deep/long/path/very-long-name.txt"
            )
    finally:
        dialog.close()


def test_selecting_compatible_operations_does_not_authorize_or_execute():
    dialog, controller, _facade = _dialog_with_controller()
    try:
        dialog.show()
        app.processEvents()
        dialog.select_compatible_btn.click()
        app.processEvents()
        assert dialog._selected_ids == {"op-copy", "op-update"}
        assert "op-blocked" not in dialog._selected_ids
        assert "Seleccionadas: 2" in dialog.selection_label.text()
        assert "Autorizables seleccionadas: 2" in dialog.selection_label.text()
        # Selection is only selection: the engine plan is untouched.
        by_id = {op.operation_id: op for op in controller.plan.operations}
        assert by_id["op-copy"].authorization_state == "PENDING"
        assert by_id["op-update"].authorization_state == "PENDING"
    finally:
        dialog.close()


def test_batch_authorization_excludes_blocked_and_informs_result():
    dialog, _controller, facade = _dialog_with_controller()
    try:
        dialog.show()
        app.processEvents()
        dialog.select_compatible_btn.click()
        dialog.authorize_selected_btn.click()
        app.processEvents()
        assert facade.batch_entries == [("op-copy", "op-update")]
        assert dialog.cell_text(0, 2) == "Autorizada (no ejecutada)"
        assert dialog.cell_text(1, 2) == "Autorizada (no ejecutada)"
        assert "BLOQUEADA" not in dialog.cell_text(2, 2)
        assert dialog.cell_text(2, 6).startswith("BLOQUEADA")
        assert "Autorizadas 2" in dialog.status_label.text()
        assert "Excluidas: 0" not in dialog.status_label.text()
        assert dialog.execute_btn.isEnabled() is True
    finally:
        dialog.close()


def test_batch_informs_excluded_selected_operations():
    dialog, controller, facade = _dialog_with_controller()
    try:
        dialog.show()
        app.processEvents()
        # Select one compatible and one blocked explicitly.
        dialog._on_selection_changed("op-copy", True)
        dialog._on_selection_changed("op-blocked", True)
        dialog._rows["op-copy"].set_selected(True)
        dialog._rows["op-blocked"].set_selected(True)
        dialog.authorize_selected_btn.click()
        app.processEvents()
        assert facade.batch_entries == [("op-copy",)]
        assert "Excluidas: 1" in dialog.status_label.text()
        assert dialog.cell_text(0, 2) == "Autorizada (no ejecutada)"
        assert dialog.cell_text(2, 6).startswith("BLOQUEADA")
    finally:
        dialog.close()


def test_technical_detail_is_associated_with_operation_and_collapsed_by_default():
    dialog, _controller, _facade = _dialog_with_controller()
    try:
        dialog.show()
        app.processEvents()
        row = dialog._rows["op-copy"]
        assert row.detail_frame.isHidden()
        row.detail_button.click()
        app.processEvents()
        assert row.detail_frame.isVisible()
        assert "ID de operación: op-copy" in row.technical_label.text()
        assert "Hash origen" in row.technical_label.text()
        row.detail_button.click()
        app.processEvents()
        assert row.detail_frame.isHidden()
    finally:
        dialog.close()
