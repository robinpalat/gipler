"""Quick-sync engine flow: safe operations in, review-required out."""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from gipler.gui.main_window import GiplerWindow
from gipler_engine.contracts.results import Freshness, Validity

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


class FakeController:
    def __init__(self, plan=None):
        self.plan = plan
        self.is_executing = False
        self.context = None
        self.prepare_calls = []
        self.authorized = []
        self.started = 0
        self.authorize_ok = True

    def set_context(self, *context):
        self.context = context
        return True

    def prepare_plan(self, selection=(), direction="MASTER_TO_REFERENCE"):
        self.prepare_calls.append((tuple(selection), direction))
        return self.plan

    def authorize_operation(self, operation_id):
        if not self.authorize_ok:
            return None
        self.authorized.append(operation_id)
        return object()

    def start_execution(self):
        self.started += 1
        self.is_executing = True
        return object()


def _operation(operation_id: str, path: str, execution_class: str):
    return SimpleNamespace(
        operation_id=operation_id,
        relative_path=path,
        execution_class=execution_class,
    )


def _plan(*operations):
    return SimpleNamespace(
        plan_id="plan-quick",
        operations=tuple(operations),
    )


def _window(tmp_path, plan=None, *, freshness=Freshness.CURRENT):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[
            {"id": "principal", "name": "Principal", "files": {}},
            {"id": "addons", "name": "Addons", "files": {}},
        ],
        work_files={},
    )
    window.engine_facade = SimpleNamespace(start_analysis=lambda *a, **k: None)
    window._engine_result = SimpleNamespace(
        workspace_id=window.profile.id,
        reference_id="principal",
        analysis_id="analysis-quick",
        revision_id="revision-quick",
        validity=Validity.COMPLETE,
        freshness=freshness,
        scope_state="COMPLETE",
        entries=(),
    )
    window._destination = "principal"
    window._engine_eligible_keys = {
        ("principal", "new.txt"),
        ("principal", "mod.txt"),
        ("principal", "bad.txt"),
    }
    window._engine_destination_ready = lambda _reference_id: True
    controller = FakeController(plan)
    window._engine_operations_controller = controller
    window._operation_plan_dialog = None
    window._quick_sync_active = False
    window._quick_sync_context = None
    window._sync_perspective_controls()
    window._global_reanalyze = lambda: None
    return window, patcher, controller


def _close(window, patcher):
    patcher.stop()
    window.close()


def test_quick_sync_empty_selection_does_nothing(tmp_path):
    window, patcher, controller = _window(tmp_path)
    try:
        assert window.btn_safe.isHidden()
        assert window.btn_execute.isHidden()
        assert not window.btn_sync.isHidden()
        assert not window.btn_plan_operations.isHidden()
        assert window.inicio_panel.copy_counters["contenido"]._metric_label == (
            "Archivos seleccionados"
        )
        window._quick_sync_engine_operations()
        assert controller.prepare_calls == []
        assert controller.authorized == []
        assert controller.started == 0
        assert "Marque al menos" in window.status.currentMessage()
    finally:
        _close(window, patcher)


def test_quick_sync_uses_only_active_reference_marked_and_eligible(tmp_path):
    plan = _plan(_operation("op-new", "new.txt", "SAFE"))
    window, patcher, controller = _window(tmp_path, plan)
    try:
        window.selection_ctrl.keys = {
            ("principal", "new.txt"),
            ("principal", "not-eligible.txt"),
            ("addons", "new.txt"),
        }
        calls = []
        window._confirm_quick_sync = (
            lambda reference, safe, pending, blocked:
            calls.append((reference, safe, pending, blocked)) or False
        )
        window._quick_sync_engine_operations()
        assert controller.prepare_calls == [(("new.txt",), "MASTER_TO_REFERENCE")]
        assert calls
        assert calls[0][1:] == (1, 0, 1)
        assert controller.authorized == []
        assert controller.started == 0
        assert "cancelada" in window.status.currentMessage().lower()
    finally:
        _close(window, patcher)


