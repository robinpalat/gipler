from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from ..shared.ids import ExecutionId, OperationId, PlanId, ReferenceId, RevisionId

class OperationExecutionState(StrEnum):
    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    STALE = "STALE"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    CANCELLED = "CANCELLED"
    STARTED = "STARTED"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    RECOVERING = "RECOVERING"
    RECOVERED = "RECOVERED"
    ABORTED = "ABORTED"

@dataclass(frozen=True, slots=True)
class OperationExecutionResult:
    operation_id: OperationId
    operation_kind: str
    relative_path: str
    state: OperationExecutionState
    detail: str = ""
    published: bool = False
    reconciliation_required: bool = False
    journal_confirmed: bool = False
    reconciliation_recorded: bool = False
    deleted: bool = False
    evidence: tuple[dict, ...] = ()

@dataclass(frozen=True, slots=True)
class OperationExecutionReport:
    execution_id: ExecutionId
    plan_id: PlanId
    reference_id: ReferenceId
    revision_id: RevisionId
    results: tuple[OperationExecutionResult, ...] = field(default_factory=tuple)
    state: OperationExecutionState = OperationExecutionState.PENDING

@dataclass(frozen=True, slots=True)
class OperationExecution:
    execution_id: ExecutionId
    operation_id: OperationId
    plan_id: PlanId
    revision_id: RevisionId
    state: OperationExecutionState = OperationExecutionState.STARTED
    results: tuple[object, ...] = field(default_factory=tuple)
