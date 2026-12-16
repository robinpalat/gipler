from __future__ import annotations

import logging
import os
import threading
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from ..contracts.commands import (
    AcceptReferenceSnapshot, AddReference, AuthorizeOperation, AuthorizePlan,
    AuthorizeTreeOperation, CancelTreeOperation, CreateWorkspace,
    DeleteWorkspace, ExecuteRecoveryAction, OpenWorkspace, PreparePlan,
    PrepareTreePlan, RejectOperation, RemoveReference, RestoreReference,
    RetireReference, SetOperationAction, StartAnalysis, StartOperation,
    StartTreeOperation,
    UpdateMembershipRules, UpdateReference, UpdateReferenceScope,
    UpdateWorkspace,
)
from ..contracts.dto import (
    CaptureRequest,
    FileExecutionRecordDTO,
    ReferenceSnapshotDTO,
)
from ..contracts.errors import (
    Blocked,
    Conflict,
    EngineError,
    NotFound,
    StaleRevision,
    Unavailable,
    ValidationError,
)
from ..contracts.handles import (
    AnalysisHandle,
    OperationHandle,
    ReferenceSnapshotAcceptanceHandle,
    TreeOperationHandle,
)
from ..contracts.ports.execution import TaskExecutor
from ..contracts.ports.psr import ReferenceSnapshotRepository
from ..contracts.queries import (
    ComparisonQuery,
    EntryQuery,
    FindingQuery,
    ReconciliationDiagnosisQuery,
    PsrComparisonQuery,
    RecoveryIncidentQuery,
    ReferenceSnapshotQuery,
    RelevantQuery,
)
from ..contracts.read_models import (
    AnalysisResultView, AnalysisStatusView, ComparisonView, EntryPage,
    ExecutionRecoveryAssessment,
    FindingPage, OperationAuthorizationView, OperationExecutionView,
    OperationPlanView, OperationPreviewView, OperationResultView,
    OperationStatusView, PlannedOperationView, ReconciliationDiagnosisView,
    RecoveryActionPlanView, RecoveryActionResultView, RecoveryIncidentPage,
    PsrComparisonView, RecoveryIncidentView, RecoveryReport,
    ReferenceSnapshotAcceptanceResultView,
    TreeDirectoryResultView, TreeElementView, TreeFileResultView,
    TreeOperationResultView, TreeOperationStatusView, TreePlanView,
    ReferenceSnapshotAcceptanceStatusView,
    ReferenceSnapshotAcceptanceView, ReferenceSnapshotStateView,
    ReferenceAdminEntriesView, ReferenceAdminEntryView,
    ReferenceScopeInitializationView, SnapshotExclusionProposalView,
    ReferenceSnapshotView, RelevantPage, WorkspaceConfigView,
    WorkspaceDeletionResult, WorkspaceSummary,
)
from ..contracts.results import (
    CancelResult, Freshness, ItemResultStatus, OperationState, ScopeState,
    ShutdownReport, SnapshotState, TaskState, Validity,
)
from ..domain.analysis.captures import CaptureStatus
from ..domain.comparison.results import ComparisonResult
from ..domain.operations.execution import (
    OperationExecutionReport, OperationExecutionState,
)
from ..domain.operations.tree import PlannedTreeOperation, TreeEligibility
from ..domain.workspace.entities import ReferenceScope
from ..domain.workspace.values import ScopeInitializationState
from ..domain.shared.paths import RelativePath
from ..domain.operations.tree_execution import TreeExecutionResult
from ..domain.operations.tree_revalidation import TreeRevalidationResult
from ..domain.operations.plan import (
    OperationAuthorizationState,
    OperationDirection,
    OperationKind,
    OperationPlan,
    PlanState,
)
from ..domain.psr import ReferenceSnapshot
from .analysis.capture import InventoryCaptureService
from .analysis.comparison import ComparisonService
from .analysis.membership import EffectiveInventory
from .analysis.scope import ScopeProjection, project_reference_scope
from .scope.initialization import build_reference_scope_initialization
from .analysis.structural_directories import structural_directory_proposals
from .operations.authorization import OperationAuthorizationService
from .operations.execution import OperationExecutionService
from .operations.planning import OperationPlanningService
from .operations.reconciliation import ReconciliationDiagnosticService
from .operations.recovery import OperationRecoveryService
from .operations.recovery_execution import RecoveryActionExecutor
from .operations.recovery_planning import RecoveryActionPlanner
from .operations.tree_authorization import TreeOperationAuthorizationService
from .operations.tree_durable import DurableTreeExecutionService
from .operations.tree_execution_session import TreeExecutionSession
from .operations.tree_file_bridge import TreeFileExecutionBridge
from .operations.tree_revalidation import TreeRevalidationService
from .operations.tree_session_revalidation import TreeSessionRevalidationService
from .operations.tree_structure import TreeStructureCreationService
from .psr.acceptance import ReferenceSnapshotAcceptanceService
from .psr.comparison import PsrComparisonService
from .psr.coordinator import ReferenceSnapshotAcceptanceCoordinator
from .psr.mapping import snapshot_from_dto
from .psr.projection import project_comparison_inputs
from .psr.exclusion import build_snapshot_exclusion_proposal
from .psr.queries import ReferenceSnapshotQueryService
from .psr.readmodels import psr_comparison_unavailable_view, psr_comparison_view
from .psr.temporal import PsrTemporalService
from .readmodels.assembler import ReadModelAssembler
from .sync_operations import SynchronousOperationRegistry
from .workspace.service import WorkspaceService


class _CancellationFlag:
    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RuntimeError("analysis cancelled")


@dataclass
class _AnalysisSession:
    workspace_id: str
    reference_id: str
    revision_id: str
    state: TaskState = TaskState.QUEUED
    message: str = ""
    result: AnalysisResultView | None = None
    comparisons: tuple[ComparisonView, ...] = ()
    domain_comparisons: tuple[ComparisonResult, ...] = ()
    effective: EffectiveInventory | None = None
    psr_comparison: PsrComparisonView | None = None
    scope: ScopeProjection | None = None
    token: _CancellationFlag = field(default_factory=_CancellationFlag)


@dataclass(frozen=True)
class _PsrSnapshotContext:
    snapshot: ReferenceSnapshot | None = None
    snapshot_id: str = ""
    status: str = "NOT_EVALUATED"
    causes: tuple[str, ...] = ()


@dataclass
class _OperationRun:
    execution_id: str
    owner_id: str
    plan_id: str
    workspace_id: str
    reference_id: str
    token: _CancellationFlag = field(default_factory=_CancellationFlag)
    report: OperationExecutionReport | None = None
    message: str = ""
    failed: bool = False
    persistence_error: str = ""
    persistence_error_history: str = ""


_BLOCKING_FILE_EXECUTION_STATES = frozenset({
    "ACTIVE", "CANCELLING", "UNKNOWN", "INTERRUPTED",
})
# Únicos estados con takeover posible: el propietario debe estar muerto.
_RECOVERABLE_FILE_EXECUTION_STATES = frozenset({"ACTIVE", "CANCELLING"})
# Sistemas de archivos en red: el PID del propietario no sería verificable.
_NETWORK_FILESYSTEMS = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs", "9p",
    "ceph", "glusterfs", "afs", "davfs", "fuse.davfs2", "lustre",
})


def _journal_filesystem_type(database_path: str) -> str:
    """Tipo de sistema de archivos del journal ("" si no puede saberse)."""
    if not database_path or database_path == ":memory:":
        return ""
    try:
        path = os.path.realpath(database_path)
        with open("/proc/mounts", encoding="utf-8") as handle:
            best_mount = ""
            filesystem = ""
            for line in handle:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount = parts[1].replace("\\040", " ")
                if path == mount or path.startswith(mount.rstrip("/") + "/"):
                    if len(mount) >= len(best_mount):
                        best_mount = mount
                        filesystem = parts[2]
            return filesystem
    except OSError:
        return ""


def _process_liveness(pid: int):
    """True vivo, False muerto, None no verificable. Sin timeouts."""
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Existe pero no se puede inspeccionar: se asume vivo.
        return True
    except OSError:
        return None
    return True


@dataclass
class _TreeOperationRun:
    tree_id: str
    workspace_id: str
    reference_id: str
    workspace_revision_id: str = ""
    token: _CancellationFlag = field(default_factory=_CancellationFlag)
    session: TreeExecutionSession | None = None
    state: TaskState = TaskState.QUEUED
    progress: float = 0.0
    message: str = ""
    result: TreeExecutionResult | None = None
    revalidation: TreeRevalidationResult | None = None
    failed: bool = False


