"""Temporal evidence projection tests for PSR_MASTER."""
from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from gipler_engine.application.psr.temporal import (
    PsrTemporalPolicy,
    PsrTemporalService,
    TemporalReason,
)
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    CreateWorkspace,
    OpenWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    StartAnalysis,
    UpdateReference,
)
from gipler_engine.contracts.queries import PsrComparisonQuery
from gipler_engine.contracts.read_models import (
    PsrComparisonEntryView,
    PsrComparisonView,
    PsrRelationResultView,
)
from gipler_engine.contracts.results import Freshness, TemporalState
from gipler_engine.domain.analysis.captures import (
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.inventory.entries import EntryKind, InventoryEntry
from gipler_engine.domain.inventory.values import EntryMetadata
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import RootId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)


def _accepted_text(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(
        timespec="seconds"
    )


def _entry(path: str, category: str, kind: str = "FILE") -> PsrComparisonEntryView:
    return PsrComparisonEntryView(
        relative_path=path,
        category=category,
        snapshot_kind=kind,
        current_kind=kind,
    )


def _view(
    reference: tuple[PsrComparisonEntryView, ...] = (),
    master: tuple[PsrComparisonEntryView, ...] = (),
) -> PsrComparisonView:
    return PsrComparisonView(
        snapshot_id="snap-1",
        status="AVAILABLE",
        psr_reference=PsrRelationResultView(
            relation="PSR_REFERENCE", status="AVAILABLE",
            snapshot_id="snap-1", entries=reference,
        ),
        psr_master=PsrRelationResultView(
            relation="PSR_MASTER", status="AVAILABLE",
            snapshot_id="snap-1", entries=master,
        ),
    )


def _master_entry(path: str, mtime: float) -> InventoryEntry:
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=EntryKind.FILE,
        metadata=EntryMetadata(size=1, mode=0o644, mtime=mtime),
    )


def test_temporal_classification_cases() -> None:
    service = PsrTemporalService()
    accepted = _accepted_text(1_700_000_000)

    newer = service.classify(
        perspective="PSR_MASTER",
        category="CONTENT_DIFFERENT",
        current_kind="FILE",
        accepted_at=accepted,
        master_mtime=1_700_000_002.0,
    )
    assert newer.state is TemporalState.MASTER_APPARENTLY_NEWER
    assert newer.reason is None

    for value in (1_700_000_000.0, 1_699_999_999.0, 1_700_000_001.0):
        result = service.classify(
            perspective="PSR_MASTER",
            category="CONTENT_DIFFERENT",
            current_kind="FILE",
            accepted_at=accepted,
            master_mtime=value,
        )
        assert result.state is TemporalState.UNDETERMINED
        assert result.reason is TemporalReason.INSUFFICIENT_TEMPORAL_DIFFERENCE

    assert service.classify(
        perspective="PSR_MASTER",
        category="CONTENT_DIFFERENT",
        current_kind="FILE",
        accepted_at=None,
        master_mtime=1_700_000_002.0,
    ).reason is TemporalReason.SNAPSHOT_TIMESTAMP_MISSING
    assert service.classify(
        perspective="PSR_MASTER",
        category="CONTENT_DIFFERENT",
        current_kind="FILE",
        accepted_at="not-a-date",
        master_mtime=1_700_000_002.0,
    ).reason is TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    assert service.classify(
        perspective="PSR_MASTER",
        category="CONTENT_DIFFERENT",
        current_kind="FILE",
        accepted_at=accepted,
        master_mtime=None,
    ).reason is TemporalReason.MASTER_TIMESTAMP_MISSING
    assert service.classify(
        perspective="PSR_MASTER",
        category="CONTENT_DIFFERENT",
        current_kind="FILE",
        accepted_at=accepted,
        master_mtime=float("nan"),
    ).reason is TemporalReason.MASTER_TIMESTAMP_INVALID


def test_temporal_classification_is_out_of_scope_for_other_entries() -> None:
    service = PsrTemporalService()
    accepted = _accepted_text(1_700_000_000)
    for overrides in (
        {"perspective": "PSR_REFERENCE"},
        {"perspective": "ACTUAL"},
        {"category": "UNCHANGED"},
        {"category": "ADDED"},
        {"category": "TYPE_DIFFERENT"},
        {"category": "NOT_COMPARABLE"},
        {"current_kind": "SYMLINK"},
        {"current_kind": "DIRECTORY"},
    ):
        values = {
            "perspective": "PSR_MASTER",
            "category": "CONTENT_DIFFERENT",
            "current_kind": "FILE",
            "accepted_at": accepted,
            "master_mtime": 1_700_000_002.0,
        }
        values.update(overrides)
        result = service.classify(**values)
        assert result.state is TemporalState.UNDETERMINED
        assert result.reason is TemporalReason.OUT_OF_SCOPE


