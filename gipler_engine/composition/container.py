from __future__ import annotations
import os
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum

from ..application.analysis.capture import InventoryCaptureService
from ..application.analysis.comparison import ComparisonService
from ..application.analysis.membership import MembershipService
from ..application.coordination import WorkspaceOperationLeases
from ..application.facade import EngineFacadeService
from ..application.operations.authorization import OperationAuthorizationService
from ..application.operations.execution import OperationExecutionService
from ..application.operations.planning import OperationPlanStore, OperationPlanningService
from ..application.operations.reconciliation import ReconciliationDiagnosticService
from ..application.operations.recovery import OperationRecoveryService
from ..application.operations.recovery_execution import RecoveryActionExecutor
from ..application.operations.recovery_planning import RecoveryActionPlanner
from ..application.operations.revalidation import OperationRevalidationService
from ..application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from ..application.operations.tree_revalidation import TreeRevalidationService
from ..application.operations.tree_session_revalidation import (
    TreeSessionRevalidationService,
)
from ..application.operations.tree_structure import TreeStructureCreationService
from ..application.operations.tree_file_bridge import TreeFileExecutionBridge
from ..application.operations.tree_durable import DurableTreeExecutionService
from ..application.psr.acceptance import ReferenceSnapshotAcceptanceService
from ..application.psr.comparison import PsrComparisonService
from ..application.psr.coordinator import ReferenceSnapshotAcceptanceCoordinator
from ..application.psr.mapping import (
    MANIFEST_FORMAT_VERSION,
    snapshot_manifest_digest,
    snapshot_manifest_digest_v1,
)
from ..application.psr.queries import ReferenceSnapshotQueryService
from ..application.readmodels.assembler import ReadModelAssembler
from ..application.sync_operations import SynchronousOperationRegistry
from ..application.workspace.service import WorkspaceService
from ..contracts.results import ShutdownReport
from ..infrastructure.cache.technical_cache import InMemoryTechnicalCache
from ..infrastructure.filesystem.hasher import LocalContentHasher
from ..infrastructure.filesystem.inventory_reader import LocalInventoryReader
from ..infrastructure.filesystem.reconciliation_observer import LocalReconciliationObserver
from ..infrastructure.git.command_cli import GitCommandExecutorCli
from ..infrastructure.git.observer_cli import GitObserverCli
from ..infrastructure.persistence.evidence_reader import SqliteEvidenceSnapshotReader
from ..infrastructure.persistence.evidence_store import SqliteOperationEvidenceStore
from ..infrastructure.persistence.destination_lock import LocalDestinationFileLocker
from ..infrastructure.persistence.identity_store import (
    SqliteIdentityStore,
    identity_database_path,
)
from ..infrastructure.persistence.psr_store import SqliteReferenceSnapshotStore
from ..infrastructure.persistence.rule_store import FileMembershipRuleRepository
from ..infrastructure.persistence.workspace_store import FileWorkspaceRepository
from ..infrastructure.publishing.directory_creator import SafeDirectoryCreator
from ..infrastructure.publishing.file_deleter import LocalSafeFileDeleter
from ..infrastructure.publishing.safe_publisher import LocalSafePublisher
from ..infrastructure.publishing.temp_artifacts import LocalTemporaryArtifactManager
from ..identity import IdentitySubsystem
from ..infrastructure.runtime.clock import SystemClock
from ..infrastructure.runtime.event_bus import InProcessEventPublisher
from ..infrastructure.runtime.psr_task_executor import PsrTaskExecutor
from ..infrastructure.runtime.task_executor import ThreadTaskExecutor

class EngineLifecycleState(StrEnum):
    INITIALIZED = "INITIALIZED"
    RUNNING = "RUNNING"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    SHUTDOWN_PENDING = "SHUTDOWN_PENDING"
    SHUTDOWN_COMPLETE = "SHUTDOWN_COMPLETE"


