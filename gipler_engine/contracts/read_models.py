"""Read models returned to presentation adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .results import (
    AcceptanceState,
    Freshness,
    ItemResultStatus,
    OperationState,
    ReconciliationClassification,
    RecoveryActionCertainty,
    RecoveryActionType,
    RecoveryCondition,
    RecoveryExecutionState,
    RecoveryPlanState,
    SnapshotState,
    TaskState,
    Validity,
)


@dataclass(frozen=True, slots=True)
class WorkspaceSummary:
    workspace_id: str
    name: str
    master_root: str
    reference_count: int = 0
    availability: str = "AVAILABLE"
    revision_id: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceDeletionResult:
    workspace_id: str
    deleted: bool = True


@dataclass(frozen=True, slots=True)
class ReferenceAdminEntryView:
    relative_path: str
    kind: str = "unknown"
    origins: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceAdminEntriesView:
    workspace_id: str
    reference_id: str
    entries: tuple[ReferenceAdminEntryView, ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceScopeView:
    state: str = "LEGACY"
    snapshot_id: str = ""
    manifest_digest: str = ""
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    excluded_master_paths: tuple[str, ...] = ()
    initialized_at: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceSummary:
    reference_id: str
    name: str
    analysis_root: str
    sync_destination: str = ""
    enabled: bool = True
    capabilities: tuple[str, ...] = ()
    status: str = "ACTIVE"
    normalization: str = "nfc"
    availability: str = "AVAILABLE"
    initial_scope: ReferenceScopeView | None = None


@dataclass(frozen=True, slots=True)
class MembershipRuleView:
    reference_id: str
    domain: str
    relative_path: str


@dataclass(frozen=True, slots=True)
class WorkspaceConfigView:
    workspace_id: str
    name: str
    master_root: str
    revision_id: str
    references: tuple[ReferenceSummary, ...] = ()
    rules: tuple[MembershipRuleView, ...] = ()
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class AnalysisStatusView:
    analysis_id: str
    reference_id: str
    revision_id: str
    state: TaskState
    validity: Validity | None = None
    freshness: Freshness | None = None
    progress: float = 0.0
    message: str = ""


@dataclass(frozen=True, slots=True)
class OperationStatusView:
    operation_id: str
    plan_id: str
    state: OperationState
    task_state: TaskState
    progress: float = 0.0
    message: str = ""
    code: str = ""
    reconciliation_recorded: bool = True


@dataclass(frozen=True, slots=True)
class ProgressView:
    task_id: str
    phase: str
    completed: int = 0
    total: int = 0
    message: str = ""


@dataclass(frozen=True, slots=True)
class EntryView:
    reference_id: str
    relative_path: str
    kind: str
    present_in_master: bool
    present_in_reference: bool
    comparison: str
    auxiliary: tuple[str, ...] = ()
    findings: tuple[str, ...] = ()
    relevant: bool = False
    availability: str = "AVAILABLE"
    left_kind: str = ""
    right_kind: str = ""
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EntryPage:
    items: tuple[EntryView, ...] = ()
    total: int = 0
    revision_id: str = ""


@dataclass(frozen=True, slots=True)
class RelevantPage:
    items: tuple[EntryView, ...] = ()
    total: int = 0
    revision_id: str = ""


@dataclass(frozen=True, slots=True)
class ComparisonView:
    reference_id: str
    relative_path: str
    outcome: str
    left_kind: str = ""
    right_kind: str = ""
    auxiliary: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AuxiliaryDifferenceView:
    reference_id: str
    relative_path: str
    kind: str


@dataclass(frozen=True, slots=True)
class FindingView:
    finding_id: str
    kind: str
    target: str
    message: str
    evidence: tuple[str, ...] = ()
    code: str = ""
    scope: str = ""


@dataclass(frozen=True, slots=True)
class FindingPage:
    items: tuple[FindingView, ...] = ()
    total: int = 0


@dataclass(frozen=True, slots=True)
class AvailabilityView:
    root_id: str
    state: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class GitObservationView:
    reference_id: str
    available: bool
    branch: str = ""
    files: tuple[dict, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class OperationPreviewView:
    plan_id: str
    reference_id: str
    revision_id: str
    state: OperationState
    candidates: tuple[dict, ...] = ()
    blockers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlannedOperationView:
    operation_id: str
    kind: str
    relative_path: str
    source_root_id: str
    destination_root_id: str
    source_kind: str = ""
    source_hash: str = ""
    destination_absent: bool = True
    destination_kind: str = ""
    destination_hash: str = ""
    authorization_state: str = "PENDING"
    blockers: tuple[str, ...] = ()
    execution_class: str = "REQUIRES_AUTHORIZATION"
    create_parent_directories: bool = False
    parent_directories: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationPlanView:
    plan_id: str
    workspace_id: str
    reference_id: str
    analysis_id: str
    revision_id: str
    rules_revision_id: str = ""
    master_capture_id: str = ""
    reference_capture_id: str = ""
    created_at: str = ""
    state: OperationState = OperationState.DRAFT
    operations: tuple[PlannedOperationView, ...] = ()
    blockers: tuple[str, ...] = ()
    pending_count: int = 0
    authorized_count: int = 0
    rejected_count: int = 0
    stale_count: int = 0
    sync_destination: str = ""
    direction: str = "MASTER_TO_REFERENCE"
    source_root_path: str = ""
    destination_root_path: str = ""


@dataclass(frozen=True, slots=True)
class OperationAuthorizationView:
    plan_id: str
    revision_id: str
    authorized_entries: tuple[str, ...] = ()
    operation_id: str = ""
    workspace_id: str = ""
    reference_id: str = ""
    operation_state: str = ""
    plan_state: str = ""


@dataclass(frozen=True, slots=True)
class TreeElementView:
    relative_path: str
    kind: str
    role: str
    eligibility: str
    reason: str = ""
    source_hash: str = ""
    operation_id: str = ""
    operation_kind: str = ""
    comparison_outcome: str = ""
    destination_absent: bool = True
    destination_device: int = 0
    destination_inode: int = 0
    destination_hash: str = ""
    reused: bool = False


@dataclass(frozen=True, slots=True)
class TreePlanView:
    tree_id: str
    workspace_id: str
    reference_id: str
    analysis_id: str
    direction: str
    root_relative_path: str
    source_root_id: str
    destination_root_id: str
    source_root_path: str
    destination_root_path: str
    master_capture_id: str
    reference_capture_id: str
    rules_revision_id: str
    manifest_digest: str
    state: OperationState
    root_mode: str = "NEW_TREE"
    executable: bool = False
    blockers: tuple[str, ...] = ()
    elements: tuple[TreeElementView, ...] = ()
    file_count: int = 0
    update_count: int = 0
    deletable_count: int = 0
    unchanged_count: int = 0
    structural_directory_count: int = 0
    empty_directory_count: int = 0
    new_directory_count: int = 0
    reused_directory_count: int = 0
    excluded_count: int = 0
    indeterminate_count: int = 0
    blocked_count: int = 0
    authorization_id: str = ""
    authorized_element_count: int = 0
    selected_element_paths: tuple[str, ...] = ()
    dependency_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TreeFileResultView:
    relative_path: str
    operation_id: str
    state: str
    operation_kind: str = ""
    detail: str = ""
    published: bool = False
    deleted: bool = False
    journal_confirmed: bool = False
    reconciliation_required: bool = False
    reconciliation_recorded: bool = False


@dataclass(frozen=True, slots=True)
class TreeDirectoryResultView:
    relative_path: str
    role: str
    state: str
    detail: str = ""
    device: int = 0
    inode: int = 0


@dataclass(frozen=True, slots=True)
class StructuralDirectoryProposalView:
    relative_path: str
    physical_file_count: int = 0
    effective_file_count: int = 0
    indeterminate_file_count: int = 0
    excluded_file_count: int = 0
    membership_rule_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScopeReviewNodeView:
    """One path in an initial scope review tree."""

    relative_path: str
    kind: str
    is_directory: bool
    is_candidate: bool
    checked_by_default: bool = False
    children: tuple["ScopeReviewNodeView", ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceScopeInitializationView:
    """Read-only Master->snapshot and snapshot->Master review proposals."""

    workspace_id: str
    reference_id: str
    snapshot_id: str
    snapshot_manifest_digest: str
    snapshot_root_path: str
    master_root: str
    master_only_nodes: tuple[ScopeReviewNodeView, ...] = ()
    snapshot_only_nodes: tuple[ScopeReviewNodeView, ...] = ()
    master_only_paths: tuple[str, ...] = ()
    snapshot_only_paths: tuple[str, ...] = ()
    master_only_candidate_paths: tuple[str, ...] = ()
    snapshot_only_candidate_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SnapshotExclusionNodeView:
    """One file or directory in a snapshot exclusion proposal tree."""

    relative_path: str
    is_directory: bool
    is_candidate: bool
    physical_file_count: int = 0
    effective_file_count: int = 0
    candidate_file_count: int = 0
    indeterminate_file_count: int = 0
    excluded_file_count: int = 0
    dependency_file_paths: tuple[str, ...] = ()
    membership_rule_paths: tuple[str, ...] = ()
    children: tuple["SnapshotExclusionNodeView", ...] = ()


@dataclass(frozen=True, slots=True)
class SnapshotExclusionProposalView:
    """Hierarchical proposal for one atomic snapshot exclusion operation."""

    workspace_id: str
    reference_id: str
    snapshot_id: str
    snapshot_root_path: str
    snapshot_manifest_digest: str
    rules_revision_id: str
    nodes: tuple[SnapshotExclusionNodeView, ...] = ()
    file_candidates: tuple[str, ...] = ()
    directory_candidates: tuple[str, ...] = ()
    physical_file_count: int = 0
    effective_file_count: int = 0

    @property
    def has_candidates(self) -> bool:
        return bool(self.file_candidates or self.directory_candidates)


@dataclass(frozen=True, slots=True)
class TreeOperationStatusView:
    operation_id: str
    tree_id: str
    workspace_id: str
    reference_id: str
    state: TaskState
    session_state: str = ""
    progress: float = 0.0
    message: str = ""
    revalidation_state: str = ""
    revalidation_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TreeOperationResultView:
    operation_id: str
    tree_id: str
    state: TaskState
    operation_state: OperationState
    session_state: str = ""
    authorization_id: str = ""
    manifest_digest: str = ""
    file_results: tuple[TreeFileResultView, ...] = ()
    directory_results: tuple[TreeDirectoryResultView, ...] = ()
    published_files: tuple[str, ...] = ()
    incorporated_files: tuple[str, ...] = ()
    updated_files: tuple[str, ...] = ()
    deleted_files: tuple[str, ...] = ()
    created_directories: tuple[str, ...] = ()
    reused_directories: tuple[str, ...] = ()
    blocked_elements: tuple[str, ...] = ()
    failed_elements: tuple[str, ...] = ()
    not_executed_elements: tuple[str, ...] = ()
    not_selected_elements: tuple[str, ...] = ()
    unchanged_elements: tuple[str, ...] = ()
    excluded_elements: tuple[str, ...] = ()
    indeterminate_elements: tuple[str, ...] = ()
    reconciliation_required: bool = False
    verification_satisfied: bool = True
    reasons: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    revalidation_state: str = ""
    revalidation_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationExecutionView:
    operation_id: str
    plan_id: str
    state: TaskState
    results: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationResultView:
    operation_id: str
    results: tuple[dict, ...] = ()
    status: ItemResultStatus | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationIdentityView:
    device: int = 0
    inode: int = 0
    mode: int = 0
    size: int = 0
    mtime_ns: int = 0
    ctime_ns: int = 0
    nlink: int = 0


@dataclass(frozen=True, slots=True)
class ReconciliationObservationView:
    role: str
    path: str = ""
    status: str = "UNKNOWN"
    kind: str = ""
    sha256: str = ""
    identity: ReconciliationIdentityView | None = None
    error: str = ""
    matches_expected_source: bool = False
    matches_expected_previous: bool = False
    attribution: str = "UNATTRIBUTED"
    artifact_role: str = ""


@dataclass(frozen=True, slots=True)
class ReconciliationEvidenceView:
    phase: str
    data: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class ReconciliationDiagnosisView:
    intent_id: str
    classification: ReconciliationClassification
    journal_complete: bool = False
    physical_complete: bool = False
    intent_found: bool = False
    operation_id: str = ""
    plan_id: str = ""
    reference_id: str = ""
    relative_path: str = ""
    operation_kind: str = ""
    revision_id: str = ""
    intent_status: str = ""
    created_at: str = ""
    completed_at: str = ""
    expected_source_hash: str = ""
    expected_destination_hash: str = ""
    destination_was_absent: bool = True
    preconditions: dict = field(default_factory=dict)
    evidence: tuple[ReconciliationEvidenceView, ...] = ()
    source: ReconciliationObservationView | None = None
    destination: ReconciliationObservationView | None = None
    temporaries: tuple[ReconciliationObservationView, ...] = ()
    inferences: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    incidents: tuple[str, ...] = ()
    missing_context: tuple[str, ...] = ()
    journal_error: str = ""
    publication_recorded: bool = False
    artifact_association_recorded: bool = False
    artifact_expected_hash: str = ""
    artifact_hash: str = ""
    artifact_identity: ReconciliationIdentityView | None = None
    cleanup_recorded: bool = False
    cleanup_attempted: bool = False
    cleanup_error: str = ""
    publication_reached: bool = False
    publication_verified: bool | None = None
    publication_durability: str = ""
    publication_kind: str = ""
    published_hash: str = ""
    published_identity: ReconciliationIdentityView | None = None
    rollback_state: str = ""
    rollback_detail: str = ""
    post_publication_error: str = ""
    cleanup_eligible: bool = False
    cleanup_confirmed: bool | None = None
    artifact_name: str = ""
    artifact_preserved: bool = False
    artifact_role: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisResultView:
    analysis_id: str
    reference_id: str
    revision_id: str
    validity: Validity
    freshness: Freshness
    entries: tuple[EntryView, ...] = ()
    findings: tuple[FindingView, ...] = ()
    workspace_id: str = ""
    rules_revision_id: str = ""
    master_capture_id: str = ""
    reference_capture_id: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    auxiliary_counts: dict[str, int] = field(default_factory=dict)
    relevant_count: int = 0
    finding_count: int = 0
    scope_state: str = "LEGACY"
    scope_snapshot_id: str = ""
    scope_excluded_paths: tuple[str, ...] = ()
    scope_review_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    clean: bool
    recovered: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True, slots=True)
class RecoveryIncidentView:
    intent_id: str
    conditions: tuple[RecoveryCondition, ...] = ()
    operation_id: str = ""
    plan_id: str = ""
    reference_id: str = ""
    relative_path: str = ""
    operation_kind: str = ""
    intent_status: str = ""
    phases: tuple[str, ...] = ()
    diagnosis: ReconciliationDiagnosisView | None = None
    associated_artifacts: tuple[ReconciliationObservationView, ...] = ()
    unattributed_artifacts: tuple[ReconciliationObservationView, ...] = ()
    incidents: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    missing_context: tuple[str, ...] = ()
    complete: bool = False
    journal_complete: bool = False
    physical_complete: bool = False
    context_verified: bool = False
    context_error: str = ""
    workspace_id: str = ""
    master_root: str = ""
    reference_root: str = ""
    journal_error: str = ""
    # Procedencia histórica registrada por la ejecución interrumpida.
    historical_master_root: str = ""
    historical_reference_root: str = ""
    historical_verified: bool = False
    historical_error: str = ""
    # La identidad física (device/inode) de las raíces no se registra en el
    # intent: se distingue de una verificación completa.
    physical_verified: bool = False


@dataclass(frozen=True, slots=True)
class RecoveryIncidentPage:
    incidents: tuple[RecoveryIncidentView, ...] = ()
    total: int = 0
    complete: bool = False
    journal_error: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionRecoveryAssessment:
    """Read-only verdict on whether a blocking execution can be recovered."""

    execution_id: str
    state: str = ""
    recoverable: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RecoveryActionContextView:
    workspace_id: str = ""
    master_root: str = ""
    reference_root: str = ""
    verified: bool = False
    explicit: bool = False
    error: str = ""
    missing_context: tuple[str, ...] = ()
    historical_master_root: str = ""
    historical_reference_root: str = ""
    historical_verified: bool = False
    historical_error: str = ""
    physical_verified: bool = False


@dataclass(frozen=True, slots=True)
class RecoveryActionView:
    action_id: str
    intent_id: str
    action_type: RecoveryActionType
    target: str = ""
    admissible: bool = False
    reason: str = ""
    preconditions: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    certainty: RecoveryActionCertainty = RecoveryActionCertainty.UNKNOWN
    invalidation_conditions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecoveryActionPlanView:
    plan_id: str
    intent_id: str
    incident_id: str
    state: RecoveryPlanState = RecoveryPlanState.PROPOSED
    execution_authorized: bool = False
    fingerprint: str = ""
    context: RecoveryActionContextView = field(default_factory=RecoveryActionContextView)
    evidence_sources: tuple[str, ...] = ()
    actions: tuple[RecoveryActionView, ...] = ()
    admissible_action_ids: tuple[str, ...] = ()
    rejected_action_ids: tuple[str, ...] = ()
    incident_conditions: tuple[RecoveryCondition, ...] = ()
    preconditions: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    invalidation_conditions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RecoveryActionResultView:
    action_id: str
    intent_id: str
    plan_id: str
    action_type: RecoveryActionType
    state: RecoveryExecutionState
    message: str = ""
    fingerprint: str = ""
    physical_changed: bool = False
    evidence_recorded: bool = False
    evidence_phases: tuple[str, ...] = ()
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    artifact_name: str = ""
    preserved_artifacts: tuple[str, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class SnapshotEntryView:
    relative_path: str
    kind: str
    content_hash: str = ""
    link_target: str = ""
    mode: int = 0
    size: int = 0


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotView:
    snapshot_id: str
    workspace_id: str
    reference_id: str
    sequence: int
    accepted_at: str
    capture_id: str
    workspace_revision_id: str
    root_path: str
    root_normalization: str
    manifest_digest: str
    entry_count: int
    rules_revision_id: str = ""
    previous_snapshot_id: str = ""
    entries: tuple[SnapshotEntryView, ...] = ()
    root_device: int = 0
    root_inode: int = 0


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotStateView:
    workspace_id: str
    reference_id: str
    state: SnapshotState = SnapshotState.NO_ACCEPTED_PSR
    active: ReferenceSnapshotView | None = None
    previous: ReferenceSnapshotView | None = None


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotAcceptanceView:
    snapshot: ReferenceSnapshotView
    accepted: bool
    idempotent: bool = False


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotAcceptanceStatusView:
    acceptance_id: str
    workspace_id: str
    reference_id: str
    state: AcceptanceState
    message: str = ""
    progress: float | None = None

    def __post_init__(self) -> None:
        for name in ("acceptance_id", "workspace_id", "reference_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.state, AcceptanceState):
            raise ValueError("state must be an AcceptanceState")
        if not isinstance(self.message, str):
            raise ValueError("message must be a string")
        if self.progress is not None:
            if (
                isinstance(self.progress, bool)
                or not isinstance(self.progress, (int, float))
                or not 0.0 <= float(self.progress) <= 1.0
            ):
                raise ValueError("progress must be between 0 and 1 or None")


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotAcceptanceResultView:
    acceptance_id: str
    state: AcceptanceState
    acceptance: ReferenceSnapshotAcceptanceView | None = None
    error_type: str = ""
    error_message: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.acceptance_id, str) or not self.acceptance_id:
            raise ValueError("acceptance_id must be a non-empty string")
        if not isinstance(self.state, AcceptanceState):
            raise ValueError("state must be an AcceptanceState")
        if self.state not in {
            AcceptanceState.COMPLETED,
            AcceptanceState.FAILED,
            AcceptanceState.CANCELLED,
        }:
            raise ValueError("acceptance result must be terminal")
        if self.acceptance is not None and not isinstance(
            self.acceptance, ReferenceSnapshotAcceptanceView
        ):
            raise ValueError(
                "acceptance must be a ReferenceSnapshotAcceptanceView or None"
            )
        if not isinstance(self.error_type, str):
            raise ValueError("error_type must be a string")
        if not isinstance(self.error_message, str):
            raise ValueError("error_message must be a string")
        if self.state is AcceptanceState.COMPLETED:
            if self.acceptance is None:
                raise ValueError("completed acceptance requires a result")
            if self.error_type or self.error_message:
                raise ValueError("completed acceptance cannot contain an error")
        elif self.state is AcceptanceState.FAILED:
            if self.acceptance is not None:
                raise ValueError("failed acceptance cannot contain a result")
            if not self.error_type and not self.error_message:
                raise ValueError("failed acceptance requires error information")
        elif self.acceptance is not None:
            raise ValueError("cancelled acceptance cannot contain a result")


@dataclass(frozen=True, slots=True)
class PsrComparisonEntryView:
    relative_path: str
    category: str
    permissions_different: bool = False
    snapshot_kind: str = ""
    current_kind: str = ""
    evidence: tuple[str, ...] = ()
    temporal_state: str = ""
    temporal_reason: str = ""


@dataclass(frozen=True, slots=True)
class PsrRelationResultView:
    relation: str
    status: str
    snapshot_id: str
    entries: tuple[PsrComparisonEntryView, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    causes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PsrComparisonView:
    analysis_id: str = ""
    reference_id: str = ""
    workspace_revision: str = ""
    snapshot_id: str = ""
    status: str = "NO_ACCEPTED_PSR"
    validity: Validity | None = None
    freshness: Freshness = Freshness.CURRENT
    causes: tuple[str, ...] = ()
    psr_reference: PsrRelationResultView | None = None
    psr_master: PsrRelationResultView | None = None
