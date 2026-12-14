from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from ..shared.paths import RelativePath

class FindingKind(StrEnum):
    INCIDENCE = "INCIDENCE"
    WARNING = "WARNING"
    BLOCKER = "BLOCKER"
    INFORMATION = "INFORMATION"

@dataclass(frozen=True, slots=True)
class FindingEvidence:
    codes: tuple[str, ...] = ()
    detail: str = ""

@dataclass(frozen=True, slots=True)
class Finding:
    kind: FindingKind
    target: RelativePath | str
    message: str = ""
    evidence: FindingEvidence = FindingEvidence()
    finding_id: str | None = None
    scope: str = "ENTRY"
    code: str = ""
