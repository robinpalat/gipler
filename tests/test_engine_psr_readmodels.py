"""Tests for public PSR comparison read-model mappings."""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from gipler_engine.application.psr.readmodels import (
    psr_comparison_unavailable_view,
    psr_comparison_view,
    psr_relation_result_view,
)
from gipler_engine.contracts.queries import PsrComparisonQuery
from gipler_engine.contracts.results import Freshness, Validity
from gipler_engine.domain.psr import (
    PsrComparisonBundle,
    PsrComparisonEntry,
    PsrComparisonOutcome,
    PsrComparisonRelation,
    PsrRelationResult,
    PsrRelationStatus,
)
from gipler_engine.domain.shared.ids import SnapshotId
from gipler_engine.domain.shared.paths import RelativePath


def _entry(
    path: str,
    category: PsrComparisonOutcome,
    *,
    permissions: bool = False,
    snapshot_kind: str = "FILE",
    current_kind: str = "FILE",
    evidence: tuple[str, ...] = (),
) -> PsrComparisonEntry:
    return PsrComparisonEntry(
        relative_path=RelativePath(path),
        category=category,
        permissions_different=permissions,
        snapshot_kind=snapshot_kind,
        current_kind=current_kind,
        evidence=evidence,
    )


def _result(
    relation: PsrComparisonRelation = PsrComparisonRelation.PSR_REFERENCE,
    *,
    status: PsrRelationStatus = PsrRelationStatus.AVAILABLE,
    entries: tuple[PsrComparisonEntry, ...] = (),
    counts: dict[str, int] | None = None,
    causes: tuple[str, ...] = (),
) -> PsrRelationResult:
    return PsrRelationResult(
        relation=relation,
        status=status,
        snapshot_id=SnapshotId("snapshot-1"),
        entries=entries,
        counts=counts or {},
        causes=causes,
    )


def _bundle(
    reference: PsrRelationResult | None = None,
    master: PsrRelationResult | None = None,
) -> PsrComparisonBundle:
    return PsrComparisonBundle(
        snapshot_id=SnapshotId("snapshot-1"),
        psr_reference=reference or _result(),
        psr_master=master or _result(PsrComparisonRelation.PSR_MASTER),
    )


def test_all_six_categories_map_directly() -> None:
    entries = tuple(
        _entry(f"{category.value}.txt", category)
        for category in PsrComparisonOutcome
    )
    result = _result(entries=entries)

    view = psr_relation_result_view(result)

    assert [entry.category for entry in view.entries] == [
        category.value for category in PsrComparisonOutcome
    ]


def test_permissions_and_evidence_are_preserved() -> None:
    result = _result(entries=(
        _entry(
            "a.txt",
            PsrComparisonOutcome.UNCHANGED,
            permissions=True,
            evidence=("PERMISSIONS",),
        ),
    ))

    entry = psr_relation_result_view(result).entries[0]

    assert entry.permissions_different is True
    assert entry.evidence == ("PERMISSIONS",)
    assert entry.snapshot_kind == "FILE"
    assert entry.current_kind == "FILE"


def test_counts_are_preserved_and_copied() -> None:
    counts = {
        "UNCHANGED": 2,
        "ADDED": 1,
        "REMOVED": 0,
        "CONTENT_DIFFERENT": 3,
        "TYPE_DIFFERENT": 0,
        "NOT_COMPARABLE": 1,
    }
    result = _result(counts=counts)

    view = psr_relation_result_view(result)
    counts["UNCHANGED"] = 99

    assert view.counts == {
        "UNCHANGED": 2,
        "ADDED": 1,
        "REMOVED": 0,
        "CONTENT_DIFFERENT": 3,
        "TYPE_DIFFERENT": 0,
        "NOT_COMPARABLE": 1,
    }


def test_snapshot_id_and_relation_identity_are_preserved() -> None:
    reference = _result()
    master = _result(PsrComparisonRelation.PSR_MASTER)

    view = psr_comparison_view(
        _bundle(reference, master),
        analysis_id="analysis-1",
        reference_id="reference-1",
        workspace_revision="rev-1",
        validity=Validity.PARTIAL,
        freshness=Freshness.STALE,
    )

    assert view.analysis_id == "analysis-1"
    assert view.reference_id == "reference-1"
    assert view.workspace_revision == "rev-1"
    assert view.validity is Validity.PARTIAL
    assert view.freshness is Freshness.STALE
    assert view.snapshot_id == "snapshot-1"
    assert view.psr_reference.snapshot_id == "snapshot-1"
    assert view.psr_master.snapshot_id == "snapshot-1"
    assert view.psr_reference.relation == "PSR_REFERENCE"
    assert view.psr_master.relation == "PSR_MASTER"


def test_relations_remain_independent() -> None:
    reference = _result(entries=(
        _entry("only-reference.txt", PsrComparisonOutcome.ADDED),
    ))
    master = _result(
        PsrComparisonRelation.PSR_MASTER,
        status=PsrRelationStatus.NOT_EVALUATED,
        causes=("MASTER_CAPTURE_NOT_COMPLETE",),
    )

    view = psr_comparison_view(_bundle(reference, master))

    assert view.psr_reference.status == "AVAILABLE"
    assert view.psr_master.status == "NOT_EVALUATED"
    assert view.psr_reference.entries[0].category == "ADDED"
    assert view.psr_master.entries == ()
    assert view.psr_master.causes == ("MASTER_CAPTURE_NOT_COMPLETE",)


