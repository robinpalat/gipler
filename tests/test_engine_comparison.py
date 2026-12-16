"""Comparison and read-model tests using isolated temporary data."""
from __future__ import annotations

import ast
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import EffectiveInventory, MembershipService
from gipler_engine.application.readmodels.assembler import ReadModelAssembler
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AddReference,
    CreateWorkspace,
    ReferenceDraft,
    StartAnalysis,
    UpdateMembershipRules,
)
from gipler_engine.contracts.queries import (
    ComparisonQuery,
    EntryQuery,
    FindingQuery,
    RelevantQuery,
)
from gipler_engine.contracts.errors import ValidationError
from gipler_engine.contracts.results import TaskState, Validity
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
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId, WorkspaceId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository

ROOT = Path(__file__).resolve().parents[1]


def _entry(path: str, kind: EntryKind = EntryKind.FILE,
           fingerprint: str | None = None,
           observation: ObservationState = ObservationState.STABLE,
           mode: int = 0o644, mtime: float = 1.0,
           link_target: str = "") -> InventoryEntry:
    has_fingerprint = kind is EntryKind.FILE and observation is ObservationState.STABLE
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(size=len(path), mode=mode, mtime=mtime,
                               link_target=link_target),
        fingerprint=(
            ContentFingerprint("sha256", fingerprint or f"hash:{path}")
            if has_fingerprint and fingerprint != ""
            else None
        ),
        link_target=link_target,
        observation=observation,
    )


def _capture(entries: tuple[InventoryEntry, ...], root_id: str = "master",
             status: CaptureStatus = CaptureStatus.COMPLETE,
             errors: tuple[str, ...] = (),
             capture_id: str = "cap") -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id), status=status,
        availability=RootAvailability.AVAILABLE, errors=errors,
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
    return InventoryCapture(RootId(root_id), RevisionId("rev-rules"), result, mapped)


def _effective(master_entries: tuple[InventoryEntry, ...],
               reference_entries: tuple[InventoryEntry, ...],
               indeterminate: tuple[str, ...] = (),
               excluded: tuple[str, ...] = (),
               master_status: CaptureStatus = CaptureStatus.COMPLETE,
               reference_status: CaptureStatus = CaptureStatus.COMPLETE,
               master_errors: tuple[str, ...] = (),
               reference_errors: tuple[str, ...] = ()) -> EffectiveInventory:
    master_capture = _capture(master_entries, "master", master_status,
                              master_errors, "cap-master")
    reference_capture = _capture(reference_entries, "reference", reference_status,
                                 reference_errors, "cap-reference")
    return EffectiveInventory(
        workspace_id=WorkspaceId("workspace-1"),
        reference_id=ReferenceId("A"),
        master_capture=master_capture,
        reference_capture=reference_capture,
        master_entries=master_capture.entries,
        reference_entries=reference_capture.entries,
        indeterminate_paths=tuple(RelativePath(path) for path in indeterminate),
        excluded_paths=tuple(RelativePath(path) for path in excluded),
        rules_revision_id="rev-rules",
    )


def _results(effective: EffectiveInventory):
    return ComparisonService().compare_effective(effective)


def _by_path(results) -> dict[str, object]:
    return {result.relative_path.value: result for result in results}


def _assembled(effective: EffectiveInventory):
    results = _results(effective)
    return ReadModelAssembler().analysis_result("analysis-1", effective, results), results


def _wait_result(container, handle, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = container.facade.get_analysis_status(handle.analysis_id)
        if status.state in {
            TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
            TaskState.CANCELLED,
        }:
            break
        time.sleep(0.01)
    return container.facade.get_analysis_result(handle.analysis_id)


def test_new_and_missing_entries(tmp_path: Path) -> None:
    effective = _effective((_entry("new.txt"),), (_entry("missing.txt"),))
    results = _by_path(_results(effective))
    assert results["new.txt"].outcome.value == "ONLY_MASTER"
    assert results["missing.txt"].outcome.value == "ONLY_REFERENCE"


def test_identical_and_modified_regular_files(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("same.txt", fingerprint="same"), _entry("changed.txt", fingerprint="left")),
        (_entry("same.txt", fingerprint="same"), _entry("changed.txt", fingerprint="right")),
    )
    results = _by_path(_results(effective))
    assert results["same.txt"].outcome.value == "IDENTICAL"
    assert results["changed.txt"].outcome.value == "CONTENT_DIFFERENT"


