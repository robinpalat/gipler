"""Durable identity and locking contracts for tree executions."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum


class TreeExecutionDurableState(StrEnum):
    PREPARED = "PREPARED"
    ACTIVE = "ACTIVE"
    VERIFYING = "VERIFYING"
    VERIFIED_PENDING_RELEASE = "VERIFIED_PENDING_RELEASE"
    CLOSED = "CLOSED"
    FAILED = "FAILED"
    PARTIAL = "PARTIAL"
    BLOCKED = "BLOCKED"
    STALE = "STALE"
    CANCELLED = "CANCELLED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class TreeRecoveryState(StrEnum):
    NONE = "NONE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"


class TreeDestinationLockState(StrEnum):
    ACTIVE = "ACTIVE"
    RELEASE_PENDING = "RELEASE_PENDING"
    RELEASED = "RELEASED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


class DurableTreeLockCategory(StrEnum):
    ACTIVE_CURRENT = "ACTIVE_CURRENT"
    ACTIVE_FOREIGN = "ACTIVE_FOREIGN"
    EXPIRED = "EXPIRED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    RELEASED = "RELEASED"
    INCONSISTENT = "INCONSISTENT"


def normalize_destination_path(path: str) -> str:
    """Normalize destination paths with the same lexical rules as reservations."""
    if not isinstance(path, str) or not path:
        raise ValueError("destination path is required")
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


@dataclass(frozen=True, slots=True)
class ProcessInstanceDTO:
    instance_id: str
    process_id: int
    started_at: str
    heartbeat_at: str


@dataclass(frozen=True, slots=True)
class TreeExecutionIdentityDTO:
    execution_id: str
    process_instance_id: str
    workspace_id: str
    reference_id: str
    workspace_revision_id: str
    analysis_id: str
    tree_id: str
    manifest_digest: str
    authorization_id: str
    direction: str
    root_relative_path: str
    source_root_id: str
    source_root_path: str
    source_device: int
    source_inode: int
    destination_root_id: str
    destination_root_path: str
    destination_device: int
    destination_inode: int
    rules_revision_id: str
    master_capture_id: str
    reference_capture_id: str
    state: TreeExecutionDurableState
    recovery_state: TreeRecoveryState
    fencing_token: int
    created_at: str
    updated_at: str
    heartbeat_at: str


@dataclass(frozen=True, slots=True)
class TreeExecutionManifestDTO:
    execution_id: str
    manifest: dict = field(default_factory=dict)
    authorization: dict = field(default_factory=dict)
    manifest_digest: str = ""
    authorization_digest: str = ""
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class TreeDestinationLockDTO:
    normalized_path: str
    execution_id: str
    process_instance_id: str
    fencing_token: int
    state: TreeDestinationLockState
    acquired_at: str
    heartbeat_at: str
    released_at: str = ""


@dataclass(frozen=True, slots=True)
class TreeExecutionOpenDTO:
    identity: TreeExecutionIdentityDTO
    manifest: TreeExecutionManifestDTO
    lock: TreeDestinationLockDTO


class TreeDirectoryUnitState(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    INTENT_RECORDED = "INTENT_RECORDED"
    EFFECT_OBSERVED = "EFFECT_OBSERVED"
    CONFIRMED = "CONFIRMED"
    NOT_APPLIED = "NOT_APPLIED"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class TreeDirectoryIntentState(StrEnum):
    NOT_RECORDED = "NOT_RECORDED"
    RECORDED = "RECORDED"


class TreeDirectoryEffectState(StrEnum):
    NOT_OBSERVED = "NOT_OBSERVED"
    OBSERVED = "OBSERVED"
    ABSENT = "ABSENT"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"


class TreeDirectoryVerificationState(StrEnum):
    PENDING = "PENDING"
    VALID = "VALID"
    INVALID = "INVALID"
    AMBIGUOUS = "AMBIGUOUS"


class TreeDirectoryCleanupState(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"
    CLEANUP_INTENT_RECORDED = "CLEANUP_INTENT_RECORDED"
    CLEANED_CONFIRMED = "CLEANED_CONFIRMED"
    CLEANUP_FAILED = "CLEANUP_FAILED"
    CLEANUP_AMBIGUOUS = "CLEANUP_AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class TreeDirectoryUnitDTO:
    unit_id: str
    execution_id: str
    relative_path: str
    role: str
    state: TreeDirectoryUnitState
    intent_state: TreeDirectoryIntentState
    effect_state: TreeDirectoryEffectState
    verification_state: TreeDirectoryVerificationState
    cleanup_state: TreeDirectoryCleanupState
    device: int = 0
    inode: int = 0
    mode: int = 0
    detail: str = ""
    intent_at: str = ""
    observed_at: str = ""
    confirmed_at: str = ""
    cleanup_intent_at: str = ""
    cleanup_completed_at: str = ""


class TreeFileUnitState(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    INTENT_RECORDED = "INTENT_RECORDED"
    INDIVIDUAL_INTENT_LINKED = "INDIVIDUAL_INTENT_LINKED"
    PUBLICATION_OBSERVED = "PUBLICATION_OBSERVED"
    CONFIRMED = "CONFIRMED"
    DELETED = "DELETED"
    NOT_APPLIED = "NOT_APPLIED"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    DIVERGED = "DIVERGED"


class TreeFileIntentState(StrEnum):
    NOT_RECORDED = "NOT_RECORDED"
    RECORDED = "RECORDED"


class TreeFilePublicationState(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    INDIVIDUAL_LINKED = "INDIVIDUAL_LINKED"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    DELETED = "DELETED"
    NOT_APPLIED = "NOT_APPLIED"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"


class TreeFileVerificationState(StrEnum):
    PENDING = "PENDING"
    VALID = "VALID"
    INVALID = "INVALID"
    AMBIGUOUS = "AMBIGUOUS"
    DIVERGED = "DIVERGED"


@dataclass(frozen=True, slots=True)
class TreeFileUnitDTO:
    unit_id: str
    execution_id: str
    relative_path: str
    operation_id: str
    operation_kind: str
    direction: str
    expected_hash: str
    state: TreeFileUnitState
    intent_state: TreeFileIntentState
    publication_state: TreeFilePublicationState
    verification_state: TreeFileVerificationState
    source_device: int = 0
    source_inode: int = 0
    individual_intent_id: str = ""
    published_hash: str = ""
    destination_device: int = 0
    destination_inode: int = 0
    detail: str = ""
    intent_at: str = ""
    individual_linked_at: str = ""
    published_at: str = ""
    verified_at: str = ""
    confirmed_at: str = ""


class TreeFinalVerificationState(StrEnum):
    PENDING = "PENDING"
    VALID = "VALID"
    DIVERGED = "DIVERGED"
    BLOCKED = "BLOCKED"


class TreeJournalConsistencyState(StrEnum):
    UNKNOWN = "UNKNOWN"
    VALID = "VALID"
    INCONSISTENT = "INCONSISTENT"


class TreeFinalReleaseState(StrEnum):
    PENDING = "PENDING"
    RELEASED = "RELEASED"
    HELD = "HELD"
    UNCERTAIN = "UNCERTAIN"


@dataclass(frozen=True, slots=True)
class TreeExecutionFinalResultDTO:
    execution_id: str
    manifest_digest: str
    authorization_id: str
    direction: str
    state: str
    verification_state: TreeFinalVerificationState
    consistency_state: TreeJournalConsistencyState
    release_state: TreeFinalReleaseState
    result: dict
    authorized_count: int
    confirmed_count: int
    not_applied_count: int
    failed_count: int
    ambiguous_count: int
    reasons: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    verified_at: str = ""
    closed_at: str = ""
    created_at: str = ""
