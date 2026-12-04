from __future__ import annotations

from typing import Protocol

from ..dto import JournalSnapshotDTO, PhysicalObservationSetDTO


class ReconciliationJournalReader(Protocol):
    """Read one persisted intent without touching the original journal."""

    def load_snapshot(self, intent_id: str) -> JournalSnapshotDTO: ...


class ReconciliationPhysicalObserver(Protocol):
    """Observe source, destination and staging residues without mutation."""

    def observe(
        self,
        master_root: str,
        reference_root: str,
        relative_path: str,
    ) -> PhysicalObservationSetDTO: ...