def test_apply_only_touches_psr_master_regular_content_differences() -> None:
    accepted = _accepted_text(1_700_000_000)
    view = _view(
        reference=(_entry("changed.txt", "CONTENT_DIFFERENT"),),
        master=(
            _entry("changed.txt", "CONTENT_DIFFERENT"),
            _entry("new.txt", "ADDED"),
            _entry("same.txt", "UNCHANGED"),
        ),
    )
    applied = PsrTemporalService().apply(
        view,
        accepted_at=accepted,
        master_entries=(
            _master_entry("changed.txt", 1_700_000_002.0),
            _master_entry("new.txt", 1_700_000_002.0),
            _master_entry("same.txt", 1_700_000_002.0),
        ),
    )

    master = {entry.relative_path: entry for entry in applied.psr_master.entries}
    reference = {entry.relative_path: entry for entry in applied.psr_reference.entries}
    assert master["changed.txt"].temporal_state == "MASTER_APPARENTLY_NEWER"
    assert master["new.txt"].temporal_state == ""
    assert master["same.txt"].temporal_state == ""
    assert reference["changed.txt"].temporal_state == ""


def test_apply_is_noop_when_result_is_not_eligible() -> None:
    accepted = _accepted_text(1_700_000_000)
    view = _view(master=(_entry("changed.txt", "CONTENT_DIFFERENT"),))
    applied = PsrTemporalService().apply(
        view,
        accepted_at=accepted,
        master_entries=(_master_entry("changed.txt", 1_700_000_002.0),),
        eligible=False,
    )
    assert applied == view


def test_policy_rejects_invalid_margin() -> None:
    try:
        PsrTemporalPolicy(float("nan"))
    except ValueError:
        pass
    else:
        raise AssertionError("invalid temporal margin was accepted")


def _container(tmp_path: Path):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "a.txt").write_text("master", encoding="utf-8")
    (reference / "a.txt").write_text("alpha", encoding="utf-8")
    config = tmp_path / "config"
    workspace_service = WorkspaceService(FileWorkspaceRepository(str(config)))
    workspace = workspace_service.create_workspace(CreateWorkspace(
        "Workspace",
        str(master),
        ReferenceDraft("Reference", str(reference)),
    ))
    container = build_engine(
        str(config),
        str(tmp_path / "evidence.sqlite"),
        workspace.workspace_id,
        str(tmp_path / "psr.sqlite"),
    )
    container.facade.executor = None
    return container, workspace, master, reference


def _accept(container, workspace):
    return container.facade.accept_reference_snapshot(
        AcceptReferenceSnapshot(
            workspace.workspace_id,
            workspace.references[0].reference_id,
        )
    )


def _accepted_epoch(accepted) -> float:
    return datetime.fromisoformat(
        accepted.snapshot.accepted_at.replace("Z", "+00:00")
    ).timestamp()


def _analyze(container, workspace):
    reference_id = workspace.references[0].reference_id
    handle = container.facade.start_analysis(StartAnalysis(
        workspace.workspace_id, (reference_id,)
    ))
    result = container.facade.get_analysis_result(handle.analysis_id)
    psr = container.facade.get_psr_comparison(
        PsrComparisonQuery(handle.analysis_id, reference_id)
    )
    return result, psr


def _psr_entries(relation):
    return {entry.relative_path: entry for entry in relation.entries}


