"""Historical PSR comparisons over already projected inventories."""
from __future__ import annotations

import os

from ...domain.analysis.captures import CaptureStatus, InventoryCapture
from ...domain.comparison.results import ComparisonOutcome, ComparisonResult
from ...domain.psr import (
    PsrComparisonBundle,
    PsrComparisonEntry,
    PsrComparisonOutcome,
    PsrComparisonRelation,
    PsrRelationResult,
    PsrRelationStatus,
    ReferenceSnapshot,
)
from ..analysis.comparison import (
    ComparisonService,
    suppress_indeterminate_results,
)
from .projection import PsrProjectedInputs

_ROOT_CAUSE = "ROOT_IDENTITY_INCOMPATIBLE"
_REFERENCE_CAUSE = "REFERENCE_CAPTURE_NOT_COMPLETE"
_MASTER_CAUSE = "MASTER_CAPTURE_NOT_COMPLETE"

_OUTCOME_MAP = {
    ComparisonOutcome.IDENTICAL: PsrComparisonOutcome.UNCHANGED,
    ComparisonOutcome.CONTENT_DIFFERENT: PsrComparisonOutcome.CONTENT_DIFFERENT,
    ComparisonOutcome.ONLY_MASTER: PsrComparisonOutcome.REMOVED,
    ComparisonOutcome.ONLY_REFERENCE: PsrComparisonOutcome.ADDED,
    ComparisonOutcome.TYPE_CONFLICT: PsrComparisonOutcome.TYPE_DIFFERENT,
    ComparisonOutcome.NOT_COMPARABLE: PsrComparisonOutcome.NOT_COMPARABLE,
}


class PsrComparisonService:
    """Compare accepted snapshots without applying membership or capture."""

    def __init__(self, comparison: ComparisonService | None = None) -> None:
        self.comparison = comparison or ComparisonService()

    def compare(
        self,
        snapshot: ReferenceSnapshot,
        inputs: PsrProjectedInputs,
        reference_capture: InventoryCapture,
        master_capture: InventoryCapture,
    ) -> PsrComparisonBundle:
        snapshot_id = snapshot.identity.snapshot_id
        if not _root_identity_compatible(snapshot, reference_capture):
            return PsrComparisonBundle(
                snapshot_id=snapshot_id,
                psr_reference=_unavailable(
                    PsrComparisonRelation.PSR_REFERENCE,
                    snapshot_id,
                    _ROOT_CAUSE,
                ),
                psr_master=_unavailable(
                    PsrComparisonRelation.PSR_MASTER,
                    snapshot_id,
                    _ROOT_CAUSE,
                ),
            )

        psr_reference = (
            self._result(PsrComparisonRelation.PSR_REFERENCE, snapshot_id, inputs)
            if reference_capture.result.status is CaptureStatus.COMPLETE
            else _unavailable(
                PsrComparisonRelation.PSR_REFERENCE,
                snapshot_id,
                _REFERENCE_CAUSE,
            )
        )
        psr_master = (
            self._result(PsrComparisonRelation.PSR_MASTER, snapshot_id, inputs)
            if master_capture.result.status is CaptureStatus.COMPLETE
            else _unavailable(
                PsrComparisonRelation.PSR_MASTER,
                snapshot_id,
                _MASTER_CAUSE,
            )
        )
        return PsrComparisonBundle(
            snapshot_id=snapshot_id,
            psr_reference=psr_reference,
            psr_master=psr_master,
        )

    def _result(
        self,
        relation: PsrComparisonRelation,
        snapshot_id,
        inputs: PsrProjectedInputs,
    ) -> PsrRelationResult:
        current_entries = (
            inputs.reference_entries
            if relation is PsrComparisonRelation.PSR_REFERENCE
            else inputs.master_entries
        )
        comparison_results = self.comparison.compare(
            inputs.snapshot_entries, current_entries
        )
        if relation is PsrComparisonRelation.PSR_MASTER:
            comparison_results = suppress_indeterminate_results(
                comparison_results, inputs.master_indeterminate_paths
            )
        snapshot_by_path = {
            entry.relative_path.value: entry
            for entry in inputs.snapshot_entries
        }
        current_by_path = {
            entry.relative_path.value: entry
            for entry in current_entries
        }
        entries = tuple(
            self._entry(result, snapshot_by_path, current_by_path)
            for result in comparison_results
        )
        counts = {outcome.value: 0 for outcome in PsrComparisonOutcome}
        for entry in entries:
            counts[entry.category.value] += 1
        return PsrRelationResult(
            relation=relation,
            status=PsrRelationStatus.AVAILABLE,
            snapshot_id=snapshot_id,
            entries=entries,
            counts=counts,
        )

    @staticmethod
    def _entry(
        result: ComparisonResult,
        snapshot_by_path,
        current_by_path,
    ) -> PsrComparisonEntry:
        try:
            category = _OUTCOME_MAP[result.outcome]
        except KeyError as exc:
            raise ValueError(
                f"unsupported comparison outcome for PSR: {result.outcome}"
            ) from exc
        path = result.relative_path.value
        snapshot_entry = snapshot_by_path.get(path)
        current_entry = current_by_path.get(path)
        return PsrComparisonEntry(
            relative_path=result.relative_path,
            category=category,
            permissions_different=any(
                item.kind == "PERMISSIONS" for item in result.auxiliary
            ),
            snapshot_kind=(
                snapshot_entry.kind.value if snapshot_entry is not None else ""
            ),
            current_kind=(
                current_entry.kind.value if current_entry is not None else ""
            ),
            evidence=result.evidence.codes,
        )


def _unavailable(
    relation: PsrComparisonRelation, snapshot_id, cause: str
) -> PsrRelationResult:
    return PsrRelationResult(
        relation=relation,
        status=PsrRelationStatus.NOT_EVALUATED
        if cause != _ROOT_CAUSE
        else PsrRelationStatus.ROOT_IDENTITY_INCOMPATIBLE,
        snapshot_id=snapshot_id,
        causes=(cause,),
    )


def _root_identity_compatible(
    snapshot: ReferenceSnapshot, reference_capture: InventoryCapture
) -> bool:
    identity = snapshot.metadata.root_identity
    result = reference_capture.result
    if (
        not result.secure
        or identity.device <= 0
        or identity.inode <= 0
        or result.root_device <= 0
        or result.root_inode <= 0
        or not result.root_path
    ):
        return False
    return (
        _path(identity.path) == _path(result.root_path)
        and _mode(identity.normalization) == _mode(result.normalization)
        and identity.device == result.root_device
        and identity.inode == result.root_inode
        and str(identity.root_id) == str(reference_capture.root_id)
    )


def _path(value: object) -> str:
    return os.path.normpath(str(value or ""))


def _mode(value: object) -> str:
    return str(value or "").casefold()
