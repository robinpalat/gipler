"""Phase-1 Operations tests: planning and explicit authorization only."""
from __future__ import annotations

import ast
import os
import time
from pathlib import Path

import pytest

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.operations.authorization import OperationAuthorizationService
from gipler_engine.application.operations.planning import (
    OperationPlanStore,
    OperationPlanningService,
)
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    CreateWorkspace,
    OpenWorkspace,
    PreparePlan,
    ReferenceDraft,
    RejectOperation,
    StartAnalysis,
    UpdateMembershipRules,
)
from gipler_engine.contracts.errors import Blocked, NotFound, StaleRevision, ValidationError
from gipler_engine.contracts.queries import EntryQuery
from gipler_engine.contracts.read_models import AnalysisResultView
from gipler_engine.contracts.results import Freshness, TaskState, Validity
from gipler_engine.domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.inventory.entries import (
    EntryKind,
    InventoryEntry,
    ObservationState,
)
from gipler_engine.domain.inventory.values import ContentFingerprint, EntryMetadata
from gipler_engine.domain.operations.plan import (
    OperationAuthorizationState,
    OperationExecutionClass,
    OperationKind,
    PlannedOperation,
    PlanState,
)
from gipler_engine.domain.operations.preconditions import OperationPrecondition
from gipler_engine.domain.shared.ids import OperationId
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId, WorkspaceId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository

ROOT = Path(__file__).resolve().parents[1]


def _entry(path: str, kind: EntryKind = EntryKind.FILE,
           fingerprint: str | None = None,
           observation: ObservationState = ObservationState.STABLE,
           mode: int = 0o644,
           link_target: str = "") -> InventoryEntry:
    has_fp = kind is EntryKind.FILE and observation is ObservationState.STABLE
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(size=len(path), mode=mode, mtime=1.0,
                               link_target=link_target),
        fingerprint=(
            ContentFingerprint("sha256", fingerprint or f"hash:{path}")
            if has_fp and fingerprint != "" else None
        ),
        link_target=link_target,
        observation=observation,
    )


def _capture(entries: tuple[InventoryEntry, ...], root_id: str,
             status: CaptureStatus = CaptureStatus.COMPLETE,
             capture_id: str = "cap") -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id), status=status,
        availability=RootAvailability.AVAILABLE,
        started_at="start", finished_at="end", capture_id=capture_id,
    )
    mapped = tuple(
        InventoryEntry(
            root_id=RootId(root_id), relative_path=entry.relative_path,
            kind=entry.kind, metadata=entry.metadata,
            fingerprint=entry.fingerprint, link_target=entry.link_target,
            observation=entry.observation,
        )
        for entry in entries
    )
    return InventoryCapture(
        RootId(root_id), RevisionId("rev-config"), result, mapped
    )


def _effective(
    master_entries: tuple[InventoryEntry, ...],
    reference_entries: tuple[InventoryEntry, ...],
    *,
    workspace_id: str = "workspace-1",
    reference_id: str = "ref-1",
    master_status: CaptureStatus = CaptureStatus.COMPLETE,
    reference_status: CaptureStatus = CaptureStatus.COMPLETE,
):
    from gipler_engine.application.analysis.membership import EffectiveInventory
    master = _capture(master_entries, "master", master_status, "cap-master")
    reference = _capture(reference_entries, "reference", reference_status, "cap-reference")
    return EffectiveInventory(
        workspace_id=WorkspaceId(workspace_id),
        reference_id=ReferenceId(reference_id),
        master_capture=master,
        reference_capture=reference,
        master_entries=master.entries,
        reference_entries=reference.entries,
        rules_revision_id="rules-rev-1",
    )


def _services() -> tuple[OperationPlanStore, OperationPlanningService, OperationAuthorizationService]:
    store = OperationPlanStore()
    return (
        store,
        OperationPlanningService(store),
        OperationAuthorizationService(store),
    )


def _plan(effective, *, selection=(), analysis_id="analysis-1"):
    store, planning, authorization = _services()
    comparisons = ComparisonService().compare_effective(effective)
    plan = planning.prepare(
        effective, comparisons, analysis_id,
        str(effective.workspace_id), str(effective.reference_id),
        selection=selection,
    )
    return store, planning, authorization, plan


def _by_path(plan) -> dict[str, object]:
    return {operation.relative_path.value: operation for operation in plan.operations}


