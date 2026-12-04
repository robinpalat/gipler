from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from ..inventory.entries import InventoryEntry
from ..shared.availability import RootAvailability
from ..shared.ids import RootId, RevisionId

class CaptureStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INVALID = "INVALID"

@dataclass(frozen=True, slots=True)
class CaptureResult:
    root_id: RootId
    status: CaptureStatus
    availability: RootAvailability = RootAvailability.AVAILABLE
    errors: tuple[str, ...] = ()
    unstable: tuple[str, ...] = ()
    started_at: str = ""
    finished_at: str = ""
    capture_id: str = ""
    cancelled: bool = False
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    normalization: str = ""
    secure: bool = False

@dataclass(frozen=True, slots=True)
class InventoryCapture:
    root_id: RootId
    revision_id: RevisionId
    result: CaptureResult
    entries: tuple[InventoryEntry, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        identities = [(entry.root_id, entry.relative_path) for entry in self.entries]
        if len(identities) != len(set(identities)):
            raise ValueError("inventory capture contains duplicate contextual identities")

    @property
    def capture_id(self) -> str:
        return self.result.capture_id

    @property
    def cancelled(self) -> bool:
        return self.result.cancelled
