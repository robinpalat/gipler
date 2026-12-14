"""Execution of independently authorized COPY_NEW/REPLACE_MODIFIED operations."""
from __future__ import annotations

import os
import threading
from dataclasses import replace

from ...contracts.directory_creation import DirectoryCreator
from ...contracts.errors import Blocked, NotFound
from ...domain.operations.execution import (
    OperationExecutionReport,
    OperationExecutionResult,
    OperationExecutionState,
)
from ...domain.operations.plan import (
    OperationDirection,
    OperationPlan,
    OperationKind,
    PlanState,
    PlannedOperation,
)
from ...domain.shared.ids import ExecutionId
from .file_executor import (
    FileExecutionContext,
    FileOperationExecutor,
    operation_result,
)
from .planning import OperationPlanStore
from .target_reservations import ReservationOwner, TargetReservationRegistry

_ACTIVE_TARGETS: set[str] = set()
_ACTIVE_LOCK = threading.RLock()
_TARGET_RESERVATIONS = TargetReservationRegistry(
    _ACTIVE_TARGETS, lock=_ACTIVE_LOCK
)


class OperationExecutionService:
    """Executes only authorized operations from one plan. No deletion support."""

    def __init__(self, publisher: object, evidence: object,
                 revalidation: object, executor: object = None,
                 plans: OperationPlanStore | None = None,
                 clock: object | None = None,
                 directory_creator: DirectoryCreator | None = None,
                 reservations: TargetReservationRegistry | None = None,
                 authority_factory: object | None = None,
                 authority_required: bool = False) -> None:
        self.publisher = publisher
        self.evidence = evidence
        self.revalidation = revalidation
        self.executor = executor
        self.plans = plans
        self.clock = clock
        self.directory_creator = directory_creator
        self.reservations = reservations or _TARGET_RESERVATIONS
        # Optional durable-authority guard factory:
        #   factory(plan, source_root, destination_root, execution_id)
        # returning a context manager exposing ``validator_for(path)``.
        self.authority_factory = authority_factory
        # When durable authority is configured for this engine, physical
        # execution must not run without an authority guard, even if a caller
        # invokes this service directly (defense in depth).
        self.authority_required = bool(authority_required)
        self.file_executor = FileOperationExecutor(
            publisher, evidence, revalidation, directory_creator,
            self.reservations,
        )

    def execute(self, plan_id: str, source_root: str, destination_root: str,
                cancellation: object | None = None,
                operation_ids: tuple[str, ...] | None = None,
                target_owner: ReservationOwner | None = None,
                authority_execution_id: str = "",
                authority_guard: object | None = None) -> OperationExecutionReport:
        plan = self._get_plan(plan_id)
        if not source_root or not destination_root:
            raise Blocked("operation source and destination are required")
        if plan.direction is OperationDirection.REFERENCE_TO_MASTER:
            if any(
                operation.kind is not OperationKind.INCORPORATE_NEW
                for operation in plan.operations
            ):
                raise Blocked("reverse plan contains a non-incorporation operation")
        elif any(
            operation.kind is OperationKind.INCORPORATE_NEW
            for operation in plan.operations
        ):
            raise Blocked("forward plan contains an incorporation operation")
        if plan.source_root_path and (
            os.path.normcase(os.path.abspath(plan.source_root_path))
            != os.path.normcase(os.path.abspath(source_root))
        ):
            raise Blocked("operation source does not match the authorized plan")
        if plan.destination_root_path and (
            os.path.normcase(os.path.abspath(plan.destination_root_path))
            != os.path.normcase(os.path.abspath(destination_root))
        ):
            raise Blocked("operation destination does not match the authorized plan")
        if plan.sync_destination and (
            os.path.normcase(os.path.abspath(plan.sync_destination))
            != os.path.normcase(os.path.abspath(destination_root))
        ):
            raise Blocked("operation destination does not match the authorized plan")
        selection = set(operation_ids or ())
        import sys

        guard = authority_guard
        managed_guard = False
        if guard is None and self.authority_factory is not None and authority_execution_id:
            guard = self.authority_factory(
                plan, source_root, destination_root, authority_execution_id
            )
            guard.__enter__()
            managed_guard = True
        if self.authority_required and guard is None:
            raise Blocked(
                "durable authority is configured but no authority guard was "
                "provided for this execution",
                code="AUTHORITY_GUARD_REQUIRED",
            )
        try:
            return self._run_plan(
                plan, source_root, destination_root, cancellation, selection,
                target_owner, guard,
            )
        finally:
            if managed_guard and guard is not None:
                guard.__exit__(*sys.exc_info())

    def _run_plan(self, plan: OperationPlan, source_root: str,
                  destination_root: str, cancellation: object | None,
                  selection: set[str], target_owner: ReservationOwner | None,
                  guard: object | None) -> OperationExecutionReport:
        results: list[OperationExecutionResult] = []
        cancelled = False
        for operation in plan.operations:
            if selection and operation.operation_id not in selection:
                continue
            if cancelled:
                results.append(operation_result(operation, OperationExecutionState.CANCELLED,
                                            "cancellation requested"))
                continue
            if _is_cancelled(cancellation):
                cancelled = True
                results.append(operation_result(operation, OperationExecutionState.CANCELLED,
                                            "cancellation requested"))
                continue
            authority_validator = None
            if guard is not None:
                relative = str(getattr(operation.relative_path, "value",
                                       operation.relative_path))
                destination = os.path.join(
                    os.path.abspath(destination_root), *relative.split("/")
                )
                authority_validator = guard.validator_for(destination)
            try:
                result = self._execute_operation(
                    plan, operation, source_root, destination_root, cancellation,
                    target_owner, authority_validator,
                )
            except Exception as exc:
                result = operation_result(
                    operation, OperationExecutionState.FAILED,
                    f"{type(exc).__name__}: {exc}",
                )
            results.append(result)
            if results[-1].state is OperationExecutionState.CANCELLED:
                cancelled = True

        report_state = self._report_state(results, cancelled)
        plan_state = self._plan_state(plan, report_state)
        updated = replace(plan, state=plan_state)
        if self.plans is not None:
            self.plans.replace(updated)
        return OperationExecutionReport(
            execution_id=ExecutionId(f"execution-{os.urandom(8).hex()}"),
            plan_id=plan.plan_id,
            reference_id=plan.reference_id,
            revision_id=plan.revision_id,
            results=tuple(results),
            state=report_state,
        )

    def start(self, plan: OperationPlan, authorization: object = None):
        """Compatibility entry point for callers that already hold a plan.

        Execution still requires physical roots; use execute() for the complete
        phase-2 flow.
        """
        raise NotImplementedError("use execute(plan_id, master_root, reference_root)")

    def _execute_operation(self, plan: OperationPlan, operation: PlannedOperation,
                           source_root: str, destination_root: str,
                           cancellation: object | None,
                           target_owner: ReservationOwner | None = None,
                           authority_validator: object | None = None) -> OperationExecutionResult:
        context = FileExecutionContext(
            plan_id=str(plan.plan_id),
            reference_id=str(plan.reference_id),
            direction=plan.direction,
            plan_state=plan.state,
            revision_id=plan.rules_revision_id or str(plan.revision_id),
            source_root_path=source_root,
            destination_root_path=destination_root,
            target_owner=target_owner,
            authority_validator=authority_validator,
        )
        return self.file_executor.execute(operation, context, cancellation)

    def _get_plan(self, plan_id: str) -> OperationPlan:
        if self.plans is not None:
            return self.plans.get(plan_id)
        raise NotFound("operation plan store is not configured")

    @staticmethod
    def _report_state(results: list[OperationExecutionResult],
                      cancelled: bool) -> OperationExecutionState:
        if any(result.reconciliation_required for result in results):
            return OperationExecutionState.RECONCILIATION_REQUIRED
        if results and all(result.state is OperationExecutionState.STALE for result in results):
            return OperationExecutionState.STALE
        if results and all(result.state is OperationExecutionState.BLOCKED for result in results):
            return OperationExecutionState.BLOCKED
        if results and all(result.state is OperationExecutionState.SUCCEEDED for result in results):
            return OperationExecutionState.SUCCEEDED
        # A publication is a physical fact: a later cancellation must not
        # relabel the whole execution as cancelled.
        if any(result.state is OperationExecutionState.SUCCEEDED for result in results):
            return OperationExecutionState.PARTIAL
        if cancelled or any(result.state is OperationExecutionState.CANCELLED for result in results):
            return OperationExecutionState.CANCELLED
        return OperationExecutionState.FAILED

    @staticmethod
    def _plan_state(plan: OperationPlan, report_state: OperationExecutionState) -> PlanState:
        if plan.state is PlanState.STALE:
            return PlanState.STALE
        if report_state is OperationExecutionState.SUCCEEDED:
            return PlanState.COMPLETED
        if report_state is OperationExecutionState.CANCELLED:
            return PlanState.CANCELLED
        if report_state is OperationExecutionState.PARTIAL or report_state is OperationExecutionState.RECONCILIATION_REQUIRED:
            return PlanState.PARTIAL
        return PlanState.FAILED


def _is_cancelled(cancellation: object | None) -> bool:
    return cancellation is not None and bool(getattr(cancellation, "cancelled", False))


def _claim_target(
    destination: str, owner: ReservationOwner | None = None
) -> bool:
    return _TARGET_RESERVATIONS.claim(destination, owner)


def _release_target(
    destination: str, owner: ReservationOwner | None = None
) -> bool:
    return _TARGET_RESERVATIONS.release(destination, owner)


def new_target_owner() -> ReservationOwner:
    return _TARGET_RESERVATIONS.new_owner()