def test_new_and_modified_files_create_individual_operations(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("new.txt", fingerprint="new"),
         _entry("modified.txt", fingerprint="master"),
         _entry("same.txt", fingerprint="same")),
        (_entry("modified.txt", fingerprint="old"),
         _entry("same.txt", fingerprint="same"),
         _entry("only-ref.txt", fingerprint="ref")),
    )
    _, _, _, plan = _plan(effective)
    operations = _by_path(plan)
    assert set(operations) == {"new.txt", "modified.txt"}
    assert operations["new.txt"].kind is OperationKind.COPY_NEW
    assert operations["new.txt"].precondition.destination_absent is True
    assert operations["new.txt"].precondition.source_hash == "new"
    assert operations["new.txt"].execution_class.value == "SAFE"
    assert operations["modified.txt"].kind is OperationKind.REPLACE_MODIFIED
    assert operations["modified.txt"].precondition.destination_absent is False
    assert operations["modified.txt"].precondition.destination_hash == "old"
    assert (
        operations["modified.txt"].execution_class.value
        == "REQUIRES_AUTHORIZATION"
    )
    assert plan.state is PlanState.DRAFT
    assert len({op.operation_id for op in plan.operations}) == 2
    assert plan.workspace_id == "workspace-1"
    assert plan.reference_id == "ref-1"
    assert plan.analysis_id == "analysis-1"
    assert plan.master_capture_id == "cap-master"
    assert plan.reference_capture_id == "cap-reference"
    assert plan.rules_revision_id == "rules-rev-1"
    assert plan.created_at


def test_execution_class_blocks_operations_with_blockers() -> None:
    operation = PlannedOperation(
        operation_id=OperationId("op-blocked"),
        kind=OperationKind.COPY_NEW,
        relative_path=RelativePath("new.txt"),
        source_root_id=RootId("master"),
        destination_root_id=RootId("reference"),
        precondition=OperationPrecondition(destination_absent=True),
        blockers=("destination changed",),
    )
    assert operation.execution_class is OperationExecutionClass.BLOCKED


def test_non_candidates_never_generate_operations(tmp_path: Path) -> None:
    effective = _effective(
        (
            _entry("new.txt"),
            _entry("same-perm", fingerprint="same", mode=0o644),
            _entry("dir", EntryKind.DIRECTORY),
            _entry("link", EntryKind.SYMLINK, link_target="target"),
            _entry("conflict", EntryKind.FILE),
            _entry("no-hash", fingerprint=""),
            _entry("unstable", observation=ObservationState.UNSTABLE),
            _entry("error", observation=ObservationState.ERROR),
        ),
        (
            _entry("same-perm", fingerprint="same", mode=0o600),
            _entry("dir", EntryKind.DIRECTORY),
            _entry("link", EntryKind.SYMLINK, link_target="target"),
            _entry("conflict", EntryKind.DIRECTORY),
            _entry("no-hash", fingerprint=""),
            _entry("unstable", observation=ObservationState.UNSTABLE),
            _entry("error", observation=ObservationState.ERROR),
        ),
    )
    _, _, _, plan = _plan(effective)
    assert {op.relative_path.value for op in plan.operations} == {"new.txt"}


def test_selection_filters_operations_without_filesystem_access(tmp_path: Path) -> None:
    marker = tmp_path / "marker.txt"
    marker.write_text("unchanged", encoding="utf-8")
    before = marker.read_bytes(), marker.stat().st_mtime_ns
    effective = _effective(
        (_entry("a.txt"), _entry("b.txt")), (),
    )
    _, _, _, plan = _plan(effective, selection=("b.txt",))
    assert {op.relative_path.value for op in plan.operations} == {"b.txt"}
    assert marker.read_bytes() == before[0]
    assert marker.stat().st_mtime_ns == before[1]


def test_partial_invalid_and_stale_analyses_are_blocked(tmp_path: Path) -> None:
    partial = _effective((_entry("a.txt"),), (), master_status=CaptureStatus.PARTIAL)
    with pytest.raises(Blocked):
        _plan(partial)
    invalid = _effective((_entry("a.txt"),), (), master_status=CaptureStatus.INVALID)
    with pytest.raises(Blocked):
        _plan(invalid)

    effective = _effective((_entry("a.txt"),), ())
    result = AnalysisResultView(
        analysis_id="analysis-1", reference_id="ref-1", revision_id="rev-config",
        validity=Validity.COMPLETE, freshness=Freshness.STALE,
        workspace_id="workspace-1",
    )
    store, planning, _ = _services()
    with pytest.raises(Blocked):
        planning.prepare(
            effective, ComparisonService().compare_effective(effective),
            "analysis-1", "workspace-1", "ref-1", analysis_result=result,
        )


def test_wrong_reference_context_is_rejected(tmp_path: Path) -> None:
    effective = _effective((_entry("a.txt"),), (), reference_id="ref-1")
    store, planning, _ = _services()
    with pytest.raises(ValidationError):
        planning.prepare(
            effective, ComparisonService().compare_effective(effective),
            "analysis-1", "workspace-1", "ref-2",
        )


