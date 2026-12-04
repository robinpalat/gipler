"""Mappings between PSR contracts, domain models and public read models."""
from __future__ import annotations

from ...contracts.dto import (
    ReferenceSnapshotDTO,
    ReferenceSnapshotStateDTO,
    RootIdentityDTO,
    SnapshotAcceptanceResultDTO,
    SnapshotEntryDTO,
    SnapshotIdentityDTO,
    SnapshotMetadataDTO,
)
from ...contracts.read_models import (
    ReferenceSnapshotAcceptanceView,
    ReferenceSnapshotStateView,
    ReferenceSnapshotView,
    SnapshotEntryView,
)
from ...domain.analysis.captures import CaptureStatus
from ...domain.inventory.entries import EntryKind
from ...domain.inventory.values import ContentFingerprint
from ...domain.psr import (
    MANIFEST_FORMAT_VERSION,
    ReferenceSnapshot,
    RootIdentity,
    SnapshotEntry,
    SnapshotIdentity,
    SnapshotMetadata,
    compute_manifest_digest,
    compute_manifest_digest_v1,
)
from ...domain.shared.availability import RootAvailability
from ...domain.shared.ids import ReferenceId, RootId, SnapshotId, WorkspaceId
from ...domain.shared.paths import RelativePath


def snapshot_entry_from_dto(entry: SnapshotEntryDTO) -> SnapshotEntry:
    kind = EntryKind(str(entry.kind).upper())
    fingerprint = None
    if kind is EntryKind.FILE:
        fingerprint = ContentFingerprint(
            str(entry.hash_algorithm or "sha256").lower(),
            entry.content_hash,
        )
    return SnapshotEntry(
        relative_path=RelativePath(entry.relative_path),
        kind=kind,
        content_hash=fingerprint,
        link_target=entry.link_target,
        mode=entry.mode,
        size=entry.size,
    )


def snapshot_manifest_digest(entries: tuple[SnapshotEntryDTO, ...]) -> str:
    """Canonical digest callable shared with SQLite infrastructure."""
    return compute_manifest_digest(
        tuple(snapshot_entry_from_dto(entry) for entry in entries)
    )


def snapshot_manifest_digest_v1(
    entries: tuple[SnapshotEntryDTO, ...],
) -> str:
    """Legacy digest callable used only to migrate snapshots stored before v3."""
    return compute_manifest_digest_v1(
        tuple(snapshot_entry_from_dto(entry) for entry in entries)
    )


def snapshot_to_dto(snapshot: ReferenceSnapshot) -> ReferenceSnapshotDTO:
    return ReferenceSnapshotDTO(
        identity=SnapshotIdentityDTO(
            workspace_id=str(snapshot.identity.workspace_id),
            reference_id=str(snapshot.identity.reference_id),
            snapshot_id=str(snapshot.identity.snapshot_id),
            sequence=snapshot.identity.sequence,
        ),
        metadata=SnapshotMetadataDTO(
            accepted_at=snapshot.metadata.accepted_at,
            capture_id=snapshot.metadata.capture_id,
            workspace_revision_id=snapshot.metadata.workspace_revision_id,
            rules_revision_id=snapshot.metadata.rules_revision_id,
            root_identity=RootIdentityDTO(
                root_id=str(snapshot.metadata.root_identity.root_id),
                path=snapshot.metadata.root_identity.path,
                normalization=snapshot.metadata.root_identity.normalization,
                device=snapshot.metadata.root_identity.device,
                inode=snapshot.metadata.root_identity.inode,
            ),
            capture_status=snapshot.metadata.capture_status.value,
            capture_availability=snapshot.metadata.capture_availability.value,
            capture_secure=snapshot.metadata.capture_secure,
            capture_started_at=snapshot.metadata.capture_started_at,
            capture_finished_at=snapshot.metadata.capture_finished_at,
            capture_errors=snapshot.metadata.capture_errors,
            capture_unstable=snapshot.metadata.capture_unstable,
            capture_cancelled=snapshot.metadata.capture_cancelled,
        ),
        entries=tuple(
            SnapshotEntryDTO(
                relative_path=entry.relative_path.value,
                kind=entry.kind.value,
                content_hash=(
                    entry.content_hash.value
                    if entry.content_hash is not None else ""
                ),
                hash_algorithm=(
                    entry.content_hash.algorithm
                    if entry.content_hash is not None else ""
                ),
                link_target=entry.link_target,
                mode=entry.mode,
                size=entry.size,
            )
            for entry in snapshot.entries
        ),
        manifest_digest=snapshot.manifest_digest,
        previous_snapshot_id=str(snapshot.previous_snapshot_id or ""),
    )