def test_type_difference_and_empty_directories(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("both", EntryKind.DIRECTORY), _entry("empty", EntryKind.DIRECTORY),
         _entry("conflict", EntryKind.FILE)),
        (_entry("both", EntryKind.DIRECTORY), _entry("empty", EntryKind.DIRECTORY),
         _entry("conflict", EntryKind.DIRECTORY)),
    )
    results = _by_path(_results(effective))
    assert results["both"].outcome.value == "IDENTICAL"
    assert results["empty"].outcome.value == "IDENTICAL"
    assert results["conflict"].outcome.value == "TYPE_CONFLICT"


def test_directory_vs_file_blocks_subtree_and_keeps_other_results(tmp_path: Path) -> None:
    effective = _effective(
        (
            _entry("data", EntryKind.DIRECTORY),
            _entry("data/child.txt"),
            _entry("outside.txt"),
        ),
        (_entry("data", EntryKind.FILE), _entry("outside.txt")),
    )
    results = _by_path(_results(effective))
    assert results["data"].outcome.value == "TYPE_CONFLICT"
    assert results["data/child.txt"].outcome.value == "NOT_COMPARABLE"
    assert "ANCESTOR_TYPE_CONFLICT" in results["data/child.txt"].evidence.codes
    assert "data/child.txt" not in results or results["data/child.txt"].outcome.value != "ONLY_MASTER"
    assert results["outside.txt"].outcome.value == "IDENTICAL"


def test_symlinks_identical_modified_type_and_broken(tmp_path: Path) -> None:
    effective = _effective(
        (
            _entry("same-link", EntryKind.SYMLINK, link_target="target"),
            _entry("changed-link", EntryKind.SYMLINK, link_target="a"),
            _entry("type-link", EntryKind.SYMLINK, link_target="target"),
            _entry("broken", EntryKind.SYMLINK, link_target="missing"),
        ),
        (
            _entry("same-link", EntryKind.SYMLINK, link_target="target"),
            _entry("changed-link", EntryKind.SYMLINK, link_target="b"),
            _entry("type-link", EntryKind.FILE),
            _entry("broken", EntryKind.SYMLINK, link_target="missing"),
        ),
    )
    results = _by_path(_results(effective))
    assert results["same-link"].outcome.value == "IDENTICAL"
    assert results["changed-link"].outcome.value == "CONTENT_DIFFERENT"
    assert results["type-link"].outcome.value == "TYPE_CONFLICT"
    assert results["broken"].outcome.value == "IDENTICAL"


def test_symlink_target_error_is_not_comparable(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("link", EntryKind.SYMLINK, link_target=""),),
        (_entry("link", EntryKind.SYMLINK, link_target=""),),
    )
    result = _by_path(_results(effective))["link"]
    assert result.outcome.value == "NOT_COMPARABLE"
    assert "SYMLINK_TARGET_ERROR" in result.evidence.codes


def test_permissions_are_auxiliary_and_relevant_without_modifying_content(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("script.sh", fingerprint="same", mode=0o644),),
        (_entry("script.sh", fingerprint="same", mode=0o755),),
    )
    assembled, results = _assembled(effective)
    result = _by_path(results)["script.sh"]
    assert result.outcome.value == "IDENTICAL"
    assert [item.kind for item in result.auxiliary] == ["PERMISSIONS"]
    assert assembled.result.auxiliary_counts == {"PERMISSIONS": 1}
    assert assembled.result.entries[0].relevant is True


def test_timestamps_do_not_create_differences(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("same.txt", fingerprint="same", mtime=1.0),),
        (_entry("same.txt", fingerprint="same", mtime=999.0),),
    )
    result = _by_path(_results(effective))["same.txt"]
    assert result.outcome.value == "IDENTICAL"
    assert result.auxiliary == ()


