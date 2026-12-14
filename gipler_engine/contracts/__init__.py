"""Public contracts of the Gipler engine."""

from .errors import (
    Blocked,
    ConfigurationCorrupted,
    Conflict,
    EngineError,
    ExternalFailure,
    NotFound,
    OperationCancelled,
    StaleRevision,
    Unauthorized,
    Unavailable,
    ValidationError,
)
from .dto import FileExecutionRecordDTO
from .handles import (
    AnalysisHandle,
    OperationHandle,
    ReferenceSnapshotAcceptanceHandle,
    TreeOperationHandle,
)
from .results import (
    AcceptanceState,
    CancelResult,
    Freshness,
    ItemResultStatus,
    OperationState,
    ReconciliationClassification,
    RecoveryActionCertainty,
    RecoveryActionType,
    RecoveryCondition,
    RecoveryExecutionState,
    RecoveryPlanState,
    ShutdownReport,
    TaskState,
    Validity,
)

__all__ = [
    "AnalysisHandle", "OperationHandle", "ReferenceSnapshotAcceptanceHandle",
    "TreeOperationHandle", "FileExecutionRecordDTO",
    "AcceptanceState", "Blocked", "Conflict", "EngineError",
    "ExternalFailure", "NotFound", "OperationCancelled", "StaleRevision", "Unauthorized",
    "Unavailable", "ValidationError", "ConfigurationCorrupted", "CancelResult", "Freshness",
    "ItemResultStatus", "OperationState", "ReconciliationClassification",
    "RecoveryActionCertainty", "RecoveryActionType", "RecoveryCondition",
    "RecoveryExecutionState", "RecoveryPlanState", "ShutdownReport",
    "TaskState", "Validity",
]
