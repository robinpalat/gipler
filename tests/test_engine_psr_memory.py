"""Contract tests for the in-memory PSR repository."""
from __future__ import annotations

import hashlib
from dataclasses import FrozenInstanceError

import pytest

from gipler_engine.contracts.dto import (
    ReferenceSnapshotDTO,
    RootIdentityDTO,
    SnapshotEntryDTO,
    SnapshotIdentityDTO,
    SnapshotMetadataDTO,
)
from gipler_engine.contracts.errors import Conflict, ValidationError
from gipler_engine.contracts.results import SnapshotState
from gipler_engine.infrastructure.persistence.memory_psr_store import (
    InMemoryReferenceSnapshotStore,
)

HASH_A = hashlib.sha256(b"a").hexdigest()
HASH_B = hashlib.sha256(b"b").hexdigest()
DIGEST_A = hashlib.sha256(b"manifest-a").hexdigest()
DIGEST_B = hashlib.sha256(b"manifest-b").hexdigest()


def _entry(path: str, *, kind: str = "FILE", content_hash: str | None = None,
           link_target: str = "", mode: int = 0o644,
           size: int = 1) -> SnapshotEntryDTO:
    if content_hash is None:
        content_hash = HASH_A if kind == "FILE" else ""
    return SnapshotEntryDTO(
        relative_path=path,
        kind=kind,
        content_hash=content_hash,
        hash_algorithm="sha256" if kind == "FILE" else "",
        link_target=link_target,
        mode=mode,
        size=size,
    )


def _snapshot(
    snapshot_id: str = "snapshot-1",
    sequence: int = 1,
    digest: str = DIGEST_A,
    *,
    workspace_id: str = "workspace-1",
    reference_id: str = "reference-1",
    previous: str = "",
    entries: tuple[SnapshotEntryDTO, ...] = (),
    status: str = "COMPLETE",
    availability: str = "AVAILABLE",
    secure: bool = True,
    errors: tuple[str, ...] = (),
    unstable: tuple[str, ...] = (),
    cancelled: bool = False,
) -> ReferenceSnapshotDTO:
    return ReferenceSnapshotDTO(
        identity=SnapshotIdentityDTO(
            workspace_id=workspace_id,
            reference_id=reference_id,
            snapshot_id=snapshot_id,
            sequence=sequence,
        ),
        metadata=SnapshotMetadataDTO(
            accepted_at="2026-11-22T10:00:00+00:00",
            capture_id=f"capture-{snapshot_id}",
            workspace_revision_id="rev-1",
            root_identity=RootIdentityDTO(
                root_id="reference",
                path="/tmp/reference",
                normalization="nfc",
            ),
            capture_status=status,
            capture_availability=availability,
            capture_secure=secure,
            capture_errors=errors,
            capture_unstable=unstable,
            capture_cancelled=cancelled,
        ),
        entries=entries,
        manifest_digest=digest,
        previous_snapshot_id=previous,
    )


def test_reference_without_snapshot_is_explicitly_no_accepted_psr() -> None:
    store = InMemoryReferenceSnapshotStore()

    state = store.get_state("workspace-1", "reference-1")

    assert state.state is SnapshotState.NO_ACCEPTED_PSR
    assert state.active is None
    assert state.previous is None
    assert store.get_active("workspace-1", "reference-1") is None
    assert store.get_previous("workspace-1", "reference-1") is None


def test_first_acceptance_and_active_lookup() -> None:
    store = InMemoryReferenceSnapshotStore()
    snapshot = _snapshot(entries=(_entry("a.txt"),))

    result = store.accept(snapshot, expected_active_snapshot_id=None)

    assert result.accepted is True
    assert result.idempotent is False
    assert result.snapshot is snapshot
    assert store.get_active("workspace-1", "reference-1") is snapshot
    assert store.get_previous("workspace-1", "reference-1") is None
    state = store.get_state("workspace-1", "reference-1")
    assert state.state is SnapshotState.ACCEPTED
    assert state.active is snapshot
    assert state.previous is None


def test_replacement_retains_previous_snapshot() -> None:
    store = InMemoryReferenceSnapshotStore()
    first = _snapshot("snapshot-1", 1, DIGEST_A)
    second = _snapshot("snapshot-2", 2, DIGEST_B, previous="snapshot-1")
    store.accept(first, None)

    result = store.accept(second, "snapshot-1")

    assert result.accepted is True
    assert store.get_active("workspace-1", "reference-1") is second
    assert store.get_previous("workspace-1", "reference-1") is first
    state = store.get_state("workspace-1", "reference-1")
    assert state.active is second
    assert state.previous is first


def test_idempotency_by_manifest_digest_does_not_rotate_history() -> None:
    store = InMemoryReferenceSnapshotStore()
    first = _snapshot("snapshot-1", 1, DIGEST_A)
    candidate = _snapshot("snapshot-2", 2, DIGEST_A, previous="snapshot-1")
    store.accept(first, None)

    result = store.accept(candidate, "snapshot-1")

    assert result.accepted is False
    assert result.idempotent is True
    assert result.snapshot is first
    assert store.get_active("workspace-1", "reference-1") is first
    assert store.get_previous("workspace-1", "reference-1") is None