def test_missing_fingerprint_unstable_and_error_entries_are_not_comparable(tmp_path: Path) -> None:
    effective = _effective(
        (
            _entry("hash-missing", fingerprint=""),
            _entry("unstable", fingerprint="h", observation=ObservationState.UNSTABLE),
            _entry("error", fingerprint="h", observation=ObservationState.ERROR),
        ),
        (
            _entry("hash-missing", fingerprint=""),
            _entry("unstable", fingerprint="h", observation=ObservationState.UNSTABLE),
            _entry("error", fingerprint="h", observation=ObservationState.ERROR),
        ),
    )
    results = _by_path(_results(effective))
    assert results["hash-missing"].outcome.value == "NOT_COMPARABLE"
    assert "HASH_UNAVAILABLE" in results["hash-missing"].evidence.codes
    assert results["unstable"].outcome.value == "NOT_COMPARABLE"
    assert "UNSTABLE_ENTRY" in results["unstable"].evidence.codes
    assert results["error"].outcome.value == "NOT_COMPARABLE"
    assert "ERROR_ENTRY" in results["error"].evidence.codes


def test_e_r_path_is_suppressed_from_comparison_results(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("excluded.txt"),),
        (),
        excluded=("excluded.txt",),
    )
    # E_R stays exclusive to the reference inventory: the master entry is kept
    # there, but it is not presented as a residual ONLY_MASTER difference.
    assert "excluded.txt" in {
        entry.relative_path.value for entry in effective.master_entries
    }
    assert _by_path(_results(effective)) == {}


def test_raw_and_effective_paths_share_the_same_suppressions(
    tmp_path: Path,
) -> None:
    effective = _effective(
        (
            _entry("excluded.txt"),
            _entry("indeterminate.txt"),
            _entry("same.txt"),
        ),
        (_entry("same.txt"),),
        indeterminate=("indeterminate.txt",),
        excluded=("excluded.txt",),
    )
    service = ComparisonService()
    raw = service.compare(
        effective.master_entries,
        effective.reference_entries,
        indeterminate_paths=effective.indeterminate_paths,
        excluded_paths=effective.excluded_paths,
    )
    effective_results = service.compare_effective(effective)
    assert [
        (r.relative_path.value, r.outcome) for r in raw
    ] == [
        (r.relative_path.value, r.outcome) for r in effective_results
    ]
    assert {r.relative_path.value for r in raw} == {"same.txt"}
    # Sin rutas, el camino crudo conserva su comportamiento primitivo.
    unsuppressed = service.compare(
        effective.master_entries, effective.reference_entries
    )
    assert "excluded.txt" in {
        r.relative_path.value for r in unsuppressed
    }


def test_i_r_reference_only_path_does_not_create_artificial_missing(tmp_path: Path) -> None:
    effective = _effective(
        (),
        (_entry("indeterminate.txt"),),
        indeterminate=("indeterminate.txt",),
    )
    assert _by_path(_results(effective)) == {}


def test_comparison_does_not_mutate_effective_inventories(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("excluded.txt"), _entry("same.txt")),
        (_entry("same.txt"),),
        excluded=("excluded.txt",),
        indeterminate=("never-present.txt",),
    )
    before_master = effective.master_entries
    before_reference = effective.reference_entries
    results = _results(effective)
    assert effective.master_entries == before_master
    assert effective.reference_entries == before_reference
    assert all(any(entry is original for original in before_master)
               for entry in effective.master_entries)
    assert "excluded.txt" not in _by_path(results)
    assert _by_path(results)["same.txt"].outcome.value == "IDENTICAL"


def test_partial_capture_keeps_valid_entries_and_global_validity(tmp_path: Path) -> None:
    effective = _effective(
        (_entry("same.txt"),),
        (_entry("same.txt"),),
        master_status=CaptureStatus.PARTIAL,
        master_errors=("READ_ERROR:other",),
    )
    assembled, results = _assembled(effective)
    assert results[0].outcome.value == "IDENTICAL"
    assert assembled.result.validity is Validity.PARTIAL
    assert any("READ_ERROR" in finding.message for finding in assembled.result.findings)
    assert any(finding.code == "READ_ERROR" for finding in assembled.result.findings)
    read_error = next(
        finding for finding in assembled.result.findings
        if finding.code == "READ_ERROR"
    )
    assert read_error.evidence == (read_error.message,)
    assert assembled.result.finding_count >= 1


