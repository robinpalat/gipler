"""Immutable, accepted Reference Snapshot models for the PSR."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..analysis.captures import CaptureStatus
from ..inventory.entries import EntryKind
from ..inventory.values import ContentFingerprint
from ..shared.availability import RootAvailability
from ..shared.errors import InvalidSnapshot
from ..shared.ids import ReferenceId, RootId, SnapshotId, WorkspaceId
from ..shared.paths import RelativePath

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_FORMAT_V1 = "gipler-psr-manifest-v1"
_MANIFEST_FORMAT_V2 = "gipler-psr-manifest-v2"
MANIFEST_FORMAT_VERSION = 2


@dataclass(frozen=True, slots=True)
class RootIdentity:
    root_id: RootId
    path: str
    normalization: str = "nfc"
    device: int = 0
    inode: int = 0

    def __post_init__(self) -> None:
        if not self.root_id:
            raise InvalidSnapshot("root id is required")
        if not self.path:
            raise InvalidSnapshot("root path is required")
        if not self.normalization:
            raise InvalidSnapshot("root normalization is required")
        if self.device < 0 or self.inode < 0:
            raise InvalidSnapshot("root device and inode must not be negative")


@dataclass(frozen=True, slots=True)
class SnapshotIdentity:
    workspace_id: WorkspaceId
    reference_id: ReferenceId
    snapshot_id: SnapshotId
    sequence: int

    def __post_init__(self) -> None:
        if not self.workspace_id:
            raise InvalidSnapshot("workspace id is required")
        if not self.reference_id:
            raise InvalidSnapshot("reference id is required")
        if not self.snapshot_id:
            raise InvalidSnapshot("snapshot id is required")
        if self.sequence < 1:
            raise InvalidSnapshot("snapshot sequence must be positive")


@dataclass(frozen=True, slots=True)
class SnapshotMetadata:
    accepted_at: str
    capture_id: str
    workspace_revision_id: str
    root_identity: RootIdentity
    capture_status: CaptureStatus
    capture_availability: RootAvailability
    capture_secure: bool
    rules_revision_id: str = ""
    capture_started_at: str = ""
    capture_finished_at: str = ""
    capture_errors: tuple[str, ...] = ()
    capture_unstable: tuple[str, ...] = ()
    capture_cancelled: bool = False

    def __post_init__(self) -> None:
        if not self.accepted_at:
            raise InvalidSnapshot("accepted_at is required")
        if not self.capture_id:
            raise InvalidSnapshot("capture_id is required")
        if not self.workspace_revision_id:
            raise InvalidSnapshot("workspace revision id is required")
        if not isinstance(self.root_identity, RootIdentity):
            raise InvalidSnapshot("root identity is required")

    def ensure_acceptable(self) -> None:
        """Reject capture states that cannot become an Accepted Snapshot."""
        if self.capture_status is not CaptureStatus.COMPLETE:
            raise InvalidSnapshot("only COMPLETE captures can be accepted")
        if self.capture_availability is not RootAvailability.AVAILABLE:
            raise InvalidSnapshot("only AVAILABLE captures can be accepted")
        if not self.capture_secure:
            raise InvalidSnapshot("insecure captures cannot be accepted")
        if self.capture_errors:
            raise InvalidSnapshot("captures with errors cannot be accepted")
        if self.capture_unstable:
            raise InvalidSnapshot("captures with unstable entries cannot be accepted")
        if self.capture_cancelled:
            raise InvalidSnapshot("cancelled captures cannot be accepted")


@dataclass(frozen=True, slots=True)
class SnapshotEntry:
    relative_path: RelativePath
    kind: EntryKind
    content_hash: ContentFingerprint | None = None
    link_target: str = ""
    mode: int = 0
    size: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.relative_path, RelativePath):
            raise InvalidSnapshot("snapshot entry path must be a RelativePath")
        if not isinstance(self.kind, EntryKind):
            raise InvalidSnapshot("snapshot entry kind is invalid")
        if self.mode < 0 or self.mode > 0o7777:
            raise InvalidSnapshot("snapshot entry mode is invalid")
        if self.size < 0:
            raise InvalidSnapshot("snapshot entry size must not be negative")

        if self.kind is EntryKind.FILE:
            if self.content_hash is None:
                raise InvalidSnapshot("regular files require a SHA-256 content hash")
            if self.link_target:
                raise InvalidSnapshot("regular files cannot have a link target")
            algorithm = self.content_hash.algorithm.lower()
            value = self.content_hash.value.lower()
            if algorithm != "sha256" or not _SHA256_RE.fullmatch(value):
                raise InvalidSnapshot("regular files require a valid SHA-256 hash")
            object.__setattr__(
                self,
                "content_hash",
                ContentFingerprint("sha256", value),
            )
        elif self.kind is EntryKind.DIRECTORY:
            if self.content_hash is not None:
                raise InvalidSnapshot("directories cannot have a content hash")
            if self.link_target:
                raise InvalidSnapshot("directories cannot have a link target")
        elif self.kind is EntryKind.SYMLINK:
            if self.content_hash is not None:
                raise InvalidSnapshot("symlinks cannot have a content hash")
            if not self.link_target:
                raise InvalidSnapshot("symlinks require a textual target")


@dataclass(frozen=True, slots=True)
class ReferenceSnapshot:
    identity: SnapshotIdentity
    metadata: SnapshotMetadata
    entries: tuple[SnapshotEntry, ...] = ()
    previous_snapshot_id: SnapshotId | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, SnapshotIdentity):
            raise InvalidSnapshot("snapshot identity is required")
        if not isinstance(self.metadata, SnapshotMetadata):
            raise InvalidSnapshot("snapshot metadata is required")
        if self.previous_snapshot_id is not None:
            if not self.previous_snapshot_id:
                raise InvalidSnapshot("previous snapshot id must not be empty")
            if self.previous_snapshot_id == self.identity.snapshot_id:
                raise InvalidSnapshot("snapshot cannot supersede itself")

        entries = tuple(self.entries)
        if any(not isinstance(entry, SnapshotEntry) for entry in entries):
            raise InvalidSnapshot("snapshot entries must be SnapshotEntry values")
        ordered = tuple(sorted(entries, key=lambda entry: entry.relative_path.value))
        paths = [entry.relative_path.value for entry in ordered]
        if len(paths) != len(set(paths)):
            raise InvalidSnapshot("snapshot contains duplicate relative paths")

        self.metadata.ensure_acceptable()
        object.__setattr__(self, "entries", ordered)

    @property
    def manifest_digest(self) -> str:
        return compute_manifest_digest(self.entries)

    @property
    def entry_count(self) -> int:
        return len(self.entries)


def compute_manifest_digest(entries: Iterable[SnapshotEntry]) -> str:
    """Return the v2 deterministic digest independent of input entry order.

    Permissions are auxiliary evidence and are intentionally excluded.
    """
    return _compute_manifest_digest(entries, MANIFEST_FORMAT_VERSION)


def compute_manifest_digest_v1(entries: Iterable[SnapshotEntry]) -> str:
    """Return the legacy v1 digest used by snapshots stored before schema v3."""
    return _compute_manifest_digest(entries, 1)


def _compute_manifest_digest(
    entries: Iterable[SnapshotEntry], version: int
) -> str:
    if version == 1:
        fmt = _MANIFEST_FORMAT_V1
        include_mode = True
    elif version == MANIFEST_FORMAT_VERSION:
        fmt = _MANIFEST_FORMAT_V2
        include_mode = False
    else:
        raise ValueError(f"unsupported manifest format version: {version}")
    ordered = sorted(tuple(entries), key=lambda entry: entry.relative_path.value)
    payload: dict[str, Any] = {
        "format": fmt,
        "entries": [
            _entry_payload(entry, include_mode=include_mode)
            for entry in ordered
        ],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _entry_payload(
    entry: SnapshotEntry, *, include_mode: bool
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "path": entry.relative_path.value,
        "kind": entry.kind.value,
        "hash_algorithm": (
            entry.content_hash.algorithm if entry.content_hash is not None else ""
        ),
        "content_hash": (
            entry.content_hash.value if entry.content_hash is not None else ""
        ),
        "link_target": entry.link_target,
        "size": entry.size if entry.kind is EntryKind.FILE else 0,
    }
    if include_mode:
        payload["mode"] = entry.mode
    return payload
