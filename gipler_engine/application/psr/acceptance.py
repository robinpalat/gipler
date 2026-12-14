"""Explicit Reference Snapshot acceptance over a validated physical capture."""
from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from dataclasses import replace

from ...contracts.commands import AcceptReferenceSnapshot, OpenWorkspace
from ...contracts.dto import CaptureRequest, ReferenceSnapshotDTO
from ...contracts.errors import (
    Conflict,
    NotFound,
    OperationCancelled,
    StaleRevision,
    ValidationError,
)
from ...contracts.ports.clock import Clock
from ...contracts.ports.psr import ReferenceSnapshotRepository
from ...contracts.read_models import ReferenceSnapshotAcceptanceView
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
from ...domain.shared.errors import InvalidSnapshot
from ...domain.shared.ids import (
    ReferenceId,
    RootId,
    SnapshotId,
    WorkspaceId,
)
from ..analysis.capture import InventoryCaptureService
from ..workspace.service import WorkspaceService
from .mapping import snapshot_acceptance_view_from_dto, snapshot_to_dto


class ReferenceSnapshotAcceptanceService:
    """Capture an active Reference and accept its new Reference Snapshot."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        inventory_capture: InventoryCaptureService,
        repository: ReferenceSnapshotRepository,
        clock: Clock,
    ) -> None:
        self.workspace_service = workspace_service
        self.inventory_capture = inventory_capture
        self.repository = repository
        self.clock = clock

    def accept_staged(
        self,
        snapshot: ReferenceSnapshotDTO,
        expected_workspace_revision: str = "",
    ) -> ReferenceSnapshotAcceptanceView:
        """Accept a snapshot captured in the Wizard staging session."""
        workspace = self.workspace_service.open_workspace(
            OpenWorkspace(str(snapshot.identity.workspace_id))
        )
        if (
            expected_workspace_revision
            and expected_workspace_revision != workspace.revision_id
        ):
            raise StaleRevision(
                "workspace revision changed: expected "
                f"{expected_workspace_revision}, current {workspace.revision_id}"
            )
        reference = _find_reference(workspace, snapshot.identity.reference_id)
        _require_active_reference(reference)
        if _path(snapshot.metadata.root_identity.path) != _path(
            reference.analysis_root
        ):
            raise ValidationError(
                "staged snapshot root does not correspond to the Reference"
            )
        if _mode(snapshot.metadata.root_identity.normalization) != _mode(
            reference.normalization
        ):
            raise ValidationError("staged snapshot normalization is incompatible")
        state = self.repository.get_state(
            str(snapshot.identity.workspace_id),
            str(snapshot.identity.reference_id),
        )
        active_id = (
            state.active.identity.snapshot_id if state.active is not None else None
        )
        if state.active is not None:
            raise Conflict(
                "staged snapshot acceptance requires no active Snapshot"
            )
        canonical = replace(
            snapshot,
            metadata=replace(
                snapshot.metadata,
                workspace_revision_id=workspace.revision_id,
            ),
        )
        result = self.repository.accept(
            canonical, expected_active_snapshot_id=active_id
        )
        return snapshot_acceptance_view_from_dto(result)

    def accept(
        self,
        command: AcceptReferenceSnapshot,
        cancellation: object | None = None,
        on_commit_started: Callable[[], None] | None = None,
    ) -> ReferenceSnapshotAcceptanceView:
        _raise_if_cancelled(cancellation)
        workspace = self.workspace_service.open_workspace(
            OpenWorkspace(command.workspace_id)
        )
        _raise_if_cancelled(cancellation)
        if (
            command.expected_workspace_revision
            and command.expected_workspace_revision != workspace.revision_id
        ):
            raise StaleRevision(
                "workspace revision changed: expected "
                f"{command.expected_workspace_revision}, "
                f"current {workspace.revision_id}"
            )
        reference = _find_reference(workspace, command.reference_id)
        _require_active_reference(reference)
        state = self.repository.get_state(
            command.workspace_id, command.reference_id
        )
        _raise_if_cancelled(cancellation)
        active = state.active
        expected_active_id = (
            active.identity.snapshot_id if active is not None else None
        )

        capture = self.inventory_capture.capture(CaptureRequest(
            root_id=command.reference_id,
            root_path=reference.analysis_root,
            revision_id=workspace.revision_id,
            normalization=reference.normalization,
            cancellation=cancellation,
        ))
        _raise_if_cancelled(cancellation)
        _validate_capture(capture, workspace.revision_id, reference)
        if active is not None:
            _require_root_compatible(active, capture)
        _raise_if_cancelled(cancellation)

        final_workspace = self.workspace_service.open_workspace(
            OpenWorkspace(command.workspace_id)
        )
        if final_workspace.revision_id != workspace.revision_id:
            raise StaleRevision(
                "workspace changed during Reference Snapshot acceptance"
            )
        _raise_if_cancelled(cancellation)
        final_reference = _find_reference(final_workspace, command.reference_id)
        _require_active_reference(final_reference)
        if (
            _path(final_reference.analysis_root) != _path(reference.analysis_root)
            or _mode(final_reference.normalization)
            != _mode(reference.normalization)
        ):
            raise StaleRevision(
                "reference changed during Reference Snapshot acceptance"
            )

        try:
            snapshot = _build_snapshot(
                command,
                workspace.revision_id,
                reference,
                capture,
                active,
                self.clock.now_iso(),
            )
        except InvalidSnapshot as exc:
            raise ValidationError(str(exc)) from exc
        _raise_if_cancelled(cancellation)
        if on_commit_started is not None:
            on_commit_started()
        result = self.repository.accept(
            snapshot_to_dto(snapshot),
            expected_active_snapshot_id=expected_active_id,
        )
        return snapshot_acceptance_view_from_dto(result)


def _raise_if_cancelled(cancellation: object | None) -> None:
    if cancellation is not None and bool(
        getattr(cancellation, "cancelled", False)
    ):
        raise OperationCancelled(
            "reference snapshot acceptance was cancelled"
        )


def _find_reference(workspace, reference_id: str):
    reference = next(
        (item for item in workspace.references
         if item.reference_id == reference_id),
        None,
    )
    if reference is None:
        raise NotFound(f"reference not found: {reference_id}")
    return reference


def _require_active_reference(reference) -> None:
    if not reference.enabled or str(reference.status).upper() != "ACTIVE":
        raise ValidationError(
            f"reference is not active for acceptance: {reference.reference_id}"
        )


def _validate_capture(capture: InventoryCapture, workspace_revision: str,
                      reference) -> None:
    result = capture.result
    if result.status is not CaptureStatus.COMPLETE:
        raise ValidationError(
            f"Reference capture is {result.status.value}; acceptance requires COMPLETE"
        )
    if result.availability is not RootAvailability.AVAILABLE:
        raise ValidationError(
            "Reference capture is not fully available; acceptance rejected"
        )
    if result.errors:
        raise ValidationError(
            "Reference capture contains errors; acceptance rejected"
        )
    if result.unstable:
        raise ValidationError(
            "Reference capture contains unstable entries; acceptance rejected"
        )
    if result.cancelled:
        raise ValidationError("Reference capture was cancelled")
    if not result.secure:
        raise ValidationError(
            "Reference capture used an insecure traversal fallback"
        )
    if not result.root_path:
        raise ValidationError("capture root identity is missing")
    if _path(result.root_path) != _path(reference.analysis_root):
        raise ValidationError("capture root does not correspond to the Reference")
    if str(capture.root_id) != str(reference.reference_id):
        raise ValidationError("capture root id does not identify the Reference")
    if str(capture.revision_id) != str(workspace_revision):
        raise StaleRevision("capture was produced for another workspace revision")
    if _mode(result.normalization) != _mode(reference.normalization):
        raise ValidationError("capture normalization is incompatible")
    if result.root_device <= 0 or result.root_inode <= 0:
        raise ValidationError("capture root identity is not verifiable")


def _require_root_compatible(active: ReferenceSnapshotDTO,
                             capture: InventoryCapture) -> None:
    identity = active.metadata.root_identity
    result = capture.result
    if identity.device <= 0 or identity.inode <= 0:
        raise Conflict(
            "Accepted Snapshot has no verifiable physical root identity; "
            "explicit review is required"
        )
    if (
        _path(identity.path) != _path(result.root_path)
        or _mode(identity.normalization) != _mode(result.normalization)
        or identity.device != result.root_device
        or identity.inode != result.root_inode
        or str(identity.root_id) != str(capture.root_id)
    ):
        raise Conflict(
            "Reference root identity changed since the Accepted Snapshot; "
            "the previous snapshot cannot be inherited silently"
        )


def _build_snapshot(command: AcceptReferenceSnapshot, workspace_revision: str,
                    reference, capture: InventoryCapture, active,
                    accepted_at: str) -> ReferenceSnapshot:
    entries = tuple(_snapshot_entry(entry) for entry in capture.entries)
    previous = (
        SnapshotId(active.identity.snapshot_id) if active is not None else None
    )
    sequence = (
        active.identity.sequence + 1 if active is not None else 1
    )
    result = capture.result
    return ReferenceSnapshot(
        identity=SnapshotIdentity(
            workspace_id=WorkspaceId(command.workspace_id),
            reference_id=ReferenceId(command.reference_id),
            snapshot_id=SnapshotId(f"snap-{uuid.uuid4().hex}"),
            sequence=sequence,
        ),
        metadata=SnapshotMetadata(
            accepted_at=accepted_at,
            capture_id=capture.capture_id,
            workspace_revision_id=workspace_revision,
            rules_revision_id=workspace_revision,
            root_identity=RootIdentity(
                root_id=RootId(command.reference_id),
                path=_path(result.root_path),
                normalization=str(reference.normalization),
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
        entries=entries,
        previous_snapshot_id=previous,
    )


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
                f"capture file has no SHA-256 fingerprint: {entry.relative_path.value}"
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


def _path(value: object) -> str:
    return os.path.normpath(str(value or ""))


def _mode(value: object) -> str:
    return str(value or "").casefold()
