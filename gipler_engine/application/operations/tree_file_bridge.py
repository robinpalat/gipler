"""Bridge one authorized tree file operation to the shared file executor."""
from __future__ import annotations

import os
from dataclasses import replace

from ...contracts.errors import NotFound
from ...domain.operations.plan import (
    OperationAuthorizationState,
    OperationDirection,
    OperationKind,
    PlanState,
    PlannedOperation,
)
from ...domain.operations.execution import OperationExecutionResult, OperationExecutionState
from ...domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    TreeElementRole,
    TreeEligibility,
)
from ...domain.operations.tree_revalidation import TreeRevalidationState
from ...domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeExecutionSessionStatus,
)
from .file_executor import (
    FileExecutionContext,
    FileOperationExecutor,
    operation_result,
)
from .planning import OperationPlanStore
from .target_reservations import ReservationOwner
from .tree_revalidation import TreeRevalidationService


class TreeFileExecutionBridge:
    """Execute one file operation only when an authorized tree authorizes it.

    The bridge validates the stored tree/authorization and derives the execution
    context from it. It never accepts caller-supplied physical roots.
    """

    def __init__(
        self,
        store: OperationPlanStore,
        file_executor: FileOperationExecutor,
        revalidation: TreeRevalidationService,
    ) -> None:
        self.store = store
        self.file_executor = file_executor
        self.revalidation = revalidation

    def execute(
        self,
        tree_id: str,
        operation_id: str,
        owner: ReservationOwner,
        *,
        expected_digest: str = "",
        expected_workspace_id: str | None = None,
        expected_reference_id: str | None = None,
        expected_direction: OperationDirection | None = None,
        cancellation: object | None = None,
    ) -> OperationExecutionResult:
        return self._execute(
            tree_id,
            operation_id,
            owner,
            expected_digest=expected_digest,
            expected_workspace_id=expected_workspace_id,
            expected_reference_id=expected_reference_id,
            expected_direction=expected_direction,
            cancellation=cancellation,
        )

    def execute_for_session(
        self,
        session,
        operation_id: str,
        cancellation: object | None = None,
        *,
        tree_execution_id: str = "",
        tree_unit_id: str = "",
        intent_link_recorder: object | None = None,
        authority_validator: object | None = None,
    ) -> OperationExecutionResult:
        """Execute one tree operation using the session's protected expectation."""
        tree = self.store.get_tree(session.tree_id)
        operation = self._operation(tree, operation_id)
        auth = tree.authorization
        if session.status is not TreeExecutionSessionStatus.RUNNING:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "session is not running",
            )
        if not session.root_reserved:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "session root reservation is not active",
            )
        if auth is None:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "tree plan is not authorized",
            )
        owner = session.owner
        root_path = os.path.join(
            auth.destination_root_path,
            *tree.root_relative_path.value.split("/"),
        )
        if not self.file_executor.reservations.owner_covers(root_path, owner):
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "tree destination is not reserved by owner",
            )
        expectation = session.expectation
        if expectation.root_state is not TreeDestinationRootState.PRESENT:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "tree structure is not recorded in the session expectation",
            )
        if (
            expectation.tree_id != tree.tree_id
            or expectation.manifest_digest != tree.manifest_digest
            or expectation.authorization_id != auth.authorization_id
            or expectation.root_relative_path != tree.root_relative_path
            or expectation.source_root_path != auth.source_root_path
            or expectation.destination_root_path != auth.destination_root_path
            or expectation.direction is not tree.direction
        ):
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "session expectation does not match the tree",
            )
        result = self._execute(
            tree.tree_id,
            operation_id,
            owner,
            expected_digest=session.manifest_digest,
            expected_workspace_id=session.workspace_id,
            expected_reference_id=session.reference_id,
            expected_direction=session.direction,
            expected_authorization_id=auth.authorization_id,
            expectation=expectation,
            cancellation=cancellation,
            tree_execution_id=tree_execution_id,
            tree_unit_id=tree_unit_id,
            intent_link_recorder=intent_link_recorder,
            authority_validator=authority_validator,
        )
        if session.expectation is not expectation:
            return operation_result(
                operation,
                OperationExecutionState.RECONCILIATION_REQUIRED
                if result.published else OperationExecutionState.BLOCKED,
                "session expectation changed during execution",
                published=result.published,
                reconciliation_required=result.published,
            )
        return result

    def _execute(
        self,
        tree_id: str,
        operation_id: str,
        owner: ReservationOwner,
        *,
        expected_digest: str = "",
        expected_workspace_id: str | None = None,
        expected_reference_id: str | None = None,
        expected_direction: OperationDirection | None = None,
        expected_authorization_id: str = "",
        expectation=None,
        cancellation: object | None = None,
        tree_execution_id: str = "",
        tree_unit_id: str = "",
        intent_link_recorder: object | None = None,
        authority_validator: object | None = None,
    ) -> OperationExecutionResult:
        tree = self.store.get_tree(tree_id)
        operation = self._operation(tree, operation_id)
        auth = tree.authorization
        if tree.state is PlanState.STALE:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree plan is stale")
        if tree.state is not PlanState.AUTHORIZED or auth is None:
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                    "tree plan is not authorized")
        if expected_digest and expected_digest != tree.manifest_digest:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree manifest digest changed")
        if expected_workspace_id is not None and expected_workspace_id != str(
            tree.workspace_id
        ):
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree workspace changed")
        if expected_reference_id is not None and expected_reference_id != str(
            tree.reference_id
        ):
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree reference changed")
        if expected_direction is not None and expected_direction is not tree.direction:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree direction changed")
        if not self._authorization_matches(tree, auth):
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree authorization does not match manifest")
        if expected_authorization_id and auth.authorization_id != expected_authorization_id:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree authorization changed")
        element = self._authorized_element(tree, auth, operation)
        if element is None:
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                    "operation is not authorized by this tree")
        allowed_kinds = (
            {
                OperationKind.COPY_NEW,
                OperationKind.REPLACE_MODIFIED,
                OperationKind.DELETE,
            }
            if tree.direction is OperationDirection.MASTER_TO_REFERENCE
            else {
                OperationKind.INCORPORATE_NEW,
                OperationKind.REPLACE_MODIFIED,
                OperationKind.DELETE,
            }
        )
        if operation.kind not in allowed_kinds:
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                    "operation kind does not match tree direction")
        if (
            element.operation_kind
            and element.operation_kind != operation.kind.value
        ):
            return operation_result(
                operation,
                OperationExecutionState.BLOCKED,
                "authorized operation kind changed",
            )
        root_path = os.path.join(
            auth.destination_root_path,
            *tree.root_relative_path.value.split("/"),
        )
        if not self.file_executor.reservations.owner_covers(root_path, owner):
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                    "tree destination is not reserved by owner")

        revalidation_kwargs = {
            "source_root_path": auth.source_root_path,
            "destination_root_path": auth.destination_root_path,
            "workspace_id": str(tree.workspace_id),
            "reference_id": str(tree.reference_id),
            "analysis_id": str(tree.analysis_id),
            "master_capture_id": tree.master_capture_id,
            "reference_capture_id": tree.reference_capture_id,
            "rules_revision_id": tree.rules_revision_id,
            "direction": tree.direction,
            "cancellation": cancellation,
        }
        if expectation is not None:
            revalidation_kwargs["expectation"] = expectation
        try:
            revalidation = self.revalidation.revalidate(
                tree.tree_id, **revalidation_kwargs
            )
        except Exception as exc:
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                    f"tree revalidation failed: {type(exc).__name__}: {exc}")
        if revalidation.state is not TreeRevalidationState.VALID:
            state = (
                OperationExecutionState.STALE
                if revalidation.state is TreeRevalidationState.STALE
                else OperationExecutionState.BLOCKED
            )
            detail = self._revalidation_detail(revalidation)
            return operation_result(operation, state, detail)

        # Re-read after revalidation: the store, authorization or reservation
        # may have changed while the read-only inspection was running.
        current = self.store.get_tree(tree.tree_id)
        if (
            current.tree_id != tree.tree_id
            or current.manifest_digest != tree.manifest_digest
            or current.state is not PlanState.AUTHORIZED
        ):
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree plan changed during revalidation")
        current_auth = current.authorization
        if current_auth is None or not self._authorization_matches(
            current, current_auth
        ):
            return operation_result(operation, OperationExecutionState.STALE,
                                    "tree authorization changed during revalidation")
        if (
            expected_authorization_id
            and current_auth.authorization_id != expected_authorization_id
        ):
            return operation_result(
                operation, OperationExecutionState.STALE,
                "tree authorization changed during revalidation",
            )
        try:
            current_operation = self._operation(current, operation_id)
        except NotFound:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "operation disappeared from the tree manifest")
        if self._authorized_element(
            current, current_auth, current_operation
        ) is None:
            return operation_result(current_operation,
                                    OperationExecutionState.BLOCKED,
                                    "operation is not authorized by this tree")
        current_root = os.path.join(
            current_auth.destination_root_path,
            *current.root_relative_path.value.split("/"),
        )
        if not self.file_executor.reservations.owner_covers(current_root, owner):
            return operation_result(current_operation,
                                    OperationExecutionState.BLOCKED,
                                    "tree destination reservation was lost")
        context = FileExecutionContext(
            plan_id=current.tree_id,
            reference_id=str(current.reference_id),
            direction=current.direction,
            plan_state=current.state,
            revision_id=current.rules_revision_id,
            source_root_path=current_auth.source_root_path,
            destination_root_path=current_auth.destination_root_path,
            target_owner=owner,
            tree_execution_id=tree_execution_id,
            tree_unit_id=tree_unit_id,
            intent_link_recorder=intent_link_recorder,
            authority_validator=authority_validator,
        )
        authorized_operation = replace(
            current_operation,
            authorization_state=OperationAuthorizationState.AUTHORIZED,
        )
        return self.file_executor.execute(
            authorized_operation, context, cancellation
        )

    @staticmethod
    def _revalidation_detail(revalidation) -> str:
        parts = [
            *revalidation.stale_reasons,
            *revalidation.blockers,
            *revalidation.uncertainties,
        ]
        if parts:
            return "; ".join(dict.fromkeys(str(item) for item in parts))
        return f"tree revalidation: {revalidation.state.value}"

    @staticmethod
    def _operation(tree: PlannedTreeOperation, operation_id: str) -> PlannedOperation:
        operation = next(
            (
                item for item in tree.file_operations
                if str(item.operation_id) == str(operation_id)
            ),
            None,
        )
        if operation is None:
            raise NotFound(f"operation is not part of tree manifest: {operation_id}")
        return operation

    @staticmethod
    def _authorization_matches(
        tree: PlannedTreeOperation, auth: TreeAuthorization
    ) -> bool:
        return (
            auth.tree_id == tree.tree_id
            and auth.manifest_digest == tree.manifest_digest
            and auth.workspace_id == tree.workspace_id
            and auth.reference_id == tree.reference_id
            and auth.analysis_id == tree.analysis_id
            and auth.direction is tree.direction
            and auth.root_relative_path == tree.root_relative_path
            and auth.source_root_id == tree.source_root_id
            and auth.destination_root_id == tree.destination_root_id
            and auth.source_root_path == tree.source_root_path
            and auth.destination_root_path == tree.destination_root_path
            and auth.master_capture_id == tree.master_capture_id
            and auth.reference_capture_id == tree.reference_capture_id
            and auth.rules_revision_id == tree.rules_revision_id
        )

    @staticmethod
    def _authorized_element(
        tree: PlannedTreeOperation,
        auth: TreeAuthorization,
        operation: PlannedOperation,
    ):
        if str(operation.operation_id) not in {
            str(item) for item in auth.authorized_file_operation_ids
        }:
            return None
        if operation.relative_path.value not in set(auth.authorized_element_paths):
            return None
        element = next(
            (
                item for item in tree.elements
                if item.relative_path.value == operation.relative_path.value
                and str(item.operation_id) == str(operation.operation_id)
            ),
            None,
        )
        if element is None:
            return None
        if element.role is not TreeElementRole.FILE:
            return None
        if operation.kind is OperationKind.DELETE:
            if element.eligibility is not TreeEligibility.DELETABLE:
                return None
            if str(operation.precondition.destination_hash).lower() != str(
                element.destination_hash
            ).lower():
                return None
        else:
            if element.eligibility is not TreeEligibility.ELIGIBLE:
                return None
            if str(operation.precondition.source_hash).lower() != str(
                element.source_hash
            ).lower():
                return None
        return element
