"""Deterministic mappings from internal PSR results to public read models."""
from __future__ import annotations

from ...contracts.read_models import (
    PsrComparisonEntryView,
    PsrComparisonView,
    PsrRelationResultView,
)
from ...contracts.results import Freshness, Validity
from ...domain.psr import (
    PsrComparisonBundle,
    PsrComparisonEntry,
    PsrComparisonRelation,
    PsrRelationResult,
    PsrRelationStatus,
)

_UNAVAILABLE_STATUSES = frozenset((
    "NO_ACCEPTED_PSR",
    "ROOT_IDENTITY_INCOMPATIBLE",
    "SNAPSHOT_UNAVAILABLE",
    "NOT_EVALUATED",
))


def psr_comparison_entry_view(
    entry: PsrComparisonEntry,
) -> PsrComparisonEntryView:
    return PsrComparisonEntryView(
        relative_path=entry.relative_path.value,
        category=entry.category.value,
        permissions_different=entry.permissions_different,
        snapshot_kind=entry.snapshot_kind,
        current_kind=entry.current_kind,
        evidence=entry.evidence,
    )


def psr_relation_result_view(
    result: PsrRelationResult,
) -> PsrRelationResultView:
    return PsrRelationResultView(
        relation=result.relation.value,
        status=result.status.value,
        snapshot_id=str(result.snapshot_id),
        entries=tuple(
            psr_comparison_entry_view(entry) for entry in result.entries
        ),
        counts=dict(result.counts),
        causes=result.causes,
    )


def psr_comparison_view(
    bundle: PsrComparisonBundle,
    *,
    analysis_id: str = "",
    reference_id: str = "",
    workspace_revision: str = "",
    validity: Validity | None = None,
    freshness: Freshness = Freshness.CURRENT,
) -> PsrComparisonView:
    relations = (bundle.psr_reference, bundle.psr_master)
    statuses = {result.status.value for result in relations}
    status = next(iter(statuses)) if len(statuses) == 1 else "MIXED"
    causes = tuple(dict.fromkeys(
        cause for result in relations for cause in result.causes
    ))
    return PsrComparisonView(
        analysis_id=analysis_id,
        reference_id=reference_id,
        workspace_revision=workspace_revision,
        snapshot_id=str(bundle.snapshot_id),
        status=status,
        validity=validity,
        freshness=freshness,
        causes=causes,
        psr_reference=psr_relation_result_view(bundle.psr_reference),
        psr_master=psr_relation_result_view(bundle.psr_master),
    )


def psr_comparison_unavailable_view(
    *,
    analysis_id: str,
    reference_id: str,
    status: str,
    workspace_revision: str = "",
    snapshot_id: str = "",
    validity: Validity | None = None,
    freshness: Freshness = Freshness.CURRENT,
    causes: tuple[str, ...] = (),
) -> PsrComparisonView:
    if status not in _UNAVAILABLE_STATUSES:
        raise ValueError(f"unsupported PSR comparison availability: {status}")
    relation_views = tuple(
        PsrRelationResultView(
            relation=relation,
            status=status,
            snapshot_id=snapshot_id,
            causes=causes,
        )
        for relation in (
            "PSR_REFERENCE",
            "PSR_MASTER",
        )
    )
    return PsrComparisonView(
        analysis_id=analysis_id,
        reference_id=reference_id,
        workspace_revision=workspace_revision,
        snapshot_id=snapshot_id,
        status=status,
        validity=validity,
        freshness=freshness,
        causes=causes,
        psr_reference=relation_views[0],
        psr_master=relation_views[1],
    )
