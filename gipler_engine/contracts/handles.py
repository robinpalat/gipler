"""Opaque public handles for long-running tasks."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AnalysisHandle:
    analysis_id: str
    workspace_id: str


@dataclass(frozen=True, slots=True)
class OperationHandle:
    operation_id: str
    plan_id: str


@dataclass(frozen=True, slots=True)
class TreeOperationHandle:
    operation_id: str
    tree_id: str
    workspace_id: str
    reference_id: str

    def __post_init__(self) -> None:
        for name in (
            "operation_id", "tree_id", "workspace_id", "reference_id"
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True, slots=True)
class ReferenceSnapshotAcceptanceHandle:
    acceptance_id: str
    workspace_id: str
    reference_id: str

    def __post_init__(self) -> None:
        for name in ("acceptance_id", "workspace_id", "reference_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
