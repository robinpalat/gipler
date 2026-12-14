"""Application mapping from InventoryReader DTOs to domain captures."""

from __future__ import annotations

import uuid

from ...contracts.dto import CaptureRequest
from ...contracts.ports.inventory import InventoryReader
from ...domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from ...domain.inventory.entries import EntryKind, InventoryEntry, ObservationState
from ...domain.inventory.values import ContentFingerprint, EntryMetadata
from ...domain.shared.availability import RootAvailability
from ...domain.shared.ids import RevisionId, RootId
from ...domain.shared.paths import RelativePath


class InventoryCaptureService:
    """Coordinates one InventoryReader and maps its DTOs to domain captures."""

    def __init__(self, reader: InventoryReader) -> None:
        self.reader = reader

    def capture(self, request: CaptureRequest) -> InventoryCapture:
        dto = self.reader.capture(request)
        root_id = RootId(dto.root_id or request.root_id)
        errors = list(dto.errors)
        status = self._status(dto.status, errors)
        availability, availability_valid = self._availability(dto.availability, errors)
        if not availability_valid and status is CaptureStatus.COMPLETE:
            status = CaptureStatus.PARTIAL
        entries: list[InventoryEntry] = []
        identities: set[tuple[str, str]] = set()

        for raw in dto.entries:
            try:
                entry, fingerprint_rejected = self._entry(root_id, raw)
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(
                    f"INVALID_ENTRY:{raw!r}:{type(exc).__name__}:{exc}"
                )
                if status is CaptureStatus.COMPLETE:
                    status = CaptureStatus.PARTIAL
                continue

            identity = (entry.root_id, entry.relative_path.value)
            if identity in identities:
                errors.append(f"DUPLICATE_IDENTITY:{entry.relative_path.value}")
                if status is CaptureStatus.COMPLETE:
                    status = CaptureStatus.PARTIAL
                continue
            identities.add(identity)

            if fingerprint_rejected:
                errors.append(f"FINGERPRINT_REJECTED:{entry.relative_path.value}")
                if status is CaptureStatus.COMPLETE:
                    status = CaptureStatus.PARTIAL
            entries.append(entry)

        if (errors or dto.unstable) and status is CaptureStatus.COMPLETE:
            status = CaptureStatus.PARTIAL
        if dto.cancelled and status is not CaptureStatus.INVALID:
            status = CaptureStatus.PARTIAL

        result = CaptureResult(
            root_id=root_id,
            status=status,
            availability=availability,
            errors=tuple(errors),
            unstable=tuple(dto.unstable),
            started_at=dto.started_at,
            finished_at=dto.finished_at,
            capture_id=dto.capture_id or f"cap-{uuid.uuid4().hex}",
            cancelled=dto.cancelled,
            root_path=str(getattr(dto, "root_path", "") or request.root_path),
            root_device=int(getattr(dto, "root_device", 0) or 0),
            root_inode=int(getattr(dto, "root_inode", 0) or 0),
            normalization=str(
                getattr(dto, "normalization", "") or request.normalization
            ),
            secure=bool(getattr(dto, "secure", False)),
        )
        return InventoryCapture(
            root_id=root_id,
            revision_id=RevisionId(request.revision_id),
            result=result,
            entries=tuple(entries),
        )

    def capture_many(self, requests: tuple[CaptureRequest, ...]) -> tuple[InventoryCapture, ...]:
        """Capture several roots sequentially; each keeps independent timestamps."""
        return tuple(self.capture(request) for request in requests)

    @staticmethod
    def _status(value: str, errors: list[str]) -> CaptureStatus:
        try:
            return CaptureStatus(str(value).upper())
        except ValueError:
            errors.append(f"INVALID_CAPTURE_STATUS:{value!r}")
            return CaptureStatus.INVALID

    @staticmethod
    def _availability(value: str, errors: list[str]) -> tuple[RootAvailability, bool]:
        try:
            return RootAvailability(str(value).upper()), True
        except ValueError:
            errors.append(f"INVALID_AVAILABILITY:{value!r}")
            return RootAvailability.UNAVAILABLE, False

    @staticmethod
    def _entry(root_id: RootId, raw: object) -> tuple[InventoryEntry, bool]:
        if not isinstance(raw, dict):
            raise TypeError("inventory entry must be a mapping")
        relative_path = RelativePath(str(raw["relative_path"]))
        kind = EntryKind(str(raw["kind"]).upper())
        observation = ObservationState(str(raw.get("observation", "STABLE")).upper())
        link_target = str(raw.get("link_target", "") or "")
        metadata = EntryMetadata(
            size=int(raw.get("size", 0) or 0),
            mode=int(raw.get("mode", 0) or 0),
            mtime=float(raw.get("mtime", 0.0) or 0.0),
            link_target=link_target,
            device=int(raw.get("device", 0) or 0),
            inode=int(raw.get("inode", 0) or 0),
        )
        fingerprint = None
        fingerprint_rejected = False
        raw_fingerprint = raw.get("fingerprint")
        if isinstance(raw_fingerprint, dict) and raw_fingerprint.get("value"):
            if kind is EntryKind.FILE and observation is ObservationState.STABLE:
                fingerprint = ContentFingerprint(
                    algorithm=str(raw_fingerprint.get("algorithm") or "sha256"),
                    value=str(raw_fingerprint["value"]),
                )
            else:
                fingerprint_rejected = True
        return InventoryEntry(
            root_id=root_id,
            relative_path=relative_path,
            kind=kind,
            exists=bool(raw.get("exists", True)),
            metadata=metadata,
            fingerprint=fingerprint,
            link_target=link_target,
            observation=observation,
        ), fingerprint_rejected
