"""Focused tests for historical PSR comparison results."""
from __future__ import annotations

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.psr.comparison import PsrComparisonService
from gipler_engine.application.psr.projection import project_comparison_inputs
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
from gipler_engine.domain.psr import (
    PsrComparisonOutcome,
    PsrComparisonRelation,
    PsrRelationStatus,
    ReferenceSnapshot,
    RootIdentity,
    SnapshotEntry,
    SnapshotIdentity,
    SnapshotMetadata,
)
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import (
    ReferenceId,
    RevisionId,
    RootId,
    SnapshotId,
    WorkspaceId,
)
from gipler_engine.domain.shared.paths import RelativePath

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64


def _snapshot_entry(path: str, *, kind: str = "FILE", digest: str = HASH_A,
                    link_target: str = "", mode: int = 0o644,
                    size: int = 1) -> SnapshotEntry:
    if kind == "FILE":
        return SnapshotEntry(
            RelativePath(path), EntryKind.FILE,
            content_hash=ContentFingerprint("sha256", digest),
            mode=mode, size=size,
        )
    if kind == "DIRECTORY":
        return SnapshotEntry(
            RelativePath(path), EntryKind.DIRECTORY, mode=mode, size=size
        )
    return SnapshotEntry(
        RelativePath(path), EntryKind.SYMLINK,
        link_target=link_target, mode=mode, size=size,
    )


def _snapshot(entries: tuple[SnapshotEntry, ...]) -> ReferenceSnapshot:
    return ReferenceSnapshot(
        identity=SnapshotIdentity(
            WorkspaceId("workspace-1"), ReferenceId("reference-1"),
            SnapshotId("snapshot-1"), 1,
        ),
        metadata=SnapshotMetadata(
            accepted_at="2026-11-22T10:00:00+00:00",
            capture_id="capture-snapshot",
            workspace_revision_id="rev-1",
            root_identity=RootIdentity(
                RootId("reference-1"), "/tmp/reference", "nfc",
                device=10, inode=20,
            ),
            capture_status=CaptureStatus.COMPLETE,
            capture_availability=RootAvailability.AVAILABLE,
            capture_secure=True,
        ),
        entries=entries,
    )


