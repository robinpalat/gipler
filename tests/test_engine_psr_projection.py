"""Tests for pure PSR snapshot-to-inventory projection helpers."""
from __future__ import annotations

import pytest

from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.psr.projection import (
    PsrProjectedInputs,
    project_comparison_inputs,
    project_snapshot_entries,
    snapshot_entry_to_inventory_entry,
)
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


def _file(path: str, digest: str = HASH_A, mode: int = 0o644,
          size: int = 3) -> SnapshotEntry:
    return SnapshotEntry(
        RelativePath(path),
        EntryKind.FILE,
        content_hash=ContentFingerprint("sha256", digest),
        mode=mode,
        size=size,
    )


def _directory(path: str, mode: int = 0o755) -> SnapshotEntry:
    return SnapshotEntry(RelativePath(path), EntryKind.DIRECTORY, mode=mode)


def _symlink(path: str, target: str = "target") -> SnapshotEntry:
    return SnapshotEntry(
        RelativePath(path),
        EntryKind.SYMLINK,
        link_target=target,
    )


def _snapshot(entries: tuple[SnapshotEntry, ...]) -> ReferenceSnapshot:
    return ReferenceSnapshot(
        identity=SnapshotIdentity(
            WorkspaceId("workspace-1"),
            ReferenceId("reference-1"),
            SnapshotId("snapshot-1"),
            1,
        ),
        metadata=SnapshotMetadata(
            accepted_at="2026-11-22T10:00:00+00:00",
            capture_id="capture-1",
            workspace_revision_id="rev-1",
            root_identity=RootIdentity(
                RootId("reference-1"),
                "/tmp/reference",
                "nfc",
                device=10,
                inode=20,
            ),
            capture_status=CaptureStatus.COMPLETE,
            capture_availability=RootAvailability.AVAILABLE,
            capture_secure=True,
        ),
        entries=entries,
    )


