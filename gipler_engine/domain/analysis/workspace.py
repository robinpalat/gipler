from __future__ import annotations
from dataclasses import dataclass, field
from ..shared.ids import ReferenceId, RevisionId, WorkspaceId
from .reference import ReferenceAnalysis
from .status import AnalysisValidity, Freshness

@dataclass(frozen=True, slots=True)
class WorkspaceAnalysis:
    workspace_id: WorkspaceId
    revision_id: RevisionId
    master_capture_id: str = ""
    references: tuple[ReferenceAnalysis, ...] = field(default_factory=tuple)
    validity: AnalysisValidity = AnalysisValidity.INVALID
    freshness: Freshness = Freshness.CURRENT
    causes: tuple[str, ...] = ()

    def reference(self, reference_id: ReferenceId) -> ReferenceAnalysis | None:
        return next((item for item in self.references if item.reference_id == reference_id), None)