def test_invalid_capture_does_not_produce_effective_comparison(tmp_path: Path) -> None:
    master = tmp_path / "master"
    master.mkdir()
    reference = tmp_path / "reference"
    # Intentionally missing reference root.
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS", str(master), ReferenceDraft("R", str(reference))
    ))
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle = container.facade.start_analysis(StartAnalysis(
            view.workspace_id, (view.references[0].reference_id,)
        ))
        result = _wait_result(container, handle)
        assert result.validity is Validity.INVALID
        assert result.entries == ()
        assert result.counts["ONLY_MASTER"] == 0
        assert any("ROOT_NOT_FOUND" in finding.message for finding in result.findings)
        assert any(finding.code == "ROOT_NOT_FOUND" for finding in result.findings)
        root_error = next(
            finding for finding in result.findings
            if finding.code == "ROOT_NOT_FOUND"
        )
        assert root_error.evidence == (root_error.message,)
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_read_models_counts_queries_and_capture_identification(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "same.txt").write_text("same", encoding="utf-8")
    (reference / "same.txt").write_text("same", encoding="utf-8")
    (master / "new.txt").write_text("new", encoding="utf-8")
    (master / "changed.txt").write_text("left", encoding="utf-8")
    (reference / "changed.txt").write_text("right", encoding="utf-8")
    (master / "permissions.txt").write_text("permissions", encoding="utf-8")
    (reference / "permissions.txt").write_text("permissions", encoding="utf-8")
    os.chmod(master / "permissions.txt", 0o644)
    os.chmod(reference / "permissions.txt", 0o600)
    (master / "conflict").write_text("file", encoding="utf-8")
    (reference / "conflict").mkdir()
    (reference / "conflict" / "child.txt").write_text("child", encoding="utf-8")

    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS", str(master), ReferenceDraft("R", str(reference))
    ))
    reference_id = view.references[0].reference_id
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle = container.facade.start_analysis(StartAnalysis(
            view.workspace_id, (reference_id,)
        ))
        result = _wait_result(container, handle)
        assert result.workspace_id == view.workspace_id
        assert result.reference_id == reference_id
        assert result.master_capture_id
        assert result.reference_capture_id
        assert result.rules_revision_id
        assert result.counts["IDENTICAL"] >= 2
        assert result.counts["ONLY_MASTER"] == 1
        assert result.counts["CONTENT_DIFFERENT"] == 1
        assert result.counts["TYPE_CONFLICT"] == 1
        assert result.auxiliary_counts["PERMISSIONS"] >= 1
        assert result.finding_count >= 1

        all_page = container.facade.query_entries(EntryQuery(
            view.workspace_id, reference_id, analysis_id=handle.analysis_id
        ))
        assert all_page.total == len(result.entries)
        new_page = container.facade.query_entries(EntryQuery(
            view.workspace_id, reference_id, analysis_id=handle.analysis_id,
            comparison="ONLY_MASTER",
        ))
        assert new_page.total == 1
        relevant_page = container.facade.query_relevant(RelevantQuery(
            view.workspace_id, reference_id, analysis_id=handle.analysis_id
        ))
        assert relevant_page.total >= 3
        comparison = container.facade.get_comparison(ComparisonQuery(
            handle.analysis_id, reference_id, "changed.txt"
        ))
        assert comparison.outcome == "CONTENT_DIFFERENT"
        findings = container.facade.get_findings(FindingQuery(
            handle.analysis_id, reference_id
        ))
        assert findings.total >= 1
        findings_only = container.facade.query_entries(EntryQuery(
            view.workspace_id, reference_id, analysis_id=handle.analysis_id,
            only_findings=True,
        ))
        assert findings_only.total >= 1
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_membership_filters_before_comparison(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "vendor").mkdir()
    (master / "vendor" / "x.txt").write_text("x", encoding="utf-8")
    (reference / "vendor").mkdir()
    (reference / "vendor" / "x.txt").write_text("x", encoding="utf-8")
    (master / "same.txt").write_text("same", encoding="utf-8")
    (reference / "same.txt").write_text("same", encoding="utf-8")
    (master / "excluded.txt").write_text("excluded", encoding="utf-8")

    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS", str(master), ReferenceDraft("R", str(reference))
    ))
    reference_id = view.references[0].reference_id
    view = workspace_service.update_membership_rules(UpdateMembershipRules(
        view.workspace_id, reference_id, view.revision_id,
        (("MASTER", "vendor"), ("REFERENCE", "excluded.txt")),
    ))
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle = container.facade.start_analysis(StartAnalysis(
            view.workspace_id, (reference_id,)
        ))
        result = _wait_result(container, handle)
        paths = {entry.relative_path: entry for entry in result.entries}
        assert "vendor/x.txt" not in paths
        assert "excluded.txt" not in paths
        assert paths["same.txt"].comparison == "IDENTICAL"
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_running_analysis_can_be_cancelled(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "a.txt").write_text("a", encoding="utf-8")
    (reference / "a.txt").write_text("a", encoding="utf-8")
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS", str(master), ReferenceDraft("R", str(reference))
    ))
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    real_capture = container.inventory_capture.capture

    def slow_capture(request):
        time.sleep(0.2)
        return real_capture(request)

    try:
        with patch.object(container.inventory_capture, "capture", side_effect=slow_capture):
            handle = container.facade.start_analysis(StartAnalysis(
                view.workspace_id, (view.references[0].reference_id,)
            ))
            cancelled = container.facade.cancel_analysis(handle.analysis_id)
            assert cancelled.accepted is True
            deadline = time.monotonic() + 5.0
            status = container.facade.get_analysis_status(handle.analysis_id)
            while time.monotonic() < deadline and status.state not in {
                TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED,
            }:
                time.sleep(0.01)
                status = container.facade.get_analysis_status(handle.analysis_id)
            assert status.state is TaskState.CANCELLED
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_references_are_independent_in_comparison(tmp_path: Path) -> None:
    master = tmp_path / "master"
    ref_a = tmp_path / "ref-a"
    ref_b = tmp_path / "ref-b"
    for directory in (master, ref_a, ref_b):
        directory.mkdir()
    (master / "a.txt").write_text("a", encoding="utf-8")
    (master / "b.txt").write_text("b", encoding="utf-8")
    (ref_a / "a.txt").write_text("a", encoding="utf-8")
    (ref_b / "b.txt").write_text("b", encoding="utf-8")
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    workspace_service = WorkspaceService(store)
    view = workspace_service.create_workspace(CreateWorkspace(
        "WS", str(master), ReferenceDraft("A", str(ref_a))
    ))
    view = workspace_service.add_reference(AddReference(
        view.workspace_id, view.revision_id, ReferenceDraft("B", str(ref_b))
    ))
    ref_a_id, ref_b_id = [item.reference_id for item in view.references]
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    try:
        handle_a = container.facade.start_analysis(StartAnalysis(view.workspace_id, (ref_a_id,)))
        handle_b = container.facade.start_analysis(StartAnalysis(view.workspace_id, (ref_b_id,)))
        result_a = _wait_result(container, handle_a)
        result_b = _wait_result(container, handle_b)
        assert [entry.relative_path for entry in result_a.entries] == ["a.txt", "b.txt"]
        assert [entry.relative_path for entry in result_b.entries] == ["a.txt", "b.txt"]
        assert result_a.reference_id == ref_a_id
        assert result_b.reference_id == ref_b_id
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


def test_comparison_architecture_boundaries() -> None:
    comparison_files = [
        ROOT / "gipler_engine" / "domain" / "comparison" / "policy.py",
        ROOT / "gipler_engine" / "domain" / "comparison" / "results.py",
        ROOT / "gipler_engine" / "application" / "analysis" / "comparison.py",
        ROOT / "gipler_engine" / "application" / "readmodels" / "assembler.py",
    ]
    forbidden = {
        "gipler_engine.infrastructure",
        "gipler_engine.application.operations",
        "gipler_engine.domain.operations",
        "gipler_engine.domain.git",
        "PySide6", "PyQt5", "PyQt6",
    }
    for path in comparison_files:
        for imported in _imports(path):
            assert not imported.startswith("gipler."), f"{path}: legacy import {imported}"
            assert not any(imported == item or imported.startswith(item + ".")
                           for item in forbidden), f"{path}: forbidden import {imported}"