def test_individual_authorization_and_rejection(tmp_path: Path) -> None:
    effective = _effective((_entry("a.txt"), _entry("b.txt")), ())
    store, planning, auth, plan = _plan(effective)
    a, b = plan.operations
    assert all(op.authorization_state is OperationAuthorizationState.PENDING for op in plan.operations)
    authorization = auth.authorize(plan.plan_id, a.operation_id)
    assert authorization.state is OperationAuthorizationState.AUTHORIZED
    current = planning.get_plan(plan.plan_id)
    assert current.operation(a.operation_id).authorization_state is OperationAuthorizationState.AUTHORIZED
    assert current.operation(b.operation_id).authorization_state is OperationAuthorizationState.PENDING
    assert current.state is PlanState.DRAFT
    auth.authorize(plan.plan_id, b.operation_id)
    current = planning.get_plan(plan.plan_id)
    assert current.state is PlanState.AUTHORIZED
    rejected = auth.reject(plan.plan_id, a.operation_id, reason="manual rejection")
    assert rejected.state is OperationAuthorizationState.REJECTED
    assert planning.get_plan(plan.plan_id).rejected_count == 1


def test_authorization_guards_plan_identity_and_stale_state(tmp_path: Path) -> None:
    effective = _effective((_entry("a.txt"),), ())
    store, planning, auth, plan = _plan(effective)
    with pytest.raises(NotFound):
        auth.authorize("missing-plan", "missing-op")
    with pytest.raises(NotFound):
        auth.authorize(plan.plan_id, "missing-op")
    planning.invalidate(plan.plan_id, "context changed")
    with pytest.raises(StaleRevision):
        auth.authorize(plan.plan_id, plan.operations[0].operation_id)


def test_new_analysis_invalidates_old_plans_and_authorizations(tmp_path: Path) -> None:
    effective = _effective((_entry("a.txt"),), ())
    store, planning, auth, plan = _plan(effective)
    auth.authorize(plan.plan_id, plan.operations[0].operation_id)
    planning.invalidate_for_workspace("workspace-1", "ref-1", "new analysis")
    stale = planning.get_plan(plan.plan_id)
    assert stale.state is PlanState.STALE
    assert stale.stale_count == 1
    with pytest.raises(StaleRevision):
        auth.authorize(plan.plan_id, plan.operations[0].operation_id)


def test_facade_end_to_end_planning_and_authorization_without_writes(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "new.txt").write_text("new", encoding="utf-8")
    (master / "same.txt").write_text("same", encoding="utf-8")
    (reference / "same.txt").write_text("same", encoding="utf-8")
    before = {
        path.relative_to(tmp_path): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (master / "new.txt", master / "same.txt", reference / "same.txt")
    }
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
        plan = container.facade.prepare_operation_plan(PreparePlan(
            reference_id, (), result.revision_id,
            workspace_id=view.workspace_id, analysis_id=handle.analysis_id,
        ))
        assert plan.state.value == "DRAFT"
        assert plan.analysis_id == handle.analysis_id
        assert {op.relative_path for op in plan.operations} == {"new.txt"}
        operation = plan.operations[0]
        auth = container.facade.authorize_operation(AuthorizeOperation(
            plan.plan_id, operation.operation_id
        ))
        assert auth.operation_id == operation.operation_id
        assert auth.operation_state == "AUTHORIZED"
        after = {
            path.relative_to(tmp_path): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in (master / "new.txt", master / "same.txt", reference / "same.txt")
        }
        assert after == before
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_membership_change_invalidates_existing_plan(tmp_path: Path) -> None:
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
        plan = container.facade.prepare_operation_plan(PreparePlan(
            reference_id, (), result.revision_id,
            workspace_id=view.workspace_id, analysis_id=handle.analysis_id,
        ))
        current = container.facade.open_workspace(OpenWorkspace(view.workspace_id))
        container.facade.update_membership_rules(UpdateMembershipRules(
            view.workspace_id, reference_id, current.revision_id,
            (("MASTER", "new.txt"),),
        ))
        stale = container.facade.get_operation_plan(plan.plan_id)
        assert stale.state.value == "STALE"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_composition_wires_planning_and_authorization(tmp_path: Path) -> None:
    config = tmp_path / "config"
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"))
    try:
        from gipler_engine.application.operations.authorization import OperationAuthorizationService
        from gipler_engine.application.operations.planning import OperationPlanningService
        assert isinstance(container.planning, OperationPlanningService)
        assert isinstance(container.authorization, OperationAuthorizationService)
    finally:
        container.shutdown(timeout_seconds=0.1)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module)
    return found


def test_operations_architecture_boundaries() -> None:
    operation_files = [
        ROOT / "gipler_engine" / "domain" / "operations" / "plan.py",
        ROOT / "gipler_engine" / "application" / "operations" / "planning.py",
        ROOT / "gipler_engine" / "application" / "operations" / "authorization.py",
    ]
    forbidden = {
        "gipler_engine.infrastructure",
        "gipler_engine.presentation_adapters",
        "gipler_engine.domain.git",
        "PySide6", "PyQt5", "PyQt6",
    }
    for path in operation_files:
        for imported in _imports(path):
            assert not imported.startswith("gipler."), f"{path}: legacy import {imported}"
            assert not any(imported == item or imported.startswith(item + ".")
                           for item in forbidden), f"{path}: forbidden import {imported}"
