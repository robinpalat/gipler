"""In-memory test repository for accepted Reference Snapshots.

This implementation is deliberately non-persistent. It exists to exercise the
PSR contract and must not be used as production persistence.
"""

from __future__ import annotations

import threading

from ...contracts.dto import (
    ReferenceSnapshotDTO,
    ReferenceSnapshotStateDTO,
    SnapshotAcceptanceResultDTO,
)
from ...contracts.errors import Conflict, ValidationError
from ...contracts.results import SnapshotState
from .psr_validation import validate_snapshot


class InMemoryReferenceSnapshotStore:
    """Contract-complete, thread-safe, process-local test store."""

    def __init__(self) -> None:
        self._active: dict[tuple[str, str], ReferenceSnapshotDTO] = {}
        self._previous: dict[tuple[str, str], ReferenceSnapshotDTO] = {}
        self._lock = threading.RLock()

    def get_state(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotStateDTO:
        key = (str(workspace_id), str(reference_id))
        with self._lock:
            active = self._active.get(key)
            if active is None:
                return ReferenceSnapshotStateDTO(
                    workspace_id=key[0],
                    reference_id=key[1],
                    state=SnapshotState.NO_ACCEPTED_PSR,
                )
            return ReferenceSnapshotStateDTO(
                workspace_id=key[0],
                reference_id=key[1],
                state=SnapshotState.ACCEPTED,
                active=active,
                previous=self._previous.get(key),
            )

    def get_active(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None:
        with self._lock:
            return self._active.get((str(workspace_id), str(reference_id)))

    def get_previous(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None:
        with self._lock:
            return self._previous.get((str(workspace_id), str(reference_id)))

    def accept(
        self,
        snapshot: ReferenceSnapshotDTO,
        expected_active_snapshot_id: str | None = None,
    ) -> SnapshotAcceptanceResultDTO:
        validate_snapshot(snapshot)
        key = (
            str(snapshot.identity.workspace_id),
            str(snapshot.identity.reference_id),
        )
        with self._lock:
            active = self._active.get(key)
            active_id = (
                active.identity.snapshot_id if active is not None else None
            )
            if expected_active_snapshot_id != active_id:
                raise Conflict(
                    "active Reference Snapshot changed: expected "
                    f"{expected_active_snapshot_id!r}, found {active_id!r}"
                )

            if (
                active is not None
                and active.manifest_digest.lower()
                == snapshot.manifest_digest.lower()
            ):
                return SnapshotAcceptanceResultDTO(
                    snapshot=active,
                    accepted=False,
                    idempotent=True,
                )

            if active is None:
                if snapshot.previous_snapshot_id:
                    raise ValidationError(
                        "first Accepted Snapshot cannot have a previous snapshot"
                    )
                if snapshot.identity.sequence != 1:
                    raise ValidationError(
                        "first Accepted Snapshot must have sequence 1"
                    )
            else:
                if snapshot.previous_snapshot_id != active.identity.snapshot_id:
                    raise ValidationError(
                        "new Accepted Snapshot must supersede the active snapshot"
                    )
                if snapshot.identity.sequence != active.identity.sequence + 1:
                    raise ValidationError(
                        "snapshot sequence must follow the active snapshot"
                    )

            self._previous[key] = active
            self._active[key] = snapshot
            return SnapshotAcceptanceResultDTO(
                snapshot=snapshot,
                accepted=True,
                idempotent=False,
            )
