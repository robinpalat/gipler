from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum

from ..comparison.results import ComparisonResult
from ..shared.ids import (
    AnalysisId, OperationId, PlanId, ReferenceId, RevisionId, RootId, WorkspaceId,
)
from ..shared.paths import RelativePath
from .preconditions import OperationPrecondition


class PlanState(StrEnum):
    DRAFT = "DRAFT"
    READY = "READY"
    AUTHORIZED = "AUTHORIZED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    STALE = "STALE"
    INVALID = "INVALID"


class OperationDirection(StrEnum):
    MASTER_TO_REFERENCE = "MASTER_TO_REFERENCE"
    REFERENCE_TO_MASTER = "REFERENCE_TO_MASTER"


class OperationKind(StrEnum):
    COPY_NEW = "COPY_NEW"
    REPLACE_MODIFIED = "REPLACE_MODIFIED"
    INCORPORATE_NEW = "INCORPORATE_NEW"
    DELETE = "DELETE"
    # Decisiones de pertenencia: no son operaciones físicas de archivos.
    INDETERMINATE = "INDETERMINATE"
    EXCLUDE = "EXCLUDE"
    # Estado pendiente de decisión: no es una acción ejecutable.
    UNDECIDED = "UNDECIDED"


MEMBERSHIP_OPERATION_KINDS = frozenset({
    OperationKind.INDETERMINATE,
    OperationKind.EXCLUDE,
})


class OperationAuthorizationState(StrEnum):
    PENDING = "PENDING"
    AUTHORIZED = "AUTHORIZED"
    REJECTED = "REJECTED"
    STALE = "STALE"


class OperationExecutionClass(StrEnum):
    """Engine-owned classification for quick-sync interaction policy."""

    SAFE = "SAFE"
    REQUIRES_AUTHORIZATION = "REQUIRES_AUTHORIZATION"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class OperationCandidate:
    reference_id: ReferenceId
    relative_path: str
    operation_kind: str
    precondition: OperationPrecondition
    comparison: ComparisonResult | None = None


@dataclass(frozen=True, slots=True)
class PlannedOperation:
    operation_id: OperationId
    kind: OperationKind
    relative_path: RelativePath
    source_root_id: RootId
    destination_root_id: RootId
    precondition: OperationPrecondition
    authorization_state: OperationAuthorizationState = OperationAuthorizationState.PENDING
    blockers: tuple[str, ...] = ()
    parent_directories: tuple[str, ...] = ()

    def with_authorization(
        self, state: OperationAuthorizationState, reason: str = ""
    ) -> "PlannedOperation":
        blockers = self.blockers
        if reason:
            blockers = (*blockers, reason)
        return replace(self, authorization_state=state, blockers=blockers)

    @property
    def is_membership(self) -> bool:
        """Decisión de pertenencia (nunca se envía al ejecutor físico)."""
        return self.kind in MEMBERSHIP_OPERATION_KINDS

    @property
    def execution_class(self) -> OperationExecutionClass:
        """Only unambiguous new-file copies are auto-authorizable.

        Overwrites, incorporations into Master and deletions keep requiring
        explicit per-operation authorization.
        """
        if self.blockers:
            return OperationExecutionClass.BLOCKED
        if self.kind is OperationKind.UNDECIDED:
            # Sin acción elegida: nunca se autoriza ni se ejecuta.
            return OperationExecutionClass.BLOCKED
        if self.is_membership:
            return OperationExecutionClass.REQUIRES_AUTHORIZATION
        if (
            self.kind is OperationKind.COPY_NEW
            and self.precondition.destination_absent
        ):
            return OperationExecutionClass.SAFE
        return OperationExecutionClass.REQUIRES_AUTHORIZATION


@dataclass(frozen=True, slots=True)
class OperationAuthorization:
    authorization_id: str
    plan_id: PlanId
    operation_id: OperationId
    workspace_id: WorkspaceId
    reference_id: ReferenceId
    revision_id: RevisionId
    state: OperationAuthorizationState
    created_at: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OperationPlan:
    plan_id: PlanId
    reference_id: ReferenceId
    revision_id: RevisionId
    candidates: tuple[OperationCandidate, ...] = field(default_factory=tuple)
    blockers: tuple[str, ...] = ()
    state: PlanState = PlanState.DRAFT
    workspace_id: WorkspaceId = WorkspaceId("")
    analysis_id: AnalysisId = AnalysisId("")
    master_capture_id: str = ""
    reference_capture_id: str = ""
    rules_revision_id: str = ""
    created_at: str = ""
    operations: tuple[PlannedOperation, ...] = field(default_factory=tuple)
    sync_destination: str = ""
    direction: OperationDirection = OperationDirection.MASTER_TO_REFERENCE
    source_root_path: str = ""
    destination_root_path: str = ""

    @property
    def pending_count(self) -> int:
        return sum(
            operation.authorization_state is OperationAuthorizationState.PENDING
            for operation in self.operations
        )

    @property
    def authorized_count(self) -> int:
        return sum(
            operation.authorization_state is OperationAuthorizationState.AUTHORIZED
            for operation in self.operations
        )

    @property
    def rejected_count(self) -> int:
        return sum(
            operation.authorization_state is OperationAuthorizationState.REJECTED
            for operation in self.operations
        )

    @property
    def stale_count(self) -> int:
        return sum(
            operation.authorization_state is OperationAuthorizationState.STALE
            for operation in self.operations
        )

    def operation(self, operation_id: OperationId) -> PlannedOperation | None:
        return next(
            (item for item in self.operations if item.operation_id == operation_id),
            None,
        )

    def with_operation(self, operation: PlannedOperation) -> "OperationPlan":
        operations = tuple(
            operation if item.operation_id == operation.operation_id else item
            for item in self.operations
        )
        state = self._state_for(operations)
        return replace(self, operations=operations, state=state)

    def stale(self, reason: str = "") -> "OperationPlan":
        operations = tuple(
            item.with_authorization(OperationAuthorizationState.STALE, reason)
            for item in self.operations
        )
        blockers = self.blockers
        if reason:
            blockers = (*blockers, reason)
        return replace(
            self,
            operations=operations,
            state=PlanState.STALE,
            blockers=blockers,
        )

    def _state_for(self, operations: tuple[PlannedOperation, ...]) -> PlanState:
        if self.state is PlanState.STALE:
            return PlanState.STALE
        if any(
            item.authorization_state is OperationAuthorizationState.STALE
            for item in operations
        ):
            return PlanState.STALE
        if operations and all(
            item.authorization_state is OperationAuthorizationState.AUTHORIZED
            for item in operations
        ):
            return PlanState.AUTHORIZED
        return PlanState.DRAFT
