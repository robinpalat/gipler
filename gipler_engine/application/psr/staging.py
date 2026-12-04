"""In-memory snapshot staging used by the Reference incorporation dialog.

The staged snapshot is a real physical capture represented by the canonical
ReferenceSnapshot DTO. It is accepted into the final PSR repository only when
the Reference/workspace has been saved.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from ...contracts.dto import ReferenceSnapshotDTO
from ...contracts.errors import ValidationError
from ...domain.analysis.captures import CaptureStatus, InventoryCapture
from ...domain.inventory.entries import EntryKind, ObservationState
from ...domain.psr import (
    ReferenceSnapshot,
    RootIdentity,
    SnapshotEntry,
    SnapshotIdentity,
    SnapshotMetadata,
)
from ...domain.shared.availability import RootAvailability
from ...domain.shared.ids import ReferenceId, RootId, SnapshotId, WorkspaceId
from .mapping import snapshot_to_dto


def stage_reference_snapshot(
    *,
    workspace_id: str,
    reference_id: str,
    normalization: str,
    capture: InventoryCapture,
    accepted_at: str = "",
) -> ReferenceSnapshotDTO:
    """Validate a physical capture and build its canonical snapshot DTO."""
    result = capture.result
    if result.status is not CaptureStatus.COMPLETE:
        raise ValidationError(
            f"Reference capture is {result.status.value}; requires COMPLETE"
        )
    if result.availability is not RootAvailability.AVAILABLE:
        raise ValidationError("Reference capture is not fully available")
    if result.errors:
        raise ValidationError("Reference capture contains errors")
    if result.unstable:
        raise ValidationError("Reference capture contains unstable entries")
    if result.cancelled:
        raise ValidationError("Reference capture was cancelled")
    if not result.secure:
        raise ValidationError("Reference capture is not secure")
    if not result.root_path:
        raise ValidationError("capture root identity is missing")
    if result.root_device <= 0 or result.root_inode <= 0:
        raise ValidationError("capture root identity is not verifiable")
    snapshot = ReferenceSnapshot(
        identity=SnapshotIdentity(
            workspace_id=WorkspaceId(workspace_id),
            reference_id=ReferenceId(reference_id),
            snapshot_id=SnapshotId(f"snap-{uuid.uuid4().hex}"),
            sequence=1,
        ),
        metadata=SnapshotMetadata(
            accepted_at=accepted_at or datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            ),
            capture_id=capture.capture_id,
            workspace_revision_id="staged",
            rules_revision_id="",
            root_identity=RootIdentity(
                root_id=RootId(reference_id),
                path=result.root_path,
                normalization=normalization or "nfc",
                device=result.root_device,
                inode=result.root_inode,
            ),
            capture_status=result.status,
            capture_availability=result.availability,
            capture_secure=result.secure,
            capture_started_at=result.started_at,
            capture_finished_at=result.finished_at,
            capture_errors=result.errors,
            capture_unstable=result.unstable,
            capture_cancelled=result.cancelled,
        ),
        entries=tuple(_snapshot_entry(entry) for entry in capture.entries),
    )
    return snapshot_to_dto(snapshot)


def _snapshot_entry(entry) -> SnapshotEntry:
    if not entry.exists:
        raise ValidationError(
            f"capture contains a non-present entry: {entry.relative_path.value}"
        )
    if entry.observation is not ObservationState.STABLE:
        raise ValidationError(
            f"capture contains an unstable entry: {entry.relative_path.value}"
        )
    if entry.kind is EntryKind.FILE:
        if entry.fingerprint is None:
            raise ValidationError(
                f"capture file has no SHA-256 fingerprint: "
                f"{entry.relative_path.value}"
            )
        if entry.fingerprint.algorithm.lower() != "sha256":
            raise ValidationError(
                f"unsupported file hash algorithm: {entry.relative_path.value}"
            )
        return SnapshotEntry(
            relative_path=entry.relative_path,
            kind=entry.kind,
            content_hash=entry.fingerprint,
            mode=entry.metadata.mode,
            size=entry.metadata.size,
        )
    if entry.kind is EntryKind.DIRECTORY:
        return SnapshotEntry(
            relative_path=entry.relative_path,
            kind=entry.kind,
            mode=entry.metadata.mode,
            size=entry.metadata.size,
        )
    return SnapshotEntry(
        relative_path=entry.relative_path,
        kind=entry.kind,
        link_target=entry.link_target or entry.metadata.link_target,
        mode=entry.metadata.mode,
        size=entry.metadata.size,
    )
