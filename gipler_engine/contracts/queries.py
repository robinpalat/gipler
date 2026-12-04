"""Public read queries and filters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotQuery:
    workspace_id: str
    reference_id: str


@dataclass(frozen=True, slots=True)
class PsrComparisonQuery:
    """Identifies one analysis/reference PSR result.

    The facade method and session storage are wired in Increment 5F.
    """

    analysis_id: str
    reference_id: str


@dataclass(frozen=True, slots=True)
class EntryQuery:
    workspace_id: str
    reference_id: str
    search: str = ""
    page: int = 0
    page_size: int = 100
    analysis_id: str = ""
    comparison: str = ""
    only_findings: bool = False


@dataclass(frozen=True, slots=True)
class RelevantQuery:
    workspace_id: str
    reference_id: str
    search: str = ""
    page: int = 0
    page_size: int = 100
    analysis_id: str = ""


@dataclass(frozen=True, slots=True)
class ComparisonQuery:
    analysis_id: str
    reference_id: str
    relative_path: str


@dataclass(frozen=True, slots=True)
class FindingQuery:
    analysis_id: str
    reference_id: str = ""


@dataclass(frozen=True, slots=True)
class ReconciliationDiagnosisQuery:
    """Request a read-only diagnosis for one persisted operation intent.

    Physical roots are supplied by the caller because the current journal does
    not persist workspace or reference roots. Empty roots produce a partial
    diagnosis instead of guessed paths.
    """

    intent_id: str
    master_root: str = ""
    reference_root: str = ""


@dataclass(frozen=True, slots=True)
class RecoveryIncidentQuery:
    """Read-only recovery inspection query.

    `workspace_id` is optional. When supplied, the service verifies that the
    intent reference and the physical roots match the workspace configuration.
    Without it, roots are treated as caller-supplied context.
    """

    intent_id: str = ""
    workspace_id: str = ""
    master_root: str = ""
    reference_root: str = ""
