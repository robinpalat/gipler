"""Immutable domain model for read-only reconciliation diagnosis."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class ReconciliationClassification(StrEnum):
    CONFIRMED_AT_PUBLISH_TIME = "CONFIRMED_AT_PUBLISH_TIME"
    PUBLISHED_NOT_JOURNAL_CONFIRMED = "PUBLISHED_NOT_JOURNAL_CONFIRMED"
    PUBLICATION_OUTCOME_MISSING = "PUBLICATION_OUTCOME_MISSING"
    NOT_PUBLISHED = "NOT_PUBLISHED"
    DESTINATION_DIVERGED = "DESTINATION_DIVERGED"
    ROLLBACK_UNSAFE = "ROLLBACK_UNSAFE"
    EVIDENCE_INCONSISTENT = "EVIDENCE_INCONSISTENT"
    UNKNOWN = "UNKNOWN"


class ObservationStatus(StrEnum):
    OBSERVED = "OBSERVED"
    ABSENT = "ABSENT"
    SYMLINK = "SYMLINK"
    UNSAFE_PATH = "UNSAFE_PATH"
    ACCESS_ERROR = "ACCESS_ERROR"
    UNSTABLE = "UNSTABLE"
    UNKNOWN = "UNKNOWN"


class ObservationKind(StrEnum):
    NONE = "NONE"
    FILE = "FILE"
    DIRECTORY = "DIRECTORY"
    SYMLINK = "SYMLINK"
    OTHER = "OTHER"


@dataclass(frozen=True, slots=True)
class PhysicalIdentity:
    device: int = 0
    inode: int = 0
    mode: int = 0
    size: int = 0
    mtime_ns: int = 0
    ctime_ns: int = 0
    nlink: int = 0


@dataclass(frozen=True, slots=True)
class PhysicalObservation:
    role: str
    path: str = ""
    status: ObservationStatus = ObservationStatus.UNKNOWN
    kind: ObservationKind = ObservationKind.NONE
    sha256: str = ""
    identity: PhysicalIdentity | None = None
    error: str = ""


@dataclass(frozen=True, slots=True)
class TemporaryObservation:
    observation: PhysicalObservation
    matches_expected_source: bool = False
    matches_expected_previous: bool = False
    attribution: str = "UNATTRIBUTED"
    artifact_role: str = ""


@dataclass(frozen=True, slots=True)
class JournalPhase:
    phase: str
    data: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class HistoricalEvidence:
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
    phases: tuple[JournalPhase, ...] = ()

    @property
    def expected_source_hash(self) -> str:
        return str(self.preconditions.get("source_hash", "") or "")

    @property
    def expected_destination_hash(self) -> str:
        return str(self.preconditions.get("destination_hash", "") or "")

    @property
    def destination_was_absent(self) -> bool:
        return bool(self.preconditions.get("destination_absent", False))

    def phase_names(self) -> set[str]:
        return {phase.phase for phase in self.phases}

    def completed_payload(self) -> dict:
        for phase in reversed(self.phases):
            if phase.phase == "COMPLETED":
                return dict(phase.data)
        return {}

    def publication_payload(self) -> dict:
        for phase in reversed(self.phases):
            if phase.phase == "PUBLISHED":
                return dict(phase.data)
        return {}

    def artifact_association_payload(self) -> dict:
        for phase in reversed(self.phases):
            if phase.phase == "ARTIFACT_RESERVED":
                return dict(phase.data)
        return {}

    def cleanup_payload(self) -> dict:
        for phase in reversed(self.phases):
            if phase.phase == "CLEANUP":
                return dict(phase.data)
        return {}

    @property
    def has_publication_evidence(self) -> bool:
        return any(phase.phase == "PUBLISHED" for phase in self.phases)

    @property
    def has_artifact_association(self) -> bool:
        return any(phase.phase == "ARTIFACT_RESERVED" for phase in self.phases)


@dataclass(frozen=True, slots=True)
class DiagnosisDecision:
    classification: ReconciliationClassification
    inferences: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    incidents: tuple[str, ...] = ()
    missing_context: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReconciliationDiagnosis:
    historical: HistoricalEvidence | None
    classification: ReconciliationClassification
    journal_complete: bool = False
    physical_complete: bool = False
    source: PhysicalObservation | None = None
    destination: PhysicalObservation | None = None
    temporaries: tuple[TemporaryObservation, ...] = ()
    inferences: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    incidents: tuple[str, ...] = ()
    missing_context: tuple[str, ...] = ()
    journal_error: str = ""
