"""Basic lifecycle and root ownership for a future tree execution session."""
from __future__ import annotations

import hashlib
import os
import stat
import threading
import uuid
from dataclasses import replace

from ...contracts.directory_creation import DirectoryCreator
from ...contracts.errors import Blocked, Conflict, StaleRevision
from ...contracts.tree_durable import (
    TreeDirectoryCleanupState,
    TreeDirectoryUnitState,
    TreeExecutionDurableState,
    TreeFilePublicationState,
    TreeFileUnitState,
    TreeFileVerificationState,
    TreeFinalReleaseState,
    TreeFinalVerificationState,
    TreeJournalConsistencyState,
)
from ...domain.inventory.entries import EntryKind
from ...domain.operations.plan import PlanState
from ...domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    TreeEligibility,
    TreeElementRole,
)
from ...domain.operations.execution import (
    OperationExecutionResult,
    OperationExecutionState,
)
from ...domain.operations.tree_execution import (
    TreeDirectoryResult,
    TreeDirectoryState,
    TreeExecutionResult,
    TreeStructureCreationResult,
    aggregate_tree_execution,
)
from ...domain.operations.tree_session import (
    TreeDestinationExpectation,
    TreeDestinationRootState,
    TreeEvidenceReference,
    TreeEvidenceState,
    TreeExecutionSessionStatus,
    TreeExpectedDirectory,
    TreeExpectedFile,
    TreePhysicalIdentity,
)
from ...domain.operations.tree_revalidation import TreeRevalidationState
from ...domain.shared.errors import InvalidOperation
from .planning import OperationPlanStore
from .target_reservations import ReservationOwner, TargetReservationRegistry
from .tree_authorization import TreeOperationAuthorizationService
from .file_executor import FileOperationExecutor
from .tree_file_bridge import TreeFileExecutionBridge
from .tree_revalidation import TreeRevalidationService
from .tree_session_revalidation import TreeSessionRevalidationService
from .tree_structure import DirectoryJournalError, TreeStructureCreationService
from .tree_durable import DurableTreeExecutionService


