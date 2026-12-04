"""Scope projection and initial-scope review proposals."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from gipler_engine.application.analysis.scope import project_reference_scope
from gipler_engine.application.scope.initialization import (
    build_reference_scope_initialization,
)
from gipler_engine.contracts.results import ScopeState
from gipler_engine.domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.inventory.entries import EntryKind, InventoryEntry
from gipler_engine.domain.inventory.values import ContentFingerprint, EntryMetadata
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.domain.workspace.entities import ReferenceScope
from gipler_engine.domain.workspace.values import ScopeInitializationState


def _entry(path: str, kind: EntryKind = EntryKind.FILE) -> InventoryEntry:
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(size=1, mode=0o644, mtime=1.0),
        fingerprint=(
            ContentFingerprint("sha256", f"hash:{path}")
            if kind is EntryKind.FILE else None
        ),
    )


def _capture(entries, *, root_id="reference", root_path="/ref",
             device=1, inode=2) -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id),
        status=CaptureStatus.COMPLETE,
        root_path=root_path,
        root_device=device,
        root_inode=inode,
        secure=True,
    )
    return InventoryCapture(
        root_id=RootId(root_id),
        revision_id=RevisionId("rev"),
        result=result,
        entries=tuple(entries),
    )


def _snapshot(*paths: str):
    return SimpleNamespace(
        identity=SimpleNamespace(snapshot_id="snap-1"),
        manifest_digest="digest-1",
        entries=tuple(
            SimpleNamespace(
                relative_path=RelativePath(path),
                kind=EntryKind.FILE,
            )
            for path in paths
        ),
    )


def _effective(master, reference=()):
    return SimpleNamespace(
        master_entries=tuple(master),
        reference_entries=tuple(reference),
    )


def _scope(paths=(), state=ScopeInitializationState.COMPLETE) -> ReferenceScope:
    return ReferenceScope(
        state=state,
        snapshot_id="snap-1",
        manifest_digest="digest-1",
        root_path="/ref",
        root_device=1,
        root_inode=2,
        excluded_master_paths=tuple(RelativePath(path) for path in paths),
    )


def test_complete_scope_filters_exact_reviewed_paths_not_future_children() -> None:
    master = (
        _entry("tests"),
        _entry("tests/a.txt"),
        _entry("tests/new.txt"),
        _entry("keep.txt"),
    )
    snapshot = _snapshot("tests/a.txt", "keep.txt")
    reference = _capture((_entry("tests/a.txt"), _entry("keep.txt")))
    projection = project_reference_scope(
        _effective(master, reference.entries),
        _scope(("tests/a.txt",)),
        snapshot,
        reference,
    )
    assert projection.state is ScopeState.COMPLETE
    assert [entry.relative_path.value for entry in projection.master_entries] == [
        "tests", "tests/new.txt", "keep.txt",
    ]
    assert projection.out_of_scope_master_paths == ("tests/a.txt",)


def test_pending_and_legacy_do_not_filter() -> None:
    master = (_entry("new.txt"),)
    for scope, expected in (
        (None, ScopeState.LEGACY),
        (_scope(state=ScopeInitializationState.PENDING), ScopeState.PENDING),
    ):
        projection = project_reference_scope(
            _effective(master),
            scope,
            None,
            _capture(()),
        )
        assert projection.state is expected
        assert projection.master_entries == master


def test_review_required_on_snapshot_root_or_structure_change() -> None:
    scope = _scope()
    reference = _capture((_entry("present.txt"),), root_path="/other")
    projection = project_reference_scope(
        _effective((_entry("present.txt"),)),
        scope,
        _snapshot("present.txt"),
        reference,
    )
    assert projection.state is ScopeState.REVIEW_REQUIRED
    assert "SCOPE_REFERENCE_ROOT_CHANGED" in projection.review_reasons


def test_scope_initialization_proposals_keep_exact_candidate_paths() -> None:
    master = _capture((
        _entry("tests", EntryKind.DIRECTORY),
        _entry("tests/a.txt"),
        _entry("tests/sub", EntryKind.DIRECTORY),
        _entry("tests/sub/b.txt"),
        _entry("keep.txt"),
    ), root_id="master", root_path="/master")
    snapshot = SimpleNamespace(
        snapshot_id="snap-1",
        manifest_digest="digest-1",
        root_path="/reference",
        entries=(
            SimpleNamespace(relative_path="keep.txt", kind="FILE"),
            SimpleNamespace(relative_path="only-reference.txt", kind="FILE"),
        ),
    )
    proposal = build_reference_scope_initialization(
        workspace_id="W",
        reference_id="A",
        master_root="/master",
        master_capture=master,
        snapshot=snapshot,
    )
    assert proposal.master_only_paths == (
        "tests", "tests/a.txt", "tests/sub", "tests/sub/b.txt",
    )
    assert proposal.master_only_candidate_paths == proposal.master_only_paths
    assert proposal.snapshot_only_paths == ("only-reference.txt",)
    root = proposal.master_only_nodes[0]
    assert root.relative_path == "tests"
    assert root.checked_by_default is True
    assert root.children
    assert proposal.snapshot_only_nodes[0].checked_by_default is False


def test_unsafe_snapshot_directory_with_present_child_is_not_candidate() -> None:
    master = _capture((_entry("vendor/present.txt"),), root_id="master",
                      root_path="/master")
    snapshot = SimpleNamespace(
        snapshot_id="snap-1",
        manifest_digest="digest-1",
        root_path="/reference",
        entries=(
            SimpleNamespace(relative_path="vendor", kind="DIRECTORY"),
            SimpleNamespace(relative_path="vendor/present.txt", kind="FILE"),
            SimpleNamespace(relative_path="vendor/missing.txt", kind="FILE"),
        ),
    )
    proposal = build_reference_scope_initialization(
        workspace_id="W",
        reference_id="A",
        master_root="/master",
        master_capture=master,
        snapshot=snapshot,
    )
    assert "vendor" in proposal.snapshot_only_paths
    assert "vendor" not in proposal.snapshot_only_candidate_paths
    assert "vendor/missing.txt" in proposal.snapshot_only_candidate_paths


def test_initial_directory_selection_does_not_hide_future_children() -> None:
    master = (
        _entry("tests", EntryKind.DIRECTORY),
        _entry("tests/a.txt"),
        _entry("tests/new.txt"),
    )
    snapshot = _snapshot("keep.txt")
    reference = _capture((_entry("keep.txt"),))
    projection = project_reference_scope(
        _effective(master, reference.entries),
        _scope(("tests", "tests/a.txt")),
        snapshot,
        reference,
    )
    assert [entry.relative_path.value for entry in projection.master_entries] == [
        "tests/new.txt",
    ]
