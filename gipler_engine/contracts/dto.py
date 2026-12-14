"""Technical DTOs exchanged with infrastructure ports.

They are deliberately independent from domain entities.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .results import SnapshotState


@dataclass(frozen=True, slots=True)
class CaptureRequest:
    root_id: str
    root_path: str
    revision_id: str
    normalization: str = "nfc"
    cancellation: object | None = None


@dataclass(frozen=True, slots=True)
class CaptureResultDTO:
    root_id: str
    status: str
    entries: tuple[dict, ...] = ()
    errors: tuple[str, ...] = ()
    availability: str = "AVAILABLE"
    started_at: str = ""
    finished_at: str = ""
    unstable: tuple[str, ...] = ()
    capture_id: str = ""
    cancelled: bool = False
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    normalization: str = ""
    secure: bool = False


@dataclass(frozen=True, slots=True)
class HashRequest:
    path: str
    algorithm: str = "sha256"
    cancellation: object | None = None
    parent_path: str = ""
    name: str = ""
    expected_dev: int | None = None
    expected_ino: int | None = None
    expected_parent_dev: int | None = None
    expected_parent_ino: int | None = None


@dataclass(frozen=True, slots=True)
class HashResultDTO:
    path: str
    algorithm: str
    value: str = ""
    error: str = ""
    size: int = 0
    mode: int = 0
    mtime: float = 0.0


@dataclass(frozen=True, slots=True)
class InitialScopeDTO:
    state: str = "PENDING"
    snapshot_id: str = ""
    manifest_digest: str = ""
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    excluded_master_paths: tuple[str, ...] = ()
    initialized_at: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceConfigDTO:
    reference_id: str
    name: str
    analysis_root: str
    sync_destination: str = ""
    enabled: bool = True
    capabilities: tuple[str, ...] = ()
    normalization: str = "nfc"
    status: str = "ACTIVE"
    availability: str = "AVAILABLE"
    initial_scope: InitialScopeDTO | None = None


@dataclass(frozen=True, slots=True)
class MembershipRuleDTO:
    reference_id: str
    domain: str
    relative_path: str


@dataclass(frozen=True, slots=True)
class RuleSetDTO:
    reference_id: str
    rules: tuple[MembershipRuleDTO, ...] = ()
    revision_id: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceConfigDTO:
    schema_version: int = 1
    workspace_id: str = ""
    name: str = ""
    master_root: str = ""
    references: tuple[ReferenceConfigDTO, ...] = ()
    rules: tuple[MembershipRuleDTO, ...] = ()
    revision_id: str = ""
    normalization: str = "nfc"


@dataclass(frozen=True, slots=True)
class GitObservationRequest:
    reference_id: str
    root_path: str


@dataclass(frozen=True, slots=True)
class GitObservationDTO:
    reference_id: str
    available: bool = False
    branch: str = ""
    files: tuple[dict, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class GitCommandDTO:
    reference_id: str
    kind: str
    arguments: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True, slots=True)
class GitCommandResultDTO:
    ok: bool
    kind: str
    message: str = ""
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True, slots=True)
class PublishRequest:
    intent_id: str
    source_path: str
    destination_path: str
    entry_kind: str
    expected_source_hash: str = ""
    expected_previous_hash: str = ""
    expected_destination_absent: bool = True
    expected_parent_identity: dict = field(default_factory=dict)
    preserve_permissions: bool = True
    cancellation: object | None = None
    association_recorder: object | None = None


@dataclass(frozen=True, slots=True)
class PublishResultDTO:
    status: str
    published: bool = False
    verified: bool = False
    durability: str = "unconfirmed"
    detail: str = ""
    post_publication_error: str = ""
    cleanup_eligible: bool = False
    cleanup_confirmed: bool = False
    artifact_name: str = ""
    artifact_preserved: bool = False
    artifact_role: str = ""
    artifact_hash: str = ""
    artifact_identity: dict = field(default_factory=dict)
    published_hash: str = ""
    published_identity: dict = field(default_factory=dict)
    rollback_state: str = "NOT_APPLICABLE"
    rollback_detail: str = ""


@dataclass(frozen=True, slots=True)
class DeletionResultDTO:
    status: str
    deleted: bool = False
    durability: str = "unconfirmed"
    detail: str = ""
    device: int = 0
    inode: int = 0
    size: int = 0
    sha256: str = ""


@dataclass(frozen=True, slots=True)
class OperationIntentDTO:
    intent_id: str
    operation_id: str
    plan_id: str
    reference_id: str
    relative_path: str
    operation_kind: str
    revision_id: str
    preconditions: dict = field(default_factory=dict)
    direction: str = ""
    source_root_path: str = ""
    destination_root_path: str = ""
    tree_execution_id: str = ""
    tree_unit_id: str = ""


@dataclass(frozen=True, slots=True)
class FileExecutionRecordDTO:
    execution_id: str
    process_instance_id: str
    plan_id: str
    workspace_id: str
    reference_id: str
    analysis_id: str = ""
    revision_id: str = ""
    state: str = "ACTIVE"
    message: str = ""
    results: tuple[dict, ...] = ()
    result_status: str = ""
    created_at: str = ""
    updated_at: str = ""
    terminal_at: str = ""

    @property
    def terminal(self) -> bool:
        return self.state in {
            "COMPLETED", "PARTIAL", "FAILED", "CANCELLED",
            "RECONCILIATION_REQUIRED", "UNKNOWN", "INTERRUPTED",
        }


@dataclass(frozen=True, slots=True)
class OperationEvidenceDTO:
    intent_id: str
    phase: str
    data: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class RecoveryCandidateDTO:
    intent_id: str
    operation_id: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class JournalIntentRecordDTO:
    intent_id: str
    operation_id: str
    plan_id: str
    reference_id: str
    relative_path: str
    operation_kind: str
    revision_id: str
    preconditions: dict = field(default_factory=dict)
    created_at: str = ""
    status: str = ""
    completed_at: str = ""
    direction: str = ""
    source_root_path: str = ""
    destination_root_path: str = ""
    tree_execution_id: str = ""
    tree_unit_id: str = ""


@dataclass(frozen=True, slots=True)
class JournalSnapshotDTO:
    """A consistent, read-only snapshot of one intent and its evidence."""

    intent: JournalIntentRecordDTO | None = None
    evidence: tuple[OperationEvidenceDTO, ...] = ()
    complete: bool = False
    error: str = ""


@dataclass(frozen=True, slots=True)
class JournalCollectionDTO:
    snapshots: tuple[JournalSnapshotDTO, ...] = ()
    complete: bool = False
    error: str = ""


@dataclass(frozen=True, slots=True)
class RootIdentityDTO:
    root_id: str
    path: str
    normalization: str = "nfc"
    device: int = 0
    inode: int = 0


@dataclass(frozen=True, slots=True)
class SnapshotIdentityDTO:
    workspace_id: str
    reference_id: str
    snapshot_id: str
    sequence: int


@dataclass(frozen=True, slots=True)
class SnapshotMetadataDTO:
    accepted_at: str
    capture_id: str
    workspace_revision_id: str
    root_identity: RootIdentityDTO
    capture_status: str
    capture_availability: str
    capture_secure: bool
    rules_revision_id: str = ""
    capture_started_at: str = ""
    capture_finished_at: str = ""
    capture_errors: tuple[str, ...] = ()
    capture_unstable: tuple[str, ...] = ()
    capture_cancelled: bool = False


@dataclass(frozen=True, slots=True)
class SnapshotEntryDTO:
    relative_path: str
    kind: str
    content_hash: str = ""
    hash_algorithm: str = "sha256"
    link_target: str = ""
    mode: int = 0
    size: int = 0


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotDTO:
    identity: SnapshotIdentityDTO
    metadata: SnapshotMetadataDTO
    entries: tuple[SnapshotEntryDTO, ...] = ()
    manifest_digest: str = ""
    previous_snapshot_id: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotStateDTO:
    workspace_id: str
    reference_id: str
    state: SnapshotState = SnapshotState.NO_ACCEPTED_PSR
    active: ReferenceSnapshotDTO | None = None
    previous: ReferenceSnapshotDTO | None = None


@dataclass(frozen=True, slots=True)
class SnapshotAcceptanceResultDTO:
    snapshot: ReferenceSnapshotDTO
    accepted: bool
    idempotent: bool = False


@dataclass(frozen=True, slots=True)
class PhysicalIdentityDTO:
    device: int = 0
    inode: int = 0
    mode: int = 0
    size: int = 0
    mtime_ns: int = 0
    ctime_ns: int = 0
    nlink: int = 0


@dataclass(frozen=True, slots=True)
class PhysicalObservationDTO:
    role: str
    path: str = ""
    status: str = "UNKNOWN"
    kind: str = ""
    sha256: str = ""
    identity: PhysicalIdentityDTO | None = None
    error: str = ""


@dataclass(frozen=True, slots=True)
class PhysicalObservationSetDTO:
    source: PhysicalObservationDTO
    destination: PhysicalObservationDTO
    temporaries: tuple[PhysicalObservationDTO, ...] = ()
    complete: bool = True
    error: str = ""