def test_analysis_uses_active_snapshot_accepted_at(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    try:
        accepted = _accept(container, workspace)
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))

        result, psr = _analyze(container, workspace)

        assert psr.snapshot_id == accepted.snapshot.snapshot_id
        entry = _psr_entries(psr.psr_master)["a.txt"]
        assert entry.category == "CONTENT_DIFFERENT"
        assert entry.temporal_state == "MASTER_APPARENTLY_NEWER"
        assert _psr_entries(psr.psr_reference)["a.txt"].category == "UNCHANGED"
        current = {item.relative_path: item for item in result.entries}
        assert current["a.txt"].comparison == "CONTENT_DIFFERENT"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_psr_reference_and_current_perspective_have_no_temporal_classification(
    tmp_path: Path,
) -> None:
    container, workspace, master, reference = _container(tmp_path)
    try:
        accepted = _accept(container, workspace)
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        os.utime(reference / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))

        result, psr = _analyze(container, workspace)

        assert (
            _psr_entries(psr.psr_reference)["a.txt"].category
            == "CONTENT_DIFFERENT"
        )
        assert _psr_entries(psr.psr_reference)["a.txt"].temporal_state == ""
        assert (
            _psr_entries(psr.psr_master)["a.txt"].temporal_state
            == "MASTER_APPARENTLY_NEWER"
        )
        assert all(not hasattr(item, "temporal_state") for item in result.entries)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_result_suppresses_temporal_classification(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    try:
        accepted = _accept(container, workspace)
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))
        original_capture = container.inventory_capture.capture

        def partial_reference(request):
            capture = original_capture(request)
            if request.root_id == workspace.references[0].reference_id:
                return InventoryCapture(
                    capture.root_id,
                    capture.revision_id,
                    replace(
                        capture.result,
                        status=CaptureStatus.PARTIAL,
                        availability=RootAvailability.PARTIALLY_READABLE,
                    ),
                    capture.entries,
                )
            return capture

        with patch.object(
            container.inventory_capture, "capture", side_effect=partial_reference
        ):
            result, psr = _analyze(container, workspace)

        assert result.validity.value == "PARTIAL"
        assert _psr_entries(psr.psr_master)["a.txt"].temporal_state == ""
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_stale_result_suppresses_temporal_classification(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    try:
        accepted = _accept(container, workspace)
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))
        original_capture = container.inventory_capture.capture
        changed = False

        def capture_then_change(request):
            nonlocal changed
            capture = original_capture(request)
            if not changed:
                changed = True
                current = container.facade.open_workspace(
                    OpenWorkspace(workspace.workspace_id)
                )
                container.facade.update_reference(UpdateReference(
                    workspace.workspace_id,
                    workspace.references[0].reference_id,
                    current.revision_id,
                    ReferenceChanges(name="Changed during analysis"),
                ))
            return capture

        with patch.object(
            container.inventory_capture, "capture", side_effect=capture_then_change
        ):
            result, psr = _analyze(container, workspace)

        assert result.freshness is Freshness.STALE
        assert _psr_entries(psr.psr_master)["a.txt"].temporal_state == ""
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_temporal_is_reconstructed_after_reopen(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    accepted = _accept(container, workspace)
    accepted_epoch = _accepted_epoch(accepted)
    os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))
    container.shutdown(timeout_seconds=1.0)

    reopened = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        workspace.workspace_id,
        str(tmp_path / "psr.sqlite"),
    )
    reopened.facade.executor = None
    try:
        reopened_workspace = reopened.facade.open_workspace(
            OpenWorkspace(workspace.workspace_id)
        )
        _result, psr = _analyze(reopened, reopened_workspace)
        assert psr.snapshot_id == accepted.snapshot.snapshot_id
        assert (
            _psr_entries(psr.psr_master)["a.txt"].temporal_state
            == "MASTER_APPARENTLY_NEWER"
        )
    finally:
        reopened.shutdown(timeout_seconds=1.0)


def test_temporal_does_not_change_snapshot_identity_or_digest(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        accepted = _accept(container, workspace)
        before = container.psr_store.get_state(
            workspace.workspace_id, reference_id
        ).active
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))

        _result, psr = _analyze(container, workspace)

        after = container.psr_store.get_state(
            workspace.workspace_id, reference_id
        ).active
        assert before is not None and after is not None
        assert before.identity.snapshot_id == after.identity.snapshot_id
        assert before.manifest_digest == after.manifest_digest
        assert psr.snapshot_id == before.identity.snapshot_id
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_invalid_master_result_has_no_temporal_entries(tmp_path: Path) -> None:
    container, workspace, master, _reference = _container(tmp_path)
    try:
        accepted = _accept(container, workspace)
        accepted_epoch = _accepted_epoch(accepted)
        os.utime(master / "a.txt", (accepted_epoch + 10, accepted_epoch + 10))
        original_capture = container.inventory_capture.capture

        def invalid_master(request):
            capture = original_capture(request)
            if request.root_id == "master":
                return InventoryCapture(
                    capture.root_id,
                    capture.revision_id,
                    replace(
                        capture.result,
                        status=CaptureStatus.INVALID,
                        availability=RootAvailability.UNAVAILABLE,
                    ),
                    capture.entries,
                )
            return capture

        with patch.object(
            container.inventory_capture, "capture", side_effect=invalid_master
        ):
            result, psr = _analyze(container, workspace)

        assert result.validity.value == "INVALID"
        assert psr.psr_master.status == "NOT_EVALUATED"
        assert psr.psr_master.entries == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


class _FixedClock:
    def __init__(self, value: str) -> None:
        self.value = value

    def now_iso(self) -> str:
        return self.value


def test_temporal_uses_active_snapshot_when_two_exist(tmp_path: Path) -> None:
    container, workspace, master, reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        container.psr_acceptance.clock = _FixedClock("2020-01-01T00:00:00+00:00")
        first = _accept(container, workspace)
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        container.psr_acceptance.clock = _FixedClock("2021-01-01T00:00:00+00:00")
        second = _accept(container, workspace)
        assert first.snapshot.snapshot_id != second.snapshot.snapshot_id
        between = datetime.fromisoformat(
            "2020-01-01T00:00:10+00:00"
        ).timestamp()
        os.utime(master / "a.txt", (between, between))

        result, psr = _analyze(container, workspace)

        assert result.validity.value == "COMPLETE"
        assert psr.snapshot_id == second.snapshot.snapshot_id
        entry = _psr_entries(psr.psr_master)["a.txt"]
        assert entry.category == "CONTENT_DIFFERENT"
        assert entry.temporal_state == "UNDETERMINED"
        assert entry.temporal_reason == "INSUFFICIENT_TEMPORAL_DIFFERENCE"
    finally:
        container.shutdown(timeout_seconds=1.0)
