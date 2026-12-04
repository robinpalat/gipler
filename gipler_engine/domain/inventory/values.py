from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class ContentFingerprint:
    algorithm: str
    value: str

    def __post_init__(self) -> None:
        if not self.algorithm:
            raise ValueError("fingerprint algorithm is required")

@dataclass(frozen=True, slots=True)
class EntryMetadata:
    size: int = 0
    mode: int = 0
    mtime: float = 0.0
    link_target: str = ""
    device: int = 0
    inode: int = 0
