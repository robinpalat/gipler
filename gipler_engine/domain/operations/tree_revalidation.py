"""Read-only physical revalidation result for an authorized tree manifest."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..shared.ids import AnalysisId, ReferenceId, RootId


class TreeRevalidationState(StrEnum):
    VALID = "VALID"
    STALE = "STALE"
    BLOCKED = "BLOCKED"
    PARTIAL = "PARTIAL"


@dataclass(frozen=True, slots=True)
class TreeRevalidationResult:
    tree_id: str
    authorization_id: str
    manifest_digest: str
    state: TreeRevalidationState
    analysis_id: AnalysisId | None = None
    reference_id: ReferenceId | None = None
    source_root_id: RootId | None = None
    destination_root_id: RootId | None = None
    source_root_path: str = ""
    destination_root_path: str = ""
    checked_elements: tuple[str, ...] = ()
    modified_elements: tuple[str, ...] = ()
    missing_elements: tuple[str, ...] = ()
    new_entries: tuple[str, ...] = ()
    type_changes: tuple[str, ...] = ()
    hash_changes: tuple[str, ...] = ()
    directory_identity_changes: tuple[str, ...] = ()
    stale_reasons: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return self.state is TreeRevalidationState.VALID

    @property
    def has_divergence(self) -> bool:
        return bool(
            self.modified_elements
            or self.missing_elements
            or self.new_entries
            or self.type_changes
            or self.hash_changes
            or self.directory_identity_changes
        )
