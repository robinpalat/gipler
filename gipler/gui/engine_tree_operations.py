"""Qt controller for public EngineFacade tree operations."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from gipler_engine.contracts.commands import (
    AuthorizeTreeOperation,
    PrepareTreePlan,
    StartTreeOperation,
)
from gipler_engine.contracts.read_models import TreePlanView
from gipler_engine.contracts.results import TaskState


def _tree_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.TreeOperations", source, None, n)


TERMINAL_TASKS = {
    TaskState.COMPLETED,
    TaskState.PARTIAL,
    TaskState.FAILED,
    TaskState.CANCELLED,
    TaskState.RECONCILIATION_REQUIRED,
}

_STATE_LABELS = {
    "QUEUED": "En cola",
    "RUNNING": "En ejecución",
    "CANCELLING": "Cancelando",
    "COMPLETED": "Completado",
    "PARTIAL": "Parcial",
    "FAILED": "Fallido",
    "CANCELLED": "Cancelado",
    "RECONCILIATION_REQUIRED": "Requiere reconciliación",
}

_DIRECTION_LABELS = {
    "MASTER_TO_REFERENCE": "Master → Reference",
    "REFERENCE_TO_MASTER": "Reference → Master",
}


@dataclass(frozen=True, slots=True)
class _TreeContext:
    workspace_id: str
    reference_id: str
    analysis_id: str
    revision_id: str = ""


def _value(value) -> str:
    return str(getattr(value, "value", value) or "")


def tree_task_label(value) -> str:
    text = _value(value)
    return _STATE_LABELS.get(text, text or "—")


def tree_direction_label(value) -> str:
    text = _value(value)
    return _DIRECTION_LABELS.get(text, text or "—")


def _tree_summary(incorporated: int, updated: int, deleted: int, directories: int, reused: int) -> str:
    return _tree_text(
        "incorporados: %1 · actualizados: %2 · eliminados: %3 · "
        "directorios creados: %4 · reutilizados: %5"
    ).replace("%1", str(incorporated)).replace(
        "%2", str(updated)
    ).replace("%3", str(deleted)).replace(
        "%4", str(directories)
    ).replace("%5", str(reused))


def tree_result_message(result) -> str:
    if result is None:
        return _tree_text("Operación de árbol finalizada.")
    state_code = _value(getattr(result, "state", ""))
    state = tree_task_label(state_code)
    incorporated = len(getattr(result, "incorporated_files", ()) or ())
    updated = len(getattr(result, "updated_files", ()) or ())
    deleted = len(getattr(result, "deleted_files", ()) or ())
    directories = len(getattr(result, "created_directories", ()) or ())
    reused_directories = sum(
        str(getattr(item, "state", "")) == "REUSED"
        for item in (getattr(result, "directory_results", ()) or ())
    )
    failed = len(getattr(result, "failed_elements", ()) or ())
    blocked = len(getattr(result, "blocked_elements", ()) or ())
    pending = len(getattr(result, "not_executed_elements", ()) or ())
    not_selected = len(getattr(result, "not_selected_elements", ()) or ())
    unchanged = len(getattr(result, "unchanged_elements", ()) or ())
    selection_suffix = (
        " " + _tree_text(
            "%n elemento elegible quedó no seleccionado.",
            not_selected,
        )
        if not_selected else ""
    )
    if unchanged:
        selection_suffix += " " + _tree_text(
            "%n archivo idéntico sin operación.",
            unchanged,
        )
    summary = _tree_summary(
        incorporated,
        updated,
        deleted,
        directories,
        reused_directories,
    )
    if getattr(result, "reconciliation_required", False):
        return (
            f"Tree: {state}. {summary}; "
            + _tree_text("reconciliación requerida.")
            + " "
            + _tree_text(
                "No se modificó Membership ni se aceptó un snapshot PSR."
            )
            + selection_suffix
        )
    if state_code == "COMPLETED":
        return (
            f"Árbol completado. {summary}. "
            + _tree_text(
                "No se modificó Membership ni se aceptó un snapshot PSR."
            )
            + selection_suffix
        )
    details = []
    if failed:
        details.append(
            _tree_text("fallidos: %1", failed).replace("%1", str(failed))
        )
    if blocked:
        details.append(
            _tree_text("bloqueados: %1", blocked).replace("%1", str(blocked))
        )
    if pending:
        details.append(
            _tree_text("no ejecutados: %1", pending).replace("%1", str(pending))
        )
    suffix = f" ({', '.join(details)})" if details else ""
    return (
        f"Árbol {state.lower()}{suffix}; {summary}. "
        + _tree_text(
            "No se modificó Membership ni se aceptó un snapshot PSR."
        )
        + selection_suffix
    )


class EngineTreeOperationsController(QObject):
    """Polls public tree sessions without blocking the Qt main thread."""

    plan_ready = Signal(object)
    plan_updated = Signal(object)
    selection_changed = Signal(object)
    execution_started = Signal(object)
    execution_status_changed = Signal(object)
    execution_finished = Signal(object)
    execution_failed = Signal(str)
    execution_cancelled = Signal(object)
    execution_cancelling = Signal(object)
    failed = Signal(str)
    invalidated = Signal(str)
    cleared = Signal()

    def __init__(self, facade, parent=None, poll_interval_ms: int = 75) -> None:
        super().__init__(parent)
        self.facade = facade
        self._context: _TreeContext | None = None
        self._plan: TreePlanView | None = None
        self._selected_paths: set[str] = set()
        self._handle = None
        self._executed_tree_ids: set[str] = set()
        self._execution_status = None
        self._execution_result = None
        self._timer = QTimer(self)
        self._timer.setInterval(max(10, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll_execution)

    @property
    def plan(self) -> TreePlanView | None:
        return self._plan

    @property
    def context(self):
        if self._context is None:
            return None
        return (
            self._context.workspace_id,
            self._context.reference_id,
            self._context.analysis_id,
            self._context.revision_id,
        )

    @property
    def execution_status(self):
        return self._execution_status

    @property
    def execution_result(self):
        return self._execution_result

    @property
    def is_executing(self) -> bool:
        return self._handle is not None or self._timer.isActive()

    def set_context(
        self, workspace_id: str, reference_id: str, analysis_id: str,
        revision_id: str = "",
    ) -> bool:
        if not workspace_id or not reference_id or not analysis_id:
            self._emit_failed(
                "workspace, reference and analysis ids are required"
            )
            return False
        context = _TreeContext(
            str(workspace_id), str(reference_id), str(analysis_id),
            str(revision_id),
        )
        if context == self._context:
            return False
        self._abandon_execution(cancel=True)
        self._plan = None
        self._selected_paths.clear()
        self._context = context
        self._execution_status = None
        self._execution_result = None
        self.invalidated.emit("tree context changed")
        return True

    def prepare_plan(
        self,
        root_path: str,
        direction: str = "MASTER_TO_REFERENCE",
        *,
        allow_existing_root: bool = True,
    ) -> TreePlanView | None:
        context = self._context
        if context is None:
            self._emit_failed("no active analysis context is available")
            return None
        if not root_path:
            self._emit_failed("a tree root path is required")
            return None
        if self.is_executing:
            self._emit_failed("cannot prepare a tree while another one runs")
            return None
        try:
            plan = self.facade.prepare_tree_plan(PrepareTreePlan(
                context.reference_id,
                str(root_path),
                context.revision_id,
                workspace_id=context.workspace_id,
                analysis_id=context.analysis_id,
                direction=str(direction),
                allow_existing_root=bool(allow_existing_root),
            ))
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context:
            self.invalidated.emit("tree context changed during preparation")
            return None
        self._plan = plan
        self._selected_paths = {
            item.relative_path for item in plan.elements
            if item.eligibility == "ELIGIBLE"
        }
        self._execution_status = None
        self._execution_result = None
        self.plan_ready.emit(plan)
        self.selection_changed.emit(self.selected_paths)
        return plan

    @property
    def selected_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._selected_paths))

    def is_selected(self, path: str) -> bool:
        return str(path) in self._selected_paths

    def select_all(self) -> None:
        plan = self._plan
        if plan is None:
            return
        self._selected_paths = {
            item.relative_path for item in plan.elements
            if item.eligibility == "ELIGIBLE"
        }
        self._selection_changed()

    def clear_selection(self) -> None:
        self._selected_paths.clear()
        self._selection_changed()

    def set_element_selected(self, path: str, selected: bool) -> None:
        plan = self._plan
        if plan is None:
            return
        element = next(
            (item for item in plan.elements
             if item.relative_path == str(path)),
            None,
        )
        if element is None or element.eligibility not in {
            "ELIGIBLE", "DELETABLE",
        }:
            return
        prefix = str(path).rstrip("/") + "/"
        descendants = {
            item.relative_path for item in plan.elements
            if item.relative_path.startswith(prefix)
            and item.eligibility == "ELIGIBLE"
        }
        if selected:
            self._selected_paths.add(str(path))
            if element.kind == "DIRECTORY":
                self._selected_paths.update(descendants)
        else:
            self._selected_paths.discard(str(path))
            self._selected_paths.difference_update(descendants)
            parts = str(path).split("/")
            for length in range(1, len(parts)):
                self._selected_paths.discard("/".join(parts[:length]))
        self._selection_changed()

    def _selection_changed(self) -> None:
        plan = self._plan
        if (
            plan is not None
            and plan.authorization_id
            and not self.is_executing
            and plan.tree_id not in self._executed_tree_ids
        ):
            try:
                plan = self.facade.invalidate_tree_authorization(
                    plan.tree_id
                )
            except Exception as exc:
                self._emit_failed(f"{type(exc).__name__}: {exc}")
                return
            self._plan = plan
        self.selection_changed.emit(self.selected_paths)
        if plan is not None:
            self.plan_updated.emit(plan)

    def refresh_plan(self) -> TreePlanView | None:
        plan = self._plan
        context = self._context
        if plan is None or context is None:
            self._emit_failed("no active tree plan")
            return None
        try:
            current = self.facade.get_tree_plan(plan.tree_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or current.tree_id != plan.tree_id:
            self.invalidated.emit("tree plan changed")
            return None
        self._plan = current
        self.plan_updated.emit(current)
        return current

    def authorize(self) -> TreePlanView | None:
        plan = self._plan
        context = self._context
        if plan is None or context is None:
            self._emit_failed("no active tree plan")
            return None
        if not plan.executable or plan.blockers:
            self._emit_failed("tree plan is not authorizable")
            return None
        if self.is_executing or plan.tree_id in self._executed_tree_ids:
            self._emit_failed("tree plan can no longer be authorized")
            return None
        if not self._selected_paths:
            self._emit_failed("select at least one eligible element")
            return None
        try:
            current = self.facade.authorize_tree_operation(
                AuthorizeTreeOperation(
                    plan.tree_id,
                    plan.manifest_digest,
                    selected_paths=self.selected_paths,
                )
            )
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or current.tree_id != plan.tree_id:
            self.invalidated.emit("tree context changed during authorization")
            return None
        self._plan = current
        self.plan_updated.emit(current)
        return current

    def start_execution(self):
        plan = self._plan
        context = self._context
        if plan is None or context is None:
            self._emit_failed("no active tree plan")
            return None
        if self.is_executing:
            self._emit_failed("a tree operation is already running")
            return None
        if plan.tree_id in self._executed_tree_ids:
            self._emit_failed("this tree plan has already been executed")
            return None
        if not plan.authorization_id:
            self._emit_failed("tree plan has not been explicitly authorized")
            return None
        try:
            handle = self.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or self._plan is None or (
            self._plan.tree_id != plan.tree_id
        ):
            try:
                self.facade.cancel_tree_operation(handle)
            except Exception:
                pass
            self.invalidated.emit("tree context changed during execution start")
            return None
        self._handle = handle
        self._execution_status = None
        self._execution_result = None
        self.execution_started.emit(handle)
        self._timer.start()
        self._poll_execution()
        return handle

    def cancel_execution(self):
        handle = self._handle
        if handle is None:
            self._emit_failed("no active tree execution")
            return None
        try:
            result = self.facade.cancel_tree_operation(handle)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        self.execution_cancelling.emit(result)
        return result

    def reset(self) -> None:
        self._abandon_execution(cancel=True)
        self._context = None
        self._plan = None
        self._selected_paths.clear()
        self._handle = None
        self._execution_status = None
        self._execution_result = None
        self.cleared.emit()

    def invalidate(self, reason: str = "tree context invalidated") -> None:
        self._abandon_execution(cancel=True)
        self._context = None
        self._plan = None
        self._selected_paths.clear()
        self._handle = None
        self._execution_status = None
        self.invalidated.emit(reason)

    def _poll_execution(self) -> None:
        handle = self._handle
        if handle is None:
            self._timer.stop()
            return
        try:
            status = self.facade.get_tree_operation_status(handle)
        except Exception as exc:
            self._timer.stop()
            self._handle = None
            self.execution_failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self._execution_status = status
        self.execution_status_changed.emit(status)
        if status.state not in TERMINAL_TASKS:
            return
        self._timer.stop()
        try:
            result = self.facade.get_tree_operation_result(handle)
        except Exception as exc:
            self._handle = None
            self.execution_failed.emit(
                str(getattr(status, "message", "") or "")
                or f"{type(exc).__name__}: {exc}"
            )
            return
        self._execution_result = result
        self._executed_tree_ids.add(handle.tree_id)
        self._handle = None
        if status.state is TaskState.CANCELLED:
            self.execution_cancelled.emit(status)
        elif status.state is TaskState.FAILED:
            self.execution_failed.emit(status.message or "tree operation failed")
        else:
            self.execution_finished.emit(result)

    def _abandon_execution(self, cancel: bool = False) -> None:
        handle = self._handle
        if handle is not None and cancel:
            try:
                self.facade.cancel_tree_operation(handle)
            except Exception:
                pass
        self._timer.stop()
        self._handle = None

    def _emit_failed(self, message: str) -> None:
        self.failed.emit(message)