@dataclass
class EngineContainer:
    facade: EngineFacadeService
    inventory: LocalInventoryReader
    inventory_capture: InventoryCaptureService
    membership: MembershipService | None
    planning: OperationPlanningService
    authorization: OperationAuthorizationService
    execution: OperationExecutionService
    revalidation: OperationRevalidationService
    tree_authorization: TreeOperationAuthorizationService
    tree_revalidation: TreeRevalidationService
    tree_session_revalidation: TreeSessionRevalidationService
    tree_structure: TreeStructureCreationService
    tree_file_bridge: TreeFileExecutionBridge
    tree_durable: DurableTreeExecutionService
    reconciliation: ReconciliationDiagnosticService
    recovery: OperationRecoveryService
    recovery_planner: RecoveryActionPlanner
    recovery_executor: RecoveryActionExecutor
    hasher: LocalContentHasher
    git_observer: GitObserverCli
    git_commands: GitCommandExecutorCli
    workspace_store: FileWorkspaceRepository
    evidence_store: SqliteOperationEvidenceStore
    psr_store: SqliteReferenceSnapshotStore
    psr_acceptance: ReferenceSnapshotAcceptanceService
    psr_queries: ReferenceSnapshotQueryService
    psr_comparison: PsrComparisonService
    psr_leases: WorkspaceOperationLeases
    psr_executor: PsrTaskExecutor
    psr_acceptance_coordinator: ReferenceSnapshotAcceptanceCoordinator
    sync_operations: SynchronousOperationRegistry
    safe_publisher: LocalSafePublisher
    artifacts: LocalTemporaryArtifactManager
    executor: ThreadTaskExecutor
    clock: SystemClock
    events: InProcessEventPublisher
    cache: InMemoryTechnicalCache
    authority: object | None = None
    authority_config: object | None = None
    authority_runtime: object | None = None
    identity: object | None = None
    _state: EngineLifecycleState = field(
        init=False, default=EngineLifecycleState.INITIALIZED
    )
    _state_lock: threading.RLock = field(
        init=False, default_factory=threading.RLock
    )
    _shutdown_lock: threading.Lock = field(
        init=False, default_factory=threading.Lock
    )

    def __post_init__(self) -> None:
        self.facade.set_shutdown_handler(self.shutdown)

    @property
    def state(self) -> EngineLifecycleState:
        with self._state_lock:
            return self._state

    def mark_running(self) -> None:
        with self._state_lock:
            if self._state is EngineLifecycleState.INITIALIZED:
                self._state = EngineLifecycleState.RUNNING

    def shutdown(self, timeout_seconds: float = 10.0) -> ShutdownReport:
        with self._shutdown_lock:
            with self._state_lock:
                if self._state is EngineLifecycleState.SHUTDOWN_COMPLETE:
                    return ShutdownReport(clean=True)
                self._state = EngineLifecycleState.SHUTTING_DOWN
            deadline = time.monotonic() + max(0.0, float(timeout_seconds))
            errors: list[str] = []

            try:
                self.sync_operations.close_admissions()
            except Exception as exc:
                errors.append(f"sync operations: {type(exc).__name__}: {exc}")
            try:
                self.facade.begin_shutdown()
            except Exception as exc:
                errors.append(f"facade: {type(exc).__name__}: {exc}")
            try:
                self.psr_leases.close_admissions()
            except Exception as exc:
                errors.append(f"leases: {type(exc).__name__}: {exc}")
            try:
                self.psr_acceptance_coordinator.begin_shutdown()
            except Exception as exc:
                errors.append(f"psr coordinator: {type(exc).__name__}: {exc}")

            remaining = max(0.0, deadline - time.monotonic())
            try:
                psr_report = self.psr_executor.close(timeout=remaining)
            except Exception as exc:
                psr_report = ShutdownReport(
                    clean=False,
                    message=f"psr executor: {type(exc).__name__}: {exc}",
                )
                errors.append(psr_report.message)

            remaining = max(0.0, deadline - time.monotonic())
            try:
                general_report = self.executor.shutdown(
                    cancel=True, timeout=remaining
                )
            except Exception as exc:
                general_report = ShutdownReport(
                    clean=False,
                    message=f"general executor: {type(exc).__name__}: {exc}",
                )
                errors.append(general_report.message)

            try:
                coordinator_pending = self.psr_acceptance_coordinator.pending_ids()
            except Exception as exc:
                coordinator_pending = ()
                errors.append(
                    f"psr coordinator pending: {type(exc).__name__}: {exc}"
                )
            remaining = max(0.0, deadline - time.monotonic())
            try:
                sync_wait = self.sync_operations.wait_for_idle(remaining)
            except Exception as exc:
                sync_wait = None
                errors.append(
                    f"sync operations wait: {type(exc).__name__}: {exc}"
                )
            sync_pending = (
                sync_wait.pending_ids if sync_wait is not None else ()
            )
            pending = tuple(dict.fromkeys(
                (*psr_report.pending_tasks,
                 *general_report.pending_tasks,
                 *coordinator_pending,
                 *sync_pending)
            ))
            if (
                pending
                or not psr_report.clean
                or not general_report.clean
                or sync_wait is None
                or not sync_wait.idle
            ):
                with self._state_lock:
                    self._state = EngineLifecycleState.SHUTDOWN_PENDING
                message = "; ".join(
                    item for item in (
                        psr_report.message,
                        general_report.message,
                        *errors,
                    ) if item
                ) or "shutdown pending"
                return ShutdownReport(
                    clean=False,
                    pending_tasks=pending,
                    message=message,
                )

            try:
                self.facade.finalize_shutdown_file_executions(
                    "engine shutdown after executor stop"
                )
            except Exception as exc:
                errors.append(f"file execution shutdown: {type(exc).__name__}: {exc}")
            try:
                self.tree_durable.close()
            except Exception as exc:
                errors.append(f"tree durable: {type(exc).__name__}: {exc}")
            try:
                self.psr_store.close()
                self.evidence_store.close()
            except Exception as exc:
                errors.append(f"store close: {type(exc).__name__}: {exc}")
                with self._state_lock:
                    self._state = EngineLifecycleState.SHUTDOWN_PENDING
                return ShutdownReport(
                    clean=False,
                    message="; ".join(errors),
                )
            # Close the durable authority database after executors stopped and
            # the journal was finalized. Active leases stay durable; closing the
            # connection never releases authority.
            try:
                authority = self.authority
                if authority is not None:
                    store = getattr(authority, "store", None)
                    if store is not None:
                        store.close()
            except Exception as exc:
                errors.append(
                    f"authority close: {type(exc).__name__}: {exc}"
                )
            try:
                runtime = self.authority_runtime
                if runtime is not None:
                    runtime.close()
            except Exception as exc:
                errors.append(
                    f"authority runtime close: {type(exc).__name__}: {exc}"
                )
            try:
                identity = self.identity
                if identity is not None:
                    close = getattr(identity, "close", None)
                    if callable(close):
                        close()
            except Exception as exc:
                errors.append(
                    f"identity close: {type(exc).__name__}: {exc}"
                )

            with self._state_lock:
                self._state = EngineLifecycleState.SHUTDOWN_COMPLETE
            message = "; ".join(errors)
            return ShutdownReport(clean=True, message=message)


