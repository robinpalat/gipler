from __future__ import annotations
from dataclasses import dataclass
from enum import StrEnum
from ..shared.ids import RootId
from ..shared.paths import RelativePath
from .values import ContentFingerprint, EntryMetadata

class EntryKind(StrEnum):
    FILE = "FILE"
    DIRECTORY = "DIRECTORY"
    SYMLINK = "SYMLINK"

class ObservationState(StrEnum):
    STABLE = "STABLE"
    UNSTABLE = "UNSTABLE"
    ERROR = "ERROR"

@dataclass(frozen=True, slots=True)
class InventoryEntry:
    root_id: RootId
    relative_path: RelativePath
    kind: EntryKind
    exists: bool = True
    metadata: EntryMetadata = EntryMetadata()
    fingerprint: ContentFingerprint | None = None
    link_target: str = ""
    observation: ObservationState = ObservationState.STABLE

    def __post_init__(self) -> None:
        if self.fingerprint is not None and (
            self.kind is not EntryKind.FILE
            or self.observation is not ObservationState.STABLE
        ):
            raise ValueError(
                "fingerprint is only valid for STABLE FILE entries"
            )
