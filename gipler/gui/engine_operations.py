"""Qt controller for the planning/authorization portion of Operations.

This module consumes only public EngineFacade contracts. It does not execute
physical operations, import engine infrastructure/domain modules, or touch the
legacy copy engine.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    AuthorizePlan,
    PreparePlan,
    RejectOperation,
    StartOperation,
)
from gipler_engine.contracts.errors import Blocked
from gipler_engine.contracts.read_models import (
    OperationPlanView,
    OperationResultView,
    OperationStatusView,
)
from gipler_engine.contracts.results import ItemResultStatus, TaskState


@dataclass(frozen=True, slots=True)
class _OperationContext:
    workspace_id: str
    reference_id: str
    analysis_id: str
    revision_id: str = ""


class EngineOperationsController(QObject):
    """Prepares, polls/refreshes and authorizes one operation plan at a time."""

    plan_ready = Signal(object)
    plan_updated = Signal(object)
    operation_authorized = Signal(object)
    operation_rejected = Signal(object)
    execution_started = Signal(object)
    execution_status_changed = Signal(object)
    operation_result_updated = Signal(object)
    execution_finished = Signal(object)
    execution_failed = Signal(str)
    execution_cancelled = Signal(object)
    execution_cancelling = Signal(object)
    execution_uncertain = Signal(object)
    reconciliation_required = Signal(object)
    failed = Signal(str)
    invalidated = Signal(str)
    cleared = Signal()

    def __init__(self, facade, parent=None, poll_interval_ms: int = 75) -> None:
        super().__init__(parent)
        self.facade = facade
        self._context: _OperationContext | None = None
        self._plan: OperationPlanView | None = None
        self._execution_handle = None
        self._execution_plan_id = ""
        self._execution_context: _OperationContext | None = None
        self._execution_status: OperationStatusView | None = None
        self._execution_result: OperationResultView | None = None
        self._executed_plan_ids: set[str] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(max(10, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll_execution)

    # -- context -------------------------------------------------------
    def set_context(self, workspace_id: str, reference_id: str,
                    analysis_id: str, revision_id: str = "") -> bool:
        if not workspace_id or not reference_id or not analysis_id:
            self._emit_failed("workspace, reference and analysis ids are required")
            return False
        context = _OperationContext(
            str(workspace_id), str(reference_id), str(analysis_id), str(revision_id)
        )
        if context == self._context:
            return False
        had_plan = self._plan is not None
        self._abandon_execution(cancel=True)
        self._plan = None
        self._context = context
        if had_plan:
            self.invalidated.emit("analysis context changed")
        return True

    def set_analysis_result(self, result) -> bool:
        return self.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )

    def clear_plan(self) -> None:
        self._abandon_execution(cancel=True)
        if self._plan is None:
            return
        self._plan = None
        self.cleared.emit()

    def invalidate(
        self,
        reason: str = "operation context invalidated",
        *,
        keep_execution_result: bool = False,
    ) -> None:
        self._abandon_execution(cancel=True)
        self._plan = None
        self._context = None
        self._execution_status = None
        if not keep_execution_result:
            self._execution_result = None
        self.invalidated.emit(reason)

    def reset(self) -> None:
        self._abandon_execution(cancel=True)
        self._plan = None
        self._context = None
        self._execution_status = None
        self._execution_result = None
        self.cleared.emit()

    @property
    def context(self) -> tuple[str, str, str, str] | None:
        if self._context is None:
            return None
        return (
            self._context.workspace_id,
            self._context.reference_id,
            self._context.analysis_id,
            self._context.revision_id,
        )

    @property
    def plan(self) -> OperationPlanView | None:
        return self._plan

    @property
    def plan_id(self) -> str:
        return self._plan.plan_id if self._plan is not None else ""

    @property
    def workspace_id(self) -> str:
        return self._context.workspace_id if self._context is not None else ""

    @property
    def reference_id(self) -> str:
        return self._context.reference_id if self._context is not None else ""

    @property
    def analysis_id(self) -> str:
        return self._context.analysis_id if self._context is not None else ""

    @property
    def execution_status(self) -> OperationStatusView | None:
        return self._execution_status

    @property
    def execution_result(self) -> OperationResultView | None:
        return self._execution_result

    @property
    def is_executing(self) -> bool:
        return self._execution_handle is not None or self._timer.isActive()

    # -- planning ------------------------------------------------------
    def prepare_plan(
        self,
        selection: tuple[str, ...] = (),
        direction: str = "MASTER_TO_REFERENCE",
        membership_actions: bool = False,
    ) -> OperationPlanView | None:
        context = self._context
        if context is None:
            self._emit_failed("no analysis context is active")
            return None
        if self.is_executing:
            self._emit_failed("cannot prepare a new plan while an execution is active")
            return None
        try:
            plan = self.facade.prepare_operation_plan(PreparePlan(
                context.reference_id,
                tuple(selection),
                context.revision_id,
                workspace_id=context.workspace_id,
                analysis_id=context.analysis_id,
                direction=direction,
                membership_actions=membership_actions,
            ))
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context:
            self.invalidated.emit("analysis context changed during plan preparation")
            return None
        if not self._plan_matches_context(plan, context):
            self._emit_failed("operation plan does not belong to the active context")
            return None
        self._plan = plan
        self.plan_ready.emit(plan)
        return plan

    def get_plan(self) -> OperationPlanView | None:
        return self.refresh_plan()

    def refresh_plan(self) -> OperationPlanView | None:
        context = self._context
        plan = self._plan
        if context is None or plan is None:
            self._emit_failed("no active operation plan")
            return None
        try:
            current = self.facade.get_operation_plan(plan.plan_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context:
            self.invalidated.emit("analysis context changed during plan refresh")
            return None
        if not self._plan_matches_context(current, context):
            self._emit_failed("operation plan does not belong to the active context")
            return None
        self._plan = current
        self.plan_updated.emit(current)
        return current

    # -- individual authorization -------------------------------------
    def authorize_operation(self, operation_id: str) -> object | None:
        return self._change_authorization(operation_id, authorize=True)

    def authorize_plan(
        self, operation_ids: tuple[str, ...], expected_revision: str = ""
    ) -> object | None:
        """Authorize a reviewed set with the existing batch contract.

        The caller is responsible for selecting the policy-allowed operations;
        this method still rejects unknown or blocked operation ids and keeps
        all context/revision checks of the individual path.
        """
        context = self._context
        plan = self._plan
        if context is None or plan is None:
            self._emit_failed("no active operation plan")
            return None
        ids = tuple(dict.fromkeys(str(item) for item in operation_ids or ()))
        if not ids:
            self._emit_failed("no operations selected for authorization")
            return None
        by_id = {operation.operation_id: operation for operation in plan.operations}
        if any(
            operation_id not in by_id
            or bool(getattr(by_id[operation_id], "blockers", ()))
            for operation_id in ids
        ):
            self._emit_failed("authorization contains an unknown or blocked operation")
            return None
        try:
            response = self.facade.authorize_plan(AuthorizePlan(
                plan.plan_id,
                expected_revision or plan.revision_id,
                ids,
            ))
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context:
            self.invalidated.emit("analysis context changed during batch authorization")
            return None
        try:
            current = self.facade.get_operation_plan(plan.plan_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or current.plan_id != plan.plan_id:
            self.invalidated.emit("analysis context changed during batch authorization")
            return None
        if not self._plan_matches_context(current, context):
            self._emit_failed("operation plan does not belong to the active context")
            return None
        self._plan = current
        self.plan_updated.emit(current)
        return response

    def reject_operation(self, operation_id: str, reason: str = "") -> object | None:
        return self._change_authorization(
            operation_id, authorize=False, reason=reason
        )

    def _change_authorization(self, operation_id: str, *, authorize: bool,
                              reason: str = "") -> object | None:
        context = self._context
        plan = self._plan
        if context is None or plan is None:
            self._emit_failed("no active operation plan")
            return None
        if not any(
            operation.operation_id == operation_id
            for operation in plan.operations
        ):
            self._emit_failed(f"operation is not in the active plan: {operation_id}")
            return None
        try:
            if authorize:
                response = self.facade.authorize_operation(AuthorizeOperation(
                    plan.plan_id, operation_id,
                ))
            else:
                response = self.facade.reject_operation(RejectOperation(
                    plan.plan_id, operation_id, reason=reason,
                ))
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context:
            self.invalidated.emit("analysis context changed during authorization")
            return None
        try:
            current = self.facade.get_operation_plan(plan.plan_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or current.plan_id != plan.plan_id:
            self.invalidated.emit("analysis context changed during authorization")
            return None
        if not self._plan_matches_context(current, context):
            self._emit_failed("operation plan does not belong to the active context")
            return None
        self._plan = current
        if authorize:
            self.operation_authorized.emit(response)
        else:
            self.operation_rejected.emit(response)
        self.plan_updated.emit(current)
        return response

    # -- execution -----------------------------------------------------
    def start_execution(self):
        context = self._context
        plan = self._plan
        if context is None or plan is None:
            self._emit_failed("no active operation plan")
            return None
        if self.is_executing:
            self._emit_failed("an execution is already running for this plan")
            return None
        if plan.plan_id in self._executed_plan_ids:
            self._emit_failed("this plan has already been executed")
            return None
        if _plan_value(plan.state) not in {"DRAFT", "READY", "AUTHORIZED"}:
            self._emit_failed("plan state does not allow execution")
            return None
        if not any(
            operation.authorization_state == "AUTHORIZED"
            for operation in plan.operations
        ):
            self._emit_failed("plan has no authorized operations")
            return None
        try:
            handle = self.facade.start_operation(StartOperation(plan.plan_id))
        except Blocked as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            if getattr(exc, "code", "") == "EXECUTION_UNRESOLVED":
                self.reconciliation_required.emit(exc)
            return None
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        if context != self._context or self._plan is None or self._plan.plan_id != plan.plan_id:
            try:
                self.facade.cancel_operation(handle.operation_id)
            except Exception:
                pass
            self.invalidated.emit("analysis context changed during execution start")
            return None
        self._execution_handle = handle
        self._execution_plan_id = plan.plan_id
        self._execution_context = context
        self._execution_status = None
        self._execution_result = None
        self.execution_started.emit(handle)
        self._timer.start()
        self._poll_execution()
        return handle

    def cancel_execution(self):
        handle = self._execution_handle
        if handle is None:
            self._emit_failed("no active execution")
            return None
        try:
            result = self.facade.cancel_operation(handle.operation_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return None
        self.execution_cancelling.emit(result)
        return result

    def _poll_execution(self) -> None:
        handle = self._execution_handle
        if handle is None:
            self._timer.stop()
            return
        context = self._execution_context
        plan_id = self._execution_plan_id
        try:
            status = self.facade.get_operation_status(handle.operation_id)
        except Exception as exc:
            self._executed_plan_ids.add(plan_id)
            self._stop_execution_tracking()
            self.execution_failed.emit(f"{type(exc).__name__}: {exc}")
            return
        if not self._execution_is_current(context, plan_id):
            self._stop_execution_tracking()
            self.invalidated.emit("execution result belongs to an obsolete context")
            return
        self._execution_status = status
        self.execution_status_changed.emit(status)
        if status.task_state not in {
            TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
            TaskState.CANCELLED, TaskState.RECONCILIATION_REQUIRED,
            TaskState.UNKNOWN,
        }:
            return
        uncertain = status.task_state is TaskState.UNKNOWN
        try:
            result = self.facade.get_operation_result(handle.operation_id)
        except Exception as exc:
            if not self._execution_is_current(context, plan_id):
                self._stop_execution_tracking()
                self.invalidated.emit("execution result belongs to an obsolete context")
                return
            self._executed_plan_ids.add(plan_id)
            self._stop_execution_tracking()
            if uncertain:
                self._execution_result = None
                self._refresh_plan_after_execution(plan_id, context)
                self.execution_uncertain.emit(status)
                return
            self.execution_failed.emit(
                str(getattr(status, "message", "") or "")
                or f"{type(exc).__name__}: {exc}"
            )
            return
        if not self._execution_is_current(context, plan_id):
            self._stop_execution_tracking()
            self.invalidated.emit("execution result belongs to an obsolete context")
            return
        self._execution_result = result
        self._executed_plan_ids.add(plan_id)
        self._timer.stop()
        self._execution_handle = None
        self._execution_context = None
        self._execution_plan_id = ""
        self.operation_result_updated.emit(result)
        self._refresh_plan_after_execution(plan_id, context)
        if status.task_state is TaskState.CANCELLED:
            self.execution_cancelled.emit(status)
        elif status.task_state is TaskState.UNKNOWN:
            self.execution_uncertain.emit(status)
        elif status.task_state is TaskState.FAILED:
            self.execution_failed.emit(status.message or "operation execution failed")
        else:
            self.execution_finished.emit(result)

    def _refresh_plan_after_execution(self, plan_id: str,
                                      context: _OperationContext) -> None:
        if context != self._context or self._plan is None or self._plan.plan_id != plan_id:
            return
        try:
            current = self.facade.get_operation_plan(plan_id)
        except Exception as exc:
            self._emit_failed(f"{type(exc).__name__}: {exc}")
            return
        if context != self._context or self._plan is None or self._plan.plan_id != plan_id:
            return
        if not self._plan_matches_context(current, context):
            self._emit_failed("operation plan does not belong to the active context")
            return
        self._plan = current
        self.plan_updated.emit(current)

    def _execution_is_current(self, context, plan_id: str) -> bool:
        return (
            context is not None
            and context == self._context
            and self._plan is not None
            and self._plan.plan_id == plan_id
        )

    def _stop_execution_tracking(self) -> None:
        self._timer.stop()
        self._execution_handle = None
        self._execution_context = None
        self._execution_plan_id = ""

    def _abandon_execution(self, cancel: bool = False) -> None:
        handle = self._execution_handle
        if handle is not None and cancel:
            try:
                self.facade.cancel_operation(handle.operation_id)
            except Exception:
                pass
        self._stop_execution_tracking()

    # -- internals -----------------------------------------------------
    @staticmethod
    def _plan_matches_context(plan: OperationPlanView,
                              context: _OperationContext) -> bool:
        return (
            str(plan.workspace_id) == context.workspace_id
            and str(plan.reference_id) == context.reference_id
            and str(plan.analysis_id) == context.analysis_id
        )

    def _emit_failed(self, message: str) -> None:
        self.failed.emit(message)


def _plan_value(value) -> str:
    return str(getattr(value, "value", value) or "")

TASK_STATE_LABELS = {
    "QUEUED": "En cola",
    "RUNNING": "En ejecución",
    "CANCELLING": "Cancelando",
    "COMPLETED": "Completado",
    "PARTIAL": "Completado con incidencias",
    "FAILED": "Fallido",
    "CANCELLED": "Cancelado",
    "RECONCILIATION_REQUIRED": "Requiere reconciliación",
    "UNKNOWN": "Estado desconocido",
}

OPERATION_STATE_LABELS = {
    "DRAFT": "Borrador",
    "READY": "Listo",
    "AUTHORIZED": "Autorizado",
    "EXECUTING": "En ejecución",
    "COMPLETED": "Completado",
    "PARTIAL": "Parcial",
    "FAILED": "Fallido",
    "CANCELLED": "Cancelado",
    "STALE": "Obsoleto",
    "INVALID": "Inválido",
}

EXECUTION_REPORT_LABELS = {
    "PENDING": "Pendiente",
    "RUNNING": "En ejecución",
    "SUCCEEDED": "Completado",
    "PARTIAL": "Completado con incidencias",
    "FAILED": "Fallido",
    "BLOCKED": "Bloqueado",
    "STALE": "Obsoleto",
    "CANCELLED": "Cancelado",
    "RECONCILIATION_REQUIRED": "Requiere reconciliación",
}

STATUS_CODE_LABELS = {
    **EXECUTION_REPORT_LABELS,
    "OPERATION_FAILED": "Fallo del motor",
    "CANCELLATION_REQUESTED": "Cancelación solicitada",
}

_REPORT_STATE_CODES = frozenset(EXECUTION_REPORT_LABELS)


def _copy_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Copy", source, None, n)

# Compatibility only for status objects produced before semantic codes
# existed. New engine statuses always carry ``code`` and
# ``reconciliation_recorded``; message text is never the primary identity.
_LEGACY_STATUS_MESSAGE_CODES = {
    "cancellation requested": "CANCELLATION_REQUESTED",
    "operation execution failed": "OPERATION_FAILED",
    "operation execution failed before producing results": "OPERATION_FAILED",
}
_LEGACY_NOT_DURABLE_SUFFIX = " (reconciliation not durably recorded)"


def task_state_label(value) -> str:
    text = _plan_value(value)
    return _copy_text(TASK_STATE_LABELS.get(text, text or "—"))


def operation_state_label(value) -> str:
    text = _plan_value(value)
    return _copy_text(OPERATION_STATE_LABELS.get(text, text or "—"))


def execution_status_message(status) -> str:
    task_label = task_state_label(getattr(status, "task_state", ""))
    operation_label = operation_state_label(getattr(status, "state", ""))
    progress = int(round(float(getattr(status, "progress", 0.0) or 0.0) * 100))
    code = str(getattr(status, "code", "") or "")
    message = str(getattr(status, "message", "") or "")
    recorded = getattr(status, "reconciliation_recorded", True)
    if not code:
        code = _LEGACY_STATUS_MESSAGE_CODES.get(message, "")
        if not code and message.endswith(_LEGACY_NOT_DURABLE_SUFFIX):
            code = "RECONCILIATION_REQUIRED"
            recorded = False
            message = message[: -len(_LEGACY_NOT_DURABLE_SUFFIX)]
    parts = [
        _copy_text("Ejecución: %1").replace("%1", task_label),
        _copy_text("operación: %1").replace("%1", operation_label),
        _copy_text("progreso: %1%").replace("%1", str(progress)),
    ]
    if code in STATUS_CODE_LABELS:
        if code not in _REPORT_STATE_CODES:
            parts.append(_copy_text(STATUS_CODE_LABELS[code]))
    elif code:
        parts.append(code)
    if code == "RECONCILIATION_REQUIRED" and not recorded:
        parts.append(_copy_text("reconciliación no registrada de forma durable"))
    if code == "OPERATION_FAILED":
        if message and message not in {
            "operation execution failed",
            "operation execution failed before producing results",
        }:
            parts.append(message)
    elif not code and message:
        parts.append(message)
    return " · ".join(parts)


def operation_result_message(result) -> str:
    if result is None:
        return ""
    items = tuple(
        item for item in (getattr(result, "results", ()) or ())
        if hasattr(item, "get")
    )
    states = [str(item.get("state", "") or "") for item in items]
    published = sum(bool(item.get("published")) for item in items)
    succeeded = states.count("SUCCEEDED")
    cancelled = states.count("CANCELLED")
    blocked = states.count("BLOCKED")
    failed = sum(state.startswith("FAILED") for state in states)
    reconciliation = sum(
        bool(item.get("reconciliation_required")) for item in items
    )
    status = getattr(result, "status", None)
    if reconciliation:
        return (
            _copy_text(
                "Reconciliación pendiente en %n operación; publicadas: %1. "
                "No repita automáticamente la operación; inspeccione la evidencia "
                "del intento y resuelva la reconciliación antes de ejecutar un "
                "nuevo plan. No se modificó Membership ni se aceptó un snapshot PSR.",
                reconciliation,
            ).replace("%1", str(published))
        )
    if status is ItemResultStatus.UNCONFIRMED:
        if not items:
            return _copy_text(
                "Resultado pendiente de confirmación durable; el journal no "
                "confirmó el terminal."
            )
        details = []
        if succeeded:
            details.append(_copy_text("%1 con resultado físico correcto").replace(
                "%1", str(succeeded)
            ))
        if failed:
            details.append(_copy_text("Fallidas: %1").replace("%1", str(failed)))
        if cancelled:
            details.append(_copy_text("Canceladas: %1").replace(
                "%1", str(cancelled)
            ))
        if blocked:
            details.append(_copy_text("Bloqueadas: %1").replace(
                "%1", str(blocked)
            ))
        detail = "; ".join(details) or _copy_text("sin resultados confirmados")
        return _copy_text(
            "Resultado pendiente de confirmación durable: %1. "
            "No se declara completada la ejecución; el journal no confirmó el "
            "terminal."
        ).replace("%1", detail)
    if not items:
        return _copy_text("Ejecución finalizada sin resultados individuales.")
    if succeeded and (cancelled or blocked or failed):
        return (
            _copy_text(
                "Ejecución parcial: %n archivo publicado; canceladas: %1; "
                "bloqueadas: %2; fallidas: %3.",
                succeeded,
            ).replace("%1", str(cancelled))
            .replace("%2", str(blocked))
            .replace("%3", str(failed))
        )
    if published and succeeded == 0:
        return _copy_text(
            "Ejecución finalizada sin publicaciones confirmadas; revise el "
            "resultado individual."
        )
    if published and succeeded == len(items):
        return (
            _copy_text(
                "Ejecución completada: %n archivo publicado. "
                "No se modificó Membership ni se aceptó un snapshot PSR.",
                published,
            )
        )
    if cancelled and not published:
        return _copy_text("Ejecución cancelada antes de publicar; no se publicaron archivos.")
    if blocked and not failed:
        return (
            _copy_text(
                "Ejecución bloqueada antes de publicar: %n operación.",
                blocked,
            )
        )
    if failed:
        return (
            _copy_text(
                "Ejecución fallida antes de publicar: %n operación.",
                failed,
            )
        )
    if published:
        return _copy_text("Ejecución finalizada: %n archivo publicado.", published)
    return _copy_text("Ejecución finalizada sin publicaciones.")
