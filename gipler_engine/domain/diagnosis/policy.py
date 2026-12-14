from __future__ import annotations
from ..comparison.results import ComparisonOutcome, ComparisonResult
from .findings import Finding, FindingEvidence, FindingKind

def finding_for_comparison(result: ComparisonResult) -> Finding | None:
    if result.outcome == ComparisonOutcome.NOT_COMPARABLE:
        return Finding(FindingKind.INCIDENCE, result.relative_path,
                       "Comparison lacks sufficient evidence",
                       FindingEvidence(("NOT_COMPARABLE",)),
                       code="NOT_COMPARABLE")
    if result.outcome == ComparisonOutcome.TYPE_CONFLICT:
        return Finding(FindingKind.INCIDENCE, result.relative_path,
                       "Type conflict prevents comparison",
                       FindingEvidence(("TYPE_CONFLICT",)),
                       code="TYPE_CONFLICT")
    return None