class EngineFacadeService:
    """Application facade for workspace, analysis comparison and read models."""

    def __init__(
        self,
        workspace_service: WorkspaceService | None = None,
        inventory_capture: InventoryCaptureService | None = None,
        membership: MembershipService | None = None,
        comparison: ComparisonService | None = None,
        assembler: ReadModelAssembler | None = None,
        executor: TaskExecutor | None = None,
        planning: OperationPlanningService | None = None,
        authorization: OperationAuthorizationService | None = None,
        execution: OperationExecutionService | None = None,
        reconciliation: ReconciliationDiagnosticService | None = None,
        recovery: OperationRecoveryService | None = None,
        recovery_planner: RecoveryActionPlanner | None = None,
        recovery_executor: RecoveryActionExecutor | None = None,
        snapshot_acceptance: ReferenceSnapshotAcceptanceService | None = None,
        snapshot_queries: ReferenceSnapshotQueryService | None = None,
        snapshot_repository: ReferenceSnapshotRepository | None = None,
        psr_comparison: PsrComparisonService | None = None,
        psr_temporal: PsrTemporalService | None = None,
        acceptance_coordinator: ReferenceSnapshotAcceptanceCoordinator | None = None,
        sync_operations: SynchronousOperationRegistry | None = None,
        tree_authorization: TreeOperationAuthorizationService | None = None,
        tree_revalidation: TreeRevalidationService | None = None,
        tree_session_revalidation: TreeSessionRevalidationService | None = None,
        tree_structure: TreeStructureCreationService | None = None,
        tree_file_bridge: TreeFileExecutionBridge | None = None,
        tree_durable: DurableTreeExecutionService | None = None,
        tree_reservations=None,
        authority=None,
        authority_config=None,
    ) -> None:
        self.workspace_service = workspace_service
        self.inventory_capture = inventory_capture
        self.membership = membership
        self.comparison = comparison or ComparisonService()
        self.assembler = assembler or ReadModelAssembler()
        self.executor = executor
        self.planning = planning
        self.authorization = authorization or (
            OperationAuthorizationService(planning.store)
            if planning is not None else None
        )
        self.execution = execution
        self.reconciliation = reconciliation
        self.recovery = recovery
        self.recovery_planner = recovery_planner
        self.recovery_executor = recovery_executor
        self.snapshot_acceptance = snapshot_acceptance
        self.snapshot_queries = snapshot_queries
        self.snapshot_repository = snapshot_repository
        self.psr_comparison = psr_comparison
        self.psr_temporal = psr_temporal or PsrTemporalService()
        self.acceptance_coordinator = acceptance_coordinator
        self.sync_operations = sync_operations
        self.tree_authorization = tree_authorization
        self.tree_revalidation = tree_revalidation
        self.tree_session_revalidation = tree_session_revalidation
        self.tree_structure = tree_structure
        self.tree_file_bridge = tree_file_bridge
        self.tree_durable = tree_durable
        self.tree_reservations = tree_reservations
        self.authority = authority
        self.authority_config = authority_config
        self._sessions: dict[str, _AnalysisSession] = {}
        self._operation_runs: dict[str, _OperationRun] = {}
        self._tree_runs: dict[str, _TreeOperationRun] = {}
        self._operation_lock = threading.RLock()
        self._tree_lock = threading.RLock()
        self._execution_owner_id: str | None = None
        self._latest: dict[tuple[str, str], str] = {}
        self._lock = threading.RLock()
        self._accepting = True
        self._shutdown_handler: Callable[[float], ShutdownReport] | None = None

    def set_shutdown_handler(
        self, handler: Callable[[float], ShutdownReport]
    ) -> None:
        self._shutdown_handler = handler

    def begin_shutdown(self) -> None:
        with self._lock:
            self._accepting = False

    def _ensure_accepting(self) -> None:
        with self._lock:
            if not self._accepting:
                raise Unavailable("engine is shutting down")

    @contextmanager
    def _sync_operation(self, label: str):
        if self.sync_operations is None:
            yield
            return
        handle = self.sync_operations.begin_operation(label)
        try:
            yield
        finally:
            self.sync_operations.end_operation(handle)

    def _workspace(self) -> WorkspaceService:
        if self.workspace_service is None:
            raise NotImplementedError("workspace service is not configured")
        return self.workspace_service

    def create_workspace(self, command: CreateWorkspace) -> WorkspaceConfigView:
        self._ensure_accepting()
        return self._workspace().create_workspace(command)

    def list_workspaces(self) -> tuple[WorkspaceSummary, ...]:
        return self._workspace().list_workspaces()

    def delete_workspace(self, command: DeleteWorkspace) -> WorkspaceDeletionResult:
        self._ensure_accepting()
        result = self._workspace().delete_workspace(command)
        self._invalidate_plans(result.workspace_id)
        return result

    def open_workspace(self, command: OpenWorkspace) -> WorkspaceConfigView:
        return self._workspace().open_workspace(command)

    def update_workspace(self, command: UpdateWorkspace) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().update_workspace(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def add_reference(self, command: AddReference) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().add_reference(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def update_reference(self, command: UpdateReference) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().update_reference(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def remove_reference(self, command: RemoveReference) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().remove_reference(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def retire_reference(self, command: RetireReference) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().retire_reference(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def restore_reference(self, command: RestoreReference) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().restore_reference(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def update_membership_rules(self, command: UpdateMembershipRules) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().update_membership_rules(command)
        self._invalidate_plans(view.workspace_id)
        return view

    def update_reference_scope(
        self, command: UpdateReferenceScope
    ) -> WorkspaceConfigView:
        self._ensure_accepting()
        view = self._workspace().update_reference_scope(command)
        self._invalidate_plans(view.workspace_id, command.reference_id)
        return view

    # -- PSR -----------------------------------------------------------
    def accept_reference_snapshot(
        self, command: AcceptReferenceSnapshot
    ) -> ReferenceSnapshotAcceptanceView:
        """Legacy synchronous acceptance; scheduled for deprecation.

        The GUI must migrate to the asynchronous handle-based API.
        """
        self._ensure_accepting()
        if self.acceptance_coordinator is None:
            raise NotImplementedError("PSR acceptance is not configured")
        return self.acceptance_coordinator.accept_sync(command)

    def accept_staged_reference_snapshot(
        self,
        snapshot: ReferenceSnapshotDTO,
        expected_workspace_revision: str = "",
    ) -> ReferenceSnapshotAcceptanceView:
        self._ensure_accepting()
        if self.snapshot_acceptance is None:
            raise NotImplementedError("snapshot acceptance is not configured")
        return self.snapshot_acceptance.accept_staged(
            snapshot, expected_workspace_revision
        )

    def start_reference_snapshot_acceptance(
        self, command: AcceptReferenceSnapshot
    ) -> ReferenceSnapshotAcceptanceHandle:
        self._ensure_accepting()
        if self.acceptance_coordinator is None:
            raise NotImplementedError(
                "asynchronous PSR acceptance is not configured"
            )
        return self.acceptance_coordinator.start(command)

    def get_reference_snapshot_acceptance_status(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> ReferenceSnapshotAcceptanceStatusView:
        if self.acceptance_coordinator is None:
            raise NotImplementedError(
                "asynchronous PSR acceptance is not configured"
            )
        return self.acceptance_coordinator.status(handle)

    def get_reference_snapshot_acceptance_result(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> ReferenceSnapshotAcceptanceResultView:
        if self.acceptance_coordinator is None:
            raise NotImplementedError(
                "asynchronous PSR acceptance is not configured"
            )
        return self.acceptance_coordinator.result(handle)

    def cancel_reference_snapshot_acceptance(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> CancelResult:
        if self.acceptance_coordinator is None:
            raise NotImplementedError(
                "asynchronous PSR acceptance is not configured"
            )
        return self.acceptance_coordinator.cancel(handle)

    def get_reference_snapshot_state(
        self, query: ReferenceSnapshotQuery
    ) -> ReferenceSnapshotStateView:
        if self.snapshot_queries is None:
            raise NotImplementedError("PSR queries are not configured")
        return self.snapshot_queries.state(query)

    def get_reference_snapshot(
        self, query: ReferenceSnapshotQuery
    ) -> ReferenceSnapshotView | None:
        if self.snapshot_queries is None:
            raise NotImplementedError("PSR queries are not configured")
        return self.snapshot_queries.active(query)

    def get_previous_reference_snapshot(
        self, query: ReferenceSnapshotQuery
    ) -> ReferenceSnapshotView | None:
        if self.snapshot_queries is None:
            raise NotImplementedError("PSR queries are not configured")
        return self.snapshot_queries.previous(query)

    def get_psr_comparison(self, query: PsrComparisonQuery) -> PsrComparisonView:
        session = self._session(query.analysis_id)
        if session.reference_id != query.reference_id:
            raise NotFound(
                "analysis does not belong to requested reference: "
                f"{query.reference_id}"
            )
        if session.psr_comparison is None:
            raise ValidationError(
                f"PSR comparison result is not ready: {query.analysis_id}"
            )
        return session.psr_comparison

    # -- analysis ------------------------------------------------------
    def start_analysis(self, command: StartAnalysis) -> AnalysisHandle:
        self._ensure_accepting()
        if self.inventory_capture is None or self.membership is None:
            raise NotImplementedError("analysis dependencies are not configured")
        if str(self.membership.workspace_id) != str(command.workspace_id):
            raise ValidationError("membership service belongs to another workspace")

        workspace = self._workspace().open_workspace(OpenWorkspace(command.workspace_id))
        references = {item.reference_id: item for item in workspace.references}
        selected = tuple(command.reference_ids) or tuple(references)
        if not selected:
            raise ValidationError("analysis requires at least one reference")
        if len(selected) != 1:
            raise ValidationError(
                "StartAnalysis supports exactly one reference per analysis handle"
            )
        reference_id = selected[0]
        reference = references.get(reference_id)
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        if self.planning is not None:
            self.planning.invalidate_for_workspace(
                command.workspace_id, reference_id,
                reason="new analysis supersedes previous plan context",
            )

        analysis_id = f"analysis-{uuid.uuid4().hex}"
        session = _AnalysisSession(
            workspace_id=command.workspace_id,
            reference_id=reference_id,
            revision_id=workspace.revision_id,
        )
        with self._lock:
            self._sessions[analysis_id] = session
            self._latest[(command.workspace_id, reference_id)] = analysis_id

        def run(token: object) -> None:
            self._run_analysis(analysis_id, workspace, reference_id, token)

        if self.executor is not None:
            self.executor.submit(run, session.token)
        else:
            self._run_analysis(analysis_id, workspace, reference_id, session.token)
        return AnalysisHandle(analysis_id=analysis_id, workspace_id=command.workspace_id)

    def get_structural_directory_proposals(
        self, analysis_id: str, reference_id: str
    ):
        session = self._session(analysis_id)
        if session.reference_id != reference_id:
            raise ValidationError("analysis does not belong to reference")
        if session.effective is None:
            raise ValidationError("analysis is not ready")
        return structural_directory_proposals(session.effective)

    def get_reference_admin_entries(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceAdminEntriesView:
        workspace = self._workspace().open_workspace(
            OpenWorkspace(workspace_id)
        )
        reference = next(
            (item for item in workspace.references
             if item.reference_id == reference_id),
            None,
        )
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        try:
            state = self.get_reference_snapshot_state(
                ReferenceSnapshotQuery(workspace_id, reference_id)
            )
            snapshot_entries = (
                {entry.relative_path: str(entry.kind).upper()
                 for entry in state.active.entries}
                if state.active is not None else {}
            )
        except Exception:
            snapshot_entries = {}
        origins_by_path: dict[str, set[str]] = {}
        for rule in workspace.rules:
            if rule.reference_id != reference_id:
                continue
            if rule.domain == "REFERENCE":
                origins_by_path.setdefault(rule.relative_path, set()).add("E_R")
            elif rule.domain == "MASTER":
                origins_by_path.setdefault(rule.relative_path, set()).add("I_R")
        scope = reference.initial_scope
        if scope is not None:
            for path in scope.excluded_master_paths:
                origins_by_path.setdefault(path, set()).add("X_R")
        entries: list[ReferenceAdminEntryView] = []
        order = {"E_R": 0, "I_R": 1, "X_R": 2}
        for path in sorted(origins_by_path):
            origins = tuple(sorted(
                origins_by_path[path],
                key=lambda origin: (order.get(origin, 99), origin),
            ))
            kind = "unknown"
            for origin in origins:
                root = (
                    reference.analysis_root
                    if origin == "E_R" else workspace.master_root
                )
                candidate = self._admin_entry_kind(
                    path, root, snapshot_entries
                )
                if candidate != "unknown":
                    kind = candidate
                    break
            entries.append(ReferenceAdminEntryView(
                relative_path=path,
                kind=kind,
                origins=origins,
            ))
        return ReferenceAdminEntriesView(
            workspace_id=workspace.workspace_id,
            reference_id=reference_id,
            entries=tuple(entries),
        )

    @staticmethod
    def _admin_entry_kind(
        path: str, root: str, snapshot_entries: dict[str, str]
    ) -> str:
        historical = snapshot_entries.get(path)
        if historical:
            return historical.lower()
        absolute = os.path.join(root, *path.split("/"))
        try:
            if os.path.islink(absolute):
                return "symlink"
            if os.path.isdir(absolute):
                return "directory"
            if os.path.isfile(absolute):
                return "file"
        except OSError:
            pass
        return "unknown"

    def get_reference_scope_initialization(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceScopeInitializationView:
        if self.inventory_capture is None or self.workspace_service is None:
            raise ValidationError("scope initialization is not configured")
        workspace = self.workspace_service.open_workspace(
            OpenWorkspace(workspace_id)
        )
        reference = next(
            (item for item in workspace.references
             if item.reference_id == reference_id),
            None,
        )
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        state = self.get_reference_snapshot_state(
            ReferenceSnapshotQuery(workspace_id, reference_id)
        )
        if state.state is not SnapshotState.ACCEPTED or state.active is None:
            raise ValidationError("no accepted reference snapshot")
        master_capture = self.inventory_capture.capture(CaptureRequest(
            root_id="master",
            root_path=workspace.master_root,
            revision_id=workspace.revision_id,
        ))
        return build_reference_scope_initialization(
            workspace_id=workspace.workspace_id,
            reference_id=reference_id,
            master_root=workspace.master_root,
            master_capture=master_capture,
            snapshot=state.active,
        )

    def get_snapshot_exclusion_proposal(
        self, analysis_id: str, reference_id: str
    ) -> SnapshotExclusionProposalView:
        session = self._session(analysis_id)
        if session.reference_id != reference_id:
            raise ValidationError("analysis does not belong to reference")
        if session.effective is None or session.result is None:
            raise ValidationError("analysis is not ready")
        if self.membership is None:
            raise ValidationError("membership service is not configured")
        state = self.get_reference_snapshot_state(
            ReferenceSnapshotQuery(session.workspace_id, reference_id)
        )
        if state.state is not SnapshotState.ACCEPTED or state.active is None:
            raise ValidationError("no accepted reference snapshot")
        return build_snapshot_exclusion_proposal(
            session.effective,
            state.active,
            session.result.entries,
            self.membership,
        )

    def get_analysis_status(self, analysis_id: str) -> AnalysisStatusView:
        session = self._session(analysis_id)
        with self._lock:
            validity = session.result.validity if session.result is not None else None
            freshness = session.result.freshness if session.result is not None else None
            return AnalysisStatusView(
                analysis_id=analysis_id,
                reference_id=session.reference_id,
                revision_id=session.revision_id,
                state=session.state,
                validity=validity,
                freshness=freshness,
                progress=1.0 if session.result is not None else 0.0,
                message=session.message,
            )

    def get_analysis_result(self, analysis_id: str) -> AnalysisResultView:
        session = self._session(analysis_id)
        if session.result is None:
            raise ValidationError(f"analysis result is not ready: {analysis_id}")
        return session.result

    def cancel_analysis(self, analysis_id: str) -> CancelResult:
        session = self._session(analysis_id)
        with self._lock:
            if session.state in {
                TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
                TaskState.CANCELLED,
            }:
                return CancelResult(
                    task_id=analysis_id,
                    accepted=False,
                    state=session.state,
                    message="analysis has already finished",
                )
            session.token.cancel()
            session.state = TaskState.CANCELLING
            session.message = "cancellation requested"
            return CancelResult(
                task_id=analysis_id,
                accepted=True,
                state=TaskState.CANCELLING,
            )

    def query_entries(self, query: EntryQuery) -> EntryPage:
        session = self._session_for_query(
            query.analysis_id, query.workspace_id, query.reference_id
        )
        result = self._require_result(session)
        entries = result.entries
        if query.search:
            needle = query.search.lower()
            entries = tuple(
                entry for entry in entries if needle in entry.relative_path.lower()
            )
        if query.comparison:
            wanted = query.comparison.upper()
            entries = tuple(
                entry for entry in entries if entry.comparison.upper() == wanted
            )
        if query.only_findings:
            entries = tuple(entry for entry in entries if entry.findings)
        page, page_size = _page(query.page, query.page_size)
        start = page * page_size
        items = entries[start:start + page_size]
        return self.assembler.entry_page(
            tuple(items), len(entries), result.revision_id
        )

    def query_relevant(self, query: RelevantQuery) -> RelevantPage:
        session = self._session_for_query(
            query.analysis_id, query.workspace_id, query.reference_id
        )
        result = self._require_result(session)
        entries = tuple(entry for entry in result.entries if entry.relevant)
        if query.search:
            needle = query.search.lower()
            entries = tuple(
                entry for entry in entries if needle in entry.relative_path.lower()
            )
        page, page_size = _page(query.page, query.page_size)
        start = page * page_size
        items = entries[start:start + page_size]
        return self.assembler.relevant_page(
            tuple(items), len(entries), result.revision_id
        )

    def get_comparison(self, query: ComparisonQuery) -> ComparisonView:
        session = self._session(query.analysis_id)
        result = self._require_result(session)
        if result.reference_id != query.reference_id:
            raise NotFound(f"analysis does not belong to reference: {query.reference_id}")
        for comparison in session.comparisons:
            if comparison.relative_path == query.relative_path:
                return comparison
        raise NotFound(f"comparison not found: {query.relative_path}")

    def get_findings(self, query: FindingQuery) -> FindingPage:
        session = self._session(query.analysis_id)
        result = self._require_result(session)
        if query.reference_id and result.reference_id != query.reference_id:
            raise NotFound(f"analysis does not belong to reference: {query.reference_id}")
        return self.assembler.finding_page(result.findings)

    # -- tree operations ------------------------------------------------
    def prepare_tree_plan(self, command: PrepareTreePlan) -> TreePlanView:
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        session, workspace_id, reference_id = self._tree_plan_context(command)
        if session.effective is None or session.result is None:
            raise ValidationError("analysis is not ready for tree planning")
        if session.result.validity is not Validity.COMPLETE:
            raise ValidationError(
                "analysis is not complete and cannot authorize operations"
            )
        if session.result.freshness is Freshness.STALE:
            raise StaleRevision("analysis is stale and cannot authorize operations")
        if session.result.scope_state not in (
            ScopeState.LEGACY.value, ScopeState.COMPLETE.value,
        ):
            raise ValidationError(
                "analysis scope is not initialized or requires review"
            )
        if command.revision_id and command.revision_id not in {
            session.result.revision_id, session.result.rules_revision_id,
        }:
            raise StaleRevision("analysis revision changed")
        direction = self._operation_direction(command.direction)
        if direction is OperationDirection.REFERENCE_TO_MASTER:
            source_root, destination_root = self._operation_reverse_roots(
                workspace_id, reference_id
            )
        else:
            destination_root = self._operation_sync_destination(
                workspace_id, reference_id
            )
            workspace = self._workspace().open_workspace(
                OpenWorkspace(workspace_id)
            )
            source_root = str(workspace.master_root)
        tree = self.planning.prepare_tree(
            self._effective_for_scope(session),
            self._domain_comparisons(session),
            session.result.analysis_id,
            workspace_id,
            reference_id,
            root_path=command.root_path,
            direction=direction,
            source_root_path=source_root,
            destination_root_path=destination_root,
            analysis_result=session.result,
            allow_existing_root=command.allow_existing_root,
        )
        return self._tree_plan_view(tree)

    def invalidate_tree_authorization(self, tree_id: str) -> TreePlanView:
        if self.planning is None or self.tree_authorization is None:
            raise NotImplementedError("tree authorization is not configured")
        with self._tree_lock:
            active = any(
                run.tree_id == tree_id and run.result is None
                for run in self._tree_runs.values()
            )
        if active:
            raise ValidationError("tree operation is already running")
        tree = self.tree_authorization.invalidate(tree_id)
        return self._tree_plan_view(tree)

    def get_tree_plan(self, tree_id: str) -> TreePlanView:
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        return self._tree_plan_view(self.planning.get_tree(tree_id))

    def authorize_tree_operation(
        self, command: AuthorizeTreeOperation
    ) -> TreePlanView:
        if self.planning is None or self.tree_authorization is None:
            raise NotImplementedError("tree authorization is not configured")
        with self._tree_lock:
            if any(
                run.tree_id == command.tree_id for run in self._tree_runs.values()
            ):
                raise ValidationError("tree operation has already been started")
        self.tree_authorization.authorize(
            command.tree_id,
            expected_digest=command.manifest_digest,
            expected_revision=command.expected_revision,
            selected_paths=command.selected_paths,
        )
        return self._tree_plan_view(self.planning.get_tree(command.tree_id))

    def start_tree_operation(
        self, command: StartTreeOperation
    ) -> TreeOperationHandle:
        self._ensure_accepting()
        if (
            self.planning is None
            or self.tree_authorization is None
            or self.tree_revalidation is None
            or self.tree_structure is None
            or self.tree_file_bridge is None
            or self.tree_durable is None
            or self.tree_reservations is None
        ):
            raise NotImplementedError("tree execution is not configured")
        tree = self.planning.get_tree(command.tree_id)
        if command.manifest_digest and command.manifest_digest != tree.manifest_digest:
            raise StaleRevision("tree manifest digest changed")
        if tree.authorization is None or not self.tree_authorization.validate(
            tree.authorization, tree_id=tree.tree_id
        ):
            raise Blocked("tree plan is not authorized")
        with self._tree_lock:
            if any(
                run.tree_id == tree.tree_id for run in self._tree_runs.values()
            ):
                raise ValidationError("tree operation has already been started")
            operation_id = f"tree-operation-{uuid.uuid4().hex}"
            analysis_session = None
            try:
                analysis_session = self._session(str(tree.analysis_id))
            except Exception:
                analysis_session = None
            run = _TreeOperationRun(
                tree_id=tree.tree_id,
                workspace_id=str(tree.workspace_id),
                reference_id=str(tree.reference_id),
                workspace_revision_id=(
                    analysis_session.revision_id
                    if analysis_session is not None else ""
                ),
                state=TaskState.QUEUED,
                message="Operación de árbol en cola",
            )
            run.session = self._create_tree_session(tree, run)
            self._tree_runs[operation_id] = run
        handle = TreeOperationHandle(
            operation_id,
            tree.tree_id,
            str(tree.workspace_id),
            str(tree.reference_id),
        )
        if self.executor is not None:
            self.executor.submit(
                lambda token: self._run_tree_operation(run, token),
                run.token,
            )
        else:
            self._run_tree_operation(run, run.token)
        return handle

    def get_tree_operation_status(
        self, handle: TreeOperationHandle
    ) -> TreeOperationStatusView:
        with self._tree_lock:
            run = self._tree_runs.get(handle.operation_id)
            if run is None:
                raise NotFound(
                    f"tree operation not found: {handle.operation_id}"
                )
            state, progress, message = run.state, run.progress, run.message
            session = run.session
            revalidation = run.revalidation
        session_state = session.status.value if session is not None else ""
        reasons = ()
        if revalidation is not None:
            reasons = tuple(dict.fromkeys(
                (*revalidation.stale_reasons, *revalidation.blockers,
                 *revalidation.uncertainties)
            ))
        return TreeOperationStatusView(
            operation_id=handle.operation_id,
            tree_id=run.tree_id,
            workspace_id=run.workspace_id,
            reference_id=run.reference_id,
            state=state,
            session_state=session_state,
            progress=progress,
            message=message,
            revalidation_state=(
                revalidation.state.value if revalidation is not None else ""
            ),
            revalidation_reasons=reasons,
        )

    def get_tree_operation_result(
        self, handle: TreeOperationHandle
    ) -> TreeOperationResultView:
        with self._tree_lock:
            run = self._tree_runs.get(handle.operation_id)
            if run is None:
                raise NotFound(
                    f"tree operation not found: {handle.operation_id}"
                )
            result = run.result
            session = run.session
            message = run.message
            failed = run.failed
            revalidation = run.revalidation
        if result is None:
            if failed:
                raise ValidationError(
                    f"tree operation failed before producing results: {message}"
                )
            raise ValidationError("tree operation has not finished")
        operation_state, task_state = _execution_public_state(result.state)
        file_results = tuple(
            TreeFileResultView(
                relative_path=item.relative_path,
                operation_id=str(item.operation_id),
                operation_kind=item.operation_kind,
                state=item.state.value,
                detail=item.detail,
                published=item.published,
                deleted=item.deleted,
                journal_confirmed=item.journal_confirmed,
                reconciliation_required=item.reconciliation_required,
                reconciliation_recorded=item.reconciliation_recorded,
            )
            for item in result.file_results
        )
        reused_directories = tuple(
            item.relative_path for item in result.directory_results
            if item.state.value == "REUSED"
        )
        directory_results = tuple(
            TreeDirectoryResultView(
                relative_path=item.relative_path,
                role=item.role.value,
                state=item.state.value,
                detail=item.detail,
                device=item.device,
                inode=item.inode,
            )
            for item in result.directory_results
        )
        revalidation_reasons = ()
        if revalidation is not None:
            revalidation_reasons = tuple(dict.fromkeys(
                (*revalidation.stale_reasons, *revalidation.blockers,
                 *revalidation.uncertainties)
            ))
        not_selected = ()
        unchanged_elements = ()
        excluded_elements = ()
        indeterminate_elements = ()
        try:
            tree = self.planning.get_tree(run.tree_id)
            auth = tree.authorization
            authorized = (
                set(auth.authorized_element_paths)
                if auth is not None else set()
            )
            not_selected = tuple(sorted(
                item.relative_path.value for item in tree.elements
                if item.eligibility in {
                    TreeEligibility.ELIGIBLE, TreeEligibility.DELETABLE,
                }
                and item.relative_path.value not in authorized
            ))
            unchanged_elements = tuple(sorted(
                item.relative_path.value for item in tree.elements
                if item.eligibility is TreeEligibility.NO_OPERATION
            ))
            excluded_elements = tuple(sorted(
                item.relative_path.value for item in tree.elements
                if item.eligibility is TreeEligibility.EXCLUDED
            ))
            indeterminate_elements = tuple(sorted(
                item.relative_path.value for item in tree.elements
                if item.eligibility is TreeEligibility.INDETERMINATE
            ))
        except Exception:
            pass
        return TreeOperationResultView(
            operation_id=handle.operation_id,
            tree_id=run.tree_id,
            state=task_state,
            operation_state=operation_state,
            session_state=session.status.value if session is not None else "",
            authorization_id=result.authorization_id,
            manifest_digest=result.manifest_digest,
            file_results=file_results,
            directory_results=directory_results,
            published_files=result.published_files,
            incorporated_files=tuple(
                item.relative_path for item in result.file_results
                if item.published and item.operation_kind != "REPLACE_MODIFIED"
            ),
            updated_files=tuple(
                item.relative_path for item in result.file_results
                if item.published and item.operation_kind == "REPLACE_MODIFIED"
            ),
            deleted_files=result.deleted_files,
            created_directories=result.created_directories,
            reused_directories=reused_directories,
            blocked_elements=result.blocked_elements,
            failed_elements=result.failed_elements,
            not_executed_elements=result.not_executed_elements,
            not_selected_elements=not_selected,
            unchanged_elements=unchanged_elements,
            excluded_elements=excluded_elements,
            indeterminate_elements=indeterminate_elements,
            reconciliation_required=result.reconciliation_required,
            verification_satisfied=result.verification_satisfied,
            reasons=result.reasons,
            blockers=result.blockers,
            uncertainties=result.uncertainties,
            revalidation_state=(
                revalidation.state.value if revalidation is not None else ""
            ),
            revalidation_reasons=revalidation_reasons,
        )

    def cancel_tree_operation(
        self, handle: TreeOperationHandle
    ) -> CancelResult:
        with self._tree_lock:
            run = self._tree_runs.get(handle.operation_id)
            if run is None:
                raise NotFound(
                    f"tree operation not found: {handle.operation_id}"
                )
            if run.result is not None:
                _, task_state = _execution_public_state(run.result.state)
                return CancelResult(
                    handle.operation_id,
                    False,
                    task_state,
                    "tree operation has already finished",
                )
            if run.failed:
                return CancelResult(
                    handle.operation_id, False, TaskState.FAILED,
                    "tree operation has already failed",
                )
            run.token.cancel()
            session = run.session
        if session is not None:
            try:
                session.cancel()
            except Exception:
                pass
        return CancelResult(
            handle.operation_id, True, TaskState.CANCELLING
        )

    def _tree_plan_context(self, command: PrepareTreePlan):
        if command.analysis_id:
            session = self._session(command.analysis_id)
        else:
            workspace_id = command.workspace_id or (
                self.membership.workspace_id
                if self.membership is not None else ""
            )
            session_id = self._latest.get((workspace_id, command.reference_id))
            if session_id is None:
                raise NotFound("no completed analysis for reference")
            session = self._session(session_id)
        workspace_id = command.workspace_id or session.workspace_id
        reference_id = command.reference_id or session.reference_id
        if session.workspace_id != workspace_id or session.reference_id != reference_id:
            raise NotFound("analysis does not belong to workspace/reference")
        if session.result is None:
            raise ValidationError("analysis result is not ready")
        return session, workspace_id, reference_id

    def _create_tree_session(self, tree, run: _TreeOperationRun):
        return TreeExecutionSession.create(
            store=self.planning.store,
            reservations=self.tree_reservations,
            authorization=self.tree_authorization,
            revalidation=self.tree_revalidation,
            tree_id=tree.tree_id,
            expected_digest=tree.manifest_digest,
            expected_workspace_id=str(tree.workspace_id),
            expected_reference_id=str(tree.reference_id),
            session_revalidation=self.tree_session_revalidation,
            structure=self.tree_structure,
            file_bridge=self.tree_file_bridge,
            durable_service=self.tree_durable,
            workspace_revision_id=run.workspace_revision_id,
            authority=self.authority,
        )

    def _run_tree_operation(
        self, run: _TreeOperationRun, token: object
    ) -> None:
        session = run.session
        assert session is not None
        result: TreeExecutionResult | None = None
        failure = ""
        try:
            self._set_tree_progress(run, TaskState.RUNNING, 0.05,
                                    "Validando árbol autorizado")
            if not session.start():
                result = session.finalize(token)
            elif bool(getattr(token, "cancelled", False)):
                self._cancel_tree_session(session)
                result = session.finalize(token)
            else:
                self._set_tree_progress(run, TaskState.RUNNING, 0.2,
                                        "Árbol validado")
                try:
                    revalidation = session.revalidate(token)
                except Exception:
                    revalidation = None
                with self._tree_lock:
                    run.revalidation = revalidation
                if bool(getattr(token, "cancelled", False)):
                    self._cancel_tree_session(session)
                    result = session.finalize(token)
                else:
                    self._set_tree_progress(
                        run, TaskState.RUNNING, 0.35,
                        "Creando estructura de directorios",
                    )
                    structure = session.create_structure(token)
                    if bool(getattr(token, "cancelled", False)):
                        self._cancel_tree_session(session)
                        result = session.finalize(token)
                    else:
                        if structure.completed:
                            self._set_tree_progress(
                                run, TaskState.RUNNING, 0.6,
                                "Publicando archivos autorizados",
                            )
                            session.execute_files(token)
                        self._set_tree_progress(
                            run, TaskState.RUNNING, 0.85,
                            "Verificando resultado final",
                        )
                        result = session.finalize(token)
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            try:
                result = session.final_result or session.finalize(token)
            except Exception:
                result = session.final_result
        finally:
            try:
                session.close()
            except Exception:
                pass
        with self._tree_lock:
            run.result = result
            run.failed = bool(failure) and result is None
            if result is not None:
                _, task_state = _execution_public_state(result.state)
                run.state = task_state
                run.message = (
                    "; ".join(result.reasons)
                    if result.reasons else task_state.value
                )
            elif failure:
                run.state = TaskState.FAILED
                run.message = failure
            else:
                run.state = TaskState.FAILED
                run.message = "tree operation produced no result"
            run.progress = 1.0

    @staticmethod
    def _cancel_tree_session(session) -> None:
        try:
            session.cancel()
        except Exception:
            pass

    def _set_tree_progress(
        self,
        run: _TreeOperationRun,
        state: TaskState,
        progress: float,
        message: str,
    ) -> None:
        with self._tree_lock:
            run.state = state
            run.progress = progress
            run.message = message

    def _tree_plan_view(self, tree: PlannedTreeOperation) -> TreePlanView:
        authorization = tree.authorization
        root_element = next(
            (
                item for item in tree.elements
                if item.relative_path == tree.root_relative_path
            ),
            None,
        )
        root_mode = (
            "MERGE_EXISTING"
            if root_element is not None and root_element.reused
            else "NEW_TREE"
        )
        return TreePlanView(
            tree_id=tree.tree_id,
            workspace_id=str(tree.workspace_id),
            reference_id=str(tree.reference_id),
            analysis_id=str(tree.analysis_id),
            direction=tree.direction.value,
            root_relative_path=tree.root_relative_path.value,
            root_mode=root_mode,
            source_root_id=str(tree.source_root_id),
            destination_root_id=str(tree.destination_root_id),
            source_root_path=tree.source_root_path,
            destination_root_path=tree.destination_root_path,
            master_capture_id=tree.master_capture_id,
            reference_capture_id=tree.reference_capture_id,
            rules_revision_id=tree.rules_revision_id,
            manifest_digest=tree.manifest_digest,
            state=_operation_state(tree.state),
            executable=tree.executable,
            blockers=tree.blockers,
            elements=tuple(
                TreeElementView(
                    relative_path=item.relative_path.value,
                    kind=item.kind.value,
                    role=item.role.value,
                    eligibility=item.eligibility.value,
                    reason=item.reason,
                    source_hash=item.source_hash,
                    operation_id=(
                        str(item.operation_id)
                        if item.operation_id is not None else ""
                    ),
                    operation_kind=item.operation_kind,
                    comparison_outcome=item.comparison_outcome,
                    destination_absent=item.destination_absent,
                    destination_device=item.destination_device,
                    destination_inode=item.destination_inode,
                    destination_hash=item.destination_hash,
                    reused=item.reused,
                )
                for item in tree.elements
            ),
            file_count=tree.file_count,
            update_count=tree.update_count,
            deletable_count=tree.deletable_count,
            unchanged_count=tree.unchanged_count,
            structural_directory_count=tree.structural_directory_count,
            empty_directory_count=tree.empty_directory_count,
            new_directory_count=tree.new_directory_count,
            reused_directory_count=tree.reused_directory_count,
            excluded_count=tree.excluded_count,
            indeterminate_count=tree.indeterminate_count,
            blocked_count=tree.blocked_count,
            authorization_id=(
                authorization.authorization_id if authorization is not None else ""
            ),
            authorized_element_count=(
                len(authorization.authorized_element_paths)
                if authorization is not None else 0
            ),
            selected_element_paths=(
                authorization.selected_element_paths
                if authorization is not None else ()
            ),
            dependency_paths=tuple(
                path for path in (
                    authorization.authorized_element_paths
                    if authorization is not None else ()
                )
                if authorization is not None
                and path not in authorization.selected_element_paths
            ),
        )

    # -- pending subsystems --------------------------------------------
    def prepare_plan(self, command: PreparePlan) -> OperationPreviewView:
        plan = self.prepare_operation_plan(command)
        return OperationPreviewView(
            plan_id=plan.plan_id,
            reference_id=plan.reference_id,
            revision_id=plan.revision_id,
            state=_operation_state(plan.state),
            candidates=tuple(
                {
                    "operation_id": operation.operation_id,
                    "kind": operation.kind.value,
                    "relative_path": operation.relative_path,
                    "authorization_state": operation.authorization_state.value,
                }
                for operation in plan.operations
            ),
            blockers=plan.blockers,
        )

    def _operation_sync_destination(
        self, workspace_id: str, reference_id: str
    ) -> str:
        workspace = self._workspace().open_workspace(OpenWorkspace(workspace_id))
        reference = next(
            (
                item for item in workspace.references
                if item.reference_id == reference_id
            ),
            None,
        )
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        if not reference.enabled or str(reference.status).upper() != "ACTIVE":
            raise Blocked("reference is not active for operations")
        capabilities = {str(item).lower() for item in reference.capabilities}
        if "destination" not in capabilities:
            raise Blocked("reference does not have the destination capability")
        if "sync" not in capabilities:
            raise Blocked("reference does not have the sync capability")
        destination = str(reference.sync_destination or "")
        if not destination:
            raise Blocked("reference has no sync destination")
        if not os.path.isabs(destination):
            raise Blocked("reference sync destination must be absolute")
        try:
            if not os.path.isdir(destination):
                raise Blocked("reference sync destination is not a directory")
            if not os.access(destination, os.W_OK | os.X_OK):
                raise Blocked("reference sync destination is not writable")
        except OSError as exc:
            raise Blocked(f"reference sync destination is not usable: {exc}") from exc
        return destination

    def _operation_workspace_reference(
        self, workspace_id: str, reference_id: str
    ):
        workspace = self._workspace().open_workspace(OpenWorkspace(workspace_id))
        reference = next(
            (
                item for item in workspace.references
                if item.reference_id == reference_id
            ),
            None,
        )
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        if not reference.enabled or str(reference.status).upper() != "ACTIVE":
            raise Blocked("reference is not active for operations")
        return workspace, reference

    def _operation_reverse_roots(
        self, workspace_id: str, reference_id: str
    ) -> tuple[str, str]:
        workspace, reference = self._operation_workspace_reference(
            workspace_id, reference_id
        )
        source = str(reference.analysis_root)
        destination = str(workspace.master_root)
        try:
            if not os.path.isdir(source):
                raise Blocked("reference source root is not a directory")
            if not os.access(source, os.R_OK | os.X_OK):
                raise Blocked("reference source root is not readable")
            if not os.path.isdir(destination):
                raise Blocked("master destination root is not a directory")
            if not os.access(destination, os.W_OK | os.X_OK):
                raise Blocked("master destination root is not writable")
        except OSError as exc:
            raise Blocked(f"operation root is not usable: {exc}") from exc
        return source, destination

    @staticmethod
    def _operation_direction(value: str) -> OperationDirection:
        try:
            return OperationDirection(str(value or "MASTER_TO_REFERENCE"))
        except ValueError as exc:
            raise ValidationError(f"unsupported operation direction: {value}") from exc

    @staticmethod
    def _validate_incorporation_plan(
        plan: OperationPlan, source_root: str, destination_root: str
    ) -> None:
        for operation in plan.operations:
            if operation.kind is not OperationKind.INCORPORATE_NEW:
                raise Blocked("reverse plan contains a non-incorporation operation")
            source = os.path.join(
                os.path.abspath(source_root),
                *operation.relative_path.value.split("/"),
            )
            destination = os.path.join(
                os.path.abspath(destination_root),
                *operation.relative_path.value.split("/"),
            )
            try:
                os.lstat(source)
            except OSError as exc:
                raise Blocked(f"incorporation source unavailable: {exc}") from exc
            if not os.path.isfile(source) or os.path.islink(source):
                raise Blocked("incorporation source is not a regular file")
            if os.path.lexists(destination):
                raise Blocked("incorporation destination already exists")
            root = os.path.abspath(destination_root)
            current = root
            parent_parts = operation.relative_path.value.split("/")[:-1]
            for part in parent_parts:
                current = os.path.join(current, part)
                try:
                    os.lstat(current)
                except FileNotFoundError:
                    break
                except OSError as exc:
                    raise Blocked(
                        f"incorporation destination parent unavailable: {exc}"
                    ) from exc
                if os.path.islink(current) or not os.path.isdir(current):
                    raise Blocked(
                        "incorporation destination parent is not a safe directory"
                    )
            if not os.access(source, os.R_OK):
                raise Blocked("incorporation source is not readable")

    def prepare_operation_plan(self, command: PreparePlan) -> OperationPlanView:
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        session, workspace_id, reference_id = self._plan_context(command)
        if session.effective is None or session.result is None:
            raise ValidationError("analysis is not ready for planning")
        if session.result.validity is not Validity.COMPLETE:
            raise ValidationError(
                "analysis is not complete and cannot authorize operations"
            )
        if session.result.freshness is Freshness.STALE:
            raise StaleRevision("analysis is stale and cannot authorize operations")
        if session.result.scope_state not in (
            ScopeState.LEGACY.value, ScopeState.COMPLETE.value,
        ):
            raise ValidationError(
                "analysis scope is not initialized or requires review"
            )
        if command.revision_id and command.revision_id not in {
            session.result.revision_id, session.result.rules_revision_id,
        }:
            raise StaleRevision("analysis revision changed")
        direction = self._operation_direction(command.direction)
        if direction is OperationDirection.REFERENCE_TO_MASTER:
            source_root, destination_root = self._operation_reverse_roots(
                workspace_id, reference_id
            )
            sync_destination = ""
        else:
            sync_destination = self._operation_sync_destination(
                workspace_id, reference_id
            )
            workspace, _reference = self._operation_workspace_reference(
                workspace_id, reference_id
            )
            source_root = str(workspace.master_root)
            destination_root = sync_destination
        plan = self.planning.prepare(
            self._effective_for_scope(session),
            self._domain_comparisons(session),
            session.result.analysis_id,
            workspace_id,
            reference_id,
            selection=command.selection,
            analysis_result=session.result,
            sync_destination=sync_destination,
            direction=direction,
            source_root_path=source_root,
            destination_root_path=destination_root,
            membership_actions=command.membership_actions,
        )
        if direction is OperationDirection.REFERENCE_TO_MASTER:
            self._validate_incorporation_plan(
                plan, source_root, destination_root
            )
        return self._plan_view(plan)

    def get_operation_plan(self, plan_id: str) -> OperationPlanView:
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        return self._plan_view(self.planning.get_plan(plan_id))

    def set_operation_action(
        self, command: SetOperationAction
    ) -> OperationPlanView:
        """Cambia la acción de una operación pendiente del plan."""
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        plan = self.planning.set_operation_action(command)
        return self._plan_view(plan)

    def authorize_plan(self, command: AuthorizePlan) -> OperationAuthorizationView:
        if self.authorization is None:
            raise NotImplementedError("operation authorization is not configured")
        if not command.entries:
            raise ValidationError("no operations were selected for authorization")
        authorizations = self.authorization.authorize_entries(
            command.plan_id, command.entries, command.revision_id
        )
        plan = self.authorization.get_plan(command.plan_id)
        return OperationAuthorizationView(
            plan_id=plan.plan_id,
            revision_id=plan.revision_id,
            authorized_entries=tuple(command.entries),
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
            operation_state=OperationAuthorizationState.AUTHORIZED.value,
            plan_state=plan.state.value,
        )

    def authorize_operation(self, command: AuthorizeOperation) -> OperationAuthorizationView:
        if self.authorization is None:
            raise NotImplementedError("operation authorization is not configured")
        authorization = self.authorization.authorize(
            command.plan_id, command.operation_id, command.expected_revision
        )
        plan = self.authorization.get_plan(command.plan_id)
        operation = plan.operation(authorization.operation_id)
        return self._authorization_view(plan, authorization, operation)

    def reject_operation(self, command: RejectOperation) -> OperationAuthorizationView:
        if self.authorization is None:
            raise NotImplementedError("operation authorization is not configured")
        authorization = self.authorization.reject(
            command.plan_id, command.operation_id,
            reason=command.reason, expected_revision=command.expected_revision,
        )
        plan = self.authorization.get_plan(command.plan_id)
        operation = plan.operation(authorization.operation_id)
        return self._authorization_view(plan, authorization, operation)

    def _execution_journal(self):
        if self.execution is None:
            return None
        journal = getattr(self.execution, "evidence", None)
        if journal is None or not hasattr(journal, "create_file_execution"):
            return None
        return journal

    def _ensure_execution_owner(self) -> str:
        if self._execution_owner_id:
            return self._execution_owner_id
        journal = self._execution_journal()
        if journal is None:
            return ""
        owner = (
            self.tree_durable.instance_id
            if self.tree_durable is not None else ""
        )
        if not owner:
            owner = f"process-{uuid.uuid4().hex}"
            try:
                journal.register_process_instance(owner)
            except Exception:
                pass
        self._execution_owner_id = owner
        return owner

    @staticmethod
    def _result_payload(report: OperationExecutionReport) -> tuple[dict, ...]:
        return tuple({
            "operation_id": item.operation_id,
            "kind": item.operation_kind,
            "relative_path": item.relative_path,
            "state": item.state.value,
            "detail": item.detail,
            "published": item.published,
            "reconciliation_required": item.reconciliation_required,
            "journal_confirmed": item.journal_confirmed,
            "reconciliation_recorded": item.reconciliation_recorded,
            "evidence": item.evidence,
        } for item in report.results)

    @staticmethod
    def _result_view_from_report(
        execution_id: str, report: OperationExecutionReport
    ) -> OperationResultView:
        return OperationResultView(
            operation_id=execution_id,
            results=EngineFacadeService._result_payload(report),
            status=ItemResultStatus.UNCONFIRMED,
        )

    def _uncertain_status(self, run: _OperationRun) -> OperationStatusView:
        return OperationStatusView(
            run.execution_id,
            run.plan_id,
            OperationState.FAILED,
            TaskState.UNKNOWN,
            progress=1.0 if run.report is not None else 0.0,
            message=(
                ("execution failed before producing a report; " if run.failed else "")
                + "execution terminal could not be persisted: "
                + (run.persistence_error or "unknown persistence error")
            ),
            code="EXECUTION_PERSISTENCE_UNCERTAIN",
            reconciliation_recorded=False,
        )

    def _persist_terminal(
        self,
        run: _OperationRun,
        state: str,
        *,
        message: str = "",
        report: OperationExecutionReport | None = None,
    ) -> None:
        journal = self._execution_journal()
        if journal is None or not run.owner_id:
            return
        results = self._result_payload(report) if report is not None else ()
        result_status = (
            _item_result_status(report.state).value if report is not None else ""
        )
        try:
            journal.update_file_execution(
                run.execution_id,
                run.owner_id,
                state,
                message=message,
                results=results,
                result_status=result_status,
            )
        except Exception as exc:
            with self._operation_lock:
                run.persistence_error = f"{type(exc).__name__}: {exc}"

    def _reconcile_persistence_error(self, run: _OperationRun) -> None:
        """Clear uncertainty only when the same execution is durably terminal.

        A late terminal write is evidence only if it belongs to this execution,
        this owner and the same terminal state/result set. A missing report can
        never be enough to turn UNKNOWN into a physical success or failure.
        """
        if not run.persistence_error or run.report is None:
            return
        journal = self._execution_journal()
        if journal is None:
            return
        try:
            record = journal.get_file_execution(run.execution_id)
        except Exception:
            return
        if record.process_instance_id != run.owner_id:
            return
        if not record.terminal:
            return
        expected_state = _execution_public_state(run.report.state)[1].value
        if record.state != expected_state:
            return
        expected_results = self._result_payload(run.report)
        if expected_results:
            durable_results = tuple(sorted(
                self._execution_result_key(item)
                for item in record.results if isinstance(item, dict)
            ))
            run_results = tuple(sorted(
                self._execution_result_key(item)
                for item in expected_results
            ))
            if durable_results != run_results:
                return
        with self._operation_lock:
            if run.persistence_error:
                run.persistence_error_history = run.persistence_error
                run.persistence_error = ""

    @staticmethod
    def _execution_result_key(item: dict) -> tuple[str, str, str]:
        return (
            str(item.get("operation_id", "")),
            str(item.get("state", "")),
            str(item.get("relative_path", "")),
        )

    def _unresolved_execution_for_plan(
        self, plan: OperationPlan
    ) -> FileExecutionRecordDTO | None:
        """Return a durable unresolved execution in the same resource scope.

        The journal is the authority. The guard is intentionally scoped to the
        same workspace/reference, then narrowed by plan/analysis/revision or by
        known operation paths when the old plan is still available in memory.
        A plan from another workspace or reference is independent for B1.2.
        """
        journal = self._execution_journal()
        if journal is None:
            return None
        try:
            records = journal.list_unresolved_file_executions()
        except Exception as exc:
            raise Unavailable(
                f"file execution guard is unavailable: {type(exc).__name__}: {exc}"
            ) from exc
        workspace_id = str(plan.workspace_id)
        reference_id = str(plan.reference_id)
        plan_id = str(plan.plan_id)
        analysis_id = str(plan.analysis_id)
        revision_id = str(plan.revision_id)
        current_paths = frozenset(
            str(operation.relative_path)
            for operation in plan.operations
        )
        for record in records:
            if record.state not in _BLOCKING_FILE_EXECUTION_STATES:
                continue
            if record.workspace_id and record.workspace_id != workspace_id:
                continue
            if record.reference_id and record.reference_id != reference_id:
                continue
            if record.workspace_id and record.reference_id:
                if record.plan_id == plan_id:
                    return record
                active_plan = None
                if self.planning is not None and record.plan_id:
                    try:
                        active_plan = self.planning.get_plan(record.plan_id)
                    except Exception:
                        active_plan = None
                if active_plan is not None:
                    active_paths = frozenset(
                        str(operation.relative_path)
                        for operation in active_plan.operations
                    )
                    if active_paths and current_paths:
                        if active_paths & current_paths:
                            return record
                        continue
                    # A known plan with no usable path set cannot prove
                    # independence.
                    return record
                if (
                    (analysis_id and record.analysis_id == analysis_id)
                    or (revision_id and record.revision_id == revision_id)
                ):
                    return record
                # The journal does not contain the affected paths. At the same
                # reference we cannot prove independence, so fail closed.
                return record
            else:
                # A malformed/legacy record without scope cannot prove that it
                # is unrelated; keep the conservative same-reference guard.
                return record
        return None

    @staticmethod
    def _record_status(
        record: FileExecutionRecordDTO, current_owner: str = ""
    ) -> OperationStatusView:
        task_map = {
            "ACTIVE": TaskState.RUNNING,
            "CANCELLING": TaskState.CANCELLING,
            "COMPLETED": TaskState.COMPLETED,
            "PARTIAL": TaskState.PARTIAL,
            "FAILED": TaskState.FAILED,
            "CANCELLED": TaskState.CANCELLED,
            "RECONCILIATION_REQUIRED": TaskState.RECONCILIATION_REQUIRED,
            "UNKNOWN": TaskState.FAILED,
            "INTERRUPTED": TaskState.FAILED,
        }
        operation_map = {
            "ACTIVE": OperationState.EXECUTING,
            "CANCELLING": OperationState.EXECUTING,
            "COMPLETED": OperationState.COMPLETED,
            "PARTIAL": OperationState.PARTIAL,
            "FAILED": OperationState.FAILED,
            "CANCELLED": OperationState.CANCELLED,
            "RECONCILIATION_REQUIRED": OperationState.PARTIAL,
            "UNKNOWN": OperationState.FAILED,
            "INTERRUPTED": OperationState.FAILED,
        }
        state = str(record.state or "UNKNOWN")
        task = task_map.get(state, TaskState.FAILED)
        operation = operation_map.get(state, OperationState.FAILED)
        terminal = state in {
            "COMPLETED", "PARTIAL", "FAILED", "CANCELLED",
            "RECONCILIATION_REQUIRED", "UNKNOWN", "INTERRUPTED",
        }
        code = state if terminal else "EXECUTION_ACTIVE"
        message = record.message or state
        if state in {"ACTIVE", "CANCELLING"}:
            if (
                current_owner
                and record.process_instance_id != current_owner
            ):
                code = "EXECUTION_OWNER_UNKNOWN"
                message = (
                    "execution state cannot be confirmed: owner belongs to "
                    "another process instance"
                )
            elif not current_owner:
                code = "EXECUTION_STATE_UNKNOWN"
                message = "execution state cannot be confirmed"
            else:
                code = "EXECUTION_STATE_UNKNOWN"
                message = (
                    "execution record exists but the worker is not owned by "
                    "this facade"
                )
        return OperationStatusView(
            record.execution_id,
            record.plan_id,
            operation,
            task,
            progress=1.0 if terminal else 0.0,
            message=message,
            code=code,
        )

    def start_operation(self, command: StartOperation) -> OperationHandle:
        self._ensure_accepting()
        if self.execution is None or self.planning is None:
            raise NotImplementedError("operation execution is not configured")
        plan = self.planning.get_plan(command.plan_id)
        if plan.state is PlanState.STALE:
            raise StaleRevision("operation plan is stale")
        if not any(
            operation.authorization_state is OperationAuthorizationState.AUTHORIZED
            for operation in plan.operations
        ):
            raise ValidationError("plan has no authorized operations")
        blocker = self._unresolved_execution_for_plan(plan)
        if blocker is not None:
            raise Blocked(
                "execution is unresolved and must be reconciled before "
                f"starting another related execution: {blocker.execution_id} "
                f"(state={blocker.state}, plan={blocker.plan_id or 'unknown'}, "
                f"reference={blocker.reference_id or 'unknown'})",
                code="EXECUTION_UNRESOLVED",
            )
        if plan.direction is OperationDirection.REFERENCE_TO_MASTER:
            source, destination = self._operation_reverse_roots(
                str(plan.workspace_id), str(plan.reference_id)
            )
            self._validate_incorporation_plan(plan, source, destination)
        else:
            source = str(
                self._workspace().open_workspace(
                    OpenWorkspace(plan.workspace_id)
                ).master_root
            )
            destination = self._operation_sync_destination(
                str(plan.workspace_id), str(plan.reference_id)
            )
            if not plan.sync_destination:
                raise Blocked("operation plan has no sync destination")
            if (
                os.path.normcase(os.path.abspath(destination))
                != os.path.normcase(os.path.abspath(plan.sync_destination))
            ):
                raise StaleRevision("reference sync destination changed")
        if plan.source_root_path and (
            os.path.normcase(os.path.abspath(source))
            != os.path.normcase(os.path.abspath(plan.source_root_path))
        ):
            raise StaleRevision("operation source root changed")
        if plan.destination_root_path and (
            os.path.normcase(os.path.abspath(destination))
            != os.path.normcase(os.path.abspath(plan.destination_root_path))
        ):
            raise StaleRevision("operation destination root changed")
        authority_acquisition = None
        authority_guard = None
        if self.authority is not None:
            from ..authority.service import AcquisitionGuard, scopes_for_plan

            scopes = scopes_for_plan(plan, source, destination)
            if not scopes:
                raise Blocked("plan has no authorizable authority scopes")
            authority_acquisition = self.authority.acquire(
                scopes,
                request_key=f"request-{plan.plan_id}-{uuid.uuid4().hex}",
            )
            try:
                self.authority.begin_build(authority_acquisition)
            except BaseException:
                authority_acquisition.abort()
                raise
        execution_id = f"operation-{uuid.uuid4().hex}"
        owner_id = self._ensure_execution_owner()
        journal = self._execution_journal()
        if journal is None or not owner_id:
            if authority_acquisition is not None:
                authority_acquisition.abort()
            raise Unavailable("file execution journal is not configured")
        try:
            journal.create_file_execution(FileExecutionRecordDTO(
                execution_id=execution_id,
                process_instance_id=owner_id,
                plan_id=plan.plan_id,
                workspace_id=str(plan.workspace_id),
                reference_id=str(plan.reference_id),
                analysis_id=str(plan.analysis_id),
                revision_id=str(plan.revision_id),
                state="ACTIVE",
            ))
            if authority_acquisition is not None:
                self.authority.record_created(authority_acquisition, execution_id)
                self.authority.link(authority_acquisition, execution_id)
                authority_guard = AcquisitionGuard(
                    self.authority, authority_acquisition, plan, destination
                )
        except BaseException:
            if authority_acquisition is not None:
                authority_acquisition.abort()
            raise
        run = _OperationRun(
            execution_id=execution_id,
            owner_id=owner_id,
            plan_id=plan.plan_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
        )
        with self._operation_lock:
            self._operation_runs[execution_id] = run

        def worker(token: object) -> None:
            try:
                report = self.execution.execute(
                    plan.plan_id,
                    source,
                    destination,
                    cancellation=token,
                    authority_guard=authority_guard,
                )
                with self._operation_lock:
                    run.report = report
                self._persist_terminal(
                    run,
                    _execution_public_state(report.state)[1].value,
                    message=report.state.value,
                    report=report,
                )
            except Exception as exc:
                with self._operation_lock:
                    run.message = f"{type(exc).__name__}: {exc}"
                    run.failed = True
                self._persist_terminal(run, "FAILED", message=run.message)
            finally:
                if authority_guard is not None:
                    try:
                        report_state = (
                            str(getattr(run.report.state, "value", run.report.state))
                            if run.report is not None else ""
                        )
                        uncertain = (
                            bool(run.persistence_error)
                            or run.failed
                            or report_state == "RECONCILIATION_REQUIRED"
                        )
                        if uncertain:
                            authority_guard.mark_recovery(
                                "execution result is uncertain"
                            )
                        else:
                            authority_guard.close()
                    except Exception:
                        pass

        try:
            if self.executor is not None:
                self.executor.submit(worker, run.token)
            else:
                worker(run.token)
        except Exception as exc:
            if authority_guard is not None:
                try:
                    if run.persistence_error:
                        authority_guard.mark_recovery(
                            "start failure with uncertain terminal"
                        )
                    else:
                        authority_guard.abort()
                except Exception:
                    pass
            with self._operation_lock:
                run.message = f"{type(exc).__name__}: {exc}"
                run.failed = True
            self._persist_terminal(run, "FAILED", message=run.message)
            raise
        return OperationHandle(operation_id=execution_id, plan_id=plan.plan_id)

    def list_unresolved_executions(self) -> tuple[FileExecutionRecordDTO, ...]:
        """Read-only view of file executions that still require reconciliation.

        Mirrors the guard used before starting a new operation: the journal is
        the authority and no state is changed here.
        """
        journal = self._execution_journal()
        if journal is None:
            return ()
        return journal.list_unresolved_file_executions()

    def assess_execution_recovery(
        self, execution_id: str
    ) -> ExecutionRecoveryAssessment:
        """Read-only verdict: recoverable only when the owner is provably dead.

        Uses the recorded process instance (PID) and only trusts the check when
        the journal lives on local storage. Never uses heartbeat age or a
        timeout as proof of death.
        """
        journal = self._execution_journal()
        if journal is None:
            return ExecutionRecoveryAssessment(
                execution_id,
                reason="file execution journal is not configured",
            )
        try:
            record = journal.get_file_execution(execution_id)
        except Exception as exc:  # noqa: BLE001 - read-only diagnosis
            return ExecutionRecoveryAssessment(
                execution_id,
                reason=f"execution is not available: {type(exc).__name__}",
            )
        state = str(record.state or "")
        if state not in _RECOVERABLE_FILE_EXECUTION_STATES:
            if state in {"UNKNOWN", "INTERRUPTED"}:
                reason = (
                    f"state {state} is not recovered automatically; "
                    "it requires manual review"
                )
            else:
                reason = f"state {state} is not recoverable"
            return ExecutionRecoveryAssessment(
                execution_id, state=state, reason=reason
            )
        filesystem = _journal_filesystem_type(
            str(getattr(journal, "database_path", "") or "")
        )
        if not filesystem or filesystem in _NETWORK_FILESYSTEMS:
            return ExecutionRecoveryAssessment(
                execution_id,
                state=state,
                reason=(
                    "journal storage cannot be verified as local; the owner "
                    "process cannot be checked safely"
                ),
            )
        try:
            instance = journal.get_process_instance(
                record.process_instance_id
            )
        except Exception:  # noqa: BLE001 - missing owner evidence
            return ExecutionRecoveryAssessment(
                execution_id,
                state=state,
                reason="owner process instance is not recorded",
            )
        liveness = _process_liveness(int(getattr(instance, "process_id", 0) or 0))
        if liveness is None:
            return ExecutionRecoveryAssessment(
                execution_id,
                state=state,
                reason=(
                    "owner process id is unavailable; liveness cannot be "
                    "proven"
                ),
            )
        if liveness:
            return ExecutionRecoveryAssessment(
                execution_id,
                state=state,
                reason="owner process is still active",
            )
        return ExecutionRecoveryAssessment(
            execution_id,
            state=state,
            recoverable=True,
            reason="owner process is no longer active",
        )

    def recover_abandoned_execution(
        self, execution_id: str
    ) -> FileExecutionRecordDTO:
        """CAS transition of an abandoned execution to reconciliation.

        Only ``ACTIVE``/``CANCELLING`` records whose owner is provably dead are
        transitioned to ``RECONCILIATION_REQUIRED``. The journal's write
        transaction revalidates owner and non-terminal state, so exactly one
        recoverer can win. No files or locks are touched here.
        """
        self._ensure_accepting()
        journal = self._execution_journal()
        if journal is None:
            raise Unavailable("file execution journal is not configured")
        record = journal.get_file_execution(execution_id)
        if record.state not in _RECOVERABLE_FILE_EXECUTION_STATES:
            raise Conflict(
                f"execution is not recoverable in state {record.state}: "
                f"{execution_id}"
            )
        assessment = self.assess_execution_recovery(execution_id)
        if not assessment.recoverable:
            raise Blocked(
                f"execution cannot be recovered: {assessment.reason}",
                code="EXECUTION_RECOVERY_BLOCKED",
            )
        try:
            return journal.update_file_execution(
                execution_id,
                record.process_instance_id,
                "RECONCILIATION_REQUIRED",
                message=(
                    "abandoned execution recovered: owner process is no "
                    "longer active"
                ),
            )
        except Conflict as exc:
            raise Conflict(
                f"execution was already recovered or changed: {execution_id}"
            ) from exc

    def get_operation_status(self, operation_id: str) -> OperationStatusView:
        with self._operation_lock:
            run = self._operation_runs.get(operation_id)
        if run is not None:
            self._reconcile_persistence_error(run)
        if run is None:
            journal = self._execution_journal()
            if journal is None:
                raise NotFound(f"operation execution not found: {operation_id}")
            return self._record_status(
                journal.get_file_execution(operation_id),
                self._ensure_execution_owner(),
            )
        if run.persistence_error:
            return self._uncertain_status(run)
        report = run.report
        if report is None:
            if run.failed:
                return OperationStatusView(
                    operation_id,
                    run.plan_id,
                    OperationState.FAILED,
                    TaskState.FAILED,
                    message=run.message or "operation execution failed",
                    code="OPERATION_FAILED",
                )
            operation_state = OperationState.EXECUTING
            task_state = (
                TaskState.CANCELLING if run.token.cancelled else TaskState.RUNNING
            )
            return OperationStatusView(
                operation_id, run.plan_id, operation_state, task_state,
                message=(
                    "cancellation requested" if run.token.cancelled
                    else run.message
                ),
                code=(
                    "CANCELLATION_REQUESTED" if run.token.cancelled else ""
                ),
            )
        operation_state, task_state = _execution_public_state(report.state)
        unrecorded = any(
            item.reconciliation_required and not item.reconciliation_recorded
            for item in report.results
        )
        message = report.state.value
        if unrecorded:
            message += " (reconciliation not durably recorded)"
        return OperationStatusView(
            operation_id, run.plan_id, operation_state, task_state,
            progress=1.0, message=message, code=report.state.value,
            reconciliation_recorded=not unrecorded,
        )

    def get_operation_result(self, operation_id: str) -> OperationResultView:
        with self._operation_lock:
            run = self._operation_runs.get(operation_id)
        if run is not None:
            self._reconcile_persistence_error(run)
        if run is None:
            journal = self._execution_journal()
            if journal is None:
                raise NotFound(f"operation execution not found: {operation_id}")
            record = journal.get_file_execution(operation_id)
            if record.state not in {
                "COMPLETED", "PARTIAL", "FAILED", "CANCELLED",
                "RECONCILIATION_REQUIRED",
            }:
                raise ValidationError("operation execution has not finished")
            try:
                status = ItemResultStatus(record.result_status) if record.result_status else None
            except ValueError:
                status = None
            return OperationResultView(
                operation_id=operation_id,
                results=tuple(record.results),
                status=status,
            )
        if run.report is None:
            if run.failed:
                raise ValidationError(
                    f"operation execution failed before producing results: "
                    f"{run.message}"
                )
            raise ValidationError("operation execution has not finished")
        if run.persistence_error:
            return self._result_view_from_report(operation_id, run.report)
        results = tuple({
            "operation_id": item.operation_id,
            "kind": item.operation_kind,
            "relative_path": item.relative_path,
            "state": item.state.value,
            "detail": item.detail,
            "published": item.published,
            "reconciliation_required": item.reconciliation_required,
            "journal_confirmed": item.journal_confirmed,
            "reconciliation_recorded": item.reconciliation_recorded,
            "evidence": item.evidence,
        } for item in run.report.results)
        return OperationResultView(
            operation_id=operation_id,
            results=results,
            status=_item_result_status(run.report.state),
        )

    def cancel_operation(self, operation_id: str) -> CancelResult:
        with self._operation_lock:
            run = self._operation_runs.get(operation_id)
        if run is None:
            journal = self._execution_journal()
            if journal is None:
                raise NotFound(f"operation execution not found: {operation_id}")
            record = journal.get_file_execution(operation_id)
            if record.state in {
                "COMPLETED", "PARTIAL", "FAILED", "CANCELLED",
                "RECONCILIATION_REQUIRED", "UNKNOWN", "INTERRUPTED",
            }:
                return CancelResult(
                    operation_id, False, TaskState.FAILED,
                    "operation execution is already terminal",
                )
            return CancelResult(
                operation_id, False, TaskState.RUNNING,
                "operation execution is not owned by this facade",
            )
        if run.report is not None:
            _, task_state = _execution_public_state(run.report.state)
            return CancelResult(
                operation_id, False, task_state,
                "operation execution already finished",
            )
        if run.failed:
            return CancelResult(
                operation_id, False, TaskState.FAILED,
                "operation execution already failed",
            )
        run.token.cancel()
        journal = self._execution_journal()
        if journal is not None:
            try:
                journal.request_file_execution_cancellation(
                    run.execution_id, run.owner_id
                )
            except Exception as exc:
                with self._operation_lock:
                    run.persistence_error = f"{type(exc).__name__}: {exc}"
        return CancelResult(operation_id, True, TaskState.CANCELLING)

    def get_operation_preview(self, plan_id: str) -> OperationPreviewView:
        if self.planning is None:
            raise NotImplementedError("operation planning is not configured")
        plan = self.planning.get_plan(plan_id)
        return OperationPreviewView(
            plan_id=plan.plan_id,
            reference_id=plan.reference_id,
            revision_id=plan.revision_id,
            state=_operation_state(plan.state),
            candidates=tuple(
                {
                    "operation_id": operation.operation_id,
                    "kind": operation.kind.value,
                    "relative_path": operation.relative_path,
                    "authorization_state": operation.authorization_state.value,
                }
                for operation in plan.operations
            ),
            blockers=plan.blockers,
        )

    def get_operation_execution(self, operation_id: str) -> OperationExecutionView:
        result = self.get_operation_result(operation_id)
        with self._operation_lock:
            run = self._operation_runs.get(operation_id)
            if run is not None:
                state = TaskState.RUNNING
                if run.persistence_error:
                    state = TaskState.UNKNOWN
                elif run.report is not None:
                    _, state = _execution_public_state(run.report.state)
                return OperationExecutionView(
                    operation_id=operation_id,
                    plan_id=run.plan_id,
                    state=state,
                    results=result.results,
                )
        journal = self._execution_journal()
        if journal is not None:
            record = journal.get_file_execution(operation_id)
            return OperationExecutionView(
                operation_id=operation_id,
                plan_id=record.plan_id,
                state=self._record_status(record).task_state,
                results=result.results,
            )
        return OperationExecutionView(
            operation_id=operation_id,
            plan_id="",
            state=TaskState.RUNNING,
            results=result.results,
        )

    def get_reconciliation_diagnosis(
        self, query: ReconciliationDiagnosisQuery
    ) -> ReconciliationDiagnosisView:
        if self.reconciliation is None:
            raise NotImplementedError("reconciliation diagnostics are not configured")
        with self._sync_operation("reconciliation diagnosis"):
            return self.reconciliation.diagnose(query)

    def list_recovery_incidents(
        self, query: RecoveryIncidentQuery
    ) -> RecoveryIncidentPage:
        if self.recovery is None:
            raise NotImplementedError("recovery inspection is not configured")
        with self._sync_operation("recovery inspection"):
            return self.recovery.list_incidents(query)

    def get_recovery_incident(
        self, query: RecoveryIncidentQuery
    ) -> RecoveryIncidentView:
        if self.recovery is None:
            raise NotImplementedError("recovery inspection is not configured")
        with self._sync_operation("recovery inspection"):
            return self.recovery.get_incident(query)

    def get_recovery_report(self, intent_id: str) -> RecoveryReport:
        if self.recovery is None:
            raise NotImplementedError("recovery inspection is not configured")
        with self._sync_operation("recovery inspection"):
            return self.recovery.get_recovery_report(intent_id)

    def plan_recovery_actions(
        self, query: RecoveryIncidentQuery
    ) -> RecoveryActionPlanView:
        if self.recovery_planner is None:
            raise NotImplementedError("recovery action planning is not configured")
        with self._sync_operation("recovery planning"):
            return self.recovery_planner.plan(query)

    def validate_recovery_action_plan(
        self, plan: RecoveryActionPlanView, query: RecoveryIncidentQuery
    ) -> RecoveryActionPlanView:
        if self.recovery_planner is None:
            raise NotImplementedError("recovery action planning is not configured")
        with self._sync_operation("recovery planning"):
            return self.recovery_planner.validate(plan, query)

    def execute_recovery_action(
        self, command: ExecuteRecoveryAction
    ) -> RecoveryActionResultView:
        self._ensure_accepting()
        if self.recovery_executor is None:
            raise NotImplementedError("recovery execution is not configured")
        with self._sync_operation("recovery execution"):
            return self.recovery_executor.execute(command)

    def authority_status(self):
        """Return a read-only operational status for durable Authority."""
        from ..authority.config import resolve_authority_config
        from ..authority.diagnostics import inspect_authority

        config = self.authority_config
        if config is None:
            config = resolve_authority_config()
        store = (
            getattr(self.authority, "store", None)
            if self.authority is not None else None
        )
        return inspect_authority(config, store=store)

    def discard_git_file(
        self,
        path: str,
        effect: Callable[[], object],
        *,
        workspace_id: str = "",
        reference_id: str = "",
        description: str = "git discard",
    ) -> object:
        """Run one Git worktree effect under durable Authority.

        The caller supplies the effect so the engine layer never imports the
        Git integration. Without durable Authority the effect runs unchanged.
        """
        self._ensure_accepting()
        if self.authority is None:
            return effect()
        from ..authority.identity import FILE, IdentityError, resolve_target
        from ..authority.lock import EXCLUSIVE, PHASE_OBJECT, LockSpec
        from ..authority.service import ScopeRequest

        try:
            identity = resolve_target(path, FILE)
        except IdentityError as exc:
            raise Blocked(str(exc)) from exc
        if not identity.is_authorizable:
            raise Blocked(
                "git discard target identity is not stable enough for authority"
            )
        execution_id = f"effect-{uuid.uuid4().hex}"
        owner = self._ensure_execution_owner()
        journal = self._execution_journal()
        if journal is not None:
            try:
                journal.create_file_execution(FileExecutionRecordDTO(
                    execution_id=execution_id,
                    process_instance_id=owner,
                    plan_id="",
                    workspace_id=workspace_id,
                    reference_id=reference_id,
                    state="ACTIVE",
                    message=description,
                ))
            except Exception:
                journal = None
        acquisition = None
        try:
            acquisition = self.authority.acquire(
                [ScopeRequest(identity, EXCLUSIVE)],
                request_key=execution_id,
            )
            self.authority.begin_build(acquisition)
            self.authority.record_created(acquisition, execution_id)
            self.authority.link(acquisition, execution_id)
        except Exception as exc:
            if acquisition is not None:
                acquisition.abort()
            if journal is not None:
                try:
                    journal.update_file_execution(
                        execution_id, owner, "FAILED",
                        message=f"{description} authority unavailable: {exc}",
                    )
                except Exception:
                    pass
            raise Blocked(
                f"{description} is blocked by durable authority: {exc}"
            ) from exc
        resource_id = acquisition.resource_ids[0]
        try:
            acquisition.mark_effect()
            acquisition.validate(resource_id, EXCLUSIVE)
            result = effect()
        except BaseException as exc:
            acquisition.mark_recovery(
                f"{description} outcome uncertain: {type(exc).__name__}: {exc}"
            )
            if journal is not None:
                try:
                    journal.update_file_execution(
                        execution_id, owner, "RECONCILIATION_REQUIRED",
                        message=f"{description} outcome uncertain: {exc}",
                    )
                except Exception:
                    pass
            raise
        try:
            current = resolve_target(path, FILE)
            if (
                current.object_key is not None
                and current.object_id is not None
                and identity.object_id != current.object_id
            ):
                acquisition.extend_locks([
                    LockSpec(current.object_key, EXCLUSIVE, PHASE_OBJECT)
                ])
                self.authority.store.rotate_object(
                    resource_id, current, acquisition.acquisition_id
                )
        except Exception:
            acquisition.mark_recovery(
                f"{description} completed but identity rebinding was uncertain"
            )
            if journal is not None:
                try:
                    journal.update_file_execution(
                        execution_id, owner, "RECONCILIATION_REQUIRED",
                        message=f"{description} identity rebinding uncertain",
                    )
                except Exception:
                    pass
            return result
        if journal is not None:
            try:
                journal.update_file_execution(
                    execution_id, owner, "COMPLETED",
                    message=description,
                )
            except Exception:
                acquisition.mark_recovery(
                    f"{description} completed but terminal evidence was not durable"
                )
                return result
        acquisition.close()
        return result

    def finalize_shutdown_file_executions(
        self, reason: str = "engine shutdown"
    ) -> tuple[FileExecutionRecordDTO, ...]:
        """Record unresolved executions owned by this facade for reconciliation.

        This is a bounded shutdown reconciliation, not takeover or recovery of
        another process. Only records owned by this facade and not terminal are
        marked; a live foreign owner remains untouched. The record is left in
        ``RECONCILIATION_REQUIRED`` (terminal, non-blocking) so the incident is
        reviewed through the recovery flow instead of blocking every later
        operation on the reference forever.
        """
        journal = self._execution_journal()
        owner = self._execution_owner_id or ""
        if journal is None or not owner:
            return ()
        changed: list[FileExecutionRecordDTO] = []
        for record in journal.list_file_executions():
            if (
                record.process_instance_id != owner
                or record.terminal
                or record.state not in {"ACTIVE", "CANCELLING"}
            ):
                continue
            try:
                changed.append(journal.update_file_execution(
                    record.execution_id,
                    owner,
                    "RECONCILIATION_REQUIRED",
                    message=f"{reason} (interrupted; reconcile artifacts)",
                ))
            except Exception:
                continue
        return tuple(changed)

    def shutdown(self, timeout_seconds: float = 10.0) -> ShutdownReport:
        self.begin_shutdown()
        handler = self._shutdown_handler
        if handler is None:
            return ShutdownReport(clean=True)
        return handler(timeout_seconds)

    # -- internals -----------------------------------------------------
    def _invalidate_plans(self, workspace_id: str, reference_id: str = "") -> None:
        if self.planning is None:
            return
        self.planning.invalidate_for_workspace(
            workspace_id, reference_id,
            reason="workspace configuration or membership changed",
        )

    def _plan_context(self, command: PreparePlan):
        if command.analysis_id:
            session = self._session(command.analysis_id)
        else:
            workspace_id = command.workspace_id or (
                self.membership.workspace_id if self.membership is not None else ""
            )
            session_id = self._latest.get((workspace_id, command.reference_id))
            if session_id is None:
                raise NotFound("no completed analysis for reference")
            session = self._session(session_id)
        workspace_id = command.workspace_id or session.workspace_id
        reference_id = command.reference_id or session.reference_id
        if session.workspace_id != workspace_id or session.reference_id != reference_id:
            raise NotFound("analysis does not belong to workspace/reference")
        if session.result is None:
            raise ValidationError("analysis result is not ready")
        return session, workspace_id, reference_id

    @staticmethod
    def _scope_from_summary(summary) -> ReferenceScope | None:
        if summary is None:
            return None
        try:
            return ReferenceScope(
                state=ScopeInitializationState(str(summary.state).upper()),
                snapshot_id=summary.snapshot_id,
                manifest_digest=summary.manifest_digest,
                root_path=summary.root_path,
                root_device=int(summary.root_device),
                root_inode=int(summary.root_inode),
                excluded_master_paths=tuple(
                    RelativePath(path) for path in summary.excluded_master_paths
                ),
                initialized_at=summary.initialized_at,
            )
        except (ValueError, InvalidMembershipRule) as exc:
            raise ValidationError(str(exc)) from exc

    @staticmethod
    def _effective_for_scope(session: _AnalysisSession) -> EffectiveInventory:
        effective = session.effective
        if effective is None or session.scope is None:
            assert effective is not None
            return effective
        return replace(
            effective,
            master_entries=session.scope.master_entries,
            reference_entries=session.scope.reference_entries,
        )

    @staticmethod
    def _domain_comparisons(session: _AnalysisSession):
        return session.domain_comparisons

    def _plan_view(self, plan: OperationPlan) -> OperationPlanView:
        return OperationPlanView(
            plan_id=plan.plan_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
            analysis_id=str(plan.analysis_id),
            revision_id=str(plan.revision_id),
            rules_revision_id=plan.rules_revision_id,
            master_capture_id=plan.master_capture_id,
            reference_capture_id=plan.reference_capture_id,
            created_at=plan.created_at,
            state=_operation_state(plan.state),
            operations=tuple(
                PlannedOperationView(
                    operation_id=operation.operation_id,
                    kind=operation.kind.value,
                    relative_path=operation.relative_path.value,
                    source_root_id=str(operation.source_root_id),
                    destination_root_id=str(operation.destination_root_id),
                    source_kind=operation.precondition.source_kind,
                    source_hash=operation.precondition.source_hash,
                    destination_absent=operation.precondition.destination_absent,
                    destination_kind=operation.precondition.destination_kind,
                    destination_hash=operation.precondition.destination_hash,
                    authorization_state=operation.authorization_state.value,
                    blockers=operation.blockers,
                    execution_class=operation.execution_class.value,
                    create_parent_directories=(
                        operation.precondition.create_parent_directories
                    ),
                    parent_directories=operation.parent_directories,
                )
                for operation in plan.operations
            ),
            blockers=plan.blockers,
            pending_count=plan.pending_count,
            authorized_count=plan.authorized_count,
            rejected_count=plan.rejected_count,
            stale_count=plan.stale_count,
            sync_destination=plan.sync_destination,
            direction=plan.direction.value,
            source_root_path=plan.source_root_path,
            destination_root_path=plan.destination_root_path,
        )

    @staticmethod
    def _authorization_view(plan: OperationPlan, authorization,
                            operation) -> OperationAuthorizationView:
        return OperationAuthorizationView(
            plan_id=plan.plan_id,
            revision_id=plan.revision_id,
            authorized_entries=(operation.relative_path.value,) if operation else (),
            operation_id=authorization.operation_id,
            workspace_id=str(plan.workspace_id),
            reference_id=str(plan.reference_id),
            operation_state=authorization.state.value,
            plan_state=plan.state.value,
        )

    def _run_analysis(self, analysis_id: str, workspace: WorkspaceConfigView,
                      reference_id: str, token: object) -> None:
        session = self._session(analysis_id)
        try:
            with self._lock:
                if session.state is TaskState.CANCELLING:
                    session.state = TaskState.CANCELLED
                    return
                session.state = TaskState.RUNNING
            reference = next(
                item for item in workspace.references
                if item.reference_id == reference_id
            )
            psr_context = self._pin_psr_snapshot(
                workspace.workspace_id, reference_id
            )
            master_capture = self.inventory_capture.capture(CaptureRequest(
                root_id="master",
                root_path=workspace.master_root,
                revision_id=workspace.revision_id,
                cancellation=token,
            ))
            _raise_if_cancelled(token)
            reference_capture = self.inventory_capture.capture(CaptureRequest(
                root_id=reference_id,
                root_path=reference.analysis_root,
                revision_id=workspace.revision_id,
                cancellation=token,
            ))
            _raise_if_cancelled(token)
            effective = self.membership.effective_inventory(
                reference_id, master_capture, reference_capture
            )
            _raise_if_cancelled(token)
            projection = project_reference_scope(
                effective,
                self._scope_from_summary(reference.initial_scope),
                psr_context.snapshot,
                reference_capture,
            )
            comparisons = (
                ()
                if effective.validity is CaptureStatus.INVALID
                else self.comparison.compare(
                    projection.master_entries,
                    projection.reference_entries,
                    indeterminate_paths=effective.indeterminate_paths,
                    excluded_paths=effective.excluded_paths,
                )
            )
            assembled = self.assembler.analysis_result(
                analysis_id, effective, comparisons
            )
            psr_view = self._build_psr_comparison(
                analysis_id, workspace, reference_id, effective, assembled,
                psr_context,
            )
            stale = self._analysis_is_stale(
                workspace.workspace_id, workspace.revision_id,
                effective.rules_revision_id,
            )
            if (
                not stale
                and assembled.result.validity is Validity.COMPLETE
                and psr_context.snapshot is not None
            ):
                psr_view = self.psr_temporal.apply(
                    psr_view,
                    accepted_at=psr_context.snapshot.metadata.accepted_at,
                    master_entries=effective.master_entries,
                )
            result = replace(
                assembled.result,
                scope_state=projection.state.value,
                scope_snapshot_id=projection.snapshot_id,
                scope_excluded_paths=projection.initial_excluded_paths,
                scope_review_reasons=projection.review_reasons,
            )
            if stale:
                result = replace(result, freshness=Freshness.STALE)
                psr_view = replace(
                    psr_view, freshness=Freshness.STALE
                )
            with self._lock:
                session.result = result
                session.comparisons = assembled.comparisons
                session.domain_comparisons = tuple(comparisons)
                session.effective = effective
                session.scope = projection
                session.psr_comparison = psr_view
                session.state = TaskState.COMPLETED
                session.message = (
                    "workspace changed during analysis" if stale else ""
                )
        except Exception as exc:  # worker boundary: expose failure through status
            with self._lock:
                if getattr(token, "cancelled", False):
                    session.state = TaskState.CANCELLED
                    session.message = "analysis cancelled"
                elif isinstance(exc, EngineError):
                    # Fallo esperable del contrato: código estable + mensaje.
                    session.state = TaskState.FAILED
                    session.message = f"{exc.code}: {exc}"
                else:
                    # Defecto interno: la traza va al registro, no a la UI.
                    logging.getLogger(__name__).exception(
                        "unexpected analysis failure: %s", analysis_id
                    )
                    session.state = TaskState.FAILED
                    session.message = "ANALYSIS_INTERNAL_ERROR"

    def _pin_psr_snapshot(
        self, workspace_id: str, reference_id: str
    ) -> _PsrSnapshotContext:
        if self.snapshot_repository is None:
            return _PsrSnapshotContext(
                status="NOT_EVALUATED",
                causes=("PSR_REPOSITORY_NOT_CONFIGURED",),
            )
        state = None
        try:
            state = self.snapshot_repository.get_state(
                workspace_id, reference_id
            )
            if state.state is SnapshotState.NO_ACCEPTED_PSR or state.active is None:
                return _PsrSnapshotContext(status="NO_ACCEPTED_PSR")
            snapshot = snapshot_from_dto(state.active)
            return _PsrSnapshotContext(
                snapshot=snapshot,
                snapshot_id=str(state.active.identity.snapshot_id),
                status="AVAILABLE",
            )
        except Exception as exc:
            active = getattr(state, "active", None)
            snapshot_id = (
                str(active.identity.snapshot_id)
                if active is not None else ""
            )
            return _PsrSnapshotContext(
                snapshot_id=snapshot_id,
                status="SNAPSHOT_UNAVAILABLE",
                causes=(
                    f"SNAPSHOT_UNAVAILABLE:{type(exc).__name__}:{exc}",
                ),
            )

    def _build_psr_comparison(
        self,
        analysis_id: str,
        workspace: WorkspaceConfigView,
        reference_id: str,
        effective: EffectiveInventory,
        assembled,
        context: _PsrSnapshotContext,
    ) -> PsrComparisonView:
        if context.snapshot is None:
            return psr_comparison_unavailable_view(
                analysis_id=analysis_id,
                reference_id=reference_id,
                workspace_revision=workspace.revision_id,
                snapshot_id=context.snapshot_id,
                status=context.status,
                validity=assembled.result.validity,
                causes=context.causes,
            )
        if self.psr_comparison is None:
            return psr_comparison_unavailable_view(
                analysis_id=analysis_id,
                reference_id=reference_id,
                workspace_revision=workspace.revision_id,
                snapshot_id=context.snapshot_id,
                status="NOT_EVALUATED",
                validity=assembled.result.validity,
                causes=("PSR_COMPARISON_NOT_CONFIGURED",),
            )
        try:
            inputs = project_comparison_inputs(context.snapshot, effective)
            bundle = self.psr_comparison.compare(
                context.snapshot,
                inputs,
                effective.reference_capture,
                effective.master_capture,
            )
            return psr_comparison_view(
                bundle,
                analysis_id=analysis_id,
                reference_id=reference_id,
                workspace_revision=workspace.revision_id,
                validity=assembled.result.validity,
            )
        except Exception as exc:
            return psr_comparison_unavailable_view(
                analysis_id=analysis_id,
                reference_id=reference_id,
                workspace_revision=workspace.revision_id,
                snapshot_id=context.snapshot_id,
                status="NOT_EVALUATED",
                validity=assembled.result.validity,
                causes=(
                    f"PSR_COMPARISON_ERROR:{type(exc).__name__}:{exc}",
                ),
            )

    def _analysis_is_stale(
        self, workspace_id: str, revision_id: str, rules_revision_id: str
    ) -> bool:
        current = self._workspace().open_workspace(OpenWorkspace(workspace_id))
        return (
            current.revision_id != revision_id
            or bool(rules_revision_id and rules_revision_id != revision_id)
        )

    def _session(self, analysis_id: str) -> _AnalysisSession:
        with self._lock:
            session = self._sessions.get(analysis_id)
        if session is None:
            raise NotFound(f"analysis not found: {analysis_id}")
        return session

    def _session_for_query(self, analysis_id: str, workspace_id: str,
                           reference_id: str) -> _AnalysisSession:
        if analysis_id:
            session = self._session(analysis_id)
        else:
            with self._lock:
                latest = self._latest.get((workspace_id, reference_id))
            if latest is None:
                raise NotFound(
                    f"no analysis for workspace/reference: {workspace_id}/{reference_id}"
                )
            session = self._session(latest)
        if (
            session.workspace_id != workspace_id
            or session.reference_id != reference_id
        ):
            raise NotFound("analysis does not belong to requested workspace/reference")
        return session

    @staticmethod
    def _require_result(session: _AnalysisSession) -> AnalysisResultView:
        if session.result is None:
            raise ValidationError(f"analysis result is not ready: {session.state.value}")
        return session.result


def _execution_public_state(state: OperationExecutionState):
    mapping = {
        OperationExecutionState.SUCCEEDED: (OperationState.COMPLETED, TaskState.COMPLETED),
        OperationExecutionState.PARTIAL: (OperationState.PARTIAL, TaskState.PARTIAL),
        OperationExecutionState.FAILED: (OperationState.FAILED, TaskState.FAILED),
        OperationExecutionState.CANCELLED: (OperationState.CANCELLED, TaskState.CANCELLED),
        OperationExecutionState.RECONCILIATION_REQUIRED: (
            OperationState.PARTIAL, TaskState.RECONCILIATION_REQUIRED
        ),
        OperationExecutionState.BLOCKED: (OperationState.FAILED, TaskState.FAILED),
        OperationExecutionState.STALE: (OperationState.STALE, TaskState.FAILED),
    }
    return mapping.get(state, (OperationState.EXECUTING, TaskState.RUNNING))


def _item_result_status(state: OperationExecutionState) -> ItemResultStatus:
    return {
        OperationExecutionState.SUCCEEDED: ItemResultStatus.SUCCEEDED,
        OperationExecutionState.PARTIAL: ItemResultStatus.PARTIAL,
        OperationExecutionState.RECONCILIATION_REQUIRED: ItemResultStatus.UNCONFIRMED,
        OperationExecutionState.CANCELLED: ItemResultStatus.SKIPPED,
        OperationExecutionState.BLOCKED: ItemResultStatus.BLOCKED,
        OperationExecutionState.STALE: ItemResultStatus.FAILED_PREPARATION,
    }.get(state, ItemResultStatus.FAILED_PREPARATION)


def _operation_state(state: PlanState):
    from ..contracts.results import OperationState
    return {
        PlanState.DRAFT: OperationState.DRAFT,
        PlanState.READY: OperationState.READY,
        PlanState.AUTHORIZED: OperationState.AUTHORIZED,
        PlanState.STALE: OperationState.STALE,
        PlanState.INVALID: OperationState.INVALID,
    }.get(state, OperationState.DRAFT)


def _page(page: int, page_size: int) -> tuple[int, int]:
    page = max(0, int(page))
    page_size = max(1, int(page_size))
    return page, page_size


def _raise_if_cancelled(token: object) -> None:
    if bool(getattr(token, "cancelled", False)):
        raise RuntimeError("analysis cancelled")
