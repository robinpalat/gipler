"""Domain tests for PSR Reference Snapshot models and invariants."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from gipler_engine.domain.analysis.captures import CaptureStatus
from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.inventory.values import ContentFingerprint
from gipler_engine.domain.psr import (
    ReferenceSnapshot,
    RootIdentity,
    SnapshotEntry,
    SnapshotIdentity,
    SnapshotMetadata,
    compute_manifest_digest,
    compute_manifest_digest_v1,
)
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.errors import InvalidPath, InvalidSnapshot
from gipler_engine.domain.shared.ids import ReferenceId, RootId, SnapshotId, WorkspaceId
from gipler_engine.domain.shared.paths import RelativePath

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64


def _file(path: str, digest: str = HASH_A, mode: int = 0o644,
          size: int = 1) -> SnapshotEntry:
    return SnapshotEntry(
        relative_path=RelativePath(path),
        kind=EntryKind.FILE,
        content_hash=ContentFingerprint("sha256", digest),
        mode=mode,
        size=size,
    )


def _directory(path: str, mode: int = 0o755) -> SnapshotEntry:
    return SnapshotEntry(
        relative_path=RelativePath(path),
        kind=EntryKind.DIRECTORY,
        mode=mode,
    )


def _symlink(path: str, target: str = "target") -> SnapshotEntry:
    return SnapshotEntry(
        relative_path=RelativePath(path),
        kind=EntryKind.SYMLINK,
        link_target=target,
    )


def _metadata(
    status: CaptureStatus = CaptureStatus.COMPLETE,
    availability: RootAvailability = RootAvailability.AVAILABLE,
    secure: bool = True,
    errors: tuple[str, ...] = (),
    unstable: tuple[str, ...] = (),
    cancelled: bool = False,
) -> SnapshotMetadata:
    return SnapshotMetadata(
        accepted_at="2026-11-22T10:00:00+00:00",
        capture_id="capture-1",
        workspace_revision_id="rev-1",
        root_identity=RootIdentity(RootId("reference"), "/tmp/reference", "nfc"),
        capture_status=status,
        capture_availability=availability,
        capture_secure=secure,
        rules_revision_id="rev-1",
        capture_started_at="2026-11-22T09:59:00+00:00",
        capture_finished_at="2026-11-22T10:00:00+00:00",
        capture_errors=errors,
        capture_unstable=unstable,
        capture_cancelled=cancelled,
    )


def _snapshot(
    entries: tuple[SnapshotEntry, ...] = (),
    *,
    snapshot_id: str = "snapshot-1",
    sequence: int = 1,
    previous: str | None = None,
    metadata: SnapshotMetadata | None = None,
) -> ReferenceSnapshot:
    return ReferenceSnapshot(
        identity=SnapshotIdentity(
            workspace_id=WorkspaceId("workspace-1"),
            reference_id=ReferenceId("reference-1"),
            snapshot_id=SnapshotId(snapshot_id),
            sequence=sequence,
        ),
        metadata=metadata or _metadata(),
        entries=entries,
        previous_snapshot_id=SnapshotId(previous) if previous else None,
    )


def test_manifest_digest_is_deterministic_and_order_independent() -> None:
    first = _snapshot((_file("b.txt", HASH_B), _file("a.txt", HASH_A)))
    second = _snapshot((_file("a.txt", HASH_A), _file("b.txt", HASH_B)))

    assert first.entries == second.entries
    assert [entry.relative_path.value for entry in first.entries] == [
        "a.txt",
        "b.txt",
    ]
    assert first.manifest_digest == second.manifest_digest
    assert first.manifest_digest == compute_manifest_digest(reversed(first.entries))
    assert len(first.manifest_digest) == 64


def test_manifest_digest_changes_with_content_but_not_permissions() -> None:
    base = _snapshot((_file("a.txt", HASH_A, mode=0o644),))
    content = _snapshot((_file("a.txt", HASH_B, mode=0o644),))
    permissions = _snapshot((_file("a.txt", HASH_A, mode=0o600),))

    assert base.manifest_digest != content.manifest_digest
    assert base.manifest_digest == permissions.manifest_digest


def test_digest_ignores_metadata_and_timestamps() -> None:
    first = _snapshot((_file("a.txt"),))
    second = ReferenceSnapshot(
        identity=first.identity,
        metadata=replace(
            _metadata(),
            accepted_at="2026-11-23T00:00:00+00:00",
            capture_id="capture-2",
            capture_started_at="start-2",
            capture_finished_at="end-2",
        ),
        entries=first.entries,
    )
    assert first.manifest_digest == second.manifest_digest


def test_digest_uses_size_only_for_files_and_ignores_directory_mode() -> None:
    directory = _directory("folder", mode=0o755)
    same_directory = SnapshotEntry(
        relative_path=RelativePath("folder"),
        kind=EntryKind.DIRECTORY,
        mode=0o755,
        size=4096,
    )
    other_mode = _directory("folder", mode=0o700)

    assert compute_manifest_digest((directory,)) == compute_manifest_digest(
        (same_directory,)
    )
    assert compute_manifest_digest((directory,)) == compute_manifest_digest(
        (other_mode,)
    )


def test_legacy_v1_digest_still_includes_mode_for_migration() -> None:
    base = _snapshot((_file("a.txt", HASH_A, mode=0o644),))
    permissions = _snapshot((_file("a.txt", HASH_A, mode=0o600),))

    assert compute_manifest_digest_v1(base.entries) != (
        compute_manifest_digest_v1(permissions.entries)
    )
    assert compute_manifest_digest_v1(base.entries) != base.manifest_digest


def test_empty_snapshot_is_valid_and_has_a_digest() -> None:
    snapshot = _snapshot()
    assert snapshot.entries == ()
    assert snapshot.entry_count == 0
    assert len(snapshot.manifest_digest) == 64


def test_duplicate_relative_paths_are_rejected() -> None:
    with pytest.raises(InvalidSnapshot):
        _snapshot((_file("same"), _file("same", HASH_B)))


def test_relative_paths_are_normalized_and_invalid_paths_are_rejected() -> None:
    with pytest.raises(InvalidPath):
        RelativePath("../escape")
    with pytest.raises(InvalidPath):
        RelativePath("/absolute")

    snapshot = _snapshot((_file("./folder//file.txt"),))
    assert snapshot.entries[0].relative_path.value == "folder/file.txt"


def test_snapshot_is_immutable_after_acceptance() -> None:
    snapshot = _snapshot((_file("a.txt"),))
    with pytest.raises(FrozenInstanceError):
        snapshot.identity = SnapshotIdentity(  # type: ignore[misc]
            WorkspaceId("other"),
            ReferenceId("reference-1"),
            SnapshotId("snapshot-2"),
            2,
        )
    with pytest.raises(FrozenInstanceError):
        snapshot.entries[0].mode = 0o600  # type: ignore[misc]


@pytest.mark.parametrize(
    ("status", "availability", "secure", "errors", "unstable", "cancelled"),
    [
        (CaptureStatus.PARTIAL, RootAvailability.AVAILABLE, True, (), (), False),
        (CaptureStatus.INVALID, RootAvailability.AVAILABLE, True, (), (), False),
        (CaptureStatus.COMPLETE, RootAvailability.PARTIALLY_READABLE, True, (), (), False),
        (CaptureStatus.COMPLETE, RootAvailability.AVAILABLE, False, (), (), False),
        (CaptureStatus.COMPLETE, RootAvailability.AVAILABLE, True, ("read",), (), False),
        (CaptureStatus.COMPLETE, RootAvailability.AVAILABLE, True, (), ("a",), False),
        (CaptureStatus.COMPLETE, RootAvailability.AVAILABLE, True, (), (), True),
    ],
)
def test_unacceptable_capture_states_cannot_be_accepted(
    status: CaptureStatus,
    availability: RootAvailability,
    secure: bool,
    errors: tuple[str, ...],
    unstable: tuple[str, ...],
    cancelled: bool,
) -> None:
    with pytest.raises(InvalidSnapshot):
        _snapshot(metadata=_metadata(
            status=status,
            availability=availability,
            secure=secure,
            errors=errors,
            unstable=unstable,
            cancelled=cancelled,
        ))


def test_file_entries_require_valid_sha256_and_no_target() -> None:
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(RelativePath("a"), EntryKind.FILE)
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("a"),
            EntryKind.FILE,
            content_hash=ContentFingerprint("md5", "a" * 32),
        )
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("a"),
            EntryKind.FILE,
            content_hash=ContentFingerprint("sha256", "not-a-sha"),
        )
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("a"),
            EntryKind.FILE,
            content_hash=ContentFingerprint("sha256", HASH_A),
            link_target="other",
        )


def test_file_hashes_are_lowercase_canonical_values() -> None:
    entry = SnapshotEntry(
        RelativePath("a"),
        EntryKind.FILE,
        content_hash=ContentFingerprint("SHA256", HASH_A.upper()),
    )
    assert entry.content_hash == ContentFingerprint("sha256", HASH_A)


def test_directory_and_symlink_fingerprint_rules() -> None:
    directory = _directory("folder")
    symlink = _symlink("link", "target")
    assert directory.content_hash is None
    assert symlink.content_hash is None
    assert symlink.link_target == "target"

    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("folder"),
            EntryKind.DIRECTORY,
            content_hash=ContentFingerprint("sha256", HASH_A),
        )
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("folder"),
            EntryKind.DIRECTORY,
            link_target="target",
        )
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(RelativePath("link"), EntryKind.SYMLINK)
    with pytest.raises(InvalidSnapshot):
        SnapshotEntry(
            RelativePath("link"),
            EntryKind.SYMLINK,
            content_hash=ContentFingerprint("sha256", HASH_A),
            link_target="target",
        )


def test_mode_and_size_invariants() -> None:
    with pytest.raises(InvalidSnapshot):
        _file("a", mode=-1)
    with pytest.raises(InvalidSnapshot):
        _file("a", mode=0o10000)
    with pytest.raises(InvalidSnapshot):
        _file("a", size=-1)


def test_identity_and_previous_relation_invariants() -> None:
    with pytest.raises(InvalidSnapshot):
        SnapshotIdentity(WorkspaceId(""), ReferenceId("r"), SnapshotId("s"), 1)
    with pytest.raises(InvalidSnapshot):
        SnapshotIdentity(WorkspaceId("w"), ReferenceId(""), SnapshotId("s"), 1)
    with pytest.raises(InvalidSnapshot):
        SnapshotIdentity(WorkspaceId("w"), ReferenceId("r"), SnapshotId(""), 1)
    with pytest.raises(InvalidSnapshot):
        SnapshotIdentity(WorkspaceId("w"), ReferenceId("r"), SnapshotId("s"), 0)
    with pytest.raises(InvalidSnapshot):
        _snapshot(snapshot_id="same", previous="same")
