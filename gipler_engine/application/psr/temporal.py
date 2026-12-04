"""Auxiliary temporal evidence for PSR_MASTER content changes.

This projection compares the active accepted snapshot's global ``accepted_at``
with the current Master file mtime. It does not read per-entry timestamps from
PSR snapshots and never changes the fundamental comparison result.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from ...contracts.read_models import PsrComparisonView
from ...contracts.results import TemporalState
from ...domain.inventory.entries import EntryKind, InventoryEntry, ObservationState

PSR_MASTER = "PSR_MASTER"
CONTENT_DIFFERENT = "CONTENT_DIFFERENT"
DEFAULT_MARGIN_SECONDS = 1.0


class TemporalReason(StrEnum):
    SNAPSHOT_TIMESTAMP_MISSING = "SNAPSHOT_TIMESTAMP_MISSING"
    SNAPSHOT_TIMESTAMP_INVALID = "SNAPSHOT_TIMESTAMP_INVALID"
    MASTER_TIMESTAMP_MISSING = "MASTER_TIMESTAMP_MISSING"
    MASTER_TIMESTAMP_INVALID = "MASTER_TIMESTAMP_INVALID"
    INSUFFICIENT_TEMPORAL_DIFFERENCE = "INSUFFICIENT_TEMPORAL_DIFFERENCE"
    OUT_OF_SCOPE = "OUT_OF_SCOPE"


@dataclass(frozen=True, slots=True)
class PsrTemporalPolicy:
    """Conservative temporal margin; extend only with an explicit decision."""

    margin_seconds: float = DEFAULT_MARGIN_SECONDS

    def __post_init__(self) -> None:
        if not math.isfinite(self.margin_seconds) or self.margin_seconds < 0:
            raise ValueError("temporal margin must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class TemporalClassification:
    state: TemporalState
    reason: TemporalReason | None = None


class PsrTemporalService:
    """Classify Master files that appear temporally newer than PSR acceptance."""

    def __init__(self, policy: PsrTemporalPolicy | None = None) -> None:
        self.policy = policy or PsrTemporalPolicy()

    def classify(
        self,
        *,
        perspective: str,
        category: str,
        current_kind: str,
        accepted_at: str | None,
        master_mtime: float | None,
    ) -> TemporalClassification:
        if _text(perspective) != PSR_MASTER:
            return TemporalClassification(
                TemporalState.UNDETERMINED, TemporalReason.OUT_OF_SCOPE
            )
        if _text(category) != CONTENT_DIFFERENT:
            return TemporalClassification(
                TemporalState.UNDETERMINED, TemporalReason.OUT_OF_SCOPE
            )
        if _text(current_kind) != EntryKind.FILE.value:
            return TemporalClassification(
                TemporalState.UNDETERMINED, TemporalReason.OUT_OF_SCOPE
            )
        accepted, accepted_reason = _parse_accepted_at(accepted_at)
        if accepted is None:
            return TemporalClassification(TemporalState.UNDETERMINED, accepted_reason)
        mtime, mtime_reason = _parse_mtime(master_mtime)
        if mtime is None:
            return TemporalClassification(TemporalState.UNDETERMINED, mtime_reason)
        if mtime > accepted + self.policy.margin_seconds:
            return TemporalClassification(TemporalState.MASTER_APPARENTLY_NEWER)
        return TemporalClassification(
            TemporalState.UNDETERMINED,
            TemporalReason.INSUFFICIENT_TEMPORAL_DIFFERENCE,
        )

    def apply(
        self,
        view: PsrComparisonView,
        *,
        accepted_at: str | None,
        master_entries: Iterable[InventoryEntry],
        eligible: bool = True,
    ) -> PsrComparisonView:
        """Attach temporal state only to eligible PSR_MASTER entries."""
        if not eligible or view.psr_master is None:
            return view
        if view.psr_master.status != "AVAILABLE":
            return view
        by_path = {entry.relative_path.value: entry for entry in master_entries}
        entries = []
        for entry in view.psr_master.entries:
            if entry.category != CONTENT_DIFFERENT:
                entries.append(entry)
                continue
            master = by_path.get(entry.relative_path)
            if (
                master is None
                or master.kind is not EntryKind.FILE
                or master.observation is not ObservationState.STABLE
            ):
                entries.append(entry)
                continue
            classification = self.classify(
                perspective=PSR_MASTER,
                category=entry.category,
                current_kind=entry.current_kind,
                accepted_at=accepted_at,
                master_mtime=master.metadata.mtime,
            )
            if classification.reason is TemporalReason.OUT_OF_SCOPE:
                entries.append(entry)
                continue
            entries.append(replace(
                entry,
                temporal_state=classification.state.value,
                temporal_reason=(
                    classification.reason.value
                    if classification.reason is not None else ""
                ),
            ))
        relation = replace(view.psr_master, entries=tuple(entries))
        return replace(view, psr_master=relation)


def _text(value: object) -> str:
    return str(getattr(value, "value", value) or "").upper()


def _parse_accepted_at(
    value: str | None,
) -> tuple[float | None, TemporalReason | None]:
    if value is None or not str(value).strip():
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_MISSING
    if not isinstance(value, str):
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    if parsed.tzinfo is None:
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    try:
        timestamp = parsed.timestamp()
    except (OverflowError, OSError, ValueError):
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    if not math.isfinite(timestamp):
        return None, TemporalReason.SNAPSHOT_TIMESTAMP_INVALID
    return timestamp, None


def _parse_mtime(value: float | None) -> tuple[float | None, TemporalReason | None]:
    if value is None:
        return None, TemporalReason.MASTER_TIMESTAMP_MISSING
    try:
        mtime = float(value)
    except (TypeError, ValueError, OverflowError):
        return None, TemporalReason.MASTER_TIMESTAMP_INVALID
    if not math.isfinite(mtime):
        return None, TemporalReason.MASTER_TIMESTAMP_INVALID
    if mtime <= 0.0:
        return None, TemporalReason.MASTER_TIMESTAMP_MISSING
    return mtime, None
