from __future__ import annotations
from dataclasses import dataclass
from .ids import RevisionId

@dataclass(frozen=True, slots=True)
class ConfigurationRevision:
    revision_id: RevisionId

    def __post_init__(self) -> None:
        if not self.revision_id:
            raise ValueError("revision_id must not be empty")
