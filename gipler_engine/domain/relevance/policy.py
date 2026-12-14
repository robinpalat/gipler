from __future__ import annotations
from ..comparison.results import ComparisonOutcome, ComparisonResult
from ..diagnosis.findings import Finding, FindingKind

class RelevancePolicy:
    """Policy is not operation eligibility. Identical clean entries are excluded."""

    def is_relevant(self, comparison: ComparisonResult | None,
                    auxiliary: tuple = (), findings: tuple[Finding, ...] = ()) -> bool:
        if comparison is not None and comparison.outcome in {
            ComparisonOutcome.ONLY_MASTER,
            ComparisonOutcome.ONLY_REFERENCE,
            ComparisonOutcome.CONTENT_DIFFERENT,
            ComparisonOutcome.TYPE_CONFLICT,
            ComparisonOutcome.NOT_COMPARABLE,
        }:
            return True
        if any(bool(getattr(item, "detail", "") or True) for item in auxiliary):
            return True
        return any(item.kind in {FindingKind.INCIDENCE, FindingKind.WARNING, FindingKind.BLOCKER}
                   for item in findings)
