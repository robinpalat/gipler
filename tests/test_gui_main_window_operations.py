"""GiplerWindow integration tests for the new Operations flow."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from gipler.gui.home_modes import CONTEXT_STATE_ROLE
from gipler.report import Row
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from .engine_workspace_bootstrap import (
    EngineReferenceSpec,
    EngineWorkspaceSpec,
    ensure_engine_workspace,
)
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    PreparePlan,
    ReferenceDraft,
    StartAnalysis,
)
from gipler_engine.contracts.read_models import (
    AnalysisResultView,
    OperationPlanView,
    OperationResultView,
    PlannedOperationView,
)
from gipler_engine.contracts.results import (
    Freshness,
    OperationState,
    ShutdownReport,
    TaskState,
    Validity,
)
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository
from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _fake_container():
    return SimpleNamespace(
        facade=SimpleNamespace(
            shutdown=Mock(return_value=ShutdownReport(clean=True))
        ),
        shutdown=Mock(),
    )


def _operation(operation_id: str = "op-1", path: str = "new.txt") -> PlannedOperationView:
    return PlannedOperationView(
        operation_id=operation_id,
        kind="COPY_NEW",
        relative_path=path,
        source_root_id="master",
        destination_root_id="principal",
        authorization_state="PENDING",
    )


def _plan(workspace_id: str = "ws-engine", reference_id: str = "principal",
          analysis_id: str = "analysis-1") -> OperationPlanView:
    return OperationPlanView(
        plan_id="plan-1",
        workspace_id=workspace_id,
        reference_id=reference_id,
        analysis_id=analysis_id,
        revision_id="revision-1",
        rules_revision_id="rules-1",
        operations=(_operation(),),
        pending_count=1,
    )


class FakeOperationsFacade:
    def __init__(self, plan: OperationPlanView | None = None):
        self.plan = plan or _plan()
        self.commands = []

    def prepare_operation_plan(self, command: PreparePlan):
        self.commands.append(command)
        return self.plan

    def get_operation_plan(self, plan_id: str):
        return self.plan


def _analysis_result(workspace_id: str = "ws-engine", reference_id: str = "principal",
                     analysis_id: str = "analysis-1") -> AnalysisResultView:
    return AnalysisResultView(
        analysis_id=analysis_id,
        reference_id=reference_id,
        revision_id="revision-1",
        validity=Validity.COMPLETE,
        freshness=Freshness.CURRENT,
        workspace_id=workspace_id,
    )


def _select_fake(window, path: str = "a.txt") -> None:
    key = ("principal", path)
    window._engine_eligible_keys = {key}
    window.selection_ctrl.keys = {key}
    window._sync_perspective_controls()


def _window(tmp_path: Path):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[
            {"id": "principal", "name": "Principal", "files": {}},
            {"id": "addons", "name": "Addons", "files": {}},
        ],
    )
    return window, patcher


def test_operations_entry_point_is_available_only_with_engine(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        assert window.btn_plan_operations.isEnabled() is False
        window.btn_plan_operations.click()
        assert window._operation_plan_dialog is None
    finally:
        patcher.stop()
        window.close()


def test_prepare_requires_a_current_new_analysis(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        window.engine_facade = FakeOperationsFacade()
        window._setup_engine_analysis()
        assert window.btn_plan_operations.isEnabled() is False
        _select_fake(window)
        assert window.btn_plan_operations.isEnabled() is True
        window.btn_plan_operations.click()
        assert window._operation_plan_dialog is None
        assert "análisis nuevo" in window.status.currentMessage().lower()
    finally:
        patcher.stop()
        window.close()


def test_prepare_uses_current_context_and_enters_home_plan_mode(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        facade = FakeOperationsFacade()
        window.engine_facade = facade
        window._setup_engine_analysis()
        window._engine_result = _analysis_result()
        window._destination = "principal"
        _select_fake(window)
        window.btn_plan_operations.click()
        assert facade.commands
        command = facade.commands[0]
        assert command.workspace_id == "ws-engine"
        assert command.reference_id == "principal"
        assert command.analysis_id == "analysis-1"
        assert window._plan_mode_active is True
        assert window.inicio_panel._home_mode == "PLAN"
        assert window._operation_plan_dialog is None
        assert window._plan_mode_view is not None
        assert window._plan_mode_view.plan_id == "plan-1"
        assert window._engine_operations_controller.plan_id == "plan-1"
        assert window._engine_operations_controller.workspace_id == "ws-engine"
        assert window._engine_operations_controller.reference_id == "principal"
        assert window._engine_operations_controller.analysis_id == "analysis-1"
    finally:
        patcher.stop()
        window.close()


def test_reference_change_invalidates_home_plan_mode(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        window.engine_facade = FakeOperationsFacade()
        window._setup_engine_analysis()
        window._engine_result = _analysis_result()
        window._destination = "principal"
        _select_fake(window)
        window._prepare_engine_operations()
        assert window._plan_mode_active is True
        assert window.inicio_panel._home_mode == "PLAN"
        assert window._operation_plan_dialog is None
        assert window._plan_mode_view is not None

        window.set_destination("addons")

        assert window._plan_mode_active is False
        assert window.inicio_panel._home_mode == "HOME"
        assert window._operation_plan_dialog is None
        assert window._plan_mode_view is None
        assert window._engine_operations_controller.plan is None
        assert window._engine_result is None
    finally:
        patcher.stop()
        window.close()


def test_workspace_context_change_invalidates_plan_mode(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        window.engine_facade = FakeOperationsFacade()
        window._setup_engine_analysis()
        window._engine_result = _analysis_result()
        _select_fake(window)
        window._prepare_engine_operations()
        assert window._plan_mode_active is True
        assert window.inicio_panel._home_mode == "PLAN"
        assert window._operation_plan_dialog is None

        window._apply_workspace_context(window.profile, window.profile_analysis)

        assert window._plan_mode_active is False
        assert window.inicio_panel._home_mode == "HOME"
        assert window._operation_plan_dialog is None
        assert window._engine_result is None
    finally:
        patcher.stop()
        window.close()


def test_legacy_copy_buttons_keep_their_meaning(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        assert window.btn_safe.text() == "Seleccionar seguras visibles"
        assert window.btn_sync.text() == "Sincronizar"
        assert window.btn_execute.text().startswith("Ejecutar copia")
        assert window.btn_plan_operations.text() == "Planificar operaciones…"
        assert window.btn_execute is not window.btn_plan_operations
        assert window.btn_sync.isHidden()
        assert window.btn_plan_operations.isHidden()
        assert not window.btn_safe.isHidden()
        assert not window.btn_execute.isHidden()
    finally:
        patcher.stop()
        window.close()


def test_real_engine_plan_mode_flow_from_main_window(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "new.txt").write_text("new", encoding="utf-8")
        config = tmp_path / "engine-config"
        ensure_engine_workspace(str(config), EngineWorkspaceSpec(
            "ws-engine", "WS", str(master),
            (EngineReferenceSpec(
                "principal", "Principal", str(reference),
                sync_destination=str(reference),
            ),),
        ))
        container = build_engine(
            str(config), str(tmp_path / "engine-evidence.sqlite"), "ws-engine"
        )
        # Keep this GUI integration test synchronous; async execution is covered
        # separately by the controller and engine execution suites.
        container.facade.executor = None
        handle = container.facade.start_analysis(StartAnalysis(
            "ws-engine", ("principal",)
        ))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {TaskState.COMPLETED, TaskState.PARTIAL,
                                TaskState.FAILED, TaskState.CANCELLED}:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        window.engine_facade = container.facade
        window._setup_engine_analysis()
        window._engine_result = result
        window._destination = "principal"
        window._engine_destination_ready = lambda _reference_id: True
        window._refresh_engine_eligibility()
        assert ("principal", "new.txt") in window._engine_eligible_keys
        window.selection_ctrl.keys = {("principal", "new.txt")}
        window._sync_perspective_controls()

        window._prepare_engine_operations()

        panel = window.inicio_panel
        controller = window._engine_operations_controller
        assert window._plan_mode_active is True
        assert panel._home_mode == "PLAN"
        assert window._operation_plan_dialog is None
        plan = window._plan_mode_view
        assert plan is not None
        assert len(plan.operations) == 1

        operation_id = plan.operations[0].operation_id
        assert controller.authorize_operation(operation_id) is not None
        window._execute_plan_authorized()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and controller.execution_result is None:
            QTest.qWait(20)
        app.processEvents()
        assert controller.execution_result is not None
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        states = {
            panel.list.item(index).data(CONTEXT_STATE_ROLE)
            for index in range(panel.list.count())
        }
        assert "Publicada" in states
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


# -- facade lifecycle --------------------------------------------------


def test_activate_engine_container_replaces_controllers_and_facade(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        first = _fake_container()
        second = _fake_container()
        window._activate_engine_container(first)
        assert window._engine_container is first
        assert window.engine_facade is first.facade
        assert window._engine_controller is not None
        assert window._engine_operations_controller is not None
        old_analysis = window._engine_controller
        old_operations = window._engine_operations_controller
        window._activate_engine_container(second)
        assert window._engine_container is second
        assert window.engine_facade is second.facade
        assert window._engine_controller is not old_analysis
        assert window._engine_operations_controller is not old_operations
        assert window.btn_plan_operations.isEnabled() is False
    finally:
        patcher.stop()
        window.close()


def test_switch_workspace_activates_new_facade_and_shuts_old_container(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_container = _fake_container()
    new_profile = replace(
        window.profile, id="second-workspace", name="Second Workspace"
    )
    old_controller = None
    try:
        window._activate_engine_container(old_container)
        old_controller = window._engine_controller
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch("gipler.gui.main_window._build_engine_container",
                   return_value=new_container):
            assert window._switch_workspace(new_profile.id) is True
        assert window.profile.id == new_profile.id
        assert window._engine_container is new_container
        assert window.engine_facade is new_container.facade
        assert window._engine_controller is not old_controller
        assert window._engine_result is None
        old_container.facade.shutdown.assert_called_once()
    finally:
        patcher.stop()
        window.close()


def test_switch_workspace_build_failure_keeps_old_workspace_and_engine(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_profile = replace(
        window.profile, id="failed-workspace", name="Failed Workspace"
    )
    try:
        window._activate_engine_container(old_container)
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch("gipler.gui.main_window._build_engine_container",
                   side_effect=RuntimeError("engine bootstrap failed")), \
             patch("PySide6.QtWidgets.QMessageBox.warning", return_value=None):
            assert window._switch_workspace(new_profile.id) is False
        assert window.profile.id != new_profile.id
        assert window._engine_container is old_container
        assert window.engine_facade is old_container.facade
        old_container.facade.shutdown.assert_not_called()
    finally:
        patcher.stop()
        window.close()


def test_switch_workspace_discards_old_analysis_result_and_plan(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_container = _fake_container()
    new_profile = replace(
        window.profile, id="third-workspace", name="Third Workspace"
    )
    try:
        window._activate_engine_container(old_container)
        window._engine_result = _analysis_result()
        window._engine_operations_controller.set_context(
            "ws-engine", "principal", "analysis-1", "revision-1"
        )
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch("gipler.gui.main_window._build_engine_container",
                   return_value=new_container):
            assert window._switch_workspace(new_profile.id) is True
        assert window._engine_result is None
        assert window._engine_operations_controller.plan is None
        assert window._operation_plan_dialog is None
    finally:
        patcher.stop()
        window.close()


def test_switch_workspace_save_failure_restores_old_facade(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_container = _fake_container()
    new_profile = replace(
        window.profile, id="unsaved-workspace", name="Unsaved Workspace"
    )
    try:
        window._activate_engine_container(old_container)
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id",
                   side_effect=OSError("cannot persist active workspace")), \
             patch("gipler.gui.main_window._build_engine_container",
                   return_value=new_container), \
             patch("PySide6.QtWidgets.QMessageBox.critical", return_value=None):
            assert window._switch_workspace(new_profile.id) is False
        assert window.profile.id != new_profile.id
        assert window._engine_container is old_container
        assert window.engine_facade is old_container.facade
        assert window._engine_controller is not None
        old_container.facade.shutdown.assert_not_called()
        new_container.facade.shutdown.assert_called_once()
    finally:
        patcher.stop()
        window.close()


def test_stale_engine_controller_cannot_update_new_context(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    container = _fake_container()
    try:
        window._activate_engine_container(container)
        stale_source = object()
        stale_result = SimpleNamespace(
            workspace_id=window.profile.id,
            reference_id=window._destination,
            analysis_id="stale-analysis",
            revision_id="stale-revision",
            entries=(),
            validity=None,
            freshness=None,
        )
        window._engine_busy = True
        window._on_engine_result(stale_result, stale_source)
        assert window._engine_result is None
        assert window._engine_busy is True
        window._on_engine_failed("stale failure", stale_source)
        assert window._engine_busy is True
        window._on_engine_cancelled(None, stale_source)
        assert window._engine_busy is True
    finally:
        patcher.stop()
        window.close()


def test_close_uses_facade_shutdown_and_blocks_on_pending(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    container = _fake_container()
    try:
        container.facade.shutdown.return_value = ShutdownReport(
            clean=False,
            pending_tasks=("psr-acceptance-1",),
            message="shutdown pending",
        )
        window._activate_engine_container(container)
        window.show()
        QTest.qWait(20)
        assert window.close() is False
        assert window.isVisible()
        assert window._engine_container is container
        assert "no terminó de cerrarse" in window.status.currentMessage()
        container.facade.shutdown.assert_called()
        container.shutdown.assert_not_called()

        container.facade.shutdown.return_value = ShutdownReport(clean=True)
        assert window.close() is True
        assert window._engine_container is container
        assert container.facade.shutdown.call_count >= 2
        container.shutdown.assert_not_called()
    finally:
        patcher.stop()
        window.close()


def test_workspace_transition_retains_pending_old_container(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_container = _fake_container()
    new_profile = replace(
        window.profile, id="pending-workspace", name="Pending Workspace"
    )
    try:
        old_container.facade.shutdown.return_value = ShutdownReport(
            clean=False,
            pending_tasks=("old-task",),
            message="old shutdown pending",
        )
        window._activate_engine_container(old_container)
        window.show()
        QTest.qWait(20)
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch("gipler.gui.main_window._build_engine_container",
                   return_value=new_container):
            assert window._switch_workspace(new_profile.id) is True
        assert window._engine_container is new_container
        assert any(
            item is old_container for item in window._pending_shutdown_containers
        )
        assert "no terminó de cerrarse" in window.status.currentMessage()
        old_container.facade.shutdown.assert_called()
        old_container.shutdown.assert_not_called()

        assert window.close() is False
        assert window.isVisible()
        old_container.facade.shutdown.return_value = ShutdownReport(clean=True)
        assert window.close() is True
        assert not window._pending_shutdown_containers
        old_container.shutdown.assert_not_called()
        new_container.shutdown.assert_not_called()
    finally:
        patcher.stop()
        window.close()


def test_workspace_cleanup_pending_is_retained(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    old_container = _fake_container()
    new_container = _fake_container()
    new_container.facade.shutdown.return_value = ShutdownReport(
        clean=False,
        pending_tasks=("new-task",),
        message="new shutdown pending",
    )
    new_profile = replace(
        window.profile, id="cleanup-pending", name="Cleanup Pending"
    )
    try:
        window._activate_engine_container(old_container)
        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch("gipler.gui.main_window._build_engine_container",
                   return_value=new_container), \
             patch.object(
                 window,
                 "_navigate_page_key",
                 side_effect=RuntimeError("cannot navigate"),
             ), \
             patch("PySide6.QtWidgets.QMessageBox.critical", return_value=None):
            assert window._switch_workspace(new_profile.id) is False
        assert window._engine_container is old_container
        assert any(
            item is new_container for item in window._pending_shutdown_containers
        )
        new_container.facade.shutdown.assert_called()
        new_container.shutdown.assert_not_called()
    finally:
        patcher.stop()
        window.close()


def test_gui_production_has_no_direct_container_shutdown_call() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "gipler" / "gui" / "main_window.py"
    ).read_text(encoding="utf-8")
    assert "engine_container.shutdown(" not in source
    assert "new_container.shutdown(" not in source
    assert "old_container.shutdown(" not in source


def test_main_window_operation_result_status_distinguishes_outcomes(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        window._on_engine_operation_result(OperationResultView(
            operation_id="execution-1",
            results=({
                "operation_id": "op-1",
                "state": "BLOCKED",
                "published": False,
            },),
        ))
        assert "bloqueada antes de publicar" in window.status.currentMessage()

        window._on_engine_operation_result(OperationResultView(
            operation_id="execution-2",
            results=(
                {"operation_id": "op-1", "state": "SUCCEEDED", "published": True},
                {"operation_id": "op-2", "state": "CANCELLED", "published": False},
            ),
        ))
        assert "Ejecución parcial" in window.status.currentMessage()

        window._on_engine_operation_result(OperationResultView(
            operation_id="execution-3",
            results=({
                "operation_id": "op-1",
                "state": "RECONCILIATION_REQUIRED",
                "published": True,
                "reconciliation_required": True,
            },),
        ))
        assert "Reconciliación pendiente" in window.status.currentMessage()
        assert "No repita automáticamente" in window.status.currentMessage()
    finally:
        patcher.stop()
        window.close()

def test_switch_workspace_shows_progress_without_blocking_events(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    new_profile = replace(
        window.profile, id="progress-workspace", name="Progress Workspace"
    )
    observed: dict[str, object] = {}
    try:
        def slow_build(_profile, *_args):
            time.sleep(0.2)
            return None

        def inspect() -> None:
            observed.update(
                active=window._workspace_switch_active,
                status=window.status.currentMessage(),
                busy=not window.inicio_panel.busy_widget.isHidden(),
                workspace_enabled=window.workspace_button.isEnabled(),
            )

        with patch("gipler.profile.load_profile", return_value=new_profile), \
             patch("gipler.profile.set_last_profile_id", return_value=None), \
             patch(
                 "gipler.gui.main_window._build_engine_container",
                 side_effect=slow_build,
             ), \
             patch.object(QMessageBox, "warning", return_value=None), \
             patch.object(QMessageBox, "critical", return_value=None):
            QTimer.singleShot(30, inspect)
            assert window._switch_workspace(new_profile.id) is True
        assert observed["active"] is True
        assert observed["status"] == "Cambiando espacio de trabajo…"
        assert observed["busy"] is True
        assert observed["workspace_enabled"] is False
        assert window._workspace_switch_active is False
        assert window.profile.id == new_profile.id
    finally:
        patcher.stop()
        window.close()