def build_engine(
    config_root: str = "",
    evidence_path: str = "",
    workspace_id: str = "",
    psr_path: str = "",
    authority_path: str = "",
) -> EngineContainer:
    """Composition root. Membership is wired only for an explicit workspace."""
    workspace_store = FileWorkspaceRepository(config_root)
    psr_leases = WorkspaceOperationLeases()
    sync_operations = SynchronousOperationRegistry()
    workspace_service = WorkspaceService(
        workspace_store,
        leases=psr_leases,
        sync_operations=sync_operations,
    )
    hasher = LocalContentHasher()
    clock = SystemClock()
    inventory = LocalInventoryReader(hasher=hasher, clock=clock)
    rule_store = FileMembershipRuleRepository(workspace_store, workspace_id)
    membership = (
        MembershipService(rule_store, workspace_id)
        if workspace_id else None
    )
    inventory_capture = InventoryCaptureService(inventory)
    if psr_path:
        effective_psr_path = psr_path
    elif config_root:
        effective_psr_path = os.path.join(
            config_root, "reference_state.sqlite3"
        )
    else:
        raise ValueError(
            "PSR SQLite storage requires an explicit psr_path or config_root"
        )
    psr_store = SqliteReferenceSnapshotStore(
        effective_psr_path,
        snapshot_manifest_digest,
        digest_versions={1: snapshot_manifest_digest_v1},
        current_manifest_version=MANIFEST_FORMAT_VERSION,
    )
    psr_acceptance = ReferenceSnapshotAcceptanceService(
        workspace_service, inventory_capture, psr_store, clock
    )
    psr_queries = ReferenceSnapshotQueryService(
        psr_store, sync_operations
    )
    psr_executor = PsrTaskExecutor()
    psr_acceptance_coordinator = ReferenceSnapshotAcceptanceCoordinator(
        workspace_service,
        psr_acceptance,
        psr_executor,
        psr_leases,
    )
    comparison_service = ComparisonService()
    psr_comparison = PsrComparisonService(comparison_service)
    executor = ThreadTaskExecutor()
    plan_store = OperationPlanStore()
    planning = OperationPlanningService(plan_store, clock)
    authorization = OperationAuthorizationService(plan_store, clock)
    evidence_store = SqliteOperationEvidenceStore(evidence_path)
    from ..authority.config import resolve_authority_config

    authority_config = resolve_authority_config(
        config_root=config_root,
        explicit_path=authority_path,
    )
    authority = None
    authority_runtime = None
    if authority_config.enabled:
        from ..authority import (
            AuthorityLockManager,
            AuthorityService,
            AuthorityStore,
        )
        from ..authority.runtime import register_runtime_instance
        authority_store = AuthorityStore(
            authority_config.database_path,
            namespace_id=authority_config.namespace_id,
        )
        authority_locks = AuthorityLockManager(
            authority_config.lock_directory
        )
        authority = AuthorityService(
            authority_store,
            authority_locks,
            process_instance_id=f"engine-{os.getpid()}",
            process_id=os.getpid(),
        )
        try:
            authority_runtime = register_runtime_instance(
                config_root,
                database_path=authority_config.database_path,
                lock_directory=authority_config.lock_directory,
                instance_id=(
                    f"engine-{os.getpid()}-{os.urandom(4).hex()}"
                ),
            )
        except BaseException:
            authority_store.close()
            raise
    safe_publisher = LocalSafePublisher()
    revalidation = OperationRevalidationService(hasher=hasher)
    tree_authorization = TreeOperationAuthorizationService(plan_store, clock)
    tree_revalidation = TreeRevalidationService(plan_store, inventory_capture)
    tree_session_revalidation = TreeSessionRevalidationService(tree_revalidation)
    directory_creator = SafeDirectoryCreator()
    execution = OperationExecutionService(
        safe_publisher, evidence_store, revalidation, executor,
        plans=plan_store, clock=clock, directory_creator=directory_creator,
        authority_required=authority is not None,
        membership_applier=workspace_service.apply_membership_decisions,
    )
    execution.file_executor.deleter = LocalSafeFileDeleter()
    tree_structure = TreeStructureCreationService(
        directory_creator, execution.reservations
    )
    tree_file_bridge = TreeFileExecutionBridge(
        plan_store, execution.file_executor, tree_revalidation
    )
    lock_base = config_root or os.path.dirname(os.path.abspath(
        effective_psr_path or evidence_path or os.getcwd()
    ))
    tree_durable = DurableTreeExecutionService(
        evidence_store,
        LocalDestinationFileLocker(
            os.path.join(lock_base, "tree-destination-locks")
        ),
    )
    journal_reader = SqliteEvidenceSnapshotReader(evidence_path)
    reconciliation = ReconciliationDiagnosticService(
        journal_reader,
        LocalReconciliationObserver(),
    )
    recovery = OperationRecoveryService(
        journal_reader, reconciliation, workspace_store
    )
    recovery_planner = RecoveryActionPlanner(recovery)
    recovery_executor = RecoveryActionExecutor(
        recovery_planner, recovery, evidence_store, safe_publisher,
        authority=authority,
    )
    identity = IdentitySubsystem()
    if workspace_id and config_root:
        identity = IdentitySubsystem(
            SqliteIdentityStore(
                identity_database_path(config_root, workspace_id)
            )
        )
    container = EngineContainer(
        facade=EngineFacadeService(
            workspace_service,
            inventory_capture,
            membership,
            comparison_service,
            ReadModelAssembler(),
            executor,
            planning=planning,
            authorization=authorization,
            execution=execution,
            reconciliation=reconciliation,
            recovery=recovery,
            recovery_planner=recovery_planner,
            recovery_executor=recovery_executor,
            snapshot_acceptance=psr_acceptance,
            snapshot_queries=psr_queries,
            snapshot_repository=psr_store,
            psr_comparison=psr_comparison,
            acceptance_coordinator=psr_acceptance_coordinator,
            sync_operations=sync_operations,
            tree_authorization=tree_authorization,
            tree_revalidation=tree_revalidation,
            tree_session_revalidation=tree_session_revalidation,
            tree_structure=tree_structure,
            tree_file_bridge=tree_file_bridge,
            tree_durable=tree_durable,
            tree_reservations=execution.reservations,
            authority=authority,
            authority_config=authority_config,
        ),
        inventory=inventory,
        inventory_capture=inventory_capture,
        membership=membership,
        planning=planning,
        authorization=authorization,
        execution=execution,
        revalidation=revalidation,
        tree_authorization=tree_authorization,
        tree_revalidation=tree_revalidation,
        tree_session_revalidation=tree_session_revalidation,
        tree_structure=tree_structure,
        tree_file_bridge=tree_file_bridge,
        tree_durable=tree_durable,
        reconciliation=reconciliation,
        recovery=recovery,
        recovery_planner=recovery_planner,
        recovery_executor=recovery_executor,
        hasher=hasher,
        git_observer=GitObserverCli(),
        git_commands=GitCommandExecutorCli(),
        workspace_store=workspace_store,
        evidence_store=evidence_store,
        psr_store=psr_store,
        psr_acceptance=psr_acceptance,
        psr_queries=psr_queries,
        psr_comparison=psr_comparison,
        psr_leases=psr_leases,
        psr_executor=psr_executor,
        psr_acceptance_coordinator=psr_acceptance_coordinator,
        sync_operations=sync_operations,
        safe_publisher=safe_publisher,
        artifacts=LocalTemporaryArtifactManager(),
        executor=executor,
        clock=clock,
        events=InProcessEventPublisher(),
        cache=InMemoryTechnicalCache(),
        authority=authority,
        authority_config=authority_config,
        authority_runtime=authority_runtime,
        identity=identity,
    )
    try:
        container.mark_running()
    except BaseException:
        if authority_runtime is not None:
            authority_runtime.close()
        raise
    return container
