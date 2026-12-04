"""Read-only PSR queries for public presentation adapters."""
from __future__ import annotations

from ...contracts.ports.psr import ReferenceSnapshotRepository
from ...contracts.queries import ReferenceSnapshotQuery
from ...contracts.read_models import (
    ReferenceSnapshotStateView,
    ReferenceSnapshotView,
)
from ..sync_operations import SynchronousOperationRegistry
from .mapping import snapshot_state_view_from_dto, snapshot_view_from_dto


class ReferenceSnapshotQueryService:
    def __init__(
        self,
        repository: ReferenceSnapshotRepository,
        sync_operations: SynchronousOperationRegistry | None = None,
    ) -> None:
        self.repository = repository
        self.sync_operations = sync_operations

    def state(self, query: ReferenceSnapshotQuery) -> ReferenceSnapshotStateView:
        if self.sync_operations is None:
            state = self.repository.get_state(
                query.workspace_id, query.reference_id
            )
            return snapshot_state_view_from_dto(state)
        handle = self.sync_operations.begin_operation("psr query")
        try:
            state = self.repository.get_state(
                query.workspace_id, query.reference_id
            )
        finally:
            self.sync_operations.end_operation(handle)
        return snapshot_state_view_from_dto(state)

    def active(self, query: ReferenceSnapshotQuery) -> ReferenceSnapshotView | None:
        return self.state(query).active

    def previous(self, query: ReferenceSnapshotQuery) -> ReferenceSnapshotView | None:
        return self.state(query).previous