def test_quick_sync_executes_only_safe_and_reports_pending_and_blocked(tmp_path):
    plan = _plan(
        _operation("op-safe", "new.txt", "SAFE"),
        _operation("op-auth", "mod.txt", "REQUIRES_AUTHORIZATION"),
        _operation("op-blocked", "bad.txt", "BLOCKED"),
    )
    window, patcher, controller = _window(tmp_path, plan)
    try:
        window.selection_ctrl.keys = {
            ("principal", "new.txt"),
            ("principal", "mod.txt"),
            ("principal", "bad.txt"),
        }
        window._confirm_quick_sync = lambda *args: True
        shown = []
        window._show_quick_sync_result = lambda text: shown.append(text)
        reanalyzed = []
        window._global_reanalyze = lambda: reanalyzed.append(True)
        window._quick_sync_engine_operations()

        assert controller.authorized == ["op-safe"]
        assert controller.started == 1
        assert window._quick_sync_context["pending"] == 1
        assert window._quick_sync_context["blocked"] == 1
        assert window.inicio_panel.copy_counters["contenido"]._metric_value == "3"
        assert window.inicio_panel.copy_counters["permisos"]._metric_value == "1"
        assert window.inicio_panel.copy_counters["atributos"]._metric_value == "1"
        assert window.inicio_panel.copy_counters["autorizacion"]._metric_value == "1"

        result = SimpleNamespace(results=(
            {"state": "SUCCEEDED", "published": True},
        ))
        assert window._on_engine_execution_finished(result, controller) is None
        assert shown
        assert "Pendientes de autorización" in shown[-1]
        assert "Bloqueadas o no elegibles" in shown[-1]
        assert reanalyzed == [True]
        assert window._quick_sync_active is False
    finally:
        _close(window, patcher)


def test_quick_sync_without_safe_operations_does_not_start(tmp_path, monkeypatch):
    plan = _plan(
        _operation("op-auth", "mod.txt", "REQUIRES_AUTHORIZATION"),
        _operation("op-blocked", "bad.txt", "BLOCKED"),
    )
    window, patcher, controller = _window(tmp_path, plan)
    try:
        messages = []
        monkeypatch.setattr(
            QMessageBox, "information",
            lambda *args, **kwargs: messages.append(args[2] if len(args) > 2 else ""),
        )
        window.selection_ctrl.keys = {
            ("principal", "mod.txt"),
            ("principal", "bad.txt"),
        }
        window._confirm_quick_sync = lambda *args: pytest.fail(
            "confirmation must not be shown without safe operations"
        )
        window._quick_sync_engine_operations()
        assert controller.authorized == []
        assert controller.started == 0
        assert messages
        assert "No hay operaciones seguras" in messages[-1]
        assert "requiere autorización" in messages[-1]
        assert "bloqueada" in messages[-1]
    finally:
        _close(window, patcher)


def test_quick_sync_cancel_and_authorization_failure_do_not_start(tmp_path):
    plan = _plan(_operation("op-safe", "new.txt", "SAFE"))
    window, patcher, controller = _window(tmp_path, plan)
    try:
        window.selection_ctrl.keys = {("principal", "new.txt")}
        window._confirm_quick_sync = lambda *args: False
        window._quick_sync_engine_operations()
        assert controller.authorized == []
        assert controller.started == 0

        controller.authorize_ok = False
        window._confirm_quick_sync = lambda *args: True
        window._quick_sync_engine_operations()
        assert controller.authorized == []
        assert controller.started == 0
        assert "No se pudieron autorizar" in window.status.currentMessage()
    finally:
        _close(window, patcher)


def test_quick_sync_blocks_stale_analysis_without_changing_selection(tmp_path):
    window, patcher, controller = _window(
        tmp_path, _plan(), freshness=Freshness.STALE
    )
    try:
        selection = {("principal", "new.txt")}
        window.selection_ctrl.keys = set(selection)
        window._quick_sync_engine_operations()
        assert controller.prepare_calls == []
        assert window.selection_ctrl.keys == selection
        assert "actualiz" in window.status.currentMessage().lower()
    finally:
        _close(window, patcher)


def test_quick_sync_end_to_end_executes_only_safe_engine_operations(
    tmp_path, monkeypatch
):
    import time
    from pathlib import Path
    from PySide6.QtTest import QTest

    from .test_gui_psr_perspectives import (
        _activate,
        _close,
        _index_for_path,
    )

    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        for path in ("master-only.txt", "a.txt"):
            index = _index_for_path(window.tree_model, path)
            assert index.isValid()
            assert ("principal", path) in window._engine_eligible_keys
        window.selection_ctrl.keys = {
            ("principal", "master-only.txt"),
            ("principal", "a.txt"),
        }
        window._sync_perspective_controls()
        assert window.btn_sync.isEnabled()
        window._confirm_quick_sync = lambda *args: True
        shown = []
        reanalyzed = []
        window._show_quick_sync_result = lambda text: shown.append(text)
        window._global_reanalyze = lambda: reanalyzed.append(True)

        window._quick_sync_engine_operations()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and window._quick_sync_active:
            QTest.qWait(50)
        assert window._quick_sync_active is False
        assert shown
        assert "1 archivo publicado" in shown[-1]
        assert "Pendientes de autorización" in shown[-1]
        assert reanalyzed == [True]

        reference = Path(window.profile.sources[0].root)
        assert (reference / "master-only.txt").read_text(encoding="utf-8") == "master"
        assert (reference / "a.txt").read_text(encoding="utf-8") == "beta"
    finally:
        _close(window, patcher, container)
