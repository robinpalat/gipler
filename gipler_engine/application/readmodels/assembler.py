"""Read-model assembly for comparisons. No domain entities are exposed."""
from __future__ import annotations

from dataclasses import dataclass

from ...contracts.read_models import (
    AnalysisResultView,
    AnalysisStatusView,
    ComparisonView,
    EntryPage,
    EntryView,
    FindingPage,
    FindingView,
    RelevantPage,
)
from ...contracts.results import Freshness, TaskState, Validity
from ...domain.comparison.results import ComparisonOutcome, ComparisonResult
from ...domain.diagnosis.findings import Finding
from ...domain.diagnosis.policy import finding_for_comparison
from ...domain.inventory.entries import InventoryEntry, ObservationState
from ...domain.relevance.policy import RelevancePolicy
from ..analysis.membership import EffectiveInventory


@dataclass(frozen=True, slots=True)
class AssembledAnalysis:
    result: AnalysisResultView
    comparisons: tuple[ComparisonView, ...]


def _legacy_capture_code(error: str) -> str:
    """Stable code for legacy capture diagnostics.

    ``CaptureResultDTO.errors`` is historically a tuple of strings whose
    prefix is already an uppercase machine code (for example
    ``ROOT_NOT_FOUND``). This adapter preserves that code without using the
    explanatory text as identity. Unknown legacy diagnostics fall back to a
    category code; their message remains available for presentation.
    """
    text = str(error or "")
    prefix = text.split(":", 1)[0].strip()
    if prefix and prefix.isupper() and all(
        char.isalnum() or char == "_" for char in prefix
    ):
        return prefix
    return "LEGACY_CAPTURE_DIAGNOSTIC"


class ReadModelAssembler:
    """Maps application/domain results to immutable public read models."""

    def __init__(self, policy: RelevancePolicy | None = None) -> None:
        self.policy = policy or RelevancePolicy()

    def analysis_result(
        self,
        analysis_id: str,
        effective: EffectiveInventory,
        comparisons: tuple[ComparisonResult, ...],
        findings: tuple[Finding, ...] = (),
    ) -> AssembledAnalysis:
        master = {entry.relative_path.value: entry for entry in effective.master_entries}
        reference = {entry.relative_path.value: entry for entry in effective.reference_entries}
        entry_views: list[EntryView] = []
        comparison_views: list[ComparisonView] = []
        comparison_findings: list[FindingView] = []

        for index, result in enumerate(comparisons):
            master_entry = master.get(result.relative_path.value)
            reference_entry = reference.get(result.relative_path.value)
            finding = finding_for_comparison(result)
            domain_findings = (finding,) if finding is not None else ()
            relevant = self.policy.is_relevant(result, result.auxiliary, domain_findings)
            findings_codes = tuple(
                result.evidence.codes
            ) if finding is None else finding.evidence.codes
            kind = (
                master_entry.kind.value if master_entry is not None
                else reference_entry.kind.value if reference_entry is not None
                else ""
            )
            left_kind = master_entry.kind.value if master_entry is not None else ""
            right_kind = reference_entry.kind.value if reference_entry is not None else ""
            entry_views.append(EntryView(
                reference_id=str(effective.reference_id),
                relative_path=result.relative_path.value,
                kind=kind,
                present_in_master=master_entry is not None,
                present_in_reference=reference_entry is not None,
                comparison=result.outcome.value,
                auxiliary=tuple(item.kind for item in result.auxiliary),
                findings=findings_codes,
                relevant=relevant,
                availability=self._availability(master_entry, reference_entry),
                left_kind=left_kind,
                right_kind=right_kind,
                evidence=result.evidence.codes,
            ))
            comparison_views.append(ComparisonView(
                reference_id=str(effective.reference_id),
                relative_path=result.relative_path.value,
                outcome=result.outcome.value,
                left_kind=left_kind,
                right_kind=right_kind,
                auxiliary=tuple(item.kind for item in result.auxiliary),
                evidence=result.evidence.codes,
            ))
            if finding is not None:
                comparison_findings.append(FindingView(
                    finding_id=f"{analysis_id}:comparison:{index}",
                    kind=finding.kind.value,
                    target=str(finding.target),
                    message=finding.message,
                    evidence=finding.evidence.codes,
                    code=(
                        finding.code
                        or (finding.evidence.codes[0]
                            if finding.evidence.codes else "")
                        or f"COMPARISON_{finding.kind.value}"
                    ),
                    scope=finding.scope,
                ))

        capture_findings = self._capture_findings(analysis_id, effective)
        all_findings = tuple(comparison_findings) + capture_findings
        counts = {outcome.value: 0 for outcome in ComparisonOutcome}
        auxiliary_counts: dict[str, int] = {}
        for result in comparisons:
            counts[result.outcome.value] += 1
            for auxiliary in result.auxiliary:
                auxiliary_counts[auxiliary.kind] = auxiliary_counts.get(auxiliary.kind, 0) + 1

        result = AnalysisResultView(
            analysis_id=analysis_id,
            reference_id=str(effective.reference_id),
            revision_id=str(effective.master_capture.revision_id),
            validity=Validity(effective.validity.value),
            freshness=Freshness.CURRENT,
            entries=tuple(entry_views),
            findings=all_findings,
            workspace_id=str(effective.workspace_id),
            rules_revision_id=effective.rules_revision_id,
            master_capture_id=effective.master_capture.capture_id,
            reference_capture_id=effective.reference_capture.capture_id,
            counts=counts,
            auxiliary_counts=auxiliary_counts,
            relevant_count=sum(1 for entry in entry_views if entry.relevant),
            finding_count=len(all_findings),
        )
        return AssembledAnalysis(result=result, comparisons=tuple(comparison_views))

    def entry_page(self, entries: tuple[EntryView, ...], total: int,
                   revision_id: str) -> EntryPage:
        return EntryPage(items=entries, total=total, revision_id=revision_id)

    def relevant_page(self, entries: tuple[EntryView, ...], total: int,
                      revision_id: str) -> RelevantPage:
        return RelevantPage(items=entries, total=total, revision_id=revision_id)

    def finding_page(self, findings: tuple[FindingView, ...]) -> FindingPage:
        return FindingPage(items=findings, total=len(findings))

    def analysis_status(self, analysis: AnalysisResultView) -> AnalysisStatusView:
        return AnalysisStatusView(
            analysis_id=analysis.analysis_id,
            reference_id=analysis.reference_id,
            revision_id=analysis.revision_id,
            state=TaskState.COMPLETED,
            validity=analysis.validity,
            freshness=analysis.freshness,
            progress=1.0,
        )

    @staticmethod
    def _availability(master: InventoryEntry | None,
                      reference: InventoryEntry | None) -> str:
        for entry in (master, reference):
            if entry is not None and entry.observation is not ObservationState.STABLE:
                return "PARTIAL"
        return "AVAILABLE"

    @staticmethod
    def _capture_findings(analysis_id: str,
                          effective: EffectiveInventory) -> tuple[FindingView, ...]:
        findings: list[FindingView] = []
        for side, capture in (
            ("master", effective.master_capture),
            ("reference", effective.reference_capture),
        ):
            for index, error in enumerate(capture.result.errors):
                findings.append(FindingView(
                    finding_id=f"{analysis_id}:capture:{side}:{index}",
                    kind="INCIDENCE",
                    target=side,
                    message=error,
                    evidence=(error,),
                    code=_legacy_capture_code(error),
                    scope="CAPTURE",
                ))
        return tuple(findings)