def _current(path: str, *, kind: EntryKind = EntryKind.FILE,
             digest: str = HASH_A, link_target: str = "",
             mode: int = 0o644, size: int = 1, mtime: float = 123.0,
             observation: ObservationState = ObservationState.STABLE) -> InventoryEntry:
    return InventoryEntry(
        root_id=RootId("current"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(
            size=size, mode=mode, mtime=mtime,
            link_target=link_target,
        ),
        fingerprint=(
            ContentFingerprint("sha256", digest)
            if kind is EntryKind.FILE
            and observation is ObservationState.STABLE
            else None
        ),
        link_target=link_target,
        observation=observation,
    )


def _capture(
    entries: tuple[InventoryEntry, ...],
    *,
    root_id: str = "reference-1",
    status: CaptureStatus = CaptureStatus.COMPLETE,
    root_path: str = "/tmp/reference",
    device: int = 10,
    inode: int = 20,
    normalization: str = "nfc",
) -> InventoryCapture:
    result = CaptureResult(
        RootId(root_id),
        status,
        RootAvailability.AVAILABLE,
        capture_id=f"capture-{root_id}",
        root_path=root_path,
        root_device=device,
        root_inode=inode,
        normalization=normalization,
        secure=True,
    )
    return InventoryCapture(RootId(root_id), RevisionId("rev-1"), result, entries)


def _effective(
    master_entries: tuple[InventoryEntry, ...],
    reference_entries: tuple[InventoryEntry, ...],
    *,
    reference_status: CaptureStatus = CaptureStatus.COMPLETE,
    master_status: CaptureStatus = CaptureStatus.COMPLETE,
    reference_device: int = 10,
    reference_inode: int = 20,
    reference_path: str = "/tmp/reference",
    master_device: int = 30,
    master_inode: int = 40,
    master_path: str = "/tmp/master",
    excluded: tuple[str, ...] = (),
    indeterminate: tuple[str, ...] = (),
) -> EffectiveInventory:
    return EffectiveInventory(
        workspace_id=WorkspaceId("workspace-1"),
        reference_id=ReferenceId("reference-1"),
        master_capture=_capture(
            master_entries, root_id="master", status=master_status,
            root_path=master_path, device=master_device, inode=master_inode,
            normalization="nfc",
        ),
        reference_capture=_capture(
            reference_entries, status=reference_status,
            root_path=reference_path, device=reference_device,
            inode=reference_inode, normalization="nfc",
        ),
        master_entries=master_entries,
        reference_entries=reference_entries,
        excluded_paths=tuple(RelativePath(path) for path in excluded),
        indeterminate_paths=tuple(
            RelativePath(path) for path in indeterminate
        ),
        rules_revision_id="rev-1",
    )


def _compare(
    snapshot: ReferenceSnapshot,
    master_entries: tuple[InventoryEntry, ...],
    reference_entries: tuple[InventoryEntry, ...],
    **kwargs,
):
    effective = _effective(master_entries, reference_entries, **kwargs)
    inputs = project_comparison_inputs(snapshot, effective)
    return PsrComparisonService().compare(
        snapshot, inputs, effective.reference_capture, effective.master_capture
    )


def _by_path(relation):
    return {entry.relative_path.value: entry for entry in relation.entries}


def test_snapshot_equal_to_reference_and_master() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    bundle = _compare(
        snapshot,
        (_current("a.txt"),),
        (_current("a.txt"),),
    )

    assert bundle.psr_reference.status is PsrRelationStatus.AVAILABLE
    assert bundle.psr_master.status is PsrRelationStatus.AVAILABLE
    assert _by_path(bundle.psr_reference)["a.txt"].category is (
        PsrComparisonOutcome.UNCHANGED
    )
    assert _by_path(bundle.psr_master)["a.txt"].category is (
        PsrComparisonOutcome.UNCHANGED
    )


def test_orientation_is_snapshot_left_and_current_right_for_both_relations() -> None:
    snapshot = _snapshot((_snapshot_entry("old.txt"),))
    reference = (_current("new.txt", digest=HASH_B),)
    master = (_current("new.txt", digest=HASH_B),)

    bundle = _compare(snapshot, master, reference)

    for relation in (bundle.psr_reference, bundle.psr_master):
        entries = _by_path(relation)
        assert entries["old.txt"].category is PsrComparisonOutcome.REMOVED
        assert entries["new.txt"].category is PsrComparisonOutcome.ADDED


def test_content_difference_and_same_content_different_names() -> None:
    snapshot = _snapshot((
        _snapshot_entry("changed.txt", digest=HASH_A),
        _snapshot_entry("old-name.txt", digest=HASH_C),
    ))
    reference = (
        _current("changed.txt", digest=HASH_B),
        _current("new-name.txt", digest=HASH_C),
    )

    bundle = _compare(snapshot, reference, reference)
    entries = _by_path(bundle.psr_reference)

    assert entries["changed.txt"].category is PsrComparisonOutcome.CONTENT_DIFFERENT
    assert entries["old-name.txt"].category is PsrComparisonOutcome.REMOVED
    assert entries["new-name.txt"].category is PsrComparisonOutcome.ADDED


def test_type_difference_marks_descendant_subtree_not_comparable() -> None:
    snapshot = _snapshot((
        _snapshot_entry("node", kind="DIRECTORY"),
        _snapshot_entry("node/child.txt", digest=HASH_B),
    ))
    reference = (_current("node", kind=EntryKind.FILE, digest=HASH_A),)

    bundle = _compare(snapshot, reference, reference)
    entries = _by_path(bundle.psr_reference)

    assert entries["node"].category is PsrComparisonOutcome.TYPE_DIFFERENT
    assert entries["node/child.txt"].category is PsrComparisonOutcome.NOT_COMPARABLE
    assert entries["node/child.txt"].evidence == ("ANCESTOR_TYPE_CONFLICT",)


def test_directories_are_structural_and_children_are_individual() -> None:
    snapshot = _snapshot((
        _snapshot_entry("docs", kind="DIRECTORY"),
        _snapshot_entry("docs/old.txt", digest=HASH_B),
    ))
    reference = (
        _current("docs", kind=EntryKind.DIRECTORY),
        _current("docs/new.txt", digest=HASH_C),
    )

    bundle = _compare(snapshot, reference, reference)
    entries = _by_path(bundle.psr_reference)

    assert entries["docs"].category is PsrComparisonOutcome.UNCHANGED
    assert entries["docs/old.txt"].category is PsrComparisonOutcome.REMOVED
    assert entries["docs/new.txt"].category is PsrComparisonOutcome.ADDED


def test_symlinks_compare_textual_targets() -> None:
    snapshot = _snapshot((
        _snapshot_entry("same-link", kind="SYMLINK", link_target="a.txt"),
        _snapshot_entry("changed-link", kind="SYMLINK", link_target="old.txt"),
    ))
    reference = (
        _current("same-link", kind=EntryKind.SYMLINK, link_target="a.txt"),
        _current("changed-link", kind=EntryKind.SYMLINK, link_target="new.txt"),
    )

    bundle = _compare(snapshot, reference, reference)
    entries = _by_path(bundle.psr_reference)

    assert entries["same-link"].category is PsrComparisonOutcome.UNCHANGED
    assert entries["changed-link"].category is PsrComparisonOutcome.CONTENT_DIFFERENT


def test_permissions_are_auxiliary_and_mtime_is_ignored() -> None:
    snapshot = _snapshot((
        _snapshot_entry("same.txt", mode=0o644),
        _snapshot_entry("changed.txt", digest=HASH_A, mode=0o644),
    ))
    reference = (
        _current("same.txt", mode=0o600, mtime=999.0),
        _current("changed.txt", digest=HASH_B, mode=0o600, mtime=999.0),
    )

    bundle = _compare(snapshot, reference, reference)
    entries = _by_path(bundle.psr_reference)

    assert entries["same.txt"].category is PsrComparisonOutcome.UNCHANGED
    assert entries["same.txt"].permissions_different is True
    assert entries["changed.txt"].category is PsrComparisonOutcome.CONTENT_DIFFERENT
    assert entries["changed.txt"].permissions_different is True
    master_entries = _by_path(bundle.psr_master)
    assert master_entries["same.txt"].permissions_different is True
    assert master_entries["changed.txt"].permissions_different is True


def test_mtime_only_does_not_change_classification() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt", mode=0o644),))
    reference = (_current("a.txt", mode=0o644, mtime=999.0),)

    bundle = _compare(snapshot, reference, reference)
    entry = _by_path(bundle.psr_reference)["a.txt"]

    assert entry.category is PsrComparisonOutcome.UNCHANGED
    assert entry.permissions_different is False


def test_observation_errors_do_not_become_removals() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    reference = (
        _current("a.txt", observation=ObservationState.ERROR),
    )

    bundle = _compare(snapshot, reference, reference)
    entry = _by_path(bundle.psr_reference)["a.txt"]

    assert entry.category is PsrComparisonOutcome.NOT_COMPARABLE
    assert "ERROR_ENTRY" in entry.evidence


def test_root_incompatibility_rejects_both_historical_relations() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    bundle = _compare(
        snapshot,
        (_current("a.txt"),),
        (_current("a.txt"),),
        reference_device=11,
    )

    for relation in (bundle.psr_reference, bundle.psr_master):
        assert relation.status is PsrRelationStatus.ROOT_IDENTITY_INCOMPATIBLE
        assert relation.entries == ()
        assert relation.causes == ("ROOT_IDENTITY_INCOMPATIBLE",)


def test_master_root_is_not_used_for_snapshot_lineage() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    bundle = _compare(
        snapshot,
        (_current("a.txt"),),
        (_current("a.txt"),),
        master_device=999,
        master_inode=888,
        master_path="/some/other/master",
    )

    assert bundle.psr_reference.status is PsrRelationStatus.AVAILABLE
    assert bundle.psr_master.status is PsrRelationStatus.AVAILABLE


def test_i_r_vendor_is_absent_from_psr_master_but_reference_is_unchanged() -> None:
    snapshot = _snapshot((
        _snapshot_entry("vendor", kind="DIRECTORY"),
        _snapshot_entry("vendor/lib.txt", digest=HASH_A),
    ))
    reference = (
        _current("vendor", kind=EntryKind.DIRECTORY),
        _current("vendor/lib.txt", digest=HASH_A),
    )
    digest_before = snapshot.manifest_digest
    entries_before = snapshot.entries

    bundle = _compare(
        snapshot,
        (),
        reference,
        indeterminate=("vendor",),
    )

    assert snapshot.manifest_digest == digest_before
    assert snapshot.entries == entries_before
    assert bundle.psr_reference.status is PsrRelationStatus.AVAILABLE
    assert _by_path(bundle.psr_reference)["vendor"].category is (
        PsrComparisonOutcome.UNCHANGED
    )
    assert _by_path(bundle.psr_reference)["vendor/lib.txt"].category is (
        PsrComparisonOutcome.UNCHANGED
    )
    assert bundle.psr_master.status is PsrRelationStatus.AVAILABLE
    assert bundle.psr_master.entries == ()


def test_i_r_directory_and_nested_rules_remove_only_covered_results() -> None:
    snapshot = _snapshot((
        _snapshot_entry("docs", kind="DIRECTORY"),
        _snapshot_entry("docs/other.txt", digest=HASH_B),
        _snapshot_entry("docs/special", kind="DIRECTORY"),
        _snapshot_entry("docs/special/file.txt", digest=HASH_C),
    ))

    bundle = _compare(
        snapshot,
        (),
        (),
        indeterminate=("docs/special", "docs/special/file.txt"),
    )
    entries = _by_path(bundle.psr_master)

    assert "docs/special" not in entries
    assert "docs/special/file.txt" not in entries
    assert entries["docs"].category is PsrComparisonOutcome.REMOVED
    assert entries["docs/other.txt"].category is PsrComparisonOutcome.REMOVED


def test_removing_i_r_reintroduces_snapshot_paths_in_psr_master() -> None:
    snapshot = _snapshot((
        _snapshot_entry("vendor", kind="DIRECTORY"),
        _snapshot_entry("vendor/lib.txt", digest=HASH_A),
    ))
    master = (
        _current("vendor", kind=EntryKind.DIRECTORY),
        _current("vendor/lib.txt", digest=HASH_A),
    )

    hidden = _compare(snapshot, (), master, indeterminate=("vendor",))
    visible = _compare(snapshot, master, master, indeterminate=())

    assert hidden.psr_master.entries == ()
    assert _by_path(visible.psr_master)["vendor"].category is (
        PsrComparisonOutcome.UNCHANGED
    )
    assert _by_path(visible.psr_master)["vendor/lib.txt"].category is (
        PsrComparisonOutcome.UNCHANGED
    )


def test_i_r_suppression_does_not_change_psr_reference_or_current_comparison() -> None:
    snapshot = _snapshot((_snapshot_entry("vendor/lib.txt", digest=HASH_A),))
    reference = (_current("vendor/lib.txt", digest=HASH_B),)
    master = (_current("vendor/lib.txt", digest=HASH_A),)
    effective = _effective(
        master, reference, indeterminate=("vendor",)
    )
    inputs = project_comparison_inputs(snapshot, effective)

    bundle = PsrComparisonService().compare(
        snapshot, inputs, effective.reference_capture, effective.master_capture
    )

    assert _by_path(bundle.psr_reference)["vendor/lib.txt"].category is (
        PsrComparisonOutcome.CONTENT_DIFFERENT
    )
    assert bundle.psr_master.entries == ()
    current_results = ComparisonService().compare_effective(effective)
    assert current_results == ()


def test_partial_reference_capture_keeps_psr_master_available_and_suppresses_i_r() -> None:
    snapshot = _snapshot((_snapshot_entry("vendor/lib.txt", digest=HASH_A),))
    reference = (_current("vendor/lib.txt", digest=HASH_A),)
    master = (_current("vendor/lib.txt", digest=HASH_A),)
    bundle = _compare(
        snapshot, master, reference,
        reference_status=CaptureStatus.PARTIAL,
        indeterminate=("vendor",),
    )

    assert bundle.psr_reference.status is PsrRelationStatus.NOT_EVALUATED
    assert bundle.psr_master.status is PsrRelationStatus.AVAILABLE
    assert bundle.psr_master.entries == ()


def test_non_complete_capture_makes_its_relation_not_evaluated() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    reference_partial = _compare(
        snapshot,
        (_current("a.txt"),),
        (_current("a.txt"),),
        reference_status=CaptureStatus.PARTIAL,
    )
    master_partial = _compare(
        snapshot,
        (_current("a.txt"),),
        (_current("a.txt"),),
        master_status=CaptureStatus.PARTIAL,
    )

    assert reference_partial.psr_reference.status is PsrRelationStatus.NOT_EVALUATED
    assert reference_partial.psr_reference.causes == (
        "REFERENCE_CAPTURE_NOT_COMPLETE",
    )
    assert reference_partial.psr_master.status is PsrRelationStatus.AVAILABLE

    assert master_partial.psr_master.status is PsrRelationStatus.NOT_EVALUATED
    assert master_partial.psr_master.causes == (
        "MASTER_CAPTURE_NOT_COMPLETE",
    )
    assert master_partial.psr_reference.status is PsrRelationStatus.AVAILABLE


def test_snapshot_is_immutable_deterministic_and_digest_is_stable() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"), _snapshot_entry("b.txt", digest=HASH_B)))
    entries_before = snapshot.entries
    digest_before = snapshot.manifest_digest
    reference = (_current("a.txt", digest=HASH_B),)

    first = _compare(snapshot, reference, reference)
    second = _compare(snapshot, reference, reference)

    assert first == second
    assert snapshot.entries == entries_before
    assert snapshot.manifest_digest == digest_before


def test_service_does_not_reapply_current_membership_filters() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    effective = _effective(
        (_current("master-excluded.txt"),),
        (_current("reference-excluded.txt"),),
        excluded=("reference-excluded.txt",),
    )
    inputs = project_comparison_inputs(snapshot, effective)
    bundle = PsrComparisonService().compare(
        snapshot, inputs, effective.reference_capture, effective.master_capture
    )

    assert "reference-excluded.txt" in _by_path(bundle.psr_reference)
    assert "master-excluded.txt" in _by_path(bundle.psr_master)


def test_bundle_uses_expected_relations_and_snapshot_id() -> None:
    snapshot = _snapshot((_snapshot_entry("a.txt"),))
    bundle = _compare(snapshot, (_current("a.txt"),), (_current("a.txt"),))

    assert bundle.snapshot_id == snapshot.identity.snapshot_id
    assert bundle.psr_reference.relation is PsrComparisonRelation.PSR_REFERENCE
    assert bundle.psr_master.relation is PsrComparisonRelation.PSR_MASTER
    assert set(bundle.psr_reference.counts) == {
        outcome.value for outcome in PsrComparisonOutcome
    }
