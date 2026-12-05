"""Integrated Plan mode in Home using the shared list and action bar."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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
        assert panel.btn_select_all.text() == "Seleccionar autorizables"
        assert panel.btn_plan_authorize.text() == "Autorizar seleccionadas"
        assert panel.btn_deselect_all.text() == "Deseleccionar"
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
        assert panel.mode_action_bar.mapTo(window, panel.mode_action_bar.rect().topLeft()).x() == (
            panel.list.mapTo(window, panel.list.rect().topLeft()).x()
        )
        panel.list.setCurrentItem(panel.list.item(0))
        app.processEvents()
        assert "Acción:" in panel.file_info.text()
        assert "Pendiente de autorización" in panel.file_info.text()
        panel.plan_exit_button.click()
        app.processEvents()
        assert window._plan_mode_active is False
        assert panel._home_mode == "HOME"
        assert panel.list is home_list
        assert panel.repository_selector.isEnabled() is True
        assert not panel.mode_action_bar.isVisible()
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
        assert len(selected) == 2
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
        assert all(
            panel.list.item(index).data(CONTEXT_STATE_ROLE) == "Publicada"
            for index in range(panel.list.count())
        )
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
