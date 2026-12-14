from __future__ import annotations
from dataclasses import dataclass
from ..shared.ids import PlanId, ReferenceId, RevisionId

@dataclass(frozen=True, slots=True)
class OperationIntent:
    reference_id: ReferenceId
    plan_id: PlanId | None
    revision_id: RevisionId
    selection: tuple[str, ...] = ()
    operation_kind: str = "EXECUTION"
