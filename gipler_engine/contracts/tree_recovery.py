"""Immutable read-only diagnostics for durable tree executions."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum, StrEnum
from typing import Any, Mapping

from .tree_durable import (
    TreeExecutionFinalResultDTO,
    TreeExecutionIdentityDTO,
)


class TreeRecoveryClassification(StrEnum):
    CLEANLY_CLOSED = "CLEANLY_CLOSED"
    INTERRUPTED = "INTERRUPTED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    EVIDENCE_INCONSISTENT = "EVIDENCE_INCONSISTENT"
    PHYSICAL_DIVERGENCE = "PHYSICAL_DIVERGENCE"
    ACTIVE_OR_UNKNOWN = "ACTIVE_OR_UNKNOWN"


class TreeRecoveryObservationState(StrEnum):
    OBSERVED = "OBSERVED"
    ABSENT = "ABSENT"
    SYMLINK = "SYMLINK"
    UNSAFE_PATH = "UNSAFE_PATH"
    ACCESS_ERROR = "ACCESS_ERROR"
    UNSTABLE = "UNSTABLE"
    UNKNOWN = "UNKNOWN"


class TreeRecoveryUnitClassification(StrEnum):
    CONFIRMED = "CONFIRMED"
    NOT_APPLIED = "NOT_APPLIED"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"
    DIVERGED = "DIVERGED"
    MISSING = "MISSING"
    UNEXPECTED = "UNEXPECTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class TreeRecoveryDirectoryUnitDTO:
    relative_path: str
    role: str
    durable_state: str
    intent_state: str
    effect_state: str
    verification_state: str
    cleanup_state: str
    unit_id: str = ""
    device: int = 0
    inode: int = 0
    mode: int = 0
    observed_state: TreeRecoveryObservationState = (
        TreeRecoveryObservationState.UNKNOWN
    )
    observed_kind: str = ""
    observed_device: int = 0
    observed_inode: int = 0
    classification: TreeRecoveryUnitClassification = (
        TreeRecoveryUnitClassification.UNKNOWN
    )
    detail: str = ""
    intent_at: str = ""
    observed_at: str = ""
    confirmed_at: str = ""
    cleanup_intent_at: str = ""
    cleanup_completed_at: str = ""


@dataclass(frozen=True, slots=True)
class TreeRecoveryFileUnitDTO:
    relative_path: str
    operation_id: str
    operation_kind: str
    direction: str
    durable_state: str
    publication_state: str
    verification_state: str
    unit_id: str = ""
    intent_state: str = ""
    individual_intent_id: str = ""
    individual_status: str = ""
    individual_phases: tuple[str, ...] = ()
    individual_evidence: tuple[dict, ...] = ()
    individual_intent: dict = field(default_factory=dict)
    individual_classification: str = ""
    expected_hash: str = ""
    published_hash: str = ""
    source_device: int = 0
    source_inode: int = 0
    destination_device: int = 0
    destination_inode: int = 0
    observed_state: TreeRecoveryObservationState = (
        TreeRecoveryObservationState.UNKNOWN
    )
    observed_kind: str = ""
    observed_hash: str = ""
    observed_device: int = 0
    observed_inode: int = 0
    journal_consistency: str = "UNKNOWN"
    classification: TreeRecoveryUnitClassification = (
        TreeRecoveryUnitClassification.UNKNOWN
    )
    detail: str = ""
    intent_at: str = ""
    individual_linked_at: str = ""
    published_at: str = ""
    verified_at: str = ""
    confirmed_at: str = ""


@dataclass(frozen=True, slots=True)
class TreeRecoveryLockDTO:
    normalized_path: str = ""
    execution_id: str = ""
    process_instance_id: str = ""
    fencing_token: int = 0
    state: str = "ABSENT"
    acquired_at: str = ""
    heartbeat_at: str = ""
    released_at: str = ""
    lease_expired: bool = False
    physical_lock_state: str = "UNKNOWN"
    related_locks: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TreeRecoveryCaptureDTO:
    root_id: str = ""
    revision_id: str = ""
    capture_id: str = ""
    status: str = ""
    availability: str = ""
    secure: bool = False
    cancelled: bool = False
    errors: tuple[str, ...] = ()
    unstable: tuple[str, ...] = ()
    started_at: str = ""
    finished_at: str = ""
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    normalization: str = ""


@dataclass(frozen=True, slots=True)
class TreeRecoverySummaryDTO:
    directory_total: int = 0
    file_total: int = 0
    confirmed: int = 0
    not_applied: int = 0
    failed: int = 0
    ambiguous: int = 0
    divergent: int = 0
    missing: int = 0
    unexpected: int = 0
    pending: int = 0


@dataclass(frozen=True, slots=True)
class TreeRecoveryReport:
    execution_id: str
    workspace_id: str = ""
    reference_id: str = ""
    tree_id: str = ""
    manifest_digest: str = ""
    authorization_id: str = ""
    direction: str = ""
    root_relative_path: str = ""
    process_instance_id: str = ""
    execution_state: str = ""
    recovery_state: str = ""
    fencing_token: int = 0
    inspected_at: str = ""
    journal_complete: bool = False
    physical_complete: bool = False
    manifest: dict = field(default_factory=dict)
    authorization: dict = field(default_factory=dict)
    authorization_digest: str = ""
    manifest_created_at: str = ""
    capture: TreeRecoveryCaptureDTO | None = None
    classifications: tuple[TreeRecoveryClassification, ...] = ()
    execution: TreeExecutionIdentityDTO | None = None
    final_result: TreeExecutionFinalResultDTO | None = None
    lock: TreeRecoveryLockDTO = field(default_factory=TreeRecoveryLockDTO)
    directories: tuple[TreeRecoveryDirectoryUnitDTO, ...] = ()
    files: tuple[TreeRecoveryFileUnitDTO, ...] = ()
    root_observed_state: TreeRecoveryObservationState = (
        TreeRecoveryObservationState.UNKNOWN
    )
    root_observed_kind: str = ""
    root_observed_device: int = 0
    root_observed_inode: int = 0
    root_classification: TreeRecoveryUnitClassification = (
        TreeRecoveryUnitClassification.UNKNOWN
    )
    unexpected_paths: tuple[str, ...] = ()
    summary: TreeRecoverySummaryDTO = field(default_factory=TreeRecoverySummaryDTO)
    uncertainties: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    journal_error: str = ""

    @property
    def has_classification(self) -> bool:
        return bool(self.classifications)

    @property
    def root(self) -> TreeRecoveryDirectoryUnitDTO | None:
        for item in self.directories:
            if item.relative_path == self.root_relative_path:
                return item
        return None

    def canonical_payload(self) -> dict:
        """Return the deterministic, JSON-compatible report representation."""
        return canonical_tree_recovery_report(self)

    def canonical_json(self) -> str:
        """Return the canonical UTF-8-safe JSON text for this report."""
        return tree_recovery_report_json(self)

    def digest(self) -> str:
        """Return the SHA-256 identity of this exact report."""
        return tree_recovery_report_digest(self)

    @property
    def report_digest(self) -> str:
        """Alias for the canonical SHA-256 identity."""
        return self.digest()

    def verify_digest(self, digest: str) -> bool:
        """Return True only when ``digest`` matches this report exactly."""
        return verify_tree_recovery_report_digest(self, digest)


TREE_RECOVERY_REPORT_FORMAT = "gipler.tree_recovery_report.v1"
TREE_RECOVERY_REPORT_DIGEST_ALGORITHM = "sha256"


def canonical_tree_recovery_report(report: TreeRecoveryReport) -> dict:
    """Build the versioned, deterministic representation of a report.

    The representation includes the complete report recursively. Mapping keys
    must be strings; maps are serialized with sorted keys. Sequence order is
    preserved because it is part of the report as emitted by the diagnostic.
    Timestamps are retained verbatim so a digest identifies the exact report,
    not just its apparent physical state.
    """
    if not isinstance(report, TreeRecoveryReport):
        raise TypeError("report must be a TreeRecoveryReport")
    return {
        "format": TREE_RECOVERY_REPORT_FORMAT,
        "digest_algorithm": TREE_RECOVERY_REPORT_DIGEST_ALGORITHM,
        "report": _canonical_value(report),
    }


def tree_recovery_report_json(report: TreeRecoveryReport) -> str:
    """Serialize a report canonically without lossy normalization."""
    payload = canonical_tree_recovery_report(report)
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def tree_recovery_report_digest(report: TreeRecoveryReport) -> str:
    """Return the SHA-256 digest of the canonical report JSON."""
    encoded = tree_recovery_report_json(report).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_tree_recovery_report_digest(
    report: TreeRecoveryReport, digest: str
) -> bool:
    """Verify a declared report digest without implying freshness/authority."""
    candidate = str(digest or "").strip().lower()
    if len(candidate) != 64 or any(
        character not in "0123456789abcdef" for character in candidate
    ):
        return False
    return hmac.compare_digest(tree_recovery_report_digest(report), candidate)


def _canonical_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _canonical_value(getattr(value, item.name))
            for item in fields(value)
        }
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("canonical mapping keys must be strings")
            if key in result:
                raise ValueError("canonical mapping keys must be unique")
            result[key] = _canonical_value(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("canonical reports cannot contain NaN or infinity")
        return value
    raise TypeError(
        f"unsupported canonical report value: {type(value).__name__}"
    )