def test_conflict_when_expected_active_snapshot_changed() -> None:
    store = InMemoryReferenceSnapshotStore()
    first = _snapshot("snapshot-1", 1, DIGEST_A)
    second = _snapshot("snapshot-2", 2, DIGEST_B, previous="snapshot-1")
    third = _snapshot("snapshot-3", 3, hashlib.sha256(b"manifest-c").hexdigest(),
                      previous="snapshot-1")
    store.accept(first, None)
    store.accept(second, "snapshot-1")

    with pytest.raises(Conflict):
        store.accept(third, "snapshot-1")

    assert store.get_active("workspace-1", "reference-1") is second


def test_first_acceptance_requires_no_active_snapshot() -> None:
    store = InMemoryReferenceSnapshotStore()
    with pytest.raises(Conflict):
        store.accept(_snapshot(), "missing")


def test_replacement_requires_the_active_snapshot_as_previous() -> None:
    store = InMemoryReferenceSnapshotStore()
    store.accept(_snapshot("snapshot-1", 1, DIGEST_A), None)

    with pytest.raises(ValidationError):
        store.accept(_snapshot("snapshot-2", 2, DIGEST_B), "snapshot-1")
    with pytest.raises(ValidationError):
        store.accept(
            _snapshot("snapshot-2", 3, DIGEST_B, previous="snapshot-1"),
            "snapshot-1",
        )
    with pytest.raises(ValidationError):
        store.accept(
            _snapshot("snapshot-2", 2, DIGEST_B, previous="other"),
            "snapshot-1",
        )


def test_first_acceptance_cannot_be_sequence_two_or_supersede_another() -> None:
    store = InMemoryReferenceSnapshotStore()
    with pytest.raises(ValidationError):
        store.accept(_snapshot(sequence=2), None)
    with pytest.raises(ValidationError):
        store.accept(_snapshot(previous="other"), None)


def test_references_and_workspaces_are_isolated() -> None:
    store = InMemoryReferenceSnapshotStore()
    a = _snapshot("a", 1, DIGEST_A, reference_id="reference-a")
    b = _snapshot("b", 1, DIGEST_B, reference_id="reference-b")
    c = _snapshot("c", 1, DIGEST_A, workspace_id="workspace-2")
    store.accept(a, None)
    store.accept(b, None)
    store.accept(c, None)

    assert store.get_active("workspace-1", "reference-a") is a
    assert store.get_active("workspace-1", "reference-b") is b
    assert store.get_active("workspace-2", "reference-1") is c
    assert store.get_active("workspace-1", "reference-c") is None


@pytest.mark.parametrize(
    ("status", "availability", "secure", "errors", "unstable", "cancelled"),
    [
        ("PARTIAL", "AVAILABLE", True, (), (), False),
        ("INVALID", "AVAILABLE", True, (), (), False),
        ("COMPLETE", "PARTIALLY_READABLE", True, (), (), False),
        ("COMPLETE", "AVAILABLE", False, (), (), False),
        ("COMPLETE", "AVAILABLE", True, ("read",), (), False),
        ("COMPLETE", "AVAILABLE", True, (), ("a",), False),
        ("COMPLETE", "AVAILABLE", True, (), (), True),
    ],
)
def test_unacceptable_capture_states_are_rejected(
    status: str,
    availability: str,
    secure: bool,
    errors: tuple[str, ...],
    unstable: tuple[str, ...],
    cancelled: bool,
) -> None:
    store = InMemoryReferenceSnapshotStore()
    snapshot = _snapshot(
        status=status,
        availability=availability,
        secure=secure,
        errors=errors,
        unstable=unstable,
        cancelled=cancelled,
    )

    with pytest.raises(ValidationError):
        store.accept(snapshot, None)

    assert store.get_active("workspace-1", "reference-1") is None


def test_duplicate_entries_are_rejected() -> None:
    store = InMemoryReferenceSnapshotStore()
    snapshot = _snapshot(entries=(_entry("same"), _entry("same", content_hash=HASH_B)))
    with pytest.raises(ValidationError):
        store.accept(snapshot, None)


def test_entry_shape_is_validated_at_the_contract_boundary() -> None:
    store = InMemoryReferenceSnapshotStore()
    cases = (
        _snapshot(entries=(_entry("a", kind="FILE", content_hash=""),)),
        _snapshot(entries=(_entry("a", kind="FILE", link_target="target"),)),
        _snapshot(entries=(_entry("a", kind="DIRECTORY", content_hash=HASH_A),)),
        _snapshot(entries=(_entry("a", kind="DIRECTORY", link_target="target"),)),
        _snapshot(entries=(_entry("a", kind="SYMLINK"),)),
        _snapshot(entries=(_entry("a", kind="SYMLINK", content_hash=HASH_A,
                                   link_target="target"),)),
        _snapshot(entries=(_entry("../a"),)),
        _snapshot(entries=(_entry("a", mode=-1),)),
        _snapshot(entries=(_entry("a", size=-1),)),
    )
    for snapshot in cases:
        with pytest.raises(ValidationError):
            store.accept(snapshot, None)


def test_snapshot_dto_is_immutable() -> None:
    snapshot = _snapshot(entries=(_entry("a.txt"),))
    with pytest.raises(FrozenInstanceError):
        snapshot.manifest_digest = "other"  # type: ignore[misc]
