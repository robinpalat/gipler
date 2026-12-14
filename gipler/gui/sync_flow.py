"""Preparation and presentation models for the simplified synchronization flow.

The engine owns planning, eligibility and validation.  This module only turns
one public operation plan plus the public analysis entries into a review model
for the GUI; it never writes files and never reconstructs engine rules.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication

from gipler_engine.contracts.read_models import OperationPlanView


def _copy_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Copy", source, None, n)


_BATCH_KINDS = frozenset({"COPY_NEW", "REPLACE_MODIFIED"})
_BATCH_CLASSES = frozenset({"SAFE", "REQUIRES_AUTHORIZATION"})


@dataclass(frozen=True, slots=True)
class SyncEntry:
    operation_id: str
    relative_path: str
    kind: str
    execution_class: str
    blockers: tuple[str, ...]
    authorization_state: str

    @property
    def batch_eligible(self) -> bool:
        """Policy B: reviewed batch for copy/update without blockers."""
        return (
            not self.blockers
            and self.execution_class in _BATCH_CLASSES
            and self.kind in _BATCH_KINDS
        )

    @property
    def action_code(self) -> str:
        return {
            "COPY_NEW": "copy",
            "REPLACE_MODIFIED": "update",
            "INCORPORATE_NEW": "incorporate",
            "DELETE": "delete",
        }.get(self.kind, "other")


@dataclass(frozen=True, slots=True)
class SyncExclusion:
    relative_path: str
    reason: str


@dataclass(frozen=True, slots=True)
class SyncProposal:
    plan: OperationPlanView
    reference_name: str
    entries: tuple[SyncEntry, ...]
    exclusions: tuple[SyncExclusion, ...]
    plan_blockers: tuple[str, ...] = ()

    @property
    def batch_entries(self) -> tuple[SyncEntry, ...]:
        return tuple(entry for entry in self.entries if entry.batch_eligible)

    @property
    def blocked_entries(self) -> tuple[SyncEntry, ...]:
        return tuple(
            entry for entry in self.entries
            if entry.blockers or entry.execution_class == "BLOCKED"
        )

    @property
    def copy_count(self) -> int:
        return sum(entry.kind == "COPY_NEW" for entry in self.batch_entries)

    @property
    def update_count(self) -> int:
        return sum(entry.kind == "REPLACE_MODIFIED" for entry in self.batch_entries)

    @property
    def blocked_count(self) -> int:
        return len(self.blocked_entries)

    @property
    def excluded_count(self) -> int:
        return len(self.exclusions)

    @property
    def batch_count(self) -> int:
        return len(self.batch_entries)


class SyncPreparation:
    """Build a review proposal from the existing operation engine."""

    def __init__(self, controller) -> None:
        self.controller = controller

    def prepare(
        self,
        result,
        *,
        reference_name: str = "",
        direction: str = "MASTER_TO_REFERENCE",
    ) -> SyncProposal | None:
        if self.controller is None or result is None:
            return None
        if not self.controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        ):
            if getattr(self.controller, "context", None) != (
                result.workspace_id,
                result.reference_id,
                result.analysis_id,
                result.revision_id,
            ):
                return None
        plan = self.controller.prepare_plan(
            selection=(),
            direction=direction,
        )
        if plan is None:
            return None
        entries = tuple(
            SyncEntry(
                operation_id=str(operation.operation_id),
                relative_path=str(operation.relative_path),
                kind=str(operation.kind),
                execution_class=str(operation.execution_class),
                blockers=tuple(str(item) for item in operation.blockers or ()),
                authorization_state=str(operation.authorization_state),
            )
            for operation in plan.operations
        )
        planned_paths = {entry.relative_path for entry in entries}
        exclusions: list[SyncExclusion] = []
        for entry in getattr(result, "entries", ()) or ():
            path = str(getattr(entry, "relative_path", "") or "")
            if not path or path in planned_paths:
                continue
            comparison = str(getattr(entry, "comparison", "") or "")
            if comparison == "IDENTICAL":
                continue
            exclusions.append(
                SyncExclusion(path, self._exclusion_reason(entry))
            )
        return SyncProposal(
            plan=plan,
            reference_name=str(reference_name or ""),
            entries=entries,
            exclusions=tuple(exclusions),
            plan_blockers=tuple(
                str(item) for item in getattr(plan, "blockers", ()) or ()
            ),
        )

    @staticmethod
    def _exclusion_reason(entry) -> str:
        availability = str(getattr(entry, "availability", "AVAILABLE") or "")
        if availability and availability != "AVAILABLE":
            return _copy_text("No disponible: %1").replace("%1", availability)
        comparison = str(getattr(entry, "comparison", "") or "")
        reasons = {
            "ONLY_REFERENCE": _copy_text(
                "Solo existe en Reference; no se copia a Reference."
            ),
            "TYPE_CONFLICT": _copy_text(
                "Conflicto de tipo: requiere intervención."
            ),
            "INDETERMINATE": _copy_text(
                "Estado indeterminado: requiere revisión."
            ),
            "NOT_COMPARABLE": _copy_text(
                "No comparable: requiere revisión."
            ),
        }
        if comparison in reasons:
            return reasons[comparison]
        return _copy_text(
            "El motor no generó una operación de sincronización para esta ruta."
        )
