from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from ..shared.paths import RelativePath

class ComparisonOutcome(StrEnum):
    IDENTICAL = "IDENTICAL"
    CONTENT_DIFFERENT = "CONTENT_DIFFERENT"
    ONLY_MASTER = "ONLY_MASTER"
    ONLY_REFERENCE = "ONLY_REFERENCE"
    TYPE_CONFLICT = "TYPE_CONFLICT"
    NOT_COMPARABLE = "NOT_COMPARABLE"

@dataclass(frozen=True, slots=True)
class AuxiliaryDifference:
    kind: str
    detail: str = ""

@dataclass(frozen=True, slots=True)
class ComparisonEvidence:
    codes: tuple[str, ...] = ()
    detail: str = ""

@dataclass(frozen=True, slots=True)
class ComparisonResult:
    relative_path: RelativePath
    outcome: ComparisonOutcome
    auxiliary: tuple[AuxiliaryDifference, ...] = ()
    evidence: ComparisonEvidence = ComparisonEvidence()
