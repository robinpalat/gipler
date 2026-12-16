"""Phase 2: simplified synchronization proposal, batch authorization and refresh."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from gipler.gui.engine_operations import EngineOperationsController
from gipler.gui.post_execution_refresh import PostExecutionRefreshCoordinator
from gipler.gui.sync_flow import SyncPreparation, SyncProposal
from gipler.gui.sync_review_dialog import SyncReviewDialog
from gipler_engine.contracts.commands import AuthorizePlan

app = QApplication.instance() or QApplication([])


def _operation(operation_id, path, kind, execution_class, blockers=()):
    return SimpleNamespace(
        operation_id=operation_id,
        relative_path=path,
        kind=kind,
        execution_class=execution_class,
        blockers=tuple(blockers),
        authorization_state="PENDING",
    )


def _plan(*operations):
    return SimpleNamespace(
        plan_id="plan-sync",
        workspace_id="ws",
        reference_id="principal",
        analysis_id="analysis",
        revision_id="revision",
        operations=tuple(operations),
        blockers=(),
    )


class _PreparationController:
    def __init__(self, plan):
        self.plan = plan
        self.context = None
        self.selection = None
        self.direction = None

    def set_context(self, workspace_id, reference_id, analysis_id, revision_id=""):
        self.context = (workspace_id, reference_id, analysis_id, revision_id)
        return True

    def prepare_plan(self, selection=(), direction="MASTER_TO_REFERENCE"):
        self.selection = tuple(selection)
        self.direction = direction
        return self.plan


def _entry(path, comparison="ONLY_MASTER", availability="AVAILABLE"):
    return SimpleNamespace(
        relative_path=path,
        comparison=comparison,
        availability=availability,
    )


def _proposal(entries=None, exclusions=()):
    if entries is None:
        entries = (
            SimpleNamespace(
                operation_id="op-copy",
                relative_path="new.txt",
                kind="COPY_NEW",
                execution_class="SAFE",
                blockers=(),
                authorization_state="PENDING",
                batch_eligible=True,
                action_code="copy",
            ),
            SimpleNamespace(
                operation_id="op-update",
                relative_path="changed.txt",
                kind="REPLACE_MODIFIED",
                execution_class="REQUIRES_AUTHORIZATION",
                blockers=(),
                authorization_state="PENDING",
                batch_eligible=True,
                action_code="update",
            ),
            SimpleNamespace(
                operation_id="op-blocked",
                relative_path="blocked.txt",
                kind="COPY_NEW",
                execution_class="BLOCKED",
                blockers=("destination changed",),
                authorization_state="PENDING",
                batch_eligible=False,
                action_code="copy",
            ),
        )
    return SyncProposal(
        plan=_plan(),
        reference_name="Principal",
        entries=tuple(entries),
        exclusions=tuple(
            SimpleNamespace(relative_path=path, reason=reason)
            for path, reason in exclusions
        ),
    )


class _DialogController(QObject):
    execution_started = Signal(object)
    execution_status_changed = Signal(object)
    operation_result_updated = Signal(object)
    execution_finished = Signal(object)
    execution_failed = Signal(str)
    execution_cancelled = Signal(object)
    execution_cancelling = Signal(object)
    failed = Signal(str)
    invalidated = Signal(str)

    def __init__(self):
        super().__init__()
        self.authorized = None
        self.started = 0

    def authorize_plan(self, operation_ids):
        self.authorized = tuple(operation_ids)
        return object()

    def start_execution(self):
        self.started += 1
        return object()

    def cancel_execution(self):
        return object()


class _FakeFacade:
    def __init__(self, plan):
        self.plan = plan
        self.command = None
        self.calls = 0

    def authorize_plan(self, command):
        self.command = command
        self.calls += 1
        return object()

    def get_operation_plan(self, _plan_id):
        return self.plan


def test_preparation_uses_engine_classes_and_exposes_exclusions():
    plan = _plan(
        _operation("op-copy", "new.txt", "COPY_NEW", "SAFE"),
        _operation("op-update", "changed.txt", "REPLACE_MODIFIED", "REQUIRES_AUTHORIZATION"),
        _operation("op-delete", "remove.txt", "DELETE", "REQUIRES_AUTHORIZATION"),
        _operation("op-blocked", "blocked.txt", "COPY_NEW", "BLOCKED", ("blocked",)),
    )
    result = SimpleNamespace(
        workspace_id="ws",
        reference_id="principal",
        analysis_id="analysis",
        revision_id="revision",
        entries=(
            _entry("new.txt"),
            _entry("changed.txt", "CONTENT_DIFFERENT"),
            _entry("remove.txt"),
            _entry("blocked.txt"),
            _entry("only-ref.txt", "ONLY_REFERENCE"),
            _entry("same.txt", "IDENTICAL"),
            _entry("conflict.txt", "TYPE_CONFLICT"),
        ),
    )
    controller = _PreparationController(plan)
    proposal = SyncPreparation(controller).prepare(result, reference_name="Principal")
    assert proposal is not None
    assert controller.selection == ()
    assert [entry.relative_path for entry in proposal.batch_entries] == [
        "new.txt", "changed.txt"
    ]
    assert proposal.copy_count == 1
    assert proposal.update_count == 1
    assert [entry.relative_path for entry in proposal.blocked_entries] == [
        "blocked.txt"
    ]
    excluded = {item.relative_path: item.reason for item in proposal.exclusions}
    assert "only-ref.txt" in excluded
    assert "conflict.txt" in excluded
    assert "same.txt" not in excluded


def test_controller_batch_authorization_uses_authorize_plan_contract():
    plan = _plan(
        _operation("op-copy", "new.txt", "COPY_NEW", "SAFE"),
        _operation("op-update", "changed.txt", "REPLACE_MODIFIED", "REQUIRES_AUTHORIZATION"),
    )
    facade = _FakeFacade(plan)
    controller = EngineOperationsController(facade)
    controller.set_context("ws", "principal", "analysis", "revision")
    controller._plan = plan
    response = controller.authorize_plan(("op-copy", "op-update"))
    assert response is not None
    assert isinstance(facade.command, AuthorizePlan)
    assert facade.command.entries == ("op-copy", "op-update")
    assert facade.calls == 1


def test_controller_batch_authorization_rejects_blocked_without_engine_call():
    plan = _plan(
        _operation("op-blocked", "blocked.txt", "COPY_NEW", "BLOCKED", ("blocked",)),
    )
    facade = _FakeFacade(plan)
    controller = EngineOperationsController(facade)
    controller.set_context("ws", "principal", "analysis", "revision")
    controller._plan = plan
    assert controller.authorize_plan(("op-blocked",)) is None
    assert facade.calls == 0


def test_review_dialog_has_no_horizontal_scroll_or_individual_buttons():
    dialog = SyncReviewDialog(
        _proposal(
            exclusions=(("outside.txt", "Solo existe en Reference; no se copia."),),
        ),
        None,
    )
    try:
        dialog.show()
        app.processEvents()
        assert dialog.scroll.horizontalScrollBar().maximum() == 0
        assert dialog.authorize_button.isEnabled() is False
        buttons = dialog.findChildren(QPushButton)
        assert {button.text() for button in buttons} == {
            "Cancelar", "Autorizar sincronización"
        }
        assert dialog.list_layout.count() >= 4
    finally:
        dialog.close()


def test_review_dialog_authorizes_one_batch_and_never_per_operation():
    controller = _DialogController()
    dialog = SyncReviewDialog(_proposal(), controller)
    try:
        dialog.show()
        app.processEvents()
        dialog.authorize_button.click()
        app.processEvents()
        assert controller.authorized == ("op-copy", "op-update")
        assert controller.started == 1
        assert controller.authorized.count("op-blocked") == 0
        assert dialog.authorize_button.isEnabled() is False
    finally:
        dialog.close()


def test_review_dialog_empty_proposal_offers_no_useless_authorization():
    empty = _proposal(entries=())
    dialog = SyncReviewDialog(empty, None)
    try:
        dialog.show()
        app.processEvents()
        assert dialog.empty_label.isVisible()
        assert not dialog.scroll.isVisible()
        assert dialog.authorize_button.isEnabled() is False
    finally:
        dialog.close()


class _CoordinatorWindow:
    def __init__(self, engine=True):
        self._engine_controller = object() if engine else None
        self._engine_busy = False
        self._preserve_operation_dialog = False
        self.started = 0
        self.status = SimpleNamespace(messages=[], showMessage=self.status_message)
        self.cancelled = 0

    def status_message(self, message, *_args):
        self.status.messages.append(message)

    def cancel_engine_analysis(self):
        self.cancelled += 1

    def _prepare_post_execution_refresh(self, _result, _message):
        self.prepared = True

    def _start_engine_analysis(self):
        self.started += 1
        return True


def test_post_execution_refresh_is_single_and_releases_after_analysis():
    window = _CoordinatorWindow()
    coordinator = PostExecutionRefreshCoordinator(window, parent=None)
    assert coordinator.request("result") is True
    assert coordinator.request("duplicate") is False
    assert window.started == 1
    assert window._preserve_operation_dialog is True
    coordinator.analysis_finished()
    assert coordinator.pending is False
    assert window._preserve_operation_dialog is False
    assert coordinator.request("next") is True
    assert window.started == 2


def test_post_execution_refresh_without_engine_reports_manual_update():
    window = _CoordinatorWindow(engine=False)
    coordinator = PostExecutionRefreshCoordinator(window, parent=None)
    assert coordinator.request(None, "finished") is False
    assert window.started == 0
    assert window.status.messages == ["finished"]


def test_new_sync_executes_reviewed_batch_and_refreshes_analysis(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        old_analysis = window._engine_result.analysis_id
        window._on_sync_requested()
        app.processEvents()
        assert window._sync_mode_active is True
        proposal = window._sync_mode_proposal
        assert proposal.batch_count == 2
        assert {
            entry.relative_path for entry in proposal.batch_entries
        } == {"a.txt", "master-only.txt"}
        assert window.inicio_panel._home_mode == "SYNC"
        assert window.inicio_panel.repository_selector.isEnabled() is False
        assert window.inicio_panel.view_selector.isEnabled() is False
        assert window.inicio_panel.mode_action_bar.isVisible()
        # La fila de selección múltiple sólo existe en Planificar.
        assert not window.inicio_panel.selection_tools.isVisible()
        assert window.inicio_panel.btn_select_all.isEnabled() is False
        assert window.inicio_panel.btn_deselect_all.isEnabled() is False
        window.inicio_panel.sync_authorize_button.click()
        deadline = 0
        while deadline < 200 and (
            window._engine_busy
            or window._post_execution_refresh.pending
            or window._engine_operations_controller.is_executing
        ):
            QTest.qWait(50)
            deadline += 1
        assert window._engine_busy is False
        assert window._engine_result is not None
        assert window._engine_result.analysis_id != old_analysis
        assert window.inicio_panel.sync_exit_button.isEnabled()
        reference = Path(window.profile.sources[0].root)
        assert (reference / "master-only.txt").read_text(encoding="utf-8") == "master"
        assert (reference / "a.txt").read_text(encoding="utf-8") == "master"
        assert (reference / "reference-only.txt").exists()
        assert window._exit_sync_mode() is True
        assert window.inicio_panel._home_mode == "HOME"
        assert window.inicio_panel.repository_selector.isEnabled() is True
    finally:
        _close(window, patcher, container)


def test_review_dialog_cancel_before_authorization_does_not_execute():
    controller = _DialogController()
    dialog = SyncReviewDialog(_proposal(), controller)
    try:
        dialog.show()
        app.processEvents()
        dialog.cancel_button.click()
        app.processEvents()
        assert controller.authorized is None
        assert controller.started == 0
        assert dialog.result() == 0
    finally:
        dialog.close()


def _run_sync_after_change(tmp_path, change):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        window._on_sync_requested()
        app.processEvents()
        assert window._sync_mode_active is True
        proposal = window._sync_mode_proposal
        assert proposal is not None
        change(window, proposal)
        window._authorize_sync_mode()
        deadline = 0
        while deadline < 200 and (
            window._engine_busy
            or window._post_execution_refresh.pending
            or window._engine_operations_controller.is_executing
        ):
            QTest.qWait(50)
            deadline += 1
        result = window._engine_operations_controller.execution_result
        return window, result
    finally:
        _close(window, patcher, container)


def test_sync_revalidates_source_change_after_proposal(tmp_path):
    window, execution = _run_sync_after_change(
        tmp_path,
        lambda w, _d: (Path(w.profile.work_dir) / "master-only.txt").write_text(
            "changed-source", encoding="utf-8"
        ),
    )
    reference = Path(window.profile.sources[0].root)
    assert not (reference / "master-only.txt").exists()
    result = {
        item.get("relative_path"): item
        for item in execution.results
    }
    assert result["master-only.txt"]["state"] == "STALE"
    assert result["master-only.txt"]["published"] is False


def test_sync_revalidates_destination_change_after_proposal(tmp_path):
    window, execution = _run_sync_after_change(
        tmp_path,
        lambda w, _d: (Path(w.profile.sources[0].root) / "a.txt").write_text(
            "changed-destination", encoding="utf-8"
        ),
    )
    reference = Path(window.profile.sources[0].root)
    assert (reference / "a.txt").read_text(encoding="utf-8") == "changed-destination"
    result = {
        item.get("relative_path"): item
        for item in execution.results
    }
    assert result["a.txt"]["state"] == "STALE"
    assert result["a.txt"]["published"] is False



def test_workspace_transition_blocks_engine_execution_only(tmp_path, monkeypatch):
    from tests.helpers import make_profile_window

    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "one", "name": "Uno", "files": {}}],
    )
    try:
        notified = []
        monkeypatch.setattr(
            QMessageBox,
            "information",
            lambda *args, **kwargs: notified.append(args),
        )
        controller = SimpleNamespace(is_executing=True)
        window._engine_operations_controller = controller
        assert window._workspace_transition_allowed() is False
        assert notified
        controller.is_executing = False
        assert window._workspace_transition_allowed() is True
    finally:
        patcher.stop()
        window.close()


def test_coordinator_waits_for_running_analysis_before_refresh():
    window = _CoordinatorWindow()
    window._engine_busy = True
    coordinator = PostExecutionRefreshCoordinator(window, parent=None)
    assert coordinator.request("result") is True
    assert window.started == 0
    assert window.cancelled == 1
    assert coordinator.waiting_for_previous is True
    assert coordinator.previous_analysis_finished() is True
    assert window.started == 1
    assert coordinator.waiting_for_previous is False
    coordinator.analysis_finished()
    assert coordinator.pending is False



def test_started_batch_marks_membership_not_individual_execution():
    controller = _DialogController()
    dialog = SyncReviewDialog(_proposal(), controller)
    try:
        dialog._on_execution_started(object())
        texts = [row[1].text() for row in dialog._rows.values()]
        assert texts == [
            "Incluido en la sincronización",
            "Incluido en la sincronización",
            "Bloqueada · requiere intervención",
        ]
        assert all("En ejecución" not in text for text in texts)
    finally:
        dialog.close()


def test_close_translation_exists_in_copy_context():
    import xml.etree.ElementTree as ET
    from pathlib import Path as _Path

    root = ET.parse(_Path("gipler/locales/gipler_en.ts")).getroot()
    context = next(c for c in root.findall("context") if c.findtext("name") == "Gipler.Copy")
    close = next(m for m in context.findall("message") if m.findtext("source") == "Cerrar")
    assert close.findtext("translation") == "Close"
    root_es = ET.parse(_Path("gipler/locales/gipler_es.ts")).getroot()
    context_es = next(c for c in root_es.findall("context") if c.findtext("name") == "Gipler.Copy")
    close_es = next(m for m in context_es.findall("message") if m.findtext("source") == "Cerrar")
    assert close_es.findtext("translation") == "Cerrar"


def test_sync_mode_reuses_home_list_and_restores_home_state(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        panel = window.inicio_panel
        home_list = panel.list
        splitter = panel.findChild(__import__("PySide6.QtWidgets", fromlist=["QSplitter"]).QSplitter)
        before_sizes = tuple(splitter.sizes())
        assert panel._home_mode == "HOME"
        assert not panel.mode_action_bar.isVisible()
        window._on_sync_requested()
        app.processEvents()
        assert window._sync_mode_active is True
        assert panel._home_mode == "SYNC"
        assert panel.list is home_list
        assert panel.repository_selector.isEnabled() is False
        assert panel.view_selector.isEnabled() is False
        assert panel.mode_action_bar.isVisible()
        bar = panel.mode_action_bar
        assert panel.mode_status_label.text() == "Sync"
        assert "Revisión de sincronización" in panel.mode_status_label.toolTip()
        assert bar.mapTo(window, bar.rect().topLeft()).x() == (
            panel.list.mapTo(window, panel.list.rect().topLeft()).x()
        )
        assert bar.width() == panel.list.width()
        edge = panel.sync_exit_button.mapTo(
            bar, panel.sync_exit_button.rect().topRight()
        ).x()
        assert bar.width() - 14 <= edge <= bar.width() - 10
        assert panel.sync_authorize_button.mapTo(
            bar, __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 0)
        ).x() > 12
        assert not panel.selection_tools.isVisible()
        assert panel.btn_select_all.isEnabled() is False
        assert panel.btn_deselect_all.isEnabled() is False
        assert panel.sync_authorize_button.isVisible()
        assert panel.sync_exit_button.isVisible()
        assert window._sync_review_dialog is None
        assert not (
            panel.list.item(0).flags()
            & panel.list.item(0).flags().__class__.ItemIsUserCheckable
        )
        panel.sync_exit_button.click()
        app.processEvents()
        assert window._sync_mode_active is False
        assert panel._home_mode == "HOME"
        assert panel.list is home_list
        assert panel.repository_selector.isEnabled() is True
        assert panel.view_selector.isEnabled() is True
        assert not panel.selection_tools.isVisible()
        assert not panel.mode_action_bar.isVisible()
        assert panel.list.count() > 0
        assert tuple(splitter.sizes()) == before_sizes
    finally:
        _close(window, patcher, container)


def test_sync_mode_can_be_entered_and_left_repeatedly(tmp_path):
    from tests.test_gui_psr_perspectives import _activate, _close

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.show()
        app.processEvents()
        for _index in range(2):
            window._on_sync_requested()
            app.processEvents()
            assert window._sync_mode_active is True
            assert window.inicio_panel.sync_exit_button.isEnabled() is True
            assert window._exit_sync_mode() is True
            app.processEvents()
            assert window._sync_mode_active is False
            assert window.inicio_panel._home_mode == "HOME"
            assert not window.inicio_panel.mode_action_bar.isVisible()
    finally:
        _close(window, patcher, container)
