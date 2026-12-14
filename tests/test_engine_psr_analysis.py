"""Integration tests for PSR comparisons in the analysis lifecycle."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    CreateWorkspace,
    OpenWorkspace,
    PreparePlan,
    ReferenceChanges,
    ReferenceDraft,
    StartAnalysis,
    UpdateMembershipRules,
    UpdateReference,
)
from gipler_engine.contracts.errors import NotFound, StaleRevision
from gipler_engine.contracts.queries import PsrComparisonQuery
from gipler_engine.contracts.results import Freshness, Validity
from gipler_engine.domain.analysis.captures import (
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)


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


def _accept(container, workspace, reference_id: str):
    return container.facade.accept_reference_snapshot(
        AcceptReferenceSnapshot(workspace.workspace_id, reference_id)
    )


def _analyze(container, workspace, reference_id: str):
    handle = container.facade.start_analysis(StartAnalysis(
        workspace.workspace_id, (reference_id,)
    ))
    result = container.facade.get_analysis_result(handle.analysis_id)
    psr = container.facade.get_psr_comparison(
        PsrComparisonQuery(handle.analysis_id, reference_id)
    )
    return handle, result, psr


def _entries(relation):
    return {entry.relative_path: entry for entry in relation.entries}


def _corrupt_active_snapshot(path: Path, snapshot_id: str) -> None:
    with sqlite3.connect(str(path)) as connection:
        connection.execute(
            "UPDATE psr_snapshot SET manifest_digest = ? WHERE snapshot_id = ?",
            ("0" * 64, snapshot_id),
        )
        connection.commit()


def test_analysis_produces_three_perspectives_with_two_captures(tmp_path: Path) -> None:
    container, workspace, master, reference = _container(tmp_path)
    try:
        view = workspace.references[0]
        accepted = _accept(container, workspace, view.reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        original_capture = container.inventory_capture.capture
        captured: list[str] = []

        def tracked(request):
            captured.append(request.root_id)
            return original_capture(request)

        with patch.object(container.inventory_capture, "capture", side_effect=tracked):
            handle, result, psr = _analyze(container, workspace, view.reference_id)

        assert len(captured) == 2
        assert set(captured) == {"master", view.reference_id}
        assert result.validity is Validity.COMPLETE
        assert result.freshness is Freshness.CURRENT
        assert result.rules_revision_id == workspace.revision_id
        assert psr.status == "AVAILABLE"
        assert psr.analysis_id == handle.analysis_id
        assert psr.reference_id == view.reference_id
        assert psr.workspace_revision == workspace.revision_id
        assert psr.snapshot_id == accepted.snapshot.snapshot_id
        assert psr.validity is Validity.COMPLETE
        assert psr.freshness is Freshness.CURRENT
        assert psr.psr_reference is not None
        assert psr.psr_master is not None
        assert _entries(psr.psr_reference)["a.txt"].category == "CONTENT_DIFFERENT"
        assert _entries(psr.psr_master)["a.txt"].category == "CONTENT_DIFFERENT"
        current = {entry.relative_path: entry for entry in result.entries}
        assert current["a.txt"].comparison == "CONTENT_DIFFERENT"

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=AssertionError("query must not capture"),
        ):
            queried = container.facade.get_psr_comparison(
                PsrComparisonQuery(handle.analysis_id, view.reference_id)
            )
        assert queried == psr
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_no_accepted_snapshot_is_normal_and_historical_results_are_absent(
    tmp_path: Path,
) -> None:
    container, workspace, _master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.COMPLETE
        assert psr.status == "NO_ACCEPTED_PSR"
        assert psr.psr_reference is not None
        assert psr.psr_master is not None
        assert psr.psr_reference.status == "NO_ACCEPTED_PSR"
        assert psr.psr_master.status == "NO_ACCEPTED_PSR"
        assert psr.psr_reference.entries == ()
        assert psr.psr_master.entries == ()
        assert psr.snapshot_id == ""
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_corrupt_active_snapshot_does_not_fall_back_to_previous(
    tmp_path: Path,
) -> None:
    container, workspace, _master, reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        first = _accept(container, workspace, reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        second = _accept(container, workspace, reference_id)
        _corrupt_active_snapshot(
            tmp_path / "psr.sqlite", second.snapshot.snapshot_id
        )

        _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.COMPLETE
        assert psr.status == "SNAPSHOT_UNAVAILABLE"
        assert psr.psr_reference is not None
        assert psr.psr_master is not None
        assert psr.psr_reference.status == "SNAPSHOT_UNAVAILABLE"
        assert psr.psr_master.status == "SNAPSHOT_UNAVAILABLE"
        assert psr.causes
        with sqlite3.connect(str(tmp_path / "psr.sqlite")) as connection:
            previous_id = connection.execute(
                """
                SELECT previous_snapshot_id FROM psr_active
                WHERE workspace_id = ? AND reference_id = ?
                """,
                (workspace.workspace_id, reference_id),
            ).fetchone()[0]
        assert previous_id == first.snapshot.snapshot_id
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_root_incompatibility_affects_both_history_relations_only(
    tmp_path: Path,
) -> None:
    container, workspace, _master, reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        _accept(container, workspace, reference_id)
        old = tmp_path / "reference-old"
        reference.rename(old)
        reference.mkdir()
        (reference / "a.txt").write_text("new-root", encoding="utf-8")

        _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.COMPLETE
        assert psr.status == "ROOT_IDENTITY_INCOMPATIBLE"
        assert psr.psr_reference.status == "ROOT_IDENTITY_INCOMPATIBLE"
        assert psr.psr_master.status == "ROOT_IDENTITY_INCOMPATIBLE"
        assert psr.psr_reference.entries == ()
        assert psr.psr_master.entries == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_audit_i_r_vendor_is_excluded_only_from_psr_master(
    tmp_path: Path,
) -> None:
    container, workspace, master, reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        (master / "vendor").mkdir()
        (reference / "vendor").mkdir()
        (master / "vendor" / "lib.txt").write_text(
            "same", encoding="utf-8"
        )
        (reference / "vendor" / "lib.txt").write_text(
            "same", encoding="utf-8"
        )
        _accept(container, workspace, reference_id)
        current = container.facade.open_workspace(
            OpenWorkspace(workspace.workspace_id)
        )
        container.facade.update_membership_rules(UpdateMembershipRules(
            workspace.workspace_id,
            reference_id,
            current.revision_id,
            (("MASTER", "vendor"),),
        ))

        _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.COMPLETE
        current_entries = {
            entry.relative_path: entry for entry in result.entries
        }
        assert "vendor/lib.txt" not in current_entries
        assert psr.status == "AVAILABLE"
        reference_entries = _entries(psr.psr_reference)
        assert reference_entries["vendor/lib.txt"].category == "UNCHANGED"
        master_entries = _entries(psr.psr_master)
        assert "vendor" not in master_entries
        assert "vendor/lib.txt" not in master_entries

        current = container.facade.open_workspace(
            OpenWorkspace(workspace.workspace_id)
        )
        container.facade.update_membership_rules(UpdateMembershipRules(
            workspace.workspace_id,
            reference_id,
            current.revision_id,
            (),
        ))
        _handle, result, psr = _analyze(
            container, workspace, reference_id
        )
        assert _entries(psr.psr_master)["vendor/lib.txt"].category == (
            "UNCHANGED"
        )
        current_entries = {
            entry.relative_path: entry for entry in result.entries
        }
        assert current_entries["vendor/lib.txt"].comparison == "IDENTICAL"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_workspace_change_during_analysis_marks_result_stale(tmp_path: Path) -> None:
    container, workspace, _master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        _accept(container, workspace, reference_id)
        original_capture = container.inventory_capture.capture
        changed = False

        def capture_then_change(request):
            nonlocal changed
            capture = original_capture(request)
            if not changed:
                changed = True
                current = container.facade.open_workspace(OpenWorkspace(
                    workspace.workspace_id
                ))
                container.facade.update_reference(UpdateReference(
                    workspace.workspace_id,
                    reference_id,
                    current.revision_id,
                    ReferenceChanges(name="Changed during analysis"),
                ))
            return capture

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=capture_then_change,
        ):
            handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.freshness is Freshness.STALE
        assert psr.freshness is Freshness.STALE
        assert result.validity is Validity.COMPLETE
        with pytest.raises(StaleRevision):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id,
                (),
                result.revision_id,
                workspace.workspace_id,
                handle.analysis_id,
            ))
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_capture_degrades_only_its_historical_relation(
    tmp_path: Path,
) -> None:
    container, workspace, _master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        _accept(container, workspace, reference_id)
        original_capture = container.inventory_capture.capture

        def partial_reference_capture(request):
            capture = original_capture(request)
            if request.root_id == reference_id:
                result = replace(
                    capture.result,
                    status=CaptureStatus.PARTIAL,
                    availability=RootAvailability.PARTIALLY_READABLE,
                )
                return InventoryCapture(
                    capture.root_id, capture.revision_id, result, capture.entries
                )
            return capture

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=partial_reference_capture,
        ):
            _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.PARTIAL
        assert psr.status == "MIXED"
        assert psr.validity is Validity.PARTIAL
        assert psr.psr_reference.status == "NOT_EVALUATED"
        assert psr.psr_master.status == "AVAILABLE"
        assert psr.psr_reference.entries == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_invalid_master_capture_makes_only_psr_master_not_evaluated(
    tmp_path: Path,
) -> None:
    container, workspace, _master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        _accept(container, workspace, reference_id)
        original_capture = container.inventory_capture.capture

        def invalid_master_capture(request):
            capture = original_capture(request)
            if request.root_id == "master":
                result = replace(
                    capture.result,
                    status=CaptureStatus.INVALID,
                    availability=RootAvailability.UNAVAILABLE,
                )
                return InventoryCapture(
                    capture.root_id, capture.revision_id, result, capture.entries
                )
            return capture

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=invalid_master_capture,
        ):
            _handle, result, psr = _analyze(container, workspace, reference_id)

        assert result.validity is Validity.INVALID
        assert psr.status == "MIXED"
        assert psr.validity is Validity.INVALID
        assert psr.psr_reference.status == "AVAILABLE"
        assert psr.psr_master.status == "NOT_EVALUATED"
        assert psr.psr_master.causes == ("MASTER_CAPTURE_NOT_COMPLETE",)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_concurrent_acceptance_does_not_change_pinned_snapshot(tmp_path: Path) -> None:
    container, workspace, _master, reference = _container(tmp_path)
    second_container = None
    try:
        reference_id = workspace.references[0].reference_id
        first = _accept(container, workspace, reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        second_container = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            workspace.workspace_id,
            str(tmp_path / "psr.sqlite"),
        )
        second_container.facade.executor = None
        original_capture = container.inventory_capture.capture
        accepted = False

        def capture_then_accept(request):
            nonlocal accepted
            capture = original_capture(request)
            if not accepted:
                accepted = True
                _accept(second_container, workspace, reference_id)
            return capture

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=capture_then_accept,
        ):
            _handle, _result, psr = _analyze(container, workspace, reference_id)

        assert psr.snapshot_id == first.snapshot.snapshot_id
        assert _entries(psr.psr_reference)["a.txt"].category == "CONTENT_DIFFERENT"
        active = container.psr_store.get_active(
            workspace.workspace_id, reference_id
        )
        assert active is not None
        assert active.identity.snapshot_id != first.snapshot.snapshot_id
    finally:
        if second_container is not None:
            second_container.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_psr_query_rejects_unknown_or_mismatched_analysis(tmp_path: Path) -> None:
    container, workspace, _master, _reference = _container(tmp_path)
    try:
        reference_id = workspace.references[0].reference_id
        handle, _result, _psr = _analyze(container, workspace, reference_id)

        with pytest.raises(NotFound):
            container.facade.get_psr_comparison(
                PsrComparisonQuery(handle.analysis_id, "other-reference")
            )
        with pytest.raises(NotFound):
            container.facade.get_psr_comparison(
                PsrComparisonQuery("missing-analysis", reference_id)
            )
    finally:
        container.shutdown(timeout_seconds=1.0)