def test_root_incompatibility_is_visible_per_relation_and_at_top_level() -> None:
    reference = _result(
        status=PsrRelationStatus.ROOT_IDENTITY_INCOMPATIBLE,
        causes=("ROOT_IDENTITY_INCOMPATIBLE",),
    )
    master = _result(
        PsrComparisonRelation.PSR_MASTER,
        status=PsrRelationStatus.ROOT_IDENTITY_INCOMPATIBLE,
        causes=("ROOT_IDENTITY_INCOMPATIBLE",),
    )

    view = psr_comparison_view(_bundle(reference, master))

    assert view.status == "ROOT_IDENTITY_INCOMPATIBLE"
    assert view.psr_reference.status == "ROOT_IDENTITY_INCOMPATIBLE"
    assert view.psr_master.status == "ROOT_IDENTITY_INCOMPATIBLE"
    assert view.psr_reference.causes == ("ROOT_IDENTITY_INCOMPATIBLE",)


def test_general_status_follows_both_relation_states() -> None:
    both_not_evaluated = psr_comparison_view(_bundle(
        _result(status=PsrRelationStatus.NOT_EVALUATED),
        _result(PsrComparisonRelation.PSR_MASTER,
                status=PsrRelationStatus.NOT_EVALUATED),
    ))
    mixed = psr_comparison_view(_bundle(
        _result(),
        _result(PsrComparisonRelation.PSR_MASTER,
                status=PsrRelationStatus.NOT_EVALUATED),
    ))

    assert both_not_evaluated.status == "NOT_EVALUATED"
    assert mixed.status == "MIXED"
    assert mixed.psr_reference.status == "AVAILABLE"
    assert mixed.psr_master.status == "NOT_EVALUATED"


def test_no_accepted_snapshot_is_a_normal_unavailable_view() -> None:
    view = psr_comparison_unavailable_view(
        analysis_id="analysis-1",
        reference_id="reference-1",
        status="NO_ACCEPTED_PSR",
    )

    assert view.status == "NO_ACCEPTED_PSR"
    assert view.psr_reference is not None
    assert view.psr_master is not None
    assert view.psr_reference.status == "NO_ACCEPTED_PSR"
    assert view.psr_master.status == "NO_ACCEPTED_PSR"
    assert view.psr_reference.entries == ()
    assert view.psr_master.entries == ()
    assert view.causes == ()


def test_snapshot_unavailable_and_not_evaluated_are_representable() -> None:
    unavailable = psr_comparison_unavailable_view(
        analysis_id="analysis-1",
        reference_id="reference-1",
        status="SNAPSHOT_UNAVAILABLE",
        snapshot_id="snapshot-1",
        causes=("PSR snapshot digest mismatch",),
    )
    not_evaluated = psr_comparison_unavailable_view(
        analysis_id="analysis-1",
        reference_id="reference-1",
        status="NOT_EVALUATED",
        causes=("REFERENCE_CAPTURE_NOT_COMPLETE",),
    )

    assert unavailable.status == "SNAPSHOT_UNAVAILABLE"
    assert unavailable.snapshot_id == "snapshot-1"
    assert unavailable.causes == ("PSR snapshot digest mismatch",)
    assert not_evaluated.status == "NOT_EVALUATED"
    assert not_evaluated.causes == ("REFERENCE_CAPTURE_NOT_COMPLETE",)


def test_unsupported_unavailable_status_is_rejected() -> None:
    with pytest.raises(ValueError):
        psr_comparison_unavailable_view(
            analysis_id="analysis-1",
            reference_id="reference-1",
            status="SOMETHING_ELSE",
        )


def test_empty_available_results_are_preserved() -> None:
    view = psr_comparison_view(_bundle())

    assert view.status == "AVAILABLE"
    assert view.psr_reference.entries == ()
    assert view.psr_reference.counts == {}
    assert view.psr_master.entries == ()
    assert view.psr_master.counts == {}


def test_mapping_is_deterministic_and_read_models_are_immutable() -> None:
    bundle = _bundle(
        _result(entries=(
            _entry("a.txt", PsrComparisonOutcome.UNCHANGED, permissions=True),
        )),
        _result(PsrComparisonRelation.PSR_MASTER, entries=(
            _entry("b.txt", PsrComparisonOutcome.REMOVED),
        )),
    )

    first = psr_comparison_view(bundle)
    second = psr_comparison_view(bundle)

    assert first == second
    with pytest.raises(FrozenInstanceError):
        first.status = "CHANGED"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        first.psr_reference.entries[0].category = "ADDED"  # type: ignore[misc]


def test_psr_comparison_query_identifies_analysis_and_reference() -> None:
    query = PsrComparisonQuery("analysis-1", "reference-1")

    assert query.analysis_id == "analysis-1"
    assert query.reference_id == "reference-1"