def snapshot_from_dto(snapshot: ReferenceSnapshotDTO) -> ReferenceSnapshot:
    return ReferenceSnapshot(
        identity=SnapshotIdentity(
            workspace_id=WorkspaceId(snapshot.identity.workspace_id),
            reference_id=ReferenceId(snapshot.identity.reference_id),
            snapshot_id=SnapshotId(snapshot.identity.snapshot_id),
            sequence=snapshot.identity.sequence,
        ),
        metadata=SnapshotMetadata(
            accepted_at=snapshot.metadata.accepted_at,
            capture_id=snapshot.metadata.capture_id,
            workspace_revision_id=snapshot.metadata.workspace_revision_id,
            rules_revision_id=snapshot.metadata.rules_revision_id,
            root_identity=RootIdentity(
                root_id=RootId(snapshot.metadata.root_identity.root_id),
                path=snapshot.metadata.root_identity.path,
                normalization=snapshot.metadata.root_identity.normalization,
                device=snapshot.metadata.root_identity.device,
                inode=snapshot.metadata.root_identity.inode,
            ),
            capture_status=CaptureStatus(snapshot.metadata.capture_status),
            capture_availability=RootAvailability(
                snapshot.metadata.capture_availability
            ),
            capture_secure=snapshot.metadata.capture_secure,
            capture_started_at=snapshot.metadata.capture_started_at,
            capture_finished_at=snapshot.metadata.capture_finished_at,
            capture_errors=snapshot.metadata.capture_errors,
            capture_unstable=snapshot.metadata.capture_unstable,
            capture_cancelled=snapshot.metadata.capture_cancelled,
        ),
        entries=tuple(
            snapshot_entry_from_dto(entry) for entry in snapshot.entries
        ),
        previous_snapshot_id=(
            SnapshotId(snapshot.previous_snapshot_id)
            if snapshot.previous_snapshot_id else None
        ),
    )


def snapshot_view_from_dto(snapshot: ReferenceSnapshotDTO) -> ReferenceSnapshotView:
    return ReferenceSnapshotView(
        snapshot_id=snapshot.identity.snapshot_id,
        workspace_id=snapshot.identity.workspace_id,
        reference_id=snapshot.identity.reference_id,
        sequence=snapshot.identity.sequence,
        accepted_at=snapshot.metadata.accepted_at,
        capture_id=snapshot.metadata.capture_id,
        workspace_revision_id=snapshot.metadata.workspace_revision_id,
        rules_revision_id=snapshot.metadata.rules_revision_id,
        root_path=snapshot.metadata.root_identity.path,
        root_normalization=snapshot.metadata.root_identity.normalization,
        root_device=int(snapshot.metadata.root_identity.device),
        root_inode=int(snapshot.metadata.root_identity.inode),
        manifest_digest=snapshot.manifest_digest,
        entry_count=len(snapshot.entries),
        previous_snapshot_id=snapshot.previous_snapshot_id,
        entries=tuple(
            SnapshotEntryView(
                relative_path=entry.relative_path,
                kind=entry.kind,
                content_hash=entry.content_hash,
                link_target=entry.link_target,
                mode=entry.mode,
                size=entry.size,
            )
            for entry in snapshot.entries
        ),
    )


def snapshot_state_view_from_dto(
    state: ReferenceSnapshotStateDTO,
) -> ReferenceSnapshotStateView:
    return ReferenceSnapshotStateView(
        workspace_id=state.workspace_id,
        reference_id=state.reference_id,
        state=state.state,
        active=(
            snapshot_view_from_dto(state.active)
            if state.active is not None else None
        ),
        previous=(
            snapshot_view_from_dto(state.previous)
            if state.previous is not None else None
        ),
    )


def snapshot_acceptance_view_from_dto(
    result: SnapshotAcceptanceResultDTO,
) -> ReferenceSnapshotAcceptanceView:
    return ReferenceSnapshotAcceptanceView(
        snapshot=snapshot_view_from_dto(result.snapshot),
        accepted=result.accepted,
        idempotent=result.idempotent,
    )
