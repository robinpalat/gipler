from __future__ import annotations
from dataclasses import dataclass
from enum import StrEnum

class ReferenceCapability(StrEnum):
    RECOGNIZER = "recognizer"
    DESTINATION = "destination"
    SYNC = "sync"
    GIT = "git"


class ReferenceStatus(StrEnum):
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"


class ScopeInitializationState(StrEnum):
    LEGACY = "LEGACY"
    PENDING = "PENDING"
    COMPLETE = "COMPLETE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"

@dataclass(frozen=True, slots=True)
class SyncDestination:
    path: str

    def __post_init__(self) -> None:
        if not self.path:
            raise ValueError("sync destination path must not be empty")
