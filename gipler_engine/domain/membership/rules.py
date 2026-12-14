from __future__ import annotations
from dataclasses import dataclass
from enum import StrEnum
from ..shared.errors import InvalidMembershipRule
from ..shared.ids import ReferenceId
from ..shared.paths import RelativePath

class MembershipDomain(StrEnum):
    MASTER = "MASTER"
    REFERENCE = "REFERENCE"

@dataclass(frozen=True, slots=True)
class MembershipRule:
    reference_id: ReferenceId
    domain: MembershipDomain
    relative_path: RelativePath

    def __post_init__(self) -> None:
        if not self.reference_id:
            raise InvalidMembershipRule("reference_id is required")
