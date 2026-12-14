"""Persistence port for accepted Reference Snapshots."""

from __future__ import annotations

from typing import Callable, Protocol

from ..dto import (
    ReferenceSnapshotDTO,
    ReferenceSnapshotStateDTO,
    SnapshotAcceptanceResultDTO,
    SnapshotEntryDTO,
)

SnapshotManifestDigest = Callable[[tuple[SnapshotEntryDTO, ...]], str]


class ReferenceSnapshotRepository(Protocol):
    """Store accepted Reference Snapshots without depending on a backend.

    ``expected_active_snapshot_id=None`` means "expect no Accepted Snapshot".
    Callers replacing an existing snapshot must pass its current snapshot id.
    """

    def get_state(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotStateDTO: ...

    def get_active(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None: ...

    def get_previous(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None: ...

    def accept(
        self,
        snapshot: ReferenceSnapshotDTO,
        expected_active_snapshot_id: str | None = None,
    ) -> SnapshotAcceptanceResultDTO: ...
