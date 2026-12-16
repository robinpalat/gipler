"""Explicit per-operation authorization. It never mutates files or plans' context."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from ...contracts.errors import Blocked, NotFound, StaleRevision, ValidationError
from ...domain.operations.plan import (
    OperationAuthorization,
    OperationAuthorizationState,
    OperationKind,
    OperationPlan,
    PlanState,
)
from .planning import OperationPlanStore


_BATCH_AUTHORIZABLE_KINDS = frozenset({
    OperationKind.COPY_NEW,
    OperationKind.REPLACE_MODIFIED,
})


class OperationAuthorizationService:
    """Explicit authorization/rejection of individual planned operations."""

    def __init__(self, store: OperationPlanStore | None = None,
                 clock: object | None = None) -> None:
        self.store = store or OperationPlanStore()
        self.clock = clock

    def authorize(self, plan_id: str, operation_id: str,
                  expected_revision: str = "") -> OperationAuthorization:
        return self._set_state(
            plan_id, operation_id, OperationAuthorizationState.AUTHORIZED,
            expected_revision,
        )

    def reject(self, plan_id: str, operation_id: str,
               reason: str = "", expected_revision: str = "") -> OperationAuthorization:
        return self._set_state(
            plan_id, operation_id, OperationAuthorizationState.REJECTED,
            expected_revision, reason=reason,
        )

    def get_plan(self, plan_id: str) -> OperationPlan:
        return self.store.get(plan_id)

    def authorize_entries(self, plan_id: str, operation_ids: tuple[str, ...],
                          expected_revision: str = "") -> tuple[OperationAuthorization, ...]:
        """Authorize a batch atomically after validating every entry.

        Batch authorization is policy-bounded: blocked operations and kinds
        outside the synchronization policy are rejected before any entry is
        changed. Individual authorization remains available to the advanced
        flow and is validated separately in ``_set_state``.
        """
        plan = self.store.get(plan_id)
        self._validate_plan(plan, expected_revision)
        ids = tuple(dict.fromkeys(str(item) for item in operation_ids))
        operations = []
        for operation_id in ids:
            operation = plan.operation(operation_id)
            if operation is None:
                raise NotFound(f"operation not found in plan: {operation_id}")
            self._validate_authorizable(operation, batch=True)
            operations.append(operation)
        # All checks passed; no invalid entry can leave an earlier entry
        # partially authorized.
        return tuple(
            self.authorize(plan_id, operation.operation_id, expected_revision)
            for operation in operations
        )

    def _set_state(self, plan_id: str, operation_id: str,
                   state: OperationAuthorizationState,
                   expected_revision: str = "", reason: str = "") -> OperationAuthorization:
        plan = self.store.get(plan_id)
        if plan.state is PlanState.STALE:
            raise StaleRevision("operation plan is stale")
        if expected_revision and expected_revision not in {
            str(plan.revision_id), str(plan.rules_revision_id),
        }:
            raise StaleRevision("operation plan revision changed")
        operation = plan.operation(operation_id)
        if operation is None:
            raise NotFound(f"operation not found in plan: {operation_id}")
        if state is OperationAuthorizationState.AUTHORIZED:
            self._validate_authorizable(operation, batch=False)
        elif operation.authorization_state is OperationAuthorizationState.STALE:
            raise StaleRevision("operation is stale")
        updated = operation.with_authorization(state, reason)
        plan = plan.with_operation(updated)
        self.store.replace(plan)
        return OperationAuthorization(
            authorization_id=f"authorization-{uuid.uuid4().hex}",
            plan_id=plan.plan_id,
            operation_id=operation.operation_id,
            workspace_id=plan.workspace_id,
            reference_id=plan.reference_id,
            revision_id=plan.revision_id,
            state=state,
            created_at=self._now(),
            reason=reason,
        )

    @staticmethod
    def _validate_plan(plan, expected_revision: str) -> None:
        if plan.state is PlanState.STALE:
            raise StaleRevision("operation plan is stale")
        if expected_revision and expected_revision not in {
            str(plan.revision_id), str(plan.rules_revision_id)
        }:
            raise StaleRevision("operation plan revision changed")

    @staticmethod
    def _validate_authorizable(operation, *, batch: bool) -> None:
        if operation.kind is OperationKind.UNDECIDED:
            raise ValidationError(
                "operation has no decision yet and cannot be authorized"
            )
        if operation.blockers:
            raise Blocked(
                "operation has blockers: " + "; ".join(operation.blockers)
            )
        if operation.authorization_state is OperationAuthorizationState.STALE:
            raise StaleRevision("operation is stale")
        if batch and operation.kind not in _BATCH_AUTHORIZABLE_KINDS:
            raise ValidationError(
                f"operation kind is not batch-authorizable: {operation.kind.value}"
            )

    def _now(self) -> str:
        if self.clock is not None and hasattr(self.clock, "now_iso"):
            return str(self.clock.now_iso())
        return datetime.now(timezone.utc).isoformat(timespec="seconds")