class TreeExecutionSession:
    """Temporary, in-memory lifecycle around one authorized tree manifest.

    The session owns only its reservation, state and destination expectation.
    It may create the authorized directory structure through an injected
    TreeStructureCreationService and publish authorized files through an
    injected TreeFileExecutionBridge. It never persists sessions or writes a
    tree journal. Physical preflight is performed by the injected
    TreeRevalidationService during start().
    """

    def __init__(
        self,
        *,
        store: OperationPlanStore,
        reservations: TargetReservationRegistry,
        authorization: TreeOperationAuthorizationService,
        revalidation: TreeRevalidationService,
        tree: PlannedTreeOperation,
        owner: ReservationOwner,
        expectation: TreeDestinationExpectation,
        session_revalidation: TreeSessionRevalidationService | None = None,
        structure: TreeStructureCreationService | None = None,
        directory_creator: DirectoryCreator | None = None,
        file_bridge: TreeFileExecutionBridge | None = None,
        file_executor: FileOperationExecutor | None = None,
        bridge: TreeFileExecutionBridge | None = None,
        executor: FileOperationExecutor | None = None,
        durable_service: DurableTreeExecutionService | None = None,
        workspace_revision_id: str = "",
        authority=None,
    ) -> None:
        self._store = store
        self._reservations = reservations
        self._authorization = authorization
        self._revalidation = revalidation
        self._session_revalidation = (
            session_revalidation
            if session_revalidation is not None
            else TreeSessionRevalidationService(revalidation)
        )
        self._tree = tree
        self._owner = owner
        self._expectation = expectation
        self._structure = (
            structure
            if structure is not None
            else (
                TreeStructureCreationService(directory_creator, reservations)
                if directory_creator is not None
                else None
            )
        )
        selected_bridge = file_bridge if file_bridge is not None else bridge
        selected_executor = (
            file_executor if file_executor is not None else executor
        )
        self._file_bridge = (
            selected_bridge
            if selected_bridge is not None
            else (
                TreeFileExecutionBridge(store, selected_executor, revalidation)
                if selected_executor is not None
                else None
            )
        )
        self._status = TreeExecutionSessionStatus.CREATED
        self._root_reserved = False
        self._last_error = ""
        self._file_results: list[OperationExecutionResult] = []
        self._directory_results: tuple[TreeDirectoryResult, ...] = ()
        self._final_result: TreeExecutionResult | None = None
        self._durable_service = durable_service
        self._workspace_revision_id = str(workspace_revision_id)
        self._durable_open = None
        self._authority = authority
        self._authority_guard = None
        self._physical_effects_started = False
        self._lock = threading.RLock()

    # -- construction --------------------------------------------------
    @classmethod
    def create(
        cls,
        *,
        store: OperationPlanStore,
        reservations: TargetReservationRegistry,
        authorization: TreeOperationAuthorizationService,
        revalidation: TreeRevalidationService,
        tree_id: str,
        expected_digest: str = "",
        expected_workspace_id: str | None = None,
        expected_reference_id: str | None = None,
        session_revalidation: TreeSessionRevalidationService | None = None,
        structure: TreeStructureCreationService | None = None,
        directory_creator: DirectoryCreator | None = None,
        file_bridge: TreeFileExecutionBridge | None = None,
        file_executor: FileOperationExecutor | None = None,
        bridge: TreeFileExecutionBridge | None = None,
        executor: FileOperationExecutor | None = None,
        durable_service: DurableTreeExecutionService | None = None,
        workspace_revision_id: str = "",
        authority=None,
    ) -> "TreeExecutionSession":
        tree = store.get_tree(tree_id)
        _validate_tree(
            tree,
            expected_digest=expected_digest,
            expected_workspace_id=expected_workspace_id,
            expected_reference_id=expected_reference_id,
        )
        if not authorization.validate(tree.authorization):
            raise StaleRevision("tree authorization is not current")
        owner = reservations.new_owner()
        expectation = TreeDestinationExpectation.initial(
            tree_id=tree.tree_id,
            manifest_digest=tree.manifest_digest,
            authorization_id=tree.authorization.authorization_id,
            workspace_id=tree.workspace_id,
            reference_id=tree.reference_id,
            analysis_id=tree.analysis_id,
            direction=tree.direction,
            source_root_id=tree.source_root_id,
            destination_root_id=tree.destination_root_id,
            source_root_path=tree.source_root_path,
            destination_root_path=tree.destination_root_path,
            root_relative_path=tree.root_relative_path,
        )
        root_element = next(
            (
                item for item in tree.elements
                if item.relative_path == tree.root_relative_path
            ),
            None,
        )
        if root_element is not None and root_element.reused:
            if (
                root_element.destination_device <= 0
                or root_element.destination_inode <= 0
            ):
                raise Blocked("existing tree root identity is unavailable")
            expectation = replace(
                expectation,
                root_state=TreeDestinationRootState.PRESENT,
                root_identity=TreePhysicalIdentity(
                    root_element.destination_device,
                    root_element.destination_inode,
                ),
                allow_extra_entries=True,
            )
        return cls(
            store=store,
            reservations=reservations,
            authorization=authorization,
            revalidation=revalidation,
            tree=tree,
            owner=owner,
            expectation=expectation,
            session_revalidation=session_revalidation,
            structure=structure,
            directory_creator=directory_creator,
            file_bridge=file_bridge,
            file_executor=file_executor,
            bridge=bridge,
            executor=executor,
            durable_service=durable_service,
            workspace_revision_id=workspace_revision_id,
            authority=authority,
        )

    # -- read-only state ----------------------------------------------
    @property
    def tree_id(self) -> str:
        return self._tree.tree_id

    @property
    def manifest_digest(self) -> str:
        return self._tree.manifest_digest

    @property
    def workspace_id(self) -> str:
        return str(self._tree.workspace_id)

    @property
    def reference_id(self) -> str:
        return str(self._tree.reference_id)

    @property
    def analysis_id(self) -> str:
        return str(self._tree.analysis_id)

    @property
    def direction(self):
        return self._tree.direction

    @property
    def source_root_path(self) -> str:
        return self._tree.source_root_path

    @property
    def destination_root_path(self) -> str:
        return self._tree.destination_root_path

    @property
    def root_relative_path(self):
        return self._tree.root_relative_path

    @property
    def authorization(self) -> TreeAuthorization:
        assert self._tree.authorization is not None
        return self._tree.authorization

    @property
    def expectation(self) -> TreeDestinationExpectation:
        with self._lock:
            return self._expectation

    @property
    def owner(self) -> ReservationOwner:
        return self._owner

    @property
    def status(self) -> TreeExecutionSessionStatus:
        with self._lock:
            return self._status

    @property
    def root_reserved(self) -> bool:
        with self._lock:
            return self._root_reserved

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def file_results(self) -> tuple[OperationExecutionResult, ...]:
        with self._lock:
            return tuple(self._file_results)

    @property
    def final_result(self) -> TreeExecutionResult | None:
        with self._lock:
            return self._final_result

    @property
    def durable_execution(self):
        with self._lock:
            return self._durable_open

    @property
    def is_terminal(self) -> bool:
        with self._lock:
            return self._status in _TERMINAL_STATES

    # -- lifecycle -----------------------------------------------------
    def start(self) -> bool:
        with self._lock:
            if self._status is not TreeExecutionSessionStatus.CREATED:
                return False
            tree = self._reload_validated_tree()
            if not self._authorization.validate(tree.authorization):
                raise StaleRevision("tree authorization is not current")
            root_path = self._root_path(tree.authorization)
            acquired = False
            try:
                if not self._reservations.reserve_subtree(root_path, self._owner):
                    return False
                acquired = True
                if not self._reservations.owner_covers(root_path, self._owner):
                    self._reservations.release(root_path, self._owner)
                    acquired = False
                    return False
                try:
                    self._acquire_authority_locked(tree)
                except Exception as exc:
                    self._abort_start_locked(
                        root_path,
                        reason=(
                            "durable authority could not be acquired: "
                            f"{type(exc).__name__}: {exc}"
                        ),
                    )
                    return False

                # Physical preflight is mandatory and read-only. The session
                # remains CREATED until every step below has succeeded.
                try:
                    revalidation = self._revalidation.revalidate(
                        tree.tree_id,
                        source_root_path=tree.authorization.source_root_path,
                        destination_root_path=tree.authorization.destination_root_path,
                        workspace_id=str(tree.workspace_id),
                        reference_id=str(tree.reference_id),
                        analysis_id=str(tree.analysis_id),
                        master_capture_id=tree.master_capture_id,
                        reference_capture_id=tree.reference_capture_id,
                        rules_revision_id=tree.rules_revision_id,
                        direction=tree.direction,
                    )
                except Exception as exc:
                    self._abort_start_locked(
                        root_path,
                        reason=f"physical preflight failed: {type(exc).__name__}: {exc}",
                    )
                    return False
                if revalidation.state is not TreeRevalidationState.VALID:
                    self._abort_start_locked(
                        root_path,
                        reason=(
                            f"physical preflight returned {revalidation.state.value}: "
                            f"{'; '.join((*revalidation.stale_reasons, *revalidation.blockers, *revalidation.uncertainties))}"
                        ),
                    )
                    return False

                # Re-read after the read-only capture: authorization, store
                # context and reservation must still be identical.
                current = self._reload_validated_tree()
                if not self._authorization.validate(current.authorization):
                    self._abort_start_locked(
                        root_path, reason="tree authorization changed during preflight"
                    )
                    return False
                current_root = self._root_path(current.authorization)
                if not self._reservations.owner_covers(current_root, self._owner):
                    self._abort_start_locked(
                        root_path, reason="tree root reservation was lost during preflight"
                    )
                    return False
                if (
                    self._expectation.root_state
                    is not TreeDestinationRootState.ABSENT
                    and self._expectation.root_state
                    is not TreeDestinationRootState.PRESENT
                ):
                    self._abort_start_locked(
                        root_path, reason="tree destination expectation is unknown"
                    )
                    return False

                if (
                    self._durable_service is None
                    and self._authority_guard is not None
                    and not self._authority_guard.execution_id
                ):
                    self._authority_guard.link(
                        f"tree-authority-{uuid.uuid4().hex}"
                    )
                self._tree = current
                self._root_reserved = True
                self._status = TreeExecutionSessionStatus.RUNNING
                return True
            except BaseException as exc:
                self._settle_authority_locked(
                    uncertain=False,
                    reason="tree start failed before physical effects",
                )
                if acquired:
                    released = self._reservations.release(root_path, self._owner)
                    self._root_reserved = not released
                else:
                    self._root_reserved = False
                self._status = TreeExecutionSessionStatus.FAILED
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise

    def revalidate(self, cancellation: object | None = None):
        """Revalidate this running session against its protected expectation."""
        with self._lock:
            return self._session_revalidation.revalidate(self, cancellation)

    def create_structure(
        self, cancellation: object | None = None
    ) -> TreeStructureCreationResult:
        """Create and record only the authorized directory structure."""
        with self._lock:
            if self._status is not TreeExecutionSessionStatus.RUNNING:
                return self._not_executed_structure_result(
                    self._tree, "session is not running"
                )
            root_path = self._root_path(self.authorization)
            if (
                not self._root_reserved
                or not self._reservations.owner_covers(root_path, self._owner)
            ):
                reason = "session root reservation is not active"
                return self._stop_structure_locked(
                    self._not_executed_structure_result(self._tree, reason),
                    TreeExecutionSessionStatus.FAILED,
                    reason,
                )
            if self._structure is None:
                reason = "structure creation service is not configured"
                return self._stop_structure_locked(
                    self._not_executed_structure_result(self._tree, reason),
                    TreeExecutionSessionStatus.FAILED,
                    reason,
                )
            if self._directory_results or self._expectation.expected_directories:
                return self._not_executed_structure_result(
                    self._tree, "tree structure is already recorded"
                )

            baseline = self._tree
            baseline_auth_id = self.authorization.authorization_id
            try:
                tree = self._reload_validated_tree()
                self._check_structure_tree(tree, baseline, baseline_auth_id)
                preflight = self._session_revalidation.revalidate(
                    self, cancellation
                )
            except Exception as exc:
                reason = (
                    "structure preflight failed: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._stop_structure_locked(
                    self._not_executed_structure_result(self._tree, reason),
                    TreeExecutionSessionStatus.FAILED,
                    reason,
                )
            if preflight.state is not TreeRevalidationState.VALID:
                reason = (
                    f"structure preflight returned {preflight.state.value}: "
                    f"{'; '.join((*preflight.stale_reasons, *preflight.blockers, *preflight.uncertainties))}"
                )
                status = (
                    TreeExecutionSessionStatus.PARTIAL
                    if preflight.state is TreeRevalidationState.PARTIAL
                    else TreeExecutionSessionStatus.FAILED
                )
                return self._stop_structure_locked(
                    self._not_executed_structure_result(tree, reason),
                    status,
                    reason,
                )

            try:
                current = self._reload_validated_tree()
                self._check_structure_tree(
                    current, baseline, baseline_auth_id
                )
                current_root = self._root_path(current.authorization)
                if (
                    not self._root_reserved
                    or not self._reservations.owner_covers(
                        current_root, self._owner
                    )
                ):
                    raise StaleRevision(
                        "tree root reservation was lost during preflight"
                    )
                if self._directory_results or self._expectation.expected_directories:
                    return self._not_executed_structure_result(
                        current, "tree structure is already recorded"
                    )
            except Exception as exc:
                reason = (
                    "structure preflight changed: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._stop_structure_locked(
                    self._not_executed_structure_result(self._tree, reason),
                    TreeExecutionSessionStatus.FAILED,
                    reason,
                )

            try:
                durable_open = self._ensure_durable_execution_locked(current)
            except Exception as exc:
                self._settle_authority_locked(
                    uncertain=True,
                    reason=(
                        "tree journal execution could not be established; "
                        "durable authority retained for reconciliation"
                    ),
                )
                reason = (
                    "durable execution could not be established: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._stop_structure_locked(
                    self._not_executed_structure_result(current, reason),
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
            self._tree = current
            root_path = current_root
            authority_options = (
                {"authority_validator": self._validate_authority_locked}
                if self._authority is not None else {}
            )
            try:
                if durable_open is None:
                    result = self._structure.create_structure(
                        current,
                        self._owner,
                        cancellation=cancellation,
                        **authority_options,
                    )
                else:
                    result = self._structure.create_structure(
                        current,
                        self._owner,
                        cancellation=cancellation,
                        journal=self._durable_service.journal,
                        execution_id=durable_open.identity.execution_id,
                        process_instance_id=(
                            durable_open.identity.process_instance_id
                        ),
                        fencing_token=durable_open.identity.fencing_token,
                        **authority_options,
                    )
            except Exception as exc:
                # An unexpected exception may have happened after a directory
                # effect; never release authority without confirmation.
                self._physical_effects_started = True
                reason = (
                    "structure creation raised: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._stop_structure_locked(
                    self._failed_structure_result(current, reason),
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
            try:
                self._validate_authority_locked()
            except Exception as exc:
                reason = (
                    "tree durable authority could not be validated after "
                    f"structure creation: {type(exc).__name__}: {exc}"
                )
                status = (
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                    if self._structure_has_effects(result)
                    else TreeExecutionSessionStatus.FAILED
                )
                return self._stop_structure_locked(result, status, reason)

            if (
                not self._root_reserved
                or not self._reservations.owner_covers(root_path, self._owner)
            ):
                reason = "tree root reservation was lost during creation"
                status = (
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                    if self._structure_has_effects(result)
                    else TreeExecutionSessionStatus.FAILED
                )
                return self._stop_structure_locked(result, status, reason)
            if result.completed:
                return self._complete_structure_locked(current, result)
            return self._partial_structure_locked(result)

    def create_tree_structure(
        self, cancellation: object | None = None
    ) -> TreeStructureCreationResult:
        """Alias for ``create_structure``."""
        return self.create_structure(cancellation)

    def execute_files(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Execute authorized tree files sequentially, updating the expectation."""
        with self._lock:
            return self._execute_files_locked(cancellation)

    def publish_files(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``execute_files``."""
        return self.execute_files(cancellation)

    def execute_authorized_files(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``execute_files``."""
        return self.execute_files(cancellation)

    def execute_tree_files(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``execute_files``."""
        return self.execute_files(cancellation)

    def publish_authorized_files(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``execute_files``."""
        return self.execute_files(cancellation)

    def finalize(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Verify the complete tree, store the final result and close safely."""
        with self._lock:
            result = self._finalize_locked(cancellation)
            self._settle_authority_from_result_locked(result.state)
            return result

    def verify_final(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``finalize``."""
        return self.finalize(cancellation)

    def final_verification(
        self, cancellation: object | None = None
    ) -> TreeExecutionResult:
        """Alias for ``finalize``."""
        return self.finalize(cancellation)

    def _finalize_locked(
        self, cancellation: object | None
    ) -> TreeExecutionResult:
        if self._final_result is not None:
            return self._final_result
        if self._status is TreeExecutionSessionStatus.CANCELLING:
            state = (
                OperationExecutionState.PARTIAL
                if self._has_any_effects()
                else OperationExecutionState.CANCELLED
            )
            reason = "session was cancelled before final verification"
            result = self._execution_result_locked(
                self._tree,
                state,
                reason,
                cancellation_requested=True,
            )
            self._final_result = result
            released = self._release_root_locked()
            if not released:
                release_reason = (
                    "tree root reservation release could not be confirmed"
                )
                self._final_result = self._degraded_final_result(
                    result, release_reason
                )
                self._status = (
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                )
                self._last_error = release_reason
                return self._final_result
            self._status = TreeExecutionSessionStatus.CLOSED
            self._last_error = reason
            return self._final_result
        if self._status is not TreeExecutionSessionStatus.RUNNING:
            result = self._execution_result_locked(
                self._tree,
                self._execution_state_from_session_status(),
                "session is not running",
            )
            self._final_result = result
            return result

        root_path = self._root_path(self.authorization)
        if (
            not self._root_reserved
            or not self._reservations.owner_covers(root_path, self._owner)
        ):
            reason = "session root reservation is not active"
            return self._finish_finalization_locked(
                self._tree,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        if self._is_cancelled(cancellation):
            reason = "cancellation requested before final verification"
            state = (
                OperationExecutionState.PARTIAL
                if self._has_any_effects()
                else OperationExecutionState.CANCELLED
            )
            status = (
                TreeExecutionSessionStatus.PARTIAL
                if state is OperationExecutionState.PARTIAL
                else TreeExecutionSessionStatus.CLOSED
            )
            return self._finish_finalization_locked(
                self._tree,
                state,
                status,
                reason,
                cancellation_requested=True,
            )

        baseline = self._tree
        baseline_auth_id = self.authorization.authorization_id
        try:
            tree = self._reload_validated_tree()
            self._check_structure_tree(tree, baseline, baseline_auth_id)
            auth = tree.authorization
            assert auth is not None
        except Exception as exc:
            reason = (
                "final verification context failed: "
                f"{type(exc).__name__}: {exc}"
            )
            state = (
                OperationExecutionState.RECONCILIATION_REQUIRED
                if self._has_any_effects()
                else OperationExecutionState.FAILED
            )
            status = (
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                if state is OperationExecutionState.RECONCILIATION_REQUIRED
                else TreeExecutionSessionStatus.FAILED
            )
            return self._finish_finalization_locked(
                self._tree, state, status, reason
            )

        try:
            problems = self._logical_completeness_problems(tree, auth)
        except Exception as exc:
            reason = (
                "logical completeness check failed: "
                f"{type(exc).__name__}: {exc}"
            )
            return self._finish_finalization_locked(
                tree,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        if problems:
            reason = "logical completeness failed: " + "; ".join(problems)
            lowered = reason.lower()
            state = (
                OperationExecutionState.PARTIAL
                if self._has_any_effects()
                else OperationExecutionState.FAILED
            )
            status = (
                TreeExecutionSessionStatus.PARTIAL
                if state is OperationExecutionState.PARTIAL
                else TreeExecutionSessionStatus.FAILED
            )
            if any(
                marker in lowered
                for marker in (
                    "uncertain", "duplicate", "contradiction",
                    "contradict", "unexpected", "extra", "changed",
                    "not a file", "not a directory", "reconciliation",
                )
            ):
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                status = TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
            return self._finish_finalization_locked(
                tree, state, status, reason
            )

        if self._durable_service is not None:
            try:
                durable_open = self._ensure_durable_execution_locked(tree)
                self._durable_service.validate(
                    durable_open.identity.execution_id
                )
                durable_problems = self._durable_finalization_problems_locked(
                    tree, auth
                )
            except Exception as exc:
                reason = (
                    "durable finalization preflight failed: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._finish_finalization_locked(
                    tree,
                    OperationExecutionState.RECONCILIATION_REQUIRED,
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
            if durable_problems:
                reason = "durable logical completeness failed: " + "; ".join(
                    durable_problems
                )
                return self._finish_finalization_locked(
                    tree,
                    OperationExecutionState.RECONCILIATION_REQUIRED,
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
            try:
                self._durable_service.mark_verifying(
                    durable_open.identity.execution_id
                )
            except Exception as exc:
                reason = (
                    "durable execution could not enter VERIFYING: "
                    f"{type(exc).__name__}: {exc}"
                )
                return self._finish_finalization_locked(
                    tree,
                    OperationExecutionState.RECONCILIATION_REQUIRED,
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
        if (
            self._status is not TreeExecutionSessionStatus.RUNNING
            or not self._root_reserved
            or not self._reservations.owner_covers(root_path, self._owner)
        ):
            reason = "session changed before final verification"
            return self._finish_finalization_locked(
                self._tree,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        expectation = self._expectation
        try:
            current = self._reload_validated_tree()
            self._check_structure_tree(current, baseline, baseline_auth_id)
            current_root = self._root_path(current.authorization)
            if (
                not self._root_reserved
                or not self._reservations.owner_covers(
                    current_root, self._owner
                )
            ):
                raise StaleRevision(
                    "tree root reservation was lost during final verification"
                )
            if self._expectation is not expectation:
                raise StaleRevision(
                    "tree destination expectation changed during final verification"
                )
        except Exception as exc:
            reason = (
                "final verification preflight changed: "
                f"{type(exc).__name__}: {exc}"
            )
            state = (
                OperationExecutionState.RECONCILIATION_REQUIRED
                if self._has_any_effects()
                else OperationExecutionState.FAILED
            )
            status = (
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                if state is OperationExecutionState.RECONCILIATION_REQUIRED
                else TreeExecutionSessionStatus.FAILED
            )
            return self._finish_finalization_locked(
                self._tree, state, status, reason
            )

        try:
            revalidation = self._session_revalidation.revalidate(
                self, cancellation
            )
        except Exception as exc:
            reason = (
                "final physical verification failed: "
                f"{type(exc).__name__}: {exc}"
            )
            return self._finish_finalization_locked(
                current,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        if revalidation.state is not TreeRevalidationState.VALID:
            reason = (
                f"final physical verification returned "
                f"{revalidation.state.value}: "
                f"{'; '.join((*revalidation.stale_reasons, *revalidation.blockers, *revalidation.uncertainties))}"
            )
            state = self._execution_state_for_revalidation(
                revalidation.state
            )
            status = {
                TreeRevalidationState.PARTIAL:
                    TreeExecutionSessionStatus.PARTIAL,
                TreeRevalidationState.STALE:
                    TreeExecutionSessionStatus.FAILED,
                TreeRevalidationState.BLOCKED:
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
            }.get(revalidation.state, TreeExecutionSessionStatus.FAILED)
            return self._finish_finalization_locked(
                current, state, status, reason
            )

        post_root = self._root_path(self.authorization)
        if (
            self._status is not TreeExecutionSessionStatus.RUNNING
            or not self._root_reserved
            or self._expectation is not expectation
            or not self._reservations.owner_covers(post_root, self._owner)
        ):
            reason = "session changed during final physical verification"
            return self._finish_finalization_locked(
                current,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        if self._is_cancelled(cancellation):
            reason = "cancellation requested after final physical verification"
            state = (
                OperationExecutionState.PARTIAL
                if self._has_any_effects()
                else OperationExecutionState.CANCELLED
            )
            status = (
                TreeExecutionSessionStatus.PARTIAL
                if state is OperationExecutionState.PARTIAL
                else TreeExecutionSessionStatus.CLOSED
            )
            return self._finish_finalization_locked(
                current,
                state,
                status,
                reason,
                cancellation_requested=True,
            )

        return self._finish_finalization_locked(
            current,
            OperationExecutionState.SUCCEEDED,
            TreeExecutionSessionStatus.CLOSED,
            "",
        )

    def _durable_finalization_problems_locked(
        self,
        tree: PlannedTreeOperation,
        auth: TreeAuthorization,
    ) -> tuple[str, ...]:
        if self._durable_service is None or self._durable_open is None:
            return ()
        journal = self._durable_service.journal
        execution_id = self._durable_open.identity.execution_id
        problems: list[str] = []
        root = tree.root_relative_path.value
        empty_paths = {
            item.relative_path.value for item in tree.eligible_empty_directories
        }
        authorized_paths = (
            set(auth.authorized_element_paths)
            if auth.selected_element_paths else None
        )
        expected_roles: dict[str, TreeElementRole] = {}
        for element in tree.elements:
            if element.eligibility is not TreeEligibility.ELIGIBLE:
                continue
            if element.kind is not EntryKind.DIRECTORY:
                continue
            if element.role not in {
                TreeElementRole.ROOT,
                TreeElementRole.STRUCTURAL_DIRECTORY,
                TreeElementRole.EMPTY_DIRECTORY,
            }:
                continue
            path = element.relative_path.value
            if authorized_paths is not None and path not in authorized_paths:
                continue
            expected_roles[path] = (
                TreeElementRole.ROOT if path == root
                else (
                    TreeElementRole.EMPTY_DIRECTORY
                    if path in empty_paths
                    else TreeElementRole.STRUCTURAL_DIRECTORY
                )
            )
        directory_units = {
            item.relative_path: item
            for item in journal.list_tree_directory_units(execution_id)
        }
        if set(directory_units) != set(expected_roles):
            problems.append("durable directory units do not match authorization")
        expectation_dirs = {
            item.relative_path.value: item
            for item in self._expectation.expected_directories
        }
        for path, expected_role in expected_roles.items():
            unit = directory_units.get(path)
            if unit is None:
                problems.append(f"durable directory unit is missing: {path}")
                continue
            if unit.state is not TreeDirectoryUnitState.CONFIRMED:
                problems.append(f"durable directory unit is not confirmed: {path}")
            if unit.cleanup_state is not TreeDirectoryCleanupState.NOT_REQUIRED:
                problems.append(f"durable directory unit has cleanup state: {path}")
            if unit.role != expected_role.value:
                problems.append(f"durable directory role changed: {path}")
            expected_identity = (
                self._expectation.root_identity if path == root
                else (
                    expectation_dirs[path].identity
                    if path in expectation_dirs else None
                )
            )
            if expected_identity is not None and (
                int(unit.device), int(unit.inode)
            ) != (
                int(expected_identity.device), int(expected_identity.inode)
            ):
                problems.append(
                    f"durable directory identity contradicts expectation: {path}"
                )
        allowed_dirs = set(expected_roles)
        for path in sorted(set(directory_units) - allowed_dirs):
            problems.append(f"unexpected durable directory unit: {path}")

        operations = self._authorized_file_operations(tree, auth)
        operation_by_path = {
            operation.relative_path.value: operation for operation in operations
        }
        file_units = {
            item.relative_path: item
            for item in journal.list_tree_file_units(execution_id)
        }
        if set(file_units) != set(operation_by_path):
            problems.append("durable file units do not match authorization")
        expectation_files = {
            item.relative_path.value: item
            for item in self._expectation.expected_files
        }
        for path, operation in operation_by_path.items():
            unit = file_units.get(path)
            if unit is None:
                problems.append(f"durable file unit is missing: {path}")
                continue
            is_delete = operation.kind.value == "DELETE"
            if is_delete:
                if unit.state is not TreeFileUnitState.DELETED:
                    problems.append(
                        f"durable file deletion is not confirmed: {path}"
                    )
            elif unit.state is not TreeFileUnitState.CONFIRMED:
                problems.append(f"durable file unit is not confirmed: {path}")
            if unit.operation_id != str(operation.operation_id):
                problems.append(f"durable file operation changed: {path}")
            if unit.operation_kind != operation.kind.value:
                problems.append(f"durable file kind changed: {path}")
            if unit.direction != tree.direction.value:
                problems.append(f"durable file direction changed: {path}")
            expected_hash = (
                operation.precondition.destination_hash
                if is_delete else operation.precondition.source_hash
            )
            if unit.expected_hash != str(expected_hash).lower():
                problems.append(f"durable file hash changed: {path}")
            if not unit.individual_intent_id:
                problems.append(f"durable file has no individual intent: {path}")
            expected = expectation_files.get(path)
            if expected is not None:
                if unit.published_hash != expected.sha256:
                    problems.append(f"durable file hash contradicts expectation: {path}")
                if expected.identity is not None and (
                    int(unit.destination_device), int(unit.destination_inode)
                ) != (
                    int(expected.identity.device), int(expected.identity.inode)
                ):
                    problems.append(
                        f"durable file identity contradicts expectation: {path}"
                    )
        for path in sorted(set(file_units) - set(operation_by_path)):
            problems.append(f"unexpected durable file unit: {path}")
        problems.extend(journal.validate_tree_file_units(execution_id))
        return tuple(dict.fromkeys(problems))

    def _durable_result_payload(
        self, result: TreeExecutionResult,
    ) -> dict:
        return {
            "state": result.state.value,
            "published_files": list(result.published_files),
            "deleted_files": list(result.deleted_files),
            "created_directories": list(result.created_directories),
            "blocked_elements": list(result.blocked_elements),
            "failed_elements": list(result.failed_elements),
            "not_executed_elements": list(result.not_executed_elements),
            "partial_manifest": bool(result.partial_manifest),
            "cancellation_requested": bool(result.cancellation_requested),
            "verification_satisfied": bool(result.verification_satisfied),
            "reconciliation_required": bool(result.reconciliation_required),
            "reasons": list(result.reasons),
            "blockers": list(result.blockers),
            "uncertainties": list(result.uncertainties),
        }

    @staticmethod
    def _durable_result_counts(
        tree: PlannedTreeOperation, result: TreeExecutionResult,
    ) -> tuple[int, int, int, int, int]:
        auth = tree.authorization
        authorized = len(auth.authorized_element_paths) if auth else 0
        confirmed = (
            len(result.published_files)
            + len(result.deleted_files)
            + len(result.created_directories)
        )
        return (
            authorized,
            confirmed,
            len(result.not_executed_elements),
            len(result.failed_elements),
            len(result.blocked_elements) + len(result.uncertainties),
        )

    def _finish_finalization_locked(
        self,
        tree: PlannedTreeOperation,
        state: OperationExecutionState,
        status: TreeExecutionSessionStatus,
        reason: str,
        cancellation_requested: bool = False,
    ) -> TreeExecutionResult:
        result = self._execution_result_locked(
            tree, state, reason, cancellation_requested
        )
        if self._durable_service is not None and self._durable_open is not None:
            success = state is OperationExecutionState.SUCCEEDED
            if success:
                verification = TreeFinalVerificationState.VALID
                consistency = TreeJournalConsistencyState.VALID
                release = TreeFinalReleaseState.PENDING
            elif state in {
                OperationExecutionState.STALE,
                OperationExecutionState.BLOCKED,
            }:
                verification = TreeFinalVerificationState.DIVERGED
                consistency = TreeJournalConsistencyState.INCONSISTENT
                release = TreeFinalReleaseState.HELD
            elif state is OperationExecutionState.RECONCILIATION_REQUIRED:
                verification = TreeFinalVerificationState.DIVERGED
                consistency = TreeJournalConsistencyState.INCONSISTENT
                release = TreeFinalReleaseState.HELD
            elif state is OperationExecutionState.CANCELLED:
                verification = TreeFinalVerificationState.PENDING
                consistency = TreeJournalConsistencyState.UNKNOWN
                release = TreeFinalReleaseState.HELD
            else:
                verification = TreeFinalVerificationState.BLOCKED
                consistency = TreeJournalConsistencyState.INCONSISTENT
                release = TreeFinalReleaseState.HELD
            try:
                counts = self._durable_result_counts(tree, result)
                self._durable_service.persist_final_result(
                    self._durable_open.identity.execution_id,
                    state=state.value,
                    verification_state=verification.value,
                    consistency_state=consistency.value,
                    result=self._durable_result_payload(result),
                    authorized_count=counts[0],
                    confirmed_count=counts[1],
                    not_applied_count=counts[2],
                    failed_count=counts[3],
                    ambiguous_count=counts[4],
                    release_state=release.value,
                    reasons=(reason,) if reason else (),
                    uncertainties=result.uncertainties,
                )
            except Exception as exc:
                persistence_reason = (
                    "durable final result could not be persisted: "
                    f"{type(exc).__name__}: {exc}"
                )
                self._final_result = self._degraded_final_result(
                    result, persistence_reason
                )
                self._release_root_locked()
                self._status = TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                self._last_error = persistence_reason
                return self._final_result
            if success:
                try:
                    self._durable_service.release(
                        self._durable_open.identity.execution_id
                    )
                except Exception as exc:
                    release_reason = (
                        "durable lock release could not be confirmed: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    self._final_result = self._degraded_final_result(
                        result, release_reason
                    )
                    self._release_root_locked()
                    self._status = (
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                    )
                    self._last_error = release_reason
                    return self._final_result
            self._final_result = result
            released = self._release_root_locked()
            if not released:
                release_reason = (
                    "tree root reservation release could not be confirmed"
                )
                self._final_result = self._degraded_final_result(
                    result, release_reason
                )
                self._status = (
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                )
                self._last_error = release_reason
                return self._final_result
            self._status = status
            self._last_error = reason
            return self._final_result

        self._final_result = result
        released = self._release_root_locked()
        if not released:
            release_reason = (
                "tree root reservation release could not be confirmed"
            )
            self._final_result = self._degraded_final_result(
                self._final_result, release_reason
            )
            self._status = TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
            self._last_error = release_reason
            return self._final_result
        self._status = status
        self._last_error = reason
        return self._final_result

    def _has_any_effects(self) -> bool:
        return bool(
            self._physical_effects_started
            or self._file_results
            or self._directory_results
            or self._published_any()
            or self._expectation.root_state
            is TreeDestinationRootState.PRESENT
        )

    @staticmethod
    def _degraded_final_result(
        result: TreeExecutionResult,
        reason: str,
    ) -> TreeExecutionResult:
        return replace(
            result,
            state=OperationExecutionState.RECONCILIATION_REQUIRED,
            reconciliation_required=True,
            reconciliation_recorded=False,
            verification_satisfied=False,
            reasons=tuple(dict.fromkeys((*result.reasons, reason))),
            uncertainties=tuple(
                dict.fromkeys((*result.uncertainties, reason))
            ),
        )

    def _logical_completeness_problems(
        self,
        tree: PlannedTreeOperation,
        auth: TreeAuthorization,
    ) -> tuple[str, ...]:
        problems: list[str] = []
        root = tree.root_relative_path.value
        elements = {
            element.relative_path.value: element
            for element in tree.elements
        }
        auth_paths = set(auth.authorized_element_paths)
        structural = set(auth.authorized_structural_directories)
        empty = set(auth.authorized_empty_directories)
        if structural & empty:
            problems.append("authorization contains contradictory directory roles")
        for path in sorted(auth_paths | structural | empty):
            element = elements.get(path)
            if element is None:
                problems.append(f"authorization references missing element: {path}")
            elif (
                element.eligibility is TreeEligibility.DELETABLE
                and element.operation_kind == "DELETE"
            ):
                continue
            elif element.eligibility is not TreeEligibility.ELIGIBLE:
                problems.append(
                    f"authorization includes non-eligible element: {path}"
                )
        if root not in auth_paths:
            problems.append("tree root is not authorized")
        for path in sorted(auth_paths):
            element = elements.get(path)
            if element is None:
                continue
            if element.kind is EntryKind.DIRECTORY:
                if path != root and path not in structural and path not in empty:
                    problems.append(
                        f"authorized directory has no authorized role: {path}"
                    )
            elif element.kind is EntryKind.FILE:
                if element.operation_id is None:
                    problems.append(
                        f"authorized file has no operation: {path}"
                    )
                elif str(element.operation_id) not in {
                    str(item) for item in auth.authorized_file_operation_ids
                }:
                    problems.append(
                        f"authorized file operation is not authorized: {path}"
                    )
            else:
                problems.append(
                    f"authorized element has unsupported kind: {path}"
                )

        expectation = self._expectation
        if expectation.uncertain_effects:
            problems.append("uncertain effects are still pending")
        if expectation.root_state is not TreeDestinationRootState.PRESENT:
            problems.append("expectation root is not PRESENT")
        if expectation.root_identity is None:
            problems.append("expectation root identity is missing")
        elif (
            int(expectation.root_identity.device) <= 0
            or int(expectation.root_identity.inode) <= 0
        ):
            problems.append("expectation root identity is not verifiable")
        if (
            expectation.tree_id != tree.tree_id
            or expectation.manifest_digest != tree.manifest_digest
            or expectation.authorization_id != auth.authorization_id
            or str(expectation.workspace_id) != str(tree.workspace_id)
            or str(expectation.reference_id) != str(tree.reference_id)
            or str(expectation.analysis_id) != str(tree.analysis_id)
            or expectation.direction is not tree.direction
            or expectation.root_relative_path != tree.root_relative_path
            or expectation.source_root_path != tree.source_root_path
            or expectation.destination_root_path != tree.destination_root_path
        ):
            problems.append("expectation context contradicts the tree")

        expected_dirs: dict[str, TreeExpectedDirectory] = {}
        for item in expectation.expected_directories:
            path = item.relative_path.value
            if path in expected_dirs:
                problems.append(f"duplicate expected directory: {path}")
            expected_dirs[path] = item
        dir_results: dict[str, TreeDirectoryResult] = {}
        for item in self._directory_results:
            if item.relative_path in dir_results:
                problems.append(f"duplicate directory result: {item.relative_path}")
            dir_results[item.relative_path] = item

        auth_nonroot = (structural | empty) - {root}
        expected_nonroot = set(expected_dirs)
        for path in sorted(auth_nonroot - expected_nonroot):
            problems.append(f"authorized directory is not registered: {path}")
        for path in sorted(expected_nonroot - auth_nonroot):
            problems.append(f"unexpected expected directory: {path}")
        for path in sorted(auth_nonroot):
            role = (
                TreeElementRole.EMPTY_DIRECTORY
                if path in empty
                else TreeElementRole.STRUCTURAL_DIRECTORY
            )
            expected = expected_dirs.get(path)
            if expected is not None:
                if expected.role is not role:
                    problems.append(f"expected directory role changed: {path}")
                if expected.kind is not EntryKind.DIRECTORY:
                    problems.append(f"expected directory is not a directory: {path}")
                if expected.identity is None:
                    problems.append(f"expected directory identity is missing: {path}")
                elif (
                    int(expected.identity.device) <= 0
                    or int(expected.identity.inode) <= 0
                ):
                    problems.append(
                        f"expected directory identity is not verifiable: {path}"
                    )
            result = dir_results.get(path)
            if result is None:
                problems.append(f"authorized directory has no result: {path}")
            elif result.state not in {
                TreeDirectoryState.CREATED, TreeDirectoryState.REUSED,
            }:
                problems.append(
                    f"authorized directory is not created or reused: {path}"
                )
            elif result.role is not role:
                problems.append(f"directory result role changed: {path}")
            elif expected is not None and expected.identity is not None:
                if (int(result.device), int(result.inode)) != (
                    int(expected.identity.device),
                    int(expected.identity.inode),
                ):
                    problems.append(
                        f"directory result identity contradicts expectation: {path}"
                    )
        root_result = dir_results.get(root)
        if root_result is None:
            problems.append("authorized root has no directory result")
        elif root_result.state not in {
            TreeDirectoryState.CREATED, TreeDirectoryState.REUSED,
        }:
            problems.append("authorized root was not created or reused by the session")
        elif (
            int(root_result.device) <= 0
            or int(root_result.inode) <= 0
        ):
            problems.append("authorized root identity is not verifiable")
        elif expectation.root_identity is not None and (
            int(root_result.device), int(root_result.inode)
        ) != (
            int(expectation.root_identity.device),
            int(expectation.root_identity.inode),
        ):
            problems.append("root result identity contradicts expectation")
        allowed_dir_results = {root, *auth_nonroot}
        for path in sorted(set(dir_results) - allowed_dir_results):
            problems.append(f"unexpected directory result: {path}")

        auth_ids = {
            str(item) for item in auth.authorized_file_operation_ids
        }
        tree_operation_ids = {
            str(operation.operation_id) for operation in tree.file_operations
        }
        for operation_id in sorted(auth_ids - tree_operation_ids):
            problems.append(
                f"authorized file operation is missing: {operation_id}"
            )
        operations = self._authorized_file_operations(tree, auth)
        operation_by_path = {
            operation.relative_path.value: operation
            for operation in operations
        }
        if {
            str(item.operation_id) for item in operations
        } != auth_ids:
            problems.append("authorized file operations are contradictory")
        expected_files: dict[str, TreeExpectedFile] = {}
        for item in expectation.expected_files:
            path = item.relative_path.value
            if path in expected_files:
                problems.append(f"duplicate expected file: {path}")
            expected_files[path] = item
        file_results: dict[str, OperationExecutionResult] = {}
        for item in self._file_results:
            path = str(item.relative_path)
            if path in file_results:
                problems.append(f"duplicate file result: {path}")
            file_results[path] = item
        authorized_file_paths = set(operation_by_path)
        delete_paths = {
            path for path, operation in operation_by_path.items()
            if operation.kind.value == "DELETE"
        }
        for path in sorted(
            authorized_file_paths - set(expected_files) - delete_paths
        ):
            problems.append(f"authorized file is not registered: {path}")
        for path in sorted(set(expected_files) - authorized_file_paths):
            problems.append(f"unexpected expected file: {path}")
        for path in sorted(authorized_file_paths - set(file_results)):
            problems.append(f"authorized file has no result: {path}")
        for path in sorted(set(file_results) - authorized_file_paths):
            problems.append(f"unexpected file result: {path}")
        for path in sorted(authorized_file_paths):
            operation = operation_by_path[path]
            expected = expected_files.get(path)
            result = file_results.get(path)
            if path in delete_paths:
                if expected is not None:
                    problems.append(f"deletion has an expected file: {path}")
                if result is None or not result.deleted or (
                    result.state is not OperationExecutionState.SUCCEEDED
                ):
                    problems.append(f"deletion result is not confirmed: {path}")
                continue
            if expected is None:
                continue
            if str(expected.operation_id) != str(operation.operation_id):
                problems.append(f"expected file operation changed: {path}")
            if expected.kind is not EntryKind.FILE:
                problems.append(f"expected file is not a file: {path}")
            if expected.sha256 != str(
                operation.precondition.source_hash
            ).lower():
                problems.append(f"expected file hash changed: {path}")
            if expected.identity is None:
                problems.append(f"expected file identity is missing: {path}")
            elif (
                int(expected.identity.device) <= 0
                or int(expected.identity.inode) <= 0
            ):
                problems.append(
                    f"expected file identity is not verifiable: {path}"
                )
            if result is None:
                continue
            if (
                str(result.operation_id) != str(operation.operation_id)
                or result.relative_path != path
                or result.operation_kind != operation.kind.value
            ):
                problems.append(f"file result contradicts operation: {path}")
            if (
                result.state is not OperationExecutionState.SUCCEEDED
                or not result.published
            ):
                problems.append(f"authorized file is not published: {path}")
            if result.reconciliation_required:
                problems.append(
                    f"authorized file result requires reconciliation: {path}"
                )
        return tuple(dict.fromkeys(problems))

    def _execute_files_locked(
        self, cancellation: object | None
    ) -> TreeExecutionResult:
        if self._status is not TreeExecutionSessionStatus.RUNNING:
            return self._execution_result_locked(
                self._tree,
                self._execution_state_from_session_status(),
                "session is not running",
            )
        root_path = self._root_path(self.authorization)
        if (
            not self._root_reserved
            or not self._reservations.owner_covers(root_path, self._owner)
        ):
            reason = "session root reservation is not active"
            self._stop_execution_locked(
                TreeExecutionSessionStatus.FAILED, reason
            )
            return self._execution_result_locked(
                self._tree, OperationExecutionState.FAILED, reason
            )
        if self._file_bridge is None:
            reason = "file execution bridge is not configured"
            self._stop_execution_locked(
                TreeExecutionSessionStatus.FAILED, reason
            )
            return self._execution_result_locked(
                self._tree, OperationExecutionState.FAILED, reason
            )
        if self._file_results:
            return self._execution_result_locked(
                self._tree,
                self._execution_state_from_session_status(),
                "execution was already started",
            )
        if self._is_cancelled(cancellation):
            reason = "cancellation requested before file execution"
            self._status = TreeExecutionSessionStatus.CANCELLING
            self._last_error = reason
            return self._execution_result_locked(
                self._tree,
                OperationExecutionState.CANCELLED,
                reason,
                cancellation_requested=True,
            )
        if self._expectation.root_state is not TreeDestinationRootState.PRESENT:
            return self._execution_result_locked(
                self._tree,
                OperationExecutionState.BLOCKED,
                "tree structure is not recorded in the session expectation",
            )

        baseline = self._tree
        baseline_auth_id = self.authorization.authorization_id
        try:
            tree = self._reload_validated_tree()
            self._check_structure_tree(tree, baseline, baseline_auth_id)
            preflight = self._session_revalidation.revalidate(
                self, cancellation
            )
        except Exception as exc:
            reason = (
                "file execution preflight failed: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.FAILED, reason
            )
            return self._execution_result_locked(
                self._tree, OperationExecutionState.FAILED, reason
            )
        if preflight.state is not TreeRevalidationState.VALID:
            reason = (
                f"file execution preflight returned {preflight.state.value}: "
                f"{'; '.join((*preflight.stale_reasons, *preflight.blockers, *preflight.uncertainties))}"
            )
            status = {
                TreeRevalidationState.STALE: TreeExecutionSessionStatus.FAILED,
                TreeRevalidationState.BLOCKED:
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                TreeRevalidationState.PARTIAL:
                    TreeExecutionSessionStatus.PARTIAL,
            }.get(preflight.state, TreeExecutionSessionStatus.FAILED)
            self._stop_execution_locked(status, reason)
            return self._execution_result_locked(
                tree,
                self._execution_state_for_revalidation(preflight.state),
                reason,
            )

        try:
            current = self._reload_validated_tree()
            self._check_structure_tree(current, baseline, baseline_auth_id)
            current_root = self._root_path(current.authorization)
            if (
                not self._root_reserved
                or not self._reservations.owner_covers(
                    current_root, self._owner
                )
            ):
                raise StaleRevision(
                    "tree root reservation was lost during preflight"
                )
            if (
                self._expectation.root_state
                is not TreeDestinationRootState.PRESENT
            ):
                return self._execution_result_locked(
                    current,
                    OperationExecutionState.BLOCKED,
                    "tree structure is not recorded in the session expectation",
                )
        except Exception as exc:
            reason = (
                "file execution preflight changed: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.FAILED, reason
            )
            return self._execution_result_locked(
                self._tree, OperationExecutionState.FAILED, reason
            )

        self._tree = current
        root_path = current_root
        auth = current.authorization
        assert auth is not None
        operations = self._authorized_file_operations(current, auth)
        if not operations:
            if current.file_operations:
                return self._execution_result_locked(
                    current,
                    OperationExecutionState.BLOCKED,
                    "no authorized file operations are available",
                )
            self._last_error = ""
            return self._execution_result_locked(
                current, OperationExecutionState.SUCCEEDED
            )

        if self._durable_service is not None:
            try:
                durable_execution = self._ensure_durable_execution_locked(
                    current
                )
                self._durable_service.validate(
                    durable_execution.identity.execution_id
                )
            except Exception as exc:
                reason = (
                    "durable file execution authority is unavailable: "
                    f"{type(exc).__name__}: {exc}"
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                return self._execution_result_locked(
                    current,
                    OperationExecutionState.RECONCILIATION_REQUIRED,
                    reason,
                )
        else:
            durable_execution = None

        try:
            self._validate_authority_locked()
        except Exception as exc:
            reason = (
                "durable tree authority is unavailable before file effects: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED, reason
            )
            return self._execution_result_locked(
                current,
                OperationExecutionState.RECONCILIATION_REQUIRED,
                reason,
            )

        def _validate_effect_authority() -> None:
            self._validate_authority_locked()
            if durable_execution is not None:
                self._durable_service.validate(
                    durable_execution.identity.execution_id
                )

        state = OperationExecutionState.SUCCEEDED
        reason = ""
        cancellation_requested = False
        for operation in operations:
            is_delete = operation.kind.value == "DELETE"
            durable_unit_id = ""
            linked_intent_ids: list[str] = []
            if self._is_cancelled(cancellation):
                cancellation_requested = True
                reason = "cancellation requested before the next publication"
                if self._published_any():
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
                else:
                    state = OperationExecutionState.CANCELLED
                    self._status = TreeExecutionSessionStatus.CANCELLING
                    self._last_error = reason
                break
            if (
                not self._root_reserved
                or not self._reservations.owner_covers(root_path, self._owner)
            ):
                reason = "tree root reservation was lost during execution"
                state = (
                    OperationExecutionState.RECONCILIATION_REQUIRED
                    if self._published_any()
                    else OperationExecutionState.FAILED
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                    if state is OperationExecutionState.RECONCILIATION_REQUIRED
                    else TreeExecutionSessionStatus.FAILED,
                    reason,
                )
                break
            expected_directory_paths = {
                self._tree.root_relative_path.value,
                *(
                    item.relative_path.value
                    for item in self._expectation.expected_directories
                ),
            }
            if (
                not is_delete
                and any(
                    parent not in expected_directory_paths
                    for parent in operation.parent_directories
                )
            ):
                reason = (
                    "operation requires a directory outside the recorded "
                    f"structure: {operation.relative_path.value}"
                )
                state = (
                    OperationExecutionState.PARTIAL
                    if self._published_any()
                    else OperationExecutionState.BLOCKED
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.PARTIAL
                    if state is OperationExecutionState.PARTIAL
                    else TreeExecutionSessionStatus.FAILED,
                    reason,
                )
                break
            expected_hash = str(
                operation.precondition.source_hash or ""
            ).lower()
            unit_expected_hash = (
                str(operation.precondition.destination_hash or "").lower()
                if is_delete else expected_hash
            )
            if not is_delete and not self._is_sha256(expected_hash):
                reason = (
                    "authorized file has no usable expected hash: "
                    f"{operation.relative_path.value}"
                )
                state = (
                    OperationExecutionState.PARTIAL
                    if self._published_any()
                    else OperationExecutionState.FAILED
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.PARTIAL
                    if state is OperationExecutionState.PARTIAL
                    else TreeExecutionSessionStatus.FAILED,
                    reason,
                )
                break
            durable_journal = (
                self._durable_service.journal
                if durable_execution is not None else None
            )
            if durable_execution is not None:
                try:
                    directory_units = {
                        item.relative_path: item
                        for item in durable_journal.list_tree_directory_units(
                            durable_execution.identity.execution_id
                        )
                    }
                    if not is_delete:
                        for parent in operation.parent_directories:
                            unit = directory_units.get(parent)
                            if (
                                unit is None
                                or unit.state
                                is not TreeDirectoryUnitState.CONFIRMED
                            ):
                                raise Conflict(
                                    "parent directory is not durably confirmed: "
                                    f"{parent}"
                                )
                    element = next(
                        (
                            item for item in current.elements
                            if item.relative_path.value
                            == operation.relative_path.value
                        ),
                        None,
                    )
                    durable_unit_id = self._durable_file_unit_id(
                        durable_execution.identity.execution_id,
                        operation.relative_path.value,
                    )
                    durable_journal.record_tree_file_intent(
                        durable_execution.identity.execution_id,
                        durable_execution.identity.process_instance_id,
                        durable_execution.identity.fencing_token,
                        durable_unit_id,
                        str(operation.operation_id),
                        operation.relative_path.value,
                        operation.kind.value,
                        current.direction.value,
                        unit_expected_hash,
                        source_device=(
                            element.source_device if element is not None else 0
                        ),
                        source_inode=(
                            element.source_inode if element is not None else 0
                        ),
                    )
                except Exception as exc:
                    reason = (
                        "durable file intent could not be established: "
                        f"{operation.relative_path.value}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break

            def _link_individual(intent_id: str) -> None:
                durable_journal.record_tree_file_individual_link(
                    durable_execution.identity.execution_id,
                    durable_execution.identity.process_instance_id,
                    durable_execution.identity.fencing_token,
                    durable_unit_id,
                    intent_id,
                )
                linked_intent_ids.append(intent_id)

            try:
                if durable_execution is None and self._authority is None:
                    result = self._file_bridge.execute_for_session(
                        self,
                        str(operation.operation_id),
                        cancellation,
                    )
                else:
                    result = self._file_bridge.execute_for_session(
                        self,
                        str(operation.operation_id),
                        cancellation,
                        tree_execution_id=(
                            durable_execution.identity.execution_id
                            if durable_execution is not None else ""
                        ),
                        tree_unit_id=durable_unit_id,
                        intent_link_recorder=(
                            _link_individual
                            if durable_execution is not None else None
                        ),
                        authority_validator=_validate_effect_authority,
                    )
            except Exception as exc:
                # The bridge may have raised after a physical effect; retain
                # authority until reconciliation proves otherwise.
                self._physical_effects_started = True
                reason = (
                    "file execution raised: "
                    f"{type(exc).__name__}: {exc}"
                )
                if durable_execution is not None and durable_unit_id:
                    if not self._durable_file_failure_locked(
                        durable_unit_id,
                        linked_intent_ids[0] if linked_intent_ids else "",
                        TreeFileUnitState.RECONCILIATION_REQUIRED,
                        TreeFilePublicationState.AMBIGUOUS,
                        TreeFileVerificationState.AMBIGUOUS,
                        reason,
                    ):
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        break
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                break
            if result.published or result.deleted:
                self._physical_effects_started = True
            self._file_results.append(result)
            if (
                str(result.operation_id) != str(operation.operation_id)
                or result.relative_path != operation.relative_path.value
                or result.operation_kind != operation.kind.value
            ):
                reason = (
                    "file result does not match the authorized operation: "
                    f"{operation.relative_path.value}"
                )
                if durable_execution is not None and durable_unit_id:
                    if not self._durable_file_failure_locked(
                        durable_unit_id,
                        linked_intent_ids[0] if linked_intent_ids else "",
                        TreeFileUnitState.RECONCILIATION_REQUIRED,
                        TreeFilePublicationState.AMBIGUOUS,
                        TreeFileVerificationState.AMBIGUOUS,
                        reason,
                    ):
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        break
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                break

            if is_delete:
                if result.state is OperationExecutionState.SUCCEEDED:
                    if not result.deleted:
                        reason = (
                            "delete reported success without deletion: "
                            f"{operation.relative_path.value}"
                        )
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        self._stop_execution_locked(
                            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                            reason,
                        )
                        break
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_confirm_file_deletion_locked(
                            operation,
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    continue
                if durable_execution is not None and durable_unit_id:
                    deleted = bool(result.deleted)
                    unit_state = (
                        TreeFileUnitState.RECONCILIATION_REQUIRED
                        if deleted else
                        (
                            TreeFileUnitState.FAILED
                            if result.state in {
                                OperationExecutionState.FAILED,
                                OperationExecutionState.BLOCKED,
                                OperationExecutionState.STALE,
                            }
                            else TreeFileUnitState.NOT_APPLIED
                        )
                    )
                    publication_state = (
                        TreeFilePublicationState.DELETED
                        if deleted else TreeFilePublicationState.NOT_APPLIED
                    )
                    verification_state = (
                        TreeFileVerificationState.AMBIGUOUS
                        if deleted else TreeFileVerificationState.INVALID
                    )
                    self._durable_file_failure_locked(
                        durable_unit_id,
                        linked_intent_ids[0] if linked_intent_ids else "",
                        unit_state,
                        publication_state,
                        verification_state,
                        result.detail or "deletion did not complete",
                        destination_device=(
                            operation.precondition.destination_device
                        ),
                        destination_inode=(
                            operation.precondition.destination_inode
                        ),
                    )
                if result.deleted or result.state is OperationExecutionState.RECONCILIATION_REQUIRED:
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        result.detail or "deletion outcome is uncertain",
                    )
                    break
                if result.state is OperationExecutionState.CANCELLED:
                    cancellation_requested = True
                    reason = result.detail or "cancellation requested before delete"
                    state = OperationExecutionState.CANCELLED
                    self._status = TreeExecutionSessionStatus.CANCELLING
                    self._last_error = reason
                    break
                state = (
                    result.state
                    if result.state in {
                        OperationExecutionState.FAILED,
                        OperationExecutionState.BLOCKED,
                        OperationExecutionState.STALE,
                    }
                    else OperationExecutionState.FAILED
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.FAILED,
                    result.detail or "deletion failed",
                )
                break

            if durable_execution is not None and durable_unit_id:
                if (
                    result.state is OperationExecutionState.SUCCEEDED
                    and result.published
                    and linked_intent_ids
                ):
                    pass
                else:
                    if not (
                        result.state is OperationExecutionState.SUCCEEDED
                        and result.published
                    ):
                        failure_state = self._file_failure_states(result)
                    elif not linked_intent_ids:
                        failure_state = (
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.AMBIGUOUS,
                            TreeFileVerificationState.AMBIGUOUS,
                        )
                    else:
                        failure_state = (
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.AMBIGUOUS,
                            TreeFileVerificationState.AMBIGUOUS,
                        )
                    if not self._durable_file_failure_locked(
                        durable_unit_id,
                        linked_intent_ids[0] if linked_intent_ids else "",
                        failure_state[0],
                        failure_state[1],
                        failure_state[2],
                        result.detail or "file result is not confirmed",
                    ):
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        break

            if result.state is OperationExecutionState.SUCCEEDED:
                if not result.published:
                    reason = (
                        "file operation reported success without publication: "
                        f"{operation.relative_path.value}"
                    )
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.AMBIGUOUS,
                            TreeFileVerificationState.AMBIGUOUS,
                            reason,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                identity, problem = self._verify_published_file(
                    operation.relative_path.value, expected_hash
                )
                if problem:
                    reason = (
                        "published file could not be verified: "
                        f"{operation.relative_path.value}: {problem}"
                    )
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                            TreeFileUnitState.DIVERGED,
                            TreeFilePublicationState.PUBLISHED,
                            TreeFileVerificationState.DIVERGED,
                            reason,
                            published_hash=expected_hash,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                reported_identity = self._reported_published_identity(result)
                if (
                    reported_identity is not None
                    and reported_identity != identity
                ):
                    reason = (
                        "published file identity contradicts the operation "
                        f"result: {operation.relative_path.value}"
                    )
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                            TreeFileUnitState.DIVERGED,
                            TreeFilePublicationState.PUBLISHED,
                            TreeFileVerificationState.DIVERGED,
                            reason,
                            published_hash=expected_hash,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                if (
                    not self._root_reserved
                    or not self._reservations.owner_covers(
                        root_path, self._owner
                    )
                ):
                    reason = (
                        "tree root reservation was lost after publication: "
                        f"{operation.relative_path.value}"
                    )
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.PUBLISHED,
                            TreeFileVerificationState.AMBIGUOUS,
                            reason,
                            published_hash=expected_hash,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                if durable_execution is not None and durable_unit_id:
                    if not linked_intent_ids:
                        reason = (
                            "published file has no linked individual intent: "
                            f"{operation.relative_path.value}"
                        )
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            "",
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.AMBIGUOUS,
                            TreeFileVerificationState.AMBIGUOUS,
                            reason,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        self._stop_execution_locked(
                            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                            reason,
                        )
                        break
                    if not self._durable_confirm_file_locked(
                        durable_unit_id,
                        linked_intent_ids[0],
                        expected_hash,
                        identity,
                    ):
                        state = OperationExecutionState.RECONCILIATION_REQUIRED
                        break
                try:
                    expected_file = TreeExpectedFile(
                        relative_path=operation.relative_path,
                        sha256=expected_hash,
                        operation_id=operation.operation_id,
                        identity=identity,
                        evidence=TreeEvidenceReference(
                            TreeEvidenceState.SESSION_VERIFIED,
                            detail=(
                                "file published and physically verified by "
                                "session"
                            ),
                        ),
                        kind=EntryKind.FILE,
                    )
                    new_expectation = self._expectation.with_file(
                        expected_file
                    )
                except Exception as exc:
                    reason = (
                        "published file cannot be recorded in expectation: "
                        f"{operation.relative_path.value}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    if durable_execution is not None and durable_unit_id:
                        if not self._durable_file_failure_locked(
                            durable_unit_id,
                            linked_intent_ids[0] if linked_intent_ids else "",
                            TreeFileUnitState.RECONCILIATION_REQUIRED,
                            TreeFilePublicationState.PUBLISHED,
                            TreeFileVerificationState.AMBIGUOUS,
                            reason,
                            published_hash=expected_hash,
                        ):
                            state = OperationExecutionState.RECONCILIATION_REQUIRED
                            break
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                self._expectation = new_expectation
                try:
                    post = self._session_revalidation.revalidate(self)
                except Exception as exc:
                    reason = (
                        "post-publication revalidation failed: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                if post.state is not TreeRevalidationState.VALID:
                    reason = (
                        f"post-publication revalidation returned "
                        f"{post.state.value}: "
                        f"{'; '.join((*post.stale_reasons, *post.blockers, *post.uncertainties))}"
                    )
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                post_root = self._root_path(self.authorization)
                if (
                    self._status is not TreeExecutionSessionStatus.RUNNING
                    or not self._root_reserved
                    or self._expectation is not new_expectation
                    or not self._reservations.owner_covers(
                        post_root, self._owner
                    )
                ):
                    reason = (
                        "session changed during post-publication "
                        "revalidation"
                    )
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                    break
                if self._is_cancelled(cancellation):
                    cancellation_requested = True
                    reason = (
                        "cancellation requested after publication: "
                        f"{operation.relative_path.value}"
                    )
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
                    break
                continue

            if result.published:
                reason = (
                    "ambiguous publication result: "
                    f"{operation.relative_path.value} "
                    f"state={result.state.value}"
                )
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                break
            if os.path.lexists(
                self._destination_path(operation.relative_path.value)
            ):
                reason = (
                    "destination exists despite a non-published result: "
                    f"{operation.relative_path.value}"
                )
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                break
            if result.state is OperationExecutionState.CANCELLED:
                cancellation_requested = True
                reason = result.detail or "cancellation requested"
                if self._published_any():
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
                else:
                    state = OperationExecutionState.CANCELLED
                    self._status = TreeExecutionSessionStatus.CANCELLING
                    self._last_error = reason
                break
            if result.state in {
                OperationExecutionState.RECONCILIATION_REQUIRED,
                OperationExecutionState.PARTIAL,
            }:
                reason = (
                    result.detail
                    or f"ambiguous file result: {result.state.value}"
                )
                state = OperationExecutionState.RECONCILIATION_REQUIRED
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                    reason,
                )
                break
            reason = result.detail or (
                f"file operation stopped with state {result.state.value}"
            )
            if self._is_cancelled(cancellation):
                cancellation_requested = True
                reason = result.detail or "cancellation requested during publication"
                if self._published_any() or self._directory_results:
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
                else:
                    state = OperationExecutionState.CANCELLED
                    self._status = TreeExecutionSessionStatus.CANCELLING
                    self._last_error = reason
                break
            if self._published_any():
                if result.state in {
                    OperationExecutionState.BLOCKED,
                    OperationExecutionState.STALE,
                }:
                    state = OperationExecutionState.RECONCILIATION_REQUIRED
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                        reason,
                    )
                else:
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
            else:
                state = (
                    result.state
                    if result.state in {
                        OperationExecutionState.FAILED,
                        OperationExecutionState.BLOCKED,
                        OperationExecutionState.STALE,
                    }
                    else OperationExecutionState.FAILED
                )
                self._stop_execution_locked(
                    TreeExecutionSessionStatus.FAILED, reason
                )
            break
        else:
            if self._is_cancelled(cancellation):
                cancellation_requested = True
                reason = "cancellation requested after all publications"
                if self._published_any():
                    state = OperationExecutionState.PARTIAL
                    self._stop_execution_locked(
                        TreeExecutionSessionStatus.PARTIAL, reason
                    )
                else:
                    state = OperationExecutionState.CANCELLED
                    self._status = TreeExecutionSessionStatus.CANCELLING
                    self._last_error = reason
            else:
                self._last_error = ""
                state = OperationExecutionState.SUCCEEDED

        return self._execution_result_locked(
            current, state, reason, cancellation_requested
        )

    def _stop_execution_locked(
        self, status: TreeExecutionSessionStatus, reason: str
    ) -> None:
        self._release_root_locked()
        self._status = status
        self._last_error = reason

    @staticmethod
    def _execution_state_for_revalidation(
        state: TreeRevalidationState,
    ) -> OperationExecutionState:
        return {
            TreeRevalidationState.VALID: OperationExecutionState.SUCCEEDED,
            TreeRevalidationState.STALE: OperationExecutionState.STALE,
            TreeRevalidationState.BLOCKED: OperationExecutionState.BLOCKED,
            TreeRevalidationState.PARTIAL: OperationExecutionState.PARTIAL,
        }[state]

    @staticmethod
    def _is_cancelled(cancellation: object | None) -> bool:
        return cancellation is not None and bool(
            getattr(cancellation, "cancelled", False)
        )

    @staticmethod
    def _reported_published_identity(
        result: OperationExecutionResult,
    ) -> TreePhysicalIdentity | None:
        for evidence in result.evidence:
            if not isinstance(evidence, dict):
                continue
            if evidence.get("phase") != "PUBLISHED":
                continue
            identity = evidence.get("published_identity")
            if not isinstance(identity, dict):
                continue
            if "device" not in identity or "inode" not in identity:
                continue
            try:
                return TreePhysicalIdentity(
                    int(identity["device"]), int(identity["inode"])
                )
            except (TypeError, ValueError):
                return TreePhysicalIdentity(0, 0)
        return None

    @staticmethod
    def _durable_file_unit_id(execution_id: str, relative_path: str) -> str:
        return str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gipler:tree-file:{execution_id}:{relative_path}",
        ))

    def _durable_file_failure_locked(
        self,
        unit_id: str,
        individual_intent_id: str,
        state: TreeFileUnitState,
        publication: TreeFilePublicationState,
        verification: TreeFileVerificationState,
        detail: str,
        *,
        published_hash: str = "",
        destination_device: int = 0,
        destination_inode: int = 0,
    ) -> bool:
        if self._durable_service is None or self._durable_open is None:
            return True
        try:
            self._durable_service.journal.record_tree_file_failure(
                self._durable_open.identity.execution_id,
                self._durable_open.identity.process_instance_id,
                self._durable_open.identity.fencing_token,
                unit_id,
                state.value,
                publication.value,
                verification.value,
                detail,
                individual_intent_id=individual_intent_id,
                published_hash=published_hash,
                destination_device=int(destination_device),
                destination_inode=int(destination_inode),
            )
            return True
        except Exception as exc:
            reason = (
                "durable file failure could not be persisted: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
            return False

    def _durable_confirm_file_locked(
        self,
        unit_id: str,
        individual_intent_id: str,
        expected_hash: str,
        identity: TreePhysicalIdentity,
    ) -> bool:
        if self._durable_service is None or self._durable_open is None:
            return True
        try:
            journal = self._durable_service.journal
            execution = self._durable_open.identity
            journal.record_tree_file_publication(
                execution.execution_id,
                execution.process_instance_id,
                execution.fencing_token,
                unit_id,
                expected_hash,
                destination_device=identity.device,
                destination_inode=identity.inode,
                detail="published file physically verified by session",
            )
            journal.confirm_tree_file_unit(
                execution.execution_id,
                execution.process_instance_id,
                execution.fencing_token,
                unit_id,
                detail="individual and aggregate evidence confirmed",
            )
            return True
        except Exception as exc:
            reason = (
                "durable file confirmation could not be persisted: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
            return False

    @staticmethod
    def _file_failure_states(
        result: OperationExecutionResult,
    ) -> tuple[TreeFileUnitState, TreeFilePublicationState, TreeFileVerificationState]:
        if result.published:
            return (
                TreeFileUnitState.RECONCILIATION_REQUIRED,
                TreeFilePublicationState.AMBIGUOUS,
                TreeFileVerificationState.AMBIGUOUS,
            )
        if result.state is OperationExecutionState.CANCELLED:
            return (
                TreeFileUnitState.NOT_APPLIED,
                TreeFilePublicationState.NOT_APPLIED,
                TreeFileVerificationState.INVALID,
            )
        if result.state in {
            OperationExecutionState.FAILED,
            OperationExecutionState.BLOCKED,
            OperationExecutionState.STALE,
        }:
            return (
                TreeFileUnitState.FAILED,
                TreeFilePublicationState.NOT_APPLIED,
                TreeFileVerificationState.INVALID,
            )
        return (
            TreeFileUnitState.RECONCILIATION_REQUIRED,
            TreeFilePublicationState.AMBIGUOUS,
            TreeFileVerificationState.AMBIGUOUS,
        )

    @staticmethod
    def _is_sha256(value: str) -> bool:
        return len(value) == 64 and all(
            character in "0123456789abcdef" for character in value
        )

    def _published_any(self) -> bool:
        return any(
            result.published or result.deleted
            for result in self._file_results
        )

    def _execution_state_from_session_status(self) -> OperationExecutionState:
        return {
            TreeExecutionSessionStatus.RUNNING: OperationExecutionState.SUCCEEDED,
            TreeExecutionSessionStatus.CANCELLING: OperationExecutionState.CANCELLED,
            TreeExecutionSessionStatus.PARTIAL: OperationExecutionState.PARTIAL,
            TreeExecutionSessionStatus.FAILED: OperationExecutionState.FAILED,
            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED:
                OperationExecutionState.RECONCILIATION_REQUIRED,
            TreeExecutionSessionStatus.CLOSED: OperationExecutionState.FAILED,
            TreeExecutionSessionStatus.CREATED: OperationExecutionState.FAILED,
        }[self._status]

    def _execution_result_locked(
        self,
        tree: PlannedTreeOperation,
        state: OperationExecutionState,
        reason: str = "",
        cancellation_requested: bool = False,
    ) -> TreeExecutionResult:
        result = aggregate_tree_execution(
            tree,
            file_results=self._file_results,
            directory_results=self._directory_results,
            cancellation_requested=cancellation_requested,
        )
        reasons = result.reasons
        if reason:
            reasons = (*reasons, reason)
        return replace(
            result,
            state=state,
            reasons=tuple(dict.fromkeys(reasons)),
            reconciliation_required=(
                state is OperationExecutionState.RECONCILIATION_REQUIRED
            ),
            reconciliation_recorded=False,
            verification_satisfied=(
                state is OperationExecutionState.SUCCEEDED
            ),
        )

    @staticmethod
    def _authorized_file_operations(tree, auth):
        authorized_ids = {
            str(item) for item in auth.authorized_file_operation_ids
        }
        authorized_paths = set(auth.authorized_element_paths)
        elements = {
            element.relative_path.value: element for element in tree.elements
        }
        result = []
        for operation in tree.file_operations:
            if str(operation.operation_id) not in authorized_ids:
                continue
            if operation.relative_path.value not in authorized_paths:
                continue
            element = elements.get(operation.relative_path.value)
            if element is None:
                continue
            if str(element.operation_id) != str(operation.operation_id):
                continue
            if (
                element.role is not TreeElementRole.FILE
                or element.eligibility not in {
                    TreeEligibility.ELIGIBLE,
                    TreeEligibility.DELETABLE,
                }
            ):
                continue
            if str(operation.precondition.source_hash).lower() != str(
                element.source_hash
            ).lower():
                continue
            result.append(operation)
        result.sort(
            key=lambda item: (
                item.relative_path.value, str(item.operation_id)
            )
        )
        return tuple(result)

    def _destination_path(self, relative_path: str) -> str:
        return os.path.join(
            self.destination_root_path, *relative_path.split("/")
        )

    def _verify_published_file(
        self, relative_path: str, expected_hash: str
    ) -> tuple[TreePhysicalIdentity | None, str]:
        path = self._destination_path(relative_path)
        try:
            entry_stat = os.lstat(path)
        except OSError as exc:
            return None, f"destination is not present: {exc}"
        if stat.S_ISLNK(entry_stat.st_mode):
            return None, "destination is a symlink"
        if not stat.S_ISREG(entry_stat.st_mode):
            return None, "destination is not a regular file"
        identity = TreePhysicalIdentity(
            int(entry_stat.st_dev), int(entry_stat.st_ino)
        )
        if int(identity.device) <= 0 or int(identity.inode) <= 0:
            return None, "destination identity is unavailable"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            return None, f"destination cannot be opened safely: {exc}"
        try:
            before = os.fstat(fd)
            if (
                int(before.st_dev), int(before.st_ino)
            ) != (identity.device, identity.inode):
                return None, "destination identity changed during verification"
            if not stat.S_ISREG(before.st_mode):
                return None, "destination is not a regular file"
            hasher = hashlib.sha256()
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
            after = os.fstat(fd)
            if (
                int(after.st_dev), int(after.st_ino)
            ) != (identity.device, identity.inode):
                return None, "destination identity changed during verification"
            if hasher.hexdigest() != expected_hash:
                return None, "destination content hash does not match"
        except OSError as exc:
            return None, f"destination could not be read: {exc}"
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        return identity, ""


    def _complete_structure_locked(
        self,
        tree: PlannedTreeOperation,
        result: TreeStructureCreationResult,
    ) -> TreeStructureCreationResult:
        if self._structure_has_effects(result):
            self._physical_effects_started = True
        problem = self._completed_structure_problem(tree, result)
        if not problem:
            problem = self._structure_physical_problem(tree, result)
        if problem:
            return self._stop_structure_locked(
                result,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                problem,
            )
        try:
            expectation = self._expectation_from_structure_result(tree, result)
        except Exception as exc:
            reason = (
                "structure result cannot be recorded: "
                f"{type(exc).__name__}: {exc}"
            )
            return self._stop_structure_locked(
                result,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        self._expectation = expectation
        try:
            post = self._session_revalidation.revalidate(self)
        except Exception as exc:
            reason = (
                "post-creation revalidation failed: "
                f"{type(exc).__name__}: {exc}"
            )
            return self._stop_structure_locked(
                result,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        if post.state is not TreeRevalidationState.VALID:
            reason = (
                f"post-creation revalidation returned {post.state.value}: "
                f"{'; '.join((*post.stale_reasons, *post.blockers, *post.uncertainties))}"
            )
            status = (
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                if post.state is TreeRevalidationState.BLOCKED
                else TreeExecutionSessionStatus.PARTIAL
            )
            return self._stop_structure_locked(result, status, reason)
        post_root = self._root_path(self.authorization)
        if (
            self._status is not TreeExecutionSessionStatus.RUNNING
            or not self._root_reserved
            or self._expectation is not expectation
            or not self._reservations.owner_covers(post_root, self._owner)
        ):
            reason = "session changed during post-creation revalidation"
            return self._stop_structure_locked(
                result,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        self._last_error = ""
        self._directory_results = tuple(result.directories)
        return result

    def _partial_structure_locked(
        self, result: TreeStructureCreationResult
    ) -> TreeStructureCreationResult:
        has_effects = self._structure_has_effects(result)
        if has_effects:
            self._physical_effects_started = True
        if not result.cleanup_complete:
            reason = "structure failure left residual or uncertain effects"
            return self._stop_structure_locked(
                result,
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
        try:
            verification = self._session_revalidation.revalidate(self)
        except Exception as exc:
            reason = (
                "cleanup verification failed: "
                f"{type(exc).__name__}: {exc}"
            )
            status = (
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                if has_effects
                else TreeExecutionSessionStatus.PARTIAL
            )
            return self._stop_structure_locked(result, status, reason)
        if verification.state is TreeRevalidationState.VALID:
            return result
        reason = (
            f"cleanup verification returned {verification.state.value}: "
            f"{'; '.join((*verification.stale_reasons, *verification.blockers, *verification.uncertainties))}"
        )
        if has_effects:
            status = TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        elif verification.state is TreeRevalidationState.PARTIAL:
            status = TreeExecutionSessionStatus.PARTIAL
        else:
            status = TreeExecutionSessionStatus.FAILED
        return self._stop_structure_locked(result, status, reason)

    @staticmethod
    def _structure_has_effects(result: TreeStructureCreationResult) -> bool:
        return bool(result.created_directories) or any(
            item.state is TreeDirectoryState.CREATED
            for item in result.directories
        )

    def _stop_structure_locked(
        self,
        result: TreeStructureCreationResult,
        status: TreeExecutionSessionStatus,
        reason: str,
    ) -> TreeStructureCreationResult:
        if self._structure_has_effects(result):
            self._physical_effects_started = True
        self._release_root_locked()
        self._status = status
        self._last_error = reason
        return result

    def _check_structure_tree(
        self,
        tree: PlannedTreeOperation,
        baseline: PlannedTreeOperation,
        baseline_auth_id: str,
    ) -> None:
        auth = tree.authorization
        if auth is None:
            raise Blocked("tree plan is not authorized")
        if not self._authorization.validate(auth):
            raise StaleRevision("tree authorization is not current")
        if auth.authorization_id != baseline_auth_id:
            raise StaleRevision("tree authorization changed")
        if tree.manifest_digest != baseline.manifest_digest:
            raise StaleRevision("tree manifest changed")
        if _authorization_matches(tree, auth) is False:
            raise StaleRevision("tree authorization does not match manifest")
        if _structure_context(tree) != _structure_context(baseline):
            raise StaleRevision("tree context changed")

    @classmethod
    def _expected_structure_roles(
        cls, tree: PlannedTreeOperation,
        auth: TreeAuthorization | None = None,
    ) -> dict[str, TreeElementRole]:
        empty_paths = {
            item.relative_path.value
            for item in tree.eligible_empty_directories
        }
        authorized_paths = (
            set(auth.authorized_element_paths)
            if auth is not None and auth.selected_element_paths
            else None
        )
        roles: dict[str, TreeElementRole] = {}
        for element in tree.elements:
            if element.eligibility is not TreeEligibility.ELIGIBLE:
                continue
            if element.kind is not EntryKind.DIRECTORY:
                continue
            if element.role not in {
                TreeElementRole.ROOT,
                TreeElementRole.STRUCTURAL_DIRECTORY,
                TreeElementRole.EMPTY_DIRECTORY,
            }:
                continue
            path = element.relative_path.value
            if authorized_paths is not None and path not in authorized_paths:
                continue
            roles[path] = (
                TreeElementRole.EMPTY_DIRECTORY
                if path in empty_paths
                else TreeElementRole.STRUCTURAL_DIRECTORY
            )
        return roles

    @classmethod
    def _ordered_structure_roles(
        cls, tree: PlannedTreeOperation,
        auth: TreeAuthorization | None = None,
    ) -> tuple[tuple[str, TreeElementRole], ...]:
        return tuple(
            sorted(
                cls._expected_structure_roles(tree, auth).items(),
                key=lambda item: (item[0].count("/"), item[0]),
            )
        )

    @classmethod
    def _not_executed_structure_result(
        cls,
        tree: PlannedTreeOperation,
        reason: str,
    ) -> TreeStructureCreationResult:
        auth = tree.authorization
        directories = tuple(
            TreeDirectoryResult(
                relative_path=path,
                role=role,
                state=TreeDirectoryState.NOT_EXECUTED,
                detail=reason,
            )
            for path, role in cls._ordered_structure_roles(tree, auth)
        )
        return TreeStructureCreationResult(
            tree_id=tree.tree_id,
            authorization_id=auth.authorization_id if auth is not None else "",
            manifest_digest=tree.manifest_digest,
            directories=directories,
            completed=False,
            cleanup_complete=True,
            blockers=(reason,),
        )

    @staticmethod
    def _failed_structure_result(
        tree: PlannedTreeOperation,
        reason: str,
    ) -> TreeStructureCreationResult:
        auth = tree.authorization
        return TreeStructureCreationResult(
            tree_id=tree.tree_id,
            authorization_id=auth.authorization_id if auth is not None else "",
            manifest_digest=tree.manifest_digest,
            completed=False,
            cleanup_complete=False,
            blockers=(reason,),
        )

    @classmethod
    def _completed_structure_problem(
        cls,
        tree: PlannedTreeOperation,
        result: TreeStructureCreationResult,
    ) -> str:
        auth = tree.authorization
        expected = cls._expected_structure_roles(tree, auth)
        expected_auth_id = auth.authorization_id if auth is not None else ""
        if result.tree_id != tree.tree_id:
            return "structure result belongs to another tree"
        if result.authorization_id != expected_auth_id:
            return "structure result belongs to another authorization"
        if result.manifest_digest != tree.manifest_digest:
            return "structure result belongs to another manifest"
        if not result.completed:
            return "structure result is not complete"
        if result.cancelled or result.blockers:
            return "structure result is not clean"
        if not result.cleanup_complete:
            return "completed structure reports incomplete cleanup"
        actual: dict[str, TreeDirectoryResult] = {}
        for item in result.directories:
            if item.relative_path in actual:
                return f"duplicate structure result: {item.relative_path}"
            actual[item.relative_path] = item
        if set(actual) != set(expected):
            return "structure result paths do not match the authorized structure"
        if tree.root_relative_path.value not in actual:
            return "structure result does not include the tree root"
        for path, role in expected.items():
            item = actual.get(path)
            if item is None:
                return f"structure result is missing: {path}"
            if item.role is not role:
                return f"structure result role changed: {path}"
            if item.state not in {
                TreeDirectoryState.CREATED, TreeDirectoryState.REUSED,
            }:
                return f"structure result is not created or reused: {path}"
            if int(item.device) <= 0 or int(item.inode) <= 0:
                return f"structure result identity is unavailable: {path}"
        return ""

    @staticmethod
    def _structure_physical_problem(
        tree: PlannedTreeOperation,
        result: TreeStructureCreationResult,
    ) -> str:
        auth = tree.authorization
        if auth is None:
            return "tree authorization is missing"
        destination = auth.destination_root_path
        for item in result.directories:
            path = os.path.join(
                destination, *item.relative_path.split("/")
            )
            try:
                st = os.lstat(path)
            except OSError:
                return f"structure result is not physically present: {item.relative_path}"
            if not stat.S_ISDIR(st.st_mode):
                return f"structure result is not a directory: {item.relative_path}"
            if (int(st.st_dev), int(st.st_ino)) != (
                int(item.device), int(item.inode)
            ):
                return f"structure result identity changed: {item.relative_path}"
        return ""

    def _expectation_from_structure_result(
        self,
        tree: PlannedTreeOperation,
        result: TreeStructureCreationResult,
    ) -> TreeDestinationExpectation:
        by_path = {item.relative_path: item for item in result.directories}
        root = by_path[tree.root_relative_path.value]
        root_identity = TreePhysicalIdentity(root.device, root.inode)
        root_evidence = TreeEvidenceReference(
            TreeEvidenceState.SESSION_VERIFIED,
            detail=(
                "root reused and identity verified by session structure service"
                if root.state is TreeDirectoryState.REUSED
                else "root created and identity verified by session structure service"
            ),
        )
        if self._expectation.root_state is TreeDestinationRootState.PRESENT:
            expectation = replace(
                self._expectation,
                root_identity=root_identity,
                root_evidence=root_evidence,
                allow_extra_entries=True,
            )
        elif self._expectation.root_state is TreeDestinationRootState.ABSENT:
            expectation = self._expectation.with_root_present(
                root_identity, root_evidence
            )
        else:
            raise ValueError("root expectation is not initially usable")
        for item in result.directories:
            if item.relative_path == tree.root_relative_path.value:
                continue
            reused = item.state is TreeDirectoryState.REUSED
            expectation = expectation.with_directory(
                TreeExpectedDirectory(
                    relative_path=item.relative_path,
                    role=item.role,
                    identity=TreePhysicalIdentity(item.device, item.inode),
                    evidence=TreeEvidenceReference(
                        TreeEvidenceState.SESSION_VERIFIED,
                        detail=(
                            "directory reused and identity verified by "
                            "session structure service"
                            if reused else
                            "directory created and identity verified by "
                            "session structure service"
                        ),
                    ),
                    created_by_session=not reused,
                )
            )
        return expectation

    def _durable_confirm_file_deletion_locked(
        self,
        operation,
        unit_id: str,
        individual_intent_id: str,
    ) -> bool:
        if self._durable_service is None or self._durable_open is None:
            return True
        if not individual_intent_id:
            self._stop_execution_locked(
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                "deletion has no linked individual intent",
            )
            return False
        try:
            execution = self._durable_open.identity
            self._durable_service.journal.record_tree_file_deletion(
                execution.execution_id,
                execution.process_instance_id,
                execution.fencing_token,
                unit_id,
                individual_intent_id,
                destination_device=int(
                    operation.precondition.destination_device
                ),
                destination_inode=int(
                    operation.precondition.destination_inode
                ),
                destination_size=int(
                    operation.precondition.destination_size
                ),
                expected_hash=str(
                    operation.precondition.destination_hash or ""
                ),
                detail="deleted file physically verified absent by session",
            )
            return True
        except Exception as exc:
            reason = (
                "durable file deletion confirmation could not be persisted: "
                f"{type(exc).__name__}: {exc}"
            )
            self._stop_execution_locked(
                TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
                reason,
            )
            return False

    def _ensure_durable_execution_locked(self, tree: PlannedTreeOperation):
        if self._durable_service is None:
            return None
        if self._durable_open is not None:
            self._durable_service.validate(
                self._durable_open.identity.execution_id
            )
            return self._durable_open
        opened = self._durable_service.open_execution(
            tree,
            workspace_revision_id=self._workspace_revision_id,
        )
        self._durable_open = opened
        self._link_authority_locked(opened.identity.execution_id)
        return opened

    # -- unified durable authority -------------------------------------
    def _acquire_authority_locked(self, tree: PlannedTreeOperation) -> None:
        if self._authority is None:
            return
        from ...authority.service import TreeAuthorityGuard

        self._authority_guard = TreeAuthorityGuard.acquire(
            self._authority, tree
        )

    def _link_authority_locked(self, execution_id: str) -> None:
        if self._authority_guard is not None:
            self._authority_guard.link(execution_id)

    def _validate_authority_locked(self) -> None:
        if self._authority_guard is not None:
            self._authority_guard.validate()

    def _settle_authority_locked(
        self, *, uncertain: bool, reason: str
    ) -> None:
        if self._authority_guard is not None:
            self._authority_guard.close(
                uncertain=uncertain, reason=reason
            )

    def _settle_authority_from_result_locked(self, state) -> None:
        if (
            self._authority_guard is None
            or self._authority_guard.settled
        ):
            return
        if state is OperationExecutionState.SUCCEEDED:
            self._settle_authority_locked(
                uncertain=False,
                reason="tree completed under durable authority",
            )
            return
        if not self._has_any_effects():
            self._settle_authority_locked(
                uncertain=False,
                reason="tree produced no physical effects",
            )
            return
        self._settle_authority_locked(
            uncertain=True,
            reason=(
                "tree ended with physical effects without confirmed success; "
                "durable authority retained for recovery"
            ),
        )

    def _abort_start_locked(self, root_path: str, *, reason: str) -> None:
        self._settle_authority_locked(
            uncertain=False, reason="tree start aborted before effects"
        )
        self._reservations.release(root_path, self._owner)
        self._root_reserved = self._reservations.owner_covers(
            root_path, self._owner
        )
        self._status = TreeExecutionSessionStatus.FAILED
        self._last_error = reason

    def cancel(self) -> TreeExecutionSessionStatus:
        with self._lock:
            if self._status is TreeExecutionSessionStatus.CANCELLING:
                return self._status
            if self._status is not TreeExecutionSessionStatus.RUNNING:
                raise InvalidOperation("only a running session can be cancelled")
            self._status = TreeExecutionSessionStatus.CANCELLING
            return self._status

    def close(self) -> None:
        with self._lock:
            if (
                self._authority_guard is not None
                and not self._authority_guard.settled
            ):
                final = self._final_result
                self._settle_authority_from_result_locked(
                    final.state if final is not None else None
                )
            if self._status is TreeExecutionSessionStatus.CLOSED:
                return
            released = self._release_root_locked()
            if not released:
                reason = (
                    "tree root reservation release could not be confirmed"
                )
                if self._final_result is not None:
                    self._final_result = self._degraded_final_result(
                        self._final_result, reason
                    )
                if self._status in {
                    TreeExecutionSessionStatus.RUNNING,
                    TreeExecutionSessionStatus.CANCELLING,
                    TreeExecutionSessionStatus.CREATED,
                }:
                    self._status = (
                        TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
                    )
                self._last_error = reason
                return
            if self._status in {
                TreeExecutionSessionStatus.RUNNING,
                TreeExecutionSessionStatus.CANCELLING,
                TreeExecutionSessionStatus.CREATED,
            }:
                self._status = TreeExecutionSessionStatus.CLOSED

    def mark_failed(self, reason: str = "") -> None:
        self._finish(TreeExecutionSessionStatus.FAILED, reason)

    def mark_partial(self, reason: str = "") -> None:
        self._finish(TreeExecutionSessionStatus.PARTIAL, reason)

    def mark_reconciliation_required(self, reason: str = "") -> None:
        self._finish(TreeExecutionSessionStatus.RECONCILIATION_REQUIRED, reason)

    # -- internals -----------------------------------------------------
    def _finish(self, status: TreeExecutionSessionStatus, reason: str = "") -> None:
        with self._lock:
            if self._status not in {
                TreeExecutionSessionStatus.RUNNING,
                TreeExecutionSessionStatus.CANCELLING,
            }:
                raise InvalidOperation("session cannot finish from its current state")
            self._release_root_locked()
            self._status = status

    def _release_root_locked(self) -> bool:
        if not self._root_reserved:
            return True
        root_path = self._root_path(self.authorization)
        try:
            released = self._reservations.release(root_path, self._owner)
        except Exception:
            released = False
        try:
            still_covered = self._reservations.owner_covers(
                root_path, self._owner
            )
        except Exception:
            still_covered = True
        self._root_reserved = still_covered
        return bool(released and not still_covered)

    def _reload_validated_tree(self) -> PlannedTreeOperation:
        current = self._store.get_tree(self._tree.tree_id)
        if current.manifest_digest != self._tree.manifest_digest:
            raise StaleRevision("tree manifest changed during session")
        _validate_tree(
            current,
            expected_digest=self._tree.manifest_digest,
            expected_workspace_id=str(self._tree.workspace_id),
            expected_reference_id=str(self._tree.reference_id),
        )
        if current.authorization is None or not _authorization_matches(
            current, current.authorization
        ):
            raise StaleRevision("tree authorization changed during session")
        return current

    @staticmethod
    def _root_path(auth: TreeAuthorization) -> str:
        return os.path.join(
            auth.destination_root_path,
            *auth.root_relative_path.value.split("/"),
        )


def _structure_context(tree: PlannedTreeOperation) -> tuple:
    return (
        tree.tree_id,
        tree.workspace_id,
        tree.reference_id,
        tree.analysis_id,
        tree.direction,
        tree.root_relative_path,
        tree.source_root_id,
        tree.destination_root_id,
        tree.source_root_path,
        tree.destination_root_path,
        tree.master_capture_id,
        tree.reference_capture_id,
        tree.rules_revision_id,
    )


_TERMINAL_STATES = {
    TreeExecutionSessionStatus.CLOSED,
    TreeExecutionSessionStatus.FAILED,
    TreeExecutionSessionStatus.PARTIAL,
    TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
}


def _validate_tree(
    tree: PlannedTreeOperation,
    *,
    expected_digest: str = "",
    expected_workspace_id: str | None = None,
    expected_reference_id: str | None = None,
) -> None:
    if tree.state is not PlanState.AUTHORIZED or tree.authorization is None:
        raise Blocked("tree plan is not authorized")
    if expected_digest and expected_digest != tree.manifest_digest:
        raise StaleRevision("tree manifest digest changed")
    if expected_workspace_id is not None and expected_workspace_id != str(
        tree.workspace_id
    ):
        raise StaleRevision("tree workspace changed")
    if expected_reference_id is not None and expected_reference_id != str(
        tree.reference_id
    ):
        raise StaleRevision("tree reference changed")
    if not _authorization_matches(tree, tree.authorization):
        raise StaleRevision("tree authorization does not match manifest")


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
