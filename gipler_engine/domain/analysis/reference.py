from __future__ import annotations
from dataclasses import dataclass, field
from ..comparison.results import ComparisonResult
from ..diagnosis.findings import Finding
from ..shared.ids import AnalysisId, ReferenceId, RevisionId
from .captures import InventoryCapture
from .status import AnalysisValidity, Freshness

@dataclass(frozen=True, slots=True)
class ReferenceAnalysis:
    analysis_id: AnalysisId
    reference_id: ReferenceId
    revision_id: RevisionId
    master_capture: InventoryCapture
    reference_capture: InventoryCapture
    comparisons: tuple[ComparisonResult, ...] = ()
    findings: tuple[Finding, ...] = ()
    validity: AnalysisValidity = AnalysisValidity.INVALID
    freshness: Freshness = Freshness.CURRENT
    causes: tuple[str, ...] = ()
