from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum

class ItemResultStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"
    FAILED_PREPARATION = "FAILED_PREPARATION"
    FAILED_PUBLICATION = "FAILED_PUBLICATION"
    FAILED_VERIFICATION = "FAILED_VERIFICATION"
    FAILED_RECOVERY = "FAILED_RECOVERY"
    UNCONFIRMED = "UNCONFIRMED"

@dataclass(frozen=True, slots=True)
class ItemResult:
    relative_path: str
    status: ItemResultStatus
    detail: str = ""

@dataclass(frozen=True, slots=True)
class OperationResult:
    results: tuple[ItemResult, ...] = ()
    complete: bool = False

@dataclass(frozen=True, slots=True)
class OperationEvidence:
    intent_id: str
    phase: str
    data: dict = field(default_factory=dict)
    created_at: str = ""
