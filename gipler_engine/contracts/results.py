"""Public status and result value objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Validity(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INVALID = "INVALID"


class Freshness(StrEnum):
    CURRENT = "CURRENT"
    STALE = "STALE"


class TemporalState(StrEnum):
    MASTER_APPARENTLY_NEWER = "MASTER_APPARENTLY_NEWER"
    UNDETERMINED = "UNDETERMINED"


class SnapshotState(StrEnum):
    NO_ACCEPTED_PSR = "NO_ACCEPTED_PSR"
    ACCEPTED = "ACCEPTED"


class ScopeState(StrEnum):
    LEGACY = "LEGACY"
    PENDING = "PENDING"
    COMPLETE = "COMPLETE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class AcceptanceState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class TaskState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    UNKNOWN = "UNKNOWN"


class OperationState(StrEnum):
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


class RecoveryActionType(StrEnum):
    KEEP_ARTIFACT = "KEEP_ARTIFACT"
    REMOVE_STAGING = "REMOVE_STAGING"
    RESTORE_PREVIOUS_CONTENT = "RESTORE_PREVIOUS_CONTENT"
    VERIFY_DESTINATION = "VERIFY_DESTINATION"
    NO_ACTION = "NO_ACTION"
    MANUAL_REVIEW = "MANUAL_REVIEW"


# Única fuente de acciones de recuperación realmente ejecutables por el
# executor. El resto son informativas o de revisión manual.
EXECUTABLE_RECOVERY_ACTIONS = frozenset({
    RecoveryActionType.REMOVE_STAGING,
    RecoveryActionType.RESTORE_PREVIOUS_CONTENT,
})


class RecoveryActionCertainty(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNKNOWN = "UNKNOWN"


class RecoveryPlanState(StrEnum):
    PROPOSED = "PROPOSED"
    BLOCKED = "BLOCKED"
    OBSOLETE = "OBSOLETE"


class RecoveryExecutionState(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    BLOCKED = "BLOCKED"
    STALE = "STALE"
    FAILED = "FAILED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class RecoveryCondition(StrEnum):
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PUBLICATION_UNCERTAIN = "PUBLICATION_UNCERTAIN"
    ARTIFACT_RETAINED = "ARTIFACT_RETAINED"
    ARTIFACT_MISSING = "ARTIFACT_MISSING"
    ARTIFACT_DIVERGED = "ARTIFACT_DIVERGED"
    CLEANUP_UNCONFIRMED = "CLEANUP_UNCONFIRMED"
    ROLLBACK_UNSAFE = "ROLLBACK_UNSAFE"
    EVIDENCE_INCONSISTENT = "EVIDENCE_INCONSISTENT"
    RECOVERY_INCOMPLETE = "RECOVERY_INCOMPLETE"
    UNKNOWN = "UNKNOWN"


class ReconciliationClassification(StrEnum):
    CONFIRMED_AT_PUBLISH_TIME = "CONFIRMED_AT_PUBLISH_TIME"
    PUBLISHED_NOT_JOURNAL_CONFIRMED = "PUBLISHED_NOT_JOURNAL_CONFIRMED"
    PUBLICATION_OUTCOME_MISSING = "PUBLICATION_OUTCOME_MISSING"
    NOT_PUBLISHED = "NOT_PUBLISHED"
    DESTINATION_DIVERGED = "DESTINATION_DIVERGED"
    ROLLBACK_UNSAFE = "ROLLBACK_UNSAFE"
    EVIDENCE_INCONSISTENT = "EVIDENCE_INCONSISTENT"
    RECOVERY_INCOMPLETE = "RECOVERY_INCOMPLETE"
    UNKNOWN = "UNKNOWN"


class ItemResultStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"
    FAILED_PREPARATION = "FAILED_PREPARATION"
    FAILED_PUBLICATION = "FAILED_PUBLICATION"
    FAILED_VERIFICATION = "FAILED_VERIFICATION"
    FAILED_RECOVERY = "FAILED_RECOVERY"
    UNCONFIRMED = "UNCONFIRMED"


@dataclass(frozen=True, slots=True)
class CancelResult:
    task_id: str
    accepted: bool
    state: TaskState
    message: str = ""


@dataclass(frozen=True, slots=True)
class ShutdownReport:
    clean: bool
    pending_tasks: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True, slots=True)
class RevisionResult:
    workspace_id: str
    revision_id: str
