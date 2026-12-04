"""Application notifications. They are not a source of truth or event store."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApplicationEvent:
    event_name: str = "ApplicationEvent"


@dataclass(frozen=True, slots=True)
class WorkspaceOpened(ApplicationEvent):
    workspace_id: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisStarted(ApplicationEvent):
    analysis_id: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisProgress(ApplicationEvent):
    analysis_id: str = ""
    phase: str = ""
    completed: int = 0
    total: int = 0


@dataclass(frozen=True, slots=True)
class AnalysisCompleted(ApplicationEvent):
    analysis_id: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisFailed(ApplicationEvent):
    analysis_id: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisCancelled(ApplicationEvent):
    analysis_id: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisStale(ApplicationEvent):
    analysis_id: str = ""


@dataclass(frozen=True, slots=True)
class OperationPrepared(ApplicationEvent):
    plan_id: str = ""


@dataclass(frozen=True, slots=True)
class OperationAuthorized(ApplicationEvent):
    plan_id: str = ""


@dataclass(frozen=True, slots=True)
class OperationProgress(ApplicationEvent):
    operation_id: str = ""
    phase: str = ""
    completed: int = 0
    total: int = 0


@dataclass(frozen=True, slots=True)
class OperationCompleted(ApplicationEvent):
    operation_id: str = ""


@dataclass(frozen=True, slots=True)
class OperationFailed(ApplicationEvent):
    operation_id: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class OperationRecoveryRequired(ApplicationEvent):
    operation_id: str = ""


@dataclass(frozen=True, slots=True)
class GitObservationUpdated(ApplicationEvent):
    reference_id: str = ""


@dataclass(frozen=True, slots=True)
class GitCommandFinished(ApplicationEvent):
    reference_id: str = ""
    kind: str = ""


@dataclass(frozen=True, slots=True)
class EvidenceRecorded(ApplicationEvent):
    intent_id: str = ""
