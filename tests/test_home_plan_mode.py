"""Integrated Plan mode in Home using the shared list and action bar."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from gipler.gui.home_modes import CONTEXT_STATE_ROLE

app = QApplication.instance() or QApplication([])


def _open_plan(window):
    window.selection_ctrl.keys = set(window._engine_eligible_keys)
    window._sync_perspective_controls()
    window._prepare_engine_operations()
    app.processEvents()
    return window.inicio_panel


def test_plan_mode_reuses_home_list_and_action_bar(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        app.processEvents()
        panel = window.inicio_panel
        home_list = panel.list
        _open_plan(window)
        assert window._plan_mode_active is True
        assert panel._home_mode == "PLAN"
        assert panel.list is home_list
        assert panel.repository_selector.isEnabled() is False
        assert panel.view_selector.isEnabled() is False
        assert panel.mode_action_bar.isVisible()
        assert panel.plan_mode_controls.isVisible()
        assert not panel.sync_mode_controls.isVisible()
        assert panel.plan_exit_button.text() == "Salir"
        assert panel.btn_select_all.text() == "Seleccionar todo"
        assert panel.btn_plan_authorize.text() == "Autorizar seleccionadas"
        assert panel.btn_deselect_all.text() == "Deseleccionar todo"
        assert not panel.btn_deselect_all.isVisible()
        assert panel.btn_plan_authorize.isVisible()
        plan_buttons = panel.plan_mode_controls.findChildren(QPushButton)
        assert [button.text() for button in plan_buttons] == [
            "Rechazar seleccionadas",
            "Ejecutar operaciones autorizadas",
            "Salir",
        ]
        assert panel.selection_tools.isVisible()
        assert window._operation_plan_dialog is None
        assert panel.mode_action_bar.width() == panel.list.width()
        bar = panel.mode_action_bar
        edge = panel.plan_exit_button.mapTo(
            bar, panel.plan_exit_button.rect().topRight()
        ).x()
        assert bar.width() - 14 <= edge <= bar.width() - 10
        assert panel.plan_reject_button.mapTo(bar, QPoint(0, 0)).x() > 12
        window.resize(window.width() + 60, window.height())
        app.processEvents()
        edge = panel.plan_exit_button.mapTo(
            bar, panel.plan_exit_button.rect().topRight()
        ).x()
        assert bar.width() - 14 <= edge <= bar.width() - 10
        assert panel.mode_action_bar.mapTo(window, panel.mode_action_bar.rect().topLeft()).x() == (
            panel.list.mapTo(window, panel.list.rect().topLeft()).x()
        )
        panel.list.setCurrentItem(panel.list.item(0))
        app.processEvents()
        assert "Acción:" in panel.file_info.text()
        assert "Sin autorización" in panel.file_info.text()
        assert "Pendiente de autorización" not in panel.file_info.text()
        # La etiqueta de modo no ocupa espacio en la barra operativa.
        assert not panel.mode_status_label.isVisible()
        panel.plan_exit_button.click()
        app.processEvents()
        assert window._plan_mode_active is False
        assert panel._home_mode == "HOME"
        assert panel.list is home_list
        assert panel.repository_selector.isEnabled() is True
        assert not panel.mode_action_bar.isVisible()
    finally:
        _close(window, patcher, container)


def test_sync_mode_anchors_operation_column_to_the_right():
    from PySide6.QtCore import QRect

    from gipler.gui.home_modes import ContextualItemDelegate

    delegate = ContextualItemDelegate()
    rect = QRect(0, 0, 709, 30)
    delegate.set_context_mode("SYNC")
    action_x, state_x = delegate.column_rects(rect)
    # La operación comparte el límite derecho de la fila...
    assert action_x + 108 - 1 == rect.right()
    # ...y el estado restante ya no reserva la columna de autorización:
    # se dibuja a la izquierda de la operación.
    assert state_x + 184 - 1 == action_x - 10 - 1

    delegate.set_context_mode("PLAN")
    action_x, state_x = delegate.column_rects(rect)
    # Distribución histórica intacta: estado al extremo y operación antes.
    assert state_x + 184 - 1 == rect.right() - 1
    assert action_x + 108 - 1 == state_x - 10 - 1


def test_plan_mode_opens_without_selection(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        app.processEvents()
        window.selection_ctrl.keys = set()
        window._sync_perspective_controls()
        assert window.btn_plan_operations.isEnabled()
        window._prepare_engine_operations()
        app.processEvents()
        assert window._plan_mode_active is True
        controller = window._engine_operations_controller
        assert controller.is_executing is False
        # Nada se autoriza ni se ejecuta al entrar.
        assert all(
            operation.authorization_state == "PENDING"
            for operation in window._plan_mode_view.operations
        )
    finally:
        _close(window, patcher, container)


def test_plan_select_and_deselect_update_the_model(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        panel = _open_plan(window)
        all_ids = set(panel._plan_items)
        assert all_ids

        # La verificación inicial está vacía: el toggle empieza ofreciendo seleccionar.
        assert panel._plan_selected_ids == set()
        assert panel.btn_select_all.text() == "Seleccionar todo"
        panel.btn_select_all.click()
        app.processEvents()
        assert panel._plan_selected_ids == all_ids
        assert panel.btn_select_all.text() == "Deseleccionar todo"
        panel.btn_select_all.click()
        app.processEvents()
        assert panel._plan_selected_ids == set()
        assert panel.btn_select_all.text() == "Seleccionar todo"
        assert all(
            item.checkState() == Qt.CheckState.Unchecked
            for item in panel._plan_items.values()
        )

        panel.btn_select_all.click()
        app.processEvents()
        assert panel._plan_selected_ids == all_ids
        assert panel.btn_select_all.text() == "Deseleccionar todo"
        assert all(
            item.checkState() == Qt.CheckState.Checked
            for item in panel._plan_items.values()
        )

        first = next(iter(panel._plan_items.values()))
        first.setCheckState(Qt.CheckState.Unchecked)
        app.processEvents()
        assert len(panel._plan_selected_ids) == len(all_ids) - 1
        assert panel.btn_select_all.text() == "Seleccionar todo"
        first.setCheckState(Qt.CheckState.Checked)
        app.processEvents()
        assert panel._plan_selected_ids == all_ids
    finally:
        _close(window, patcher, container)


def test_plan_selectors_change_actions_without_adding_rows(tmp_path):
    from gipler.gui.home_modes import CONTEXT_ACTION_ROLE
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        app.processEvents()
        panel = _open_plan(window)
        rows = [
            (str(operation.operation_id), operation.relative_path, str(operation.kind))
            for operation in panel._plan_view.operations
        ]
        # Una sola fila por archivo y sin acciones de pertenencia iniciales.
        paths = [path for _id, path, _kind in rows]
        assert len(paths) == len(set(paths))
        assert "INDETERMINATE" not in {kind for *_x, kind in rows}
        assert "EXCLUDE" not in {kind for *_x, kind in rows}
        assert "UNDECIDED" in {kind for *_x, kind in rows}
        copy_id = next(op_id for op_id, _path, kind in rows if kind == "COPY_NEW")
        pending_id = next(
            op_id for op_id, _path, kind in rows if kind == "UNDECIDED"
        )
        total = len(rows)

        def action(operation_id):
            return panel._plan_items[operation_id].data(CONTEXT_ACTION_ROLE)

        assert action(copy_id) == "Copiar"
        assert action(pending_id) == "Pendiente"

        # Indeterminar: cambia la acción de la MISMA fila, sin duplicarla.
        panel.btn_select_indeterminate.click()
        app.processEvents()
        assert set(panel._plan_selected_ids) == {copy_id}
        assert action(copy_id) == "Indeterminar"
        assert len(panel._plan_items) == total

        # Excluir: restablece la anterior y excluye las filas pendientes.
        panel.btn_select_exclude.click()
        app.processEvents()
        exclude_ids = {
            str(operation.operation_id)
            for operation in panel._plan_view.operations
            if str(operation.kind) == "EXCLUDE"
        }
        assert exclude_ids
        assert set(panel._plan_selected_ids) == exclude_ids
        assert action(copy_id) == "Copiar"
        assert action(pending_id) == "Excluir"
        assert len(panel._plan_items) == total

        # Volver a indeterminar restablece la selección de exclusión.
        panel.btn_select_indeterminate.click()
        app.processEvents()
        assert set(panel._plan_selected_ids) == {copy_id}
        assert action(copy_id) == "Indeterminar"
        assert action(pending_id) == "Pendiente"

        # El toggle no convierte acciones; deseleccionar restablece el original.
        panel.btn_select_all.click()
        app.processEvents()
        assert set(panel._plan_selected_ids) == panel._plan_eligible_ids()
        assert action(copy_id) == "Indeterminar"
        panel.btn_select_all.click()
        app.processEvents()
        assert panel._plan_selected_ids == set()
        assert action(copy_id) == "Copiar"

        # Disponibilidad independiente por tipo.
        saved = {
            op_id: panel._plan_items[op_id] for op_id in exclude_ids
            if op_id in panel._plan_items
        }
        for operation_id in saved:
            panel._plan_items.pop(operation_id, None)
        panel._refresh_plan_controls()
        assert not panel.btn_select_exclude.isEnabled()
        assert panel.btn_select_indeterminate.isEnabled()
        panel._plan_items.update(saved)
        panel._refresh_plan_controls()
    finally:
        _close(window, patcher, container)


def test_plan_mode_starts_unchecked_with_all_operations(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        app.processEvents()
        keys = sorted(window._engine_eligible_keys)
        assert len(keys) >= 2
        # Un clic/estado previo no influye en el contenido ni en la verificación.
        window.selection_ctrl.keys = {keys[0]}
        window._sync_perspective_controls()
        window._prepare_engine_operations()
        app.processEvents()
        panel = window.inicio_panel
        assert panel._home_mode == "PLAN"
        assert panel._plan_selected_ids == set()
        assert panel.plan_selected_ids() == ()
        assert all(
            item.checkState() == Qt.CheckState.Unchecked
            for item in panel._plan_items.values()
        )
        assert len(panel._plan_items) >= len(keys)
        # El usuario marca explícitamente lo que quiere autorizar.
        panel.set_plan_items_checked(True)
        assert len(panel.plan_selected_ids()) == len(panel._plan_items)
    finally:
        _close(window, patcher, container)


def test_plan_selection_authorization_and_execution_are_separate(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        panel = _open_plan(window)
        controller = window._engine_operations_controller
        panel.plan_select_button.click()
        app.processEvents()
        selected = panel.plan_selected_ids()
        assert set(selected) == set(panel._plan_items)
        kinds = {
            operation.operation_id: str(operation.kind)
            for operation in panel._plan_view.operations
        }
        plan = controller.plan
        assert all(
            operation.authorization_state == "PENDING"
            for operation in plan.operations
        )
        panel.plan_authorize_button.click()
        app.processEvents()
        assert panel.plan_execute_button.isEnabled() is True
        assert all(
            operation.authorization_state == "AUTHORIZED"
            for operation in controller.plan.operations
            if str(operation.kind) != "UNDECIDED"
        )
        # Lo pendiente de decisión no se autoriza.
        assert any(
            str(operation.kind) == "UNDECIDED"
            and operation.authorization_state == "PENDING"
            for operation in controller.plan.operations
        )
        panel.plan_execute_button.click()
        app.processEvents()
        deadline = 0
        while deadline < 200 and (
            window._engine_busy
            or window._post_execution_refresh.pending
            or controller.is_executing
        ):
            QTest.qWait(50)
            deadline += 1
        app.processEvents()
        states_by_kind: dict[str, set[str]] = {}
        for operation_id, kind in kinds.items():
            states_by_kind.setdefault(kind, set()).add(
                str(panel._plan_items[operation_id].data(CONTEXT_STATE_ROLE))
            )
        assert states_by_kind["UNDECIDED"] == {"Bloqueada"}
        assert states_by_kind["COPY_NEW"] == {"Publicada"}
        assert "Plan completado" in panel.mode_status_label.text()
        assert window._exit_plan_mode() is True
        assert window.inicio_panel._home_mode == "HOME"
        assert panel.btn_select_all.text() == "Seleccionar todo"
        assert panel.btn_deselect_all.text() == "Deseleccionar todo"
        assert not panel.btn_plan_authorize.isVisible()
    finally:
        _close(window, patcher, container)


def test_plan_and_sync_modes_are_mutually_exclusive(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        window.selection_ctrl.keys = set(window._engine_eligible_keys)
        window._sync_perspective_controls()
        window._prepare_engine_operations()
        app.processEvents()
        assert window._plan_mode_active is True
        plan_view = window._plan_mode_view
        window._on_sync_requested()
        app.processEvents()
        assert window._sync_mode_active is False
        assert window._plan_mode_active is True
        assert window._plan_mode_view is plan_view
        assert window.inicio_panel._home_mode == "PLAN"
        assert window._exit_plan_mode() is True
        window._on_sync_requested()
        app.processEvents()
        assert window._sync_mode_active is True
        assert window._plan_mode_active is False
        assert window.inicio_panel._home_mode == "SYNC"
        window._prepare_engine_operations()
        app.processEvents()
        assert window._sync_mode_active is True
        assert window._plan_mode_active is False
        assert window.inicio_panel._home_mode == "SYNC"
    finally:
        _close(window, patcher, container)


def test_sync_and_plan_offer_cancellation_during_execution(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        window._on_sync_requested()
        app.processEvents()
        panel = window.inicio_panel
        panel.set_sync_running(True)
        app.processEvents()
        assert panel.sync_exit_button.text() == "Cancelar ejecución"
        assert panel.sync_exit_button.isEnabled()
        assert not panel.sync_authorize_button.isEnabled()
        assert not panel.btn_select_all.isEnabled()
        assert panel.mode_action_bar.height() == 50
        class _FakeController:
            is_executing = True
            def __init__(self):
                self.calls = 0
            def cancel_execution(self):
                self.calls += 1
                return object()
            def clear_plan(self):
                pass
            def set_context(self, *_args):
                pass
        real_controller = window._engine_operations_controller
        fake = _FakeController()
        window._engine_operations_controller = fake
        assert window._leave_operation_mode_for_navigation() is False
        assert fake.calls == 0
        assert window._exit_sync_mode() is False
        assert fake.calls == 1
        assert window._sync_mode_active is True
        assert panel.mode_status_label.text().startswith("Cancelación solicitada")
        assert panel.sync_exit_button.text() == "Cancelando…"
        assert not panel.sync_exit_button.isEnabled()
        fake.is_executing = False
        assert window._exit_sync_mode() is True
        assert window._sync_mode_active is False
        window._engine_operations_controller = real_controller

        window.selection_ctrl.keys = set(window._engine_eligible_keys)
        window._sync_perspective_controls()
        window._prepare_engine_operations()
        app.processEvents()
        panel = window.inicio_panel
        panel.set_plan_running(True)
        app.processEvents()
        assert panel.plan_exit_button.text() == "Cancelar ejecución"
        assert panel.plan_exit_button.isEnabled()
        assert not panel.plan_select_button.isEnabled()
        assert not panel.plan_reject_button.isEnabled()
        assert not panel.plan_execute_button.isEnabled()
        assert not panel.btn_select_all.isEnabled()
        assert panel.mode_action_bar.height() == 50
        fake = _FakeController()
        window._engine_operations_controller = fake
        assert window._leave_operation_mode_for_navigation() is False
        assert fake.calls == 0
        assert window._exit_plan_mode() is False
        assert fake.calls == 1
        assert window._plan_mode_active is True
        assert panel.mode_status_label.text().startswith("Cancelación solicitada")
        assert panel.plan_exit_button.text() == "Cancelando…"
        assert not panel.plan_exit_button.isEnabled()
        fake.is_executing = False
        assert window._exit_plan_mode() is True
        assert window._plan_mode_active is False
        window._engine_operations_controller = real_controller
    finally:
        _close(window, patcher, container)
