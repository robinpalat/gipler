"""GUI integration tests for the new asynchronous analysis bridge."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import time
from pathlib import Path

from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.engine_analysis import (
    EngineAnalysisController,
    execution_label,
    freshness_label,
    rows_from_analysis_result,
    validity_label,
)
from gipler.report import Row
from .helpers import make_profile_window
from gipler_engine.composition.container import build_engine
from .engine_workspace_bootstrap import (
    EngineReferenceSpec,
    EngineWorkspaceSpec,
    ensure_engine_workspace,
)
from gipler_engine.contracts.handles import AnalysisHandle
from gipler_engine.contracts.read_models import (
    AnalysisResultView,
    AnalysisStatusView,
    EntryView,
    FindingView,
)
from gipler_engine.contracts.results import (
    CancelResult,
    Freshness,
    TaskState,
    Validity,
)
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository

app = QApplication.instance() or QApplication([])


def _result(reference_id: str = "ref-1",
            workspace_id: str = "workspace-1") -> AnalysisResultView:
    entries = (
        EntryView(
            reference_id=reference_id, relative_path="new.txt", kind="FILE",
            present_in_master=True, present_in_reference=False,
            comparison="ONLY_MASTER", relevant=True,
        ),
        EntryView(
            reference_id=reference_id, relative_path="same.txt", kind="FILE",
            present_in_master=True, present_in_reference=True,
            comparison="IDENTICAL", relevant=False,
        ),
        EntryView(
            reference_id=reference_id, relative_path="perm.txt", kind="FILE",
            present_in_master=True, present_in_reference=True,
            comparison="IDENTICAL", auxiliary=("PERMISSIONS",), relevant=True,
        ),
        EntryView(
            reference_id=reference_id, relative_path="conflict", kind="FILE",
            present_in_master=True, present_in_reference=True,
            comparison="TYPE_CONFLICT", findings=("TYPE_CONFLICT",),
            relevant=True,
        ),
    )
    return AnalysisResultView(
        analysis_id="analysis-1",
        reference_id=reference_id,
        revision_id="rev-1",
        validity=Validity.COMPLETE,
        freshness=Freshness.CURRENT,
        entries=entries,
        findings=(),
        workspace_id=workspace_id,
        counts={"ONLY_MASTER": 1, "IDENTICAL": 2, "TYPE_CONFLICT": 1},
    )


class FakeFacade:
    def __init__(self, result_validity: Validity = Validity.COMPLETE) -> None:
        self.cancelled = False
        self.result_validity = result_validity
        self.calls = 0
        self.references: dict[str, str] = {}
        self.workspaces: dict[str, str] = {}
        self.states: dict[str, list[TaskState]] = {}

    def start_analysis(self, command):
        self.calls += 1
        analysis_id = f"analysis-{self.calls}"
        reference_id = command.reference_ids[0]
        self.references[analysis_id] = reference_id
        self.workspaces[analysis_id] = command.workspace_id
        self.states[analysis_id] = [
            TaskState.QUEUED, TaskState.RUNNING, TaskState.COMPLETED,
        ]
        return AnalysisHandle(analysis_id, command.workspace_id)

    def get_analysis_status(self, analysis_id: str) -> AnalysisStatusView:
        if self.cancelled:
            state = TaskState.CANCELLED
        else:
            states = self.states[analysis_id]
            state = states.pop(0) if len(states) > 1 else states[0]
        return AnalysisStatusView(
            analysis_id, self.references[analysis_id], "rev-1", state,
            Validity.COMPLETE if state in (TaskState.COMPLETED, TaskState.PARTIAL)
            else None,
            Freshness.CURRENT if state in (TaskState.COMPLETED, TaskState.PARTIAL)
            else None,
        )

    def get_analysis_result(self, analysis_id: str) -> AnalysisResultView:
        result = _result(
            self.references[analysis_id], self.workspaces[analysis_id]
        )
        from dataclasses import replace
        return replace(result, validity=self.result_validity)

    def cancel_analysis(self, analysis_id: str) -> CancelResult:
        self.cancelled = True
        return CancelResult(analysis_id, True, TaskState.CANCELLING)


def test_execution_and_validity_labels_are_independent() -> None:
    assert execution_label(TaskState.QUEUED) == "En cola"
    assert execution_label(TaskState.RUNNING) == "En ejecución"
    assert execution_label(TaskState.CANCELLING) == "Cancelando"
    assert execution_label(TaskState.COMPLETED) == "Completado"
    assert execution_label(TaskState.CANCELLED) == "Cancelado"
    assert execution_label(TaskState.FAILED) == "Fallido"
    assert validity_label(Validity.COMPLETE) == "COMPLETE"
    assert validity_label(Validity.PARTIAL) == "PARTIAL"
    assert validity_label(Validity.INVALID) == "INVALID"
    assert freshness_label(Freshness.STALE) == "STALE"


def test_rows_from_read_models_preserve_gui_states() -> None:
    rows = rows_from_analysis_result(_result("ref-1"), "ref-1")
    by_path = {row.path: row for row in rows}
    assert by_path["new.txt"].axis_a == "new_in_dev"
    assert by_path["same.txt"].axis_a == "identical"
    assert by_path["perm.txt"].axis_a == "identical"
    assert by_path["perm.txt"].perm == "PERMISSIONS"
    assert by_path["conflict"].axis_a == "not_comparable"
    assert "type_conflict" in by_path["conflict"].incidences
    assert all(row.destination == "ref-1" for row in rows)


def test_controller_starts_without_blocking_and_emits_result() -> None:
    facade = FakeFacade()
    controller = EngineAnalysisController(facade, poll_interval_ms=10)
    statuses = QSignalSpy(controller.status_changed)
    results = QSignalSpy(controller.result_ready)
    handle = controller.start("workspace-1", "ref-1")
    assert handle.analysis_id == "analysis-1"
    assert results.count() == 0
    QTest.qWait(120)
    assert statuses.count() >= 1
    assert results.count() == 1
    emitted = results.at(0)[0]
    assert emitted.reference_id == "ref-1"
    assert emitted.validity is Validity.COMPLETE


def test_controller_cancellation_reaches_facade_and_status() -> None:
    facade = FakeFacade()
    controller = EngineAnalysisController(facade, poll_interval_ms=10)
    statuses = QSignalSpy(controller.status_changed)
    cancelled = QSignalSpy(controller.cancelled)
    controller.start("workspace-1", "ref-1")
    result = controller.cancel()
    assert result is not None
    assert result.accepted is True
    QTest.qWait(120)
    assert facade.cancelled is True
    assert cancelled.count() == 1
    assert any(
        statuses.at(index)[0].state is TaskState.CANCELLED
        for index in range(statuses.count())
    )


def test_controller_emits_invalid_and_partial_results_for_visual_state() -> None:
    for validity in (Validity.PARTIAL, Validity.INVALID):
        facade = FakeFacade(result_validity=validity)
        controller = EngineAnalysisController(facade, poll_interval_ms=10)
        results = QSignalSpy(controller.result_ready)
        controller.start("workspace-1", "ref-1")
        QTest.qWait(200)
        assert results.count() == 1
        assert results.at(0)[0].validity is validity


def test_controller_surfaces_worker_failure() -> None:
    class FailingFacade(FakeFacade):
        def get_analysis_status(self, analysis_id: str):
            raise RuntimeError("worker exploded")

    controller = EngineAnalysisController(FailingFacade(), poll_interval_ms=10)
    failed = QSignalSpy(controller.failed)
    controller.start("workspace-1", "ref-1")
    QTest.qWait(80)
    assert failed.count() == 1
    assert "worker exploded" in failed.at(0)[0]


def test_controller_ignores_result_after_reference_change() -> None:
    facade = FakeFacade()
    controller = EngineAnalysisController(facade, poll_interval_ms=10)
    results = QSignalSpy(controller.result_ready)
    controller.start("workspace-1", "ref-1")
    controller.reset()
    controller.start("workspace-1", "ref-2")
    QTest.qWait(120)
    assert results.count() == 1
    assert results.at(0)[0].reference_id == "ref-2"


def test_main_window_refresh_uses_new_engine_and_updates_tree(tmp_path: Path) -> None:
    window, patcher = make_profile_window(
        str(tmp_path),
        [Row("seed.txt", "principal", "principal", "identical", "", [])],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    try:
        facade = FakeFacade()
        window.engine_facade = facade
        window._setup_engine_analysis()
        window._global_reanalyze()
        QTest.qWait(500)
        assert window._engine_result is not None
        assert window._engine_result.workspace_id == window.profile.id
        assert window._engine_result.reference_id == window._destination
        paths = {row.path for row in window.rows}
        assert "new.txt" in paths
        assert "same.txt" in paths
        assert window._engine_busy is False
    finally:
        patcher.stop()
        window.close()


def test_main_window_status_includes_capture_diagnostic(tmp_path: Path) -> None:
    window, patcher = make_profile_window(
        str(tmp_path),
        [Row("seed.txt", "principal", "principal", "identical", "", [])],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    message = "ROOT_NOT_FOUND:/tmp/root:FileNotFoundError"
    try:
        result = AnalysisResultView(
            analysis_id="analysis-1",
            reference_id=window._destination,
            revision_id="rev-1",
            validity=Validity.PARTIAL,
            freshness=Freshness.CURRENT,
            entries=(),
            findings=(
                FindingView(
                    "analysis-1:capture:master:0",
                    "INCIDENCE",
                    "master",
                    message,
                    (message,),
                    code="ROOT_NOT_FOUND",
                    scope="CAPTURE",
                ),
            ),
            workspace_id=window.profile.id,
        )
        window._on_engine_result(result)
        current = window.status.currentMessage()
        assert message in current
        assert current.count(message) == 1
    finally:
        patcher.stop()
        window.close()


def test_real_engine_runs_asynchronously_through_gui_controller(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "same.txt").write_text("same", encoding="utf-8")
    (reference / "same.txt").write_text("same", encoding="utf-8")
    (master / "new.txt").write_text("new", encoding="utf-8")
    config = tmp_path / "config"
    workspace_id = "gui-workspace"
    ensure_engine_workspace(str(config), EngineWorkspaceSpec(
        workspace_id, "GUI", str(master),
        (EngineReferenceSpec("ref-1", "R", str(reference)),),
    ))
    container = build_engine(
        str(config), str(tmp_path / "evidence.sqlite"), workspace_id
    )
    controller = EngineAnalysisController(container.facade, poll_interval_ms=10)
    results = QSignalSpy(controller.result_ready)
    try:
        controller.start(workspace_id, "ref-1")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and results.count() == 0:
            QTest.qWait(20)
        assert results.count() == 1
        result = results.at(0)[0]
        assert result.workspace_id == workspace_id
        assert result.reference_id == "ref-1"
        rows = rows_from_analysis_result(result, "ref-1")
        by_path = {row.path: row for row in rows}
        assert by_path["new.txt"].axis_a == "new_in_dev"
        assert by_path["same.txt"].axis_a == "identical"
    finally:
        controller.reset()
        container.shutdown(timeout_seconds=1.0)


def test_real_invalid_analysis_is_presented_as_invalid_not_empty_valid(tmp_path: Path) -> None:
    master = tmp_path / "master"
    master.mkdir()
    (master / "file.txt").write_text("file", encoding="utf-8")
    missing_reference = tmp_path / "missing-reference"
    config = tmp_path / "config"
    workspace_id = "gui-invalid-workspace"
    ensure_engine_workspace(str(config), EngineWorkspaceSpec(
        workspace_id, "GUI", str(master),
        (EngineReferenceSpec("ref-1", "R", str(missing_reference)),),
    ))
    container = build_engine(
        str(config), str(tmp_path / "evidence.sqlite"), workspace_id
    )
    controller = EngineAnalysisController(container.facade, poll_interval_ms=10)
    results = QSignalSpy(controller.result_ready)
    try:
        controller.start(workspace_id, "ref-1")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and results.count() == 0:
            QTest.qWait(20)
        assert results.count() == 1
        result = results.at(0)[0]
        assert result.validity is Validity.INVALID
        assert result.entries == ()
        assert result.findings
        assert rows_from_analysis_result(result, "ref-1") == []
    finally:
        controller.reset()
        container.shutdown(timeout_seconds=1.0)


def test_workspace_bootstrap_synchronizes_workspace_and_references(tmp_path: Path) -> None:
    master = tmp_path / "master"
    first = tmp_path / "first"
    second = tmp_path / "second"
    for path in (master, first, second):
        path.mkdir()
    config = tmp_path / "config"
    spec = EngineWorkspaceSpec(
        workspace_id="workspace-1",
        name="Workspace",
        master_root=str(master),
        references=(EngineReferenceSpec("ref-1", "Uno", str(first)),),
    )
    ensure_engine_workspace(str(config), spec)
    updated = EngineWorkspaceSpec(
        workspace_id="workspace-1",
        name="Workspace renamed",
        master_root=str(master),
        references=(
            EngineReferenceSpec("ref-1", "Uno", str(first)),
            EngineReferenceSpec("ref-2", "Dos", str(second)),
        ),
    )
    ensure_engine_workspace(str(config), updated)
    loaded = FileWorkspaceRepository(str(config)).load("workspace-1")
    assert loaded.name == "Workspace renamed"
    assert {reference.reference_id for reference in loaded.references} == {"ref-1", "ref-2"}