def _current(path: str, kind: EntryKind = EntryKind.FILE,
             digest: str = HASH_A) -> InventoryEntry:
    return InventoryEntry(
        root_id=RootId("current"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(
            size=3,
            mode=0o644,
            mtime=123.0,
            link_target="target" if kind is EntryKind.SYMLINK else "",
        ),
        fingerprint=(
            ContentFingerprint("sha256", digest)
            if kind is EntryKind.FILE else None
        ),
        link_target="target" if kind is EntryKind.SYMLINK else "",
    )


def _capture(entries: tuple[InventoryEntry, ...], root_id: str) -> InventoryCapture:
    result = CaptureResult(
        RootId(root_id),
        CaptureStatus.COMPLETE,
        RootAvailability.AVAILABLE,
        capture_id=f"capture-{root_id}",
    )
    return InventoryCapture(RootId(root_id), RevisionId("rev-1"), result, entries)


def _effective(
    *,
    master_entries: tuple[InventoryEntry, ...] = (),
    reference_entries: tuple[InventoryEntry, ...] = (),
    excluded: tuple[str, ...] = (),
    indeterminate: tuple[str, ...] = (),
) -> EffectiveInventory:
    return EffectiveInventory(
        workspace_id=WorkspaceId("workspace-1"),
        reference_id=ReferenceId("reference-1"),
        master_capture=_capture(master_entries, "master"),
        reference_capture=_capture(reference_entries, "reference-1"),
        master_entries=master_entries,
        reference_entries=reference_entries,
        indeterminate_paths=tuple(RelativePath(path) for path in indeterminate),
        excluded_paths=tuple(RelativePath(path) for path in excluded),
        rules_revision_id="rev-1",
    )


def test_snapshot_file_converts_to_inventory_entry() -> None:
    entry = _file("folder/file.txt", HASH_A, mode=0o640, size=7)

    converted = snapshot_entry_to_inventory_entry(
        entry, root_id=RootId("snapshot-1")
    )

    assert isinstance(converted, InventoryEntry)
    assert converted.root_id == "snapshot-1"
    assert converted.relative_path == RelativePath("folder/file.txt")
    assert converted.kind is EntryKind.FILE
    assert converted.exists is True
    assert converted.metadata.size == 7
    assert converted.metadata.mode == 0o640
    assert converted.metadata.mtime == 0.0
    assert converted.fingerprint == ContentFingerprint("sha256", HASH_A)
    assert converted.link_target == ""
    assert converted.observation is ObservationState.STABLE


def test_directories_and_symlinks_convert_without_fingerprints() -> None:
    directory = snapshot_entry_to_inventory_entry(
        _directory("folder", mode=0o750), root_id=RootId("snapshot-1")
    )
    symlink = snapshot_entry_to_inventory_entry(
        _symlink("link", "folder/file.txt"), root_id=RootId("snapshot-1")
    )

    assert directory.kind is EntryKind.DIRECTORY
    assert directory.fingerprint is None
    assert directory.metadata.mode == 0o750
    assert symlink.kind is EntryKind.SYMLINK
    assert symlink.fingerprint is None
    assert symlink.link_target == "folder/file.txt"
    assert symlink.metadata.link_target == "folder/file.txt"


def test_simple_e_r_exclusion_is_applied_to_snapshot_projection() -> None:
    snapshot = _snapshot((_file("keep.txt"), _file("excluded.txt", HASH_B)))

    projected = project_snapshot_entries(
        snapshot, (RelativePath("excluded.txt"),)
    )

    assert tuple(entry.relative_path.value for entry in projected) == ("keep.txt",)


def test_directory_exclusion_removes_descendants_but_not_similar_prefixes() -> None:
    snapshot = _snapshot((
        _directory("docs"),
        _file("docs/readme.md"),
        _file("docs/nested/file.txt", HASH_B),
        _file("docs2/file.txt", HASH_B),
    ))

    projected = project_snapshot_entries(snapshot, (RelativePath("docs"),))

    assert tuple(entry.relative_path.value for entry in projected) == (
        "docs2/file.txt",
    )


def test_nested_e_r_rules_remain_exclusions_without_reinclusion() -> None:
    snapshot = _snapshot((
        _file("docs/private.txt"),
        _file("docs/keep.txt", HASH_B),
        _file("other.txt", HASH_B),
    ))

    projected = project_snapshot_entries(
        snapshot,
        (RelativePath("docs"), RelativePath("docs/keep.txt")),
    )

    assert tuple(entry.relative_path.value for entry in projected) == ("other.txt",)


def test_projection_is_deterministic_and_does_not_reorder_snapshot() -> None:
    snapshot = _snapshot((
        _file("b.txt", HASH_B),
        _directory("folder"),
        _file("a.txt"),
    ))
    exclusions = (RelativePath("folder"), RelativePath("missing"))

    first = project_snapshot_entries(snapshot, exclusions)
    second = project_snapshot_entries(snapshot, tuple(reversed(exclusions)))

    assert first == second
    assert tuple(entry.relative_path.value for entry in first) == ("a.txt", "b.txt")
    assert tuple(entry.relative_path.value for entry in snapshot.entries) == (
        "a.txt", "b.txt", "folder",
    )


def test_projection_preserves_snapshot_immutability_and_digest() -> None:
    snapshot = _snapshot((_file("a.txt"), _directory("folder")))
    entries_before = snapshot.entries
    digest_before = snapshot.manifest_digest

    project_snapshot_entries(snapshot, (RelativePath("folder"),))

    assert snapshot.entries == entries_before
    assert snapshot.manifest_digest == digest_before


def test_snapshot_projection_does_not_apply_i_r() -> None:
    snapshot = _snapshot((_file("vendor/lib.txt"), _file("src/app.py", HASH_B)))
    effective = _effective(indeterminate=("vendor",))

    inputs = project_comparison_inputs(snapshot, effective)

    assert tuple(entry.relative_path.value for entry in inputs.snapshot_entries) == (
        "src/app.py", "vendor/lib.txt",
    )
    assert inputs.master_indeterminate_paths == (RelativePath("vendor"),)


def test_current_entries_are_reused_without_double_filtering() -> None:
    snapshot = _snapshot((_file("snapshot.txt"),))
    master_entry = _current("master.txt")
    reference_entry = _current("reference.txt", digest=HASH_B)
    effective = _effective(
        master_entries=(master_entry,),
        reference_entries=(reference_entry,),
        excluded=("reference.txt",),
        indeterminate=("master.txt",),
    )

    inputs = project_comparison_inputs(snapshot, effective)

    assert isinstance(inputs, PsrProjectedInputs)
    assert inputs.master_entries is effective.master_entries
    assert inputs.reference_entries is effective.reference_entries
    assert inputs.master_entries == (master_entry,)
    assert inputs.reference_entries == (reference_entry,)
    assert inputs.master_indeterminate_paths == (RelativePath("master.txt"),)


def test_projection_rejects_mismatched_logical_identity() -> None:
    snapshot = _snapshot((_file("a.txt"),))
    effective = _effective()
    mismatched = EffectiveInventory(
        workspace_id=WorkspaceId("another-workspace"),
        reference_id=ReferenceId("reference-1"),
        master_capture=effective.master_capture,
        reference_capture=effective.reference_capture,
        master_entries=effective.master_entries,
        reference_entries=effective.reference_entries,
        indeterminate_paths=effective.indeterminate_paths,
        excluded_paths=effective.excluded_paths,
        rules_revision_id=effective.rules_revision_id,
    )

    with pytest.raises(ValueError):
        project_comparison_inputs(snapshot, mismatched)
