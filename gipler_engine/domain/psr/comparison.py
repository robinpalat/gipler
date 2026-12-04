"""Internal historical comparison result models for the PSR."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from ..shared.ids import SnapshotId
from ..shared.paths import RelativePath


class PsrComparisonRelation(StrEnum):
    PSR_REFERENCE = "PSR_REFERENCE"
    PSR_MASTER = "PSR_MASTER"


class PsrComparisonOutcome(StrEnum):
    UNCHANGED = "UNCHANGED"
    ADDED = "ADDED"
    REMOVED = "REMOVED"
    CONTENT_DIFFERENT = "CONTENT_DIFFERENT"
    TYPE_DIFFERENT = "TYPE_DIFFERENT"
    NOT_COMPARABLE = "NOT_COMPARABLE"


class PsrRelationStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    ROOT_IDENTITY_INCOMPATIBLE = "ROOT_IDENTITY_INCOMPATIBLE"
    SNAPSHOT_UNAVAILABLE = "SNAPSHOT_UNAVAILABLE"
    NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True, slots=True)
class PsrComparisonEntry:
    relative_path: RelativePath
    category: PsrComparisonOutcome
    permissions_different: bool = False
    snapshot_kind: str = ""
    current_kind: str = ""
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PsrRelationResult:
    relation: PsrComparisonRelation
    status: PsrRelationStatus
    snapshot_id: SnapshotId
    entries: tuple[PsrComparisonEntry, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    causes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PsrComparisonBundle:
    snapshot_id: SnapshotId
    psr_reference: PsrRelationResult
    psr_master: PsrRelationResult
