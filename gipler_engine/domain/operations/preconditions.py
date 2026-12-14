from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class OperationPrecondition:
    source_kind: str = ""
    source_hash: str = ""
    source_link_target: str = ""
    destination_absent: bool = True
    destination_kind: str = ""
    destination_hash: str = ""
    destination_size: int = 0
    destination_device: int = 0
    destination_inode: int = 0
    revision_id: str = ""
    create_parent_directories: bool = False
