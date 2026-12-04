"""Qt bridge for the new EngineFacade analysis flow.

This module consumes only public engine contracts. It never imports engine
infrastructure or domain modules.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from gipler.report import Row, RowMeta
from gipler.selection import make_selection_key
from gipler_engine.contracts.commands import StartAnalysis
from gipler_engine.contracts.results import Freshness, TaskState, Validity


TERMINAL_STATES = {
    TaskState.COMPLETED,
    TaskState.PARTIAL,
    TaskState.FAILED,
    TaskState.CANCELLED,
}

STATE_LABELS = {
    TaskState.QUEUED: "En cola",
    TaskState.RUNNING: "En ejecución",
    TaskState.CANCELLING: "Cancelando",
    TaskState.COMPLETED: "Completado",
    TaskState.PARTIAL: "Completado con incidencias",
    TaskState.FAILED: "Fallido",
    TaskState.CANCELLED: "Cancelado",
    TaskState.RECONCILIATION_REQUIRED: "Requiere reconciliación",
}

VALIDITY_LABELS = {
    Validity.COMPLETE: "COMPLETE",
    Validity.PARTIAL: "PARTIAL",
    Validity.INVALID: "INVALID",
}

FRESHNESS_LABELS = {
    Freshness.CURRENT: "CURRENT",
    Freshness.STALE: "STALE",
}

OUTCOME_TO_AXIS = {
    "ONLY_MASTER": "new_in_dev",
    "ONLY_REFERENCE": "missing_in_dev",
    "IDENTICAL": "identical",
    "CONTENT_DIFFERENT": "modified_in_dev",
    "TYPE_CONFLICT": "not_comparable",
    "NOT_COMPARABLE": "not_comparable",
}


def execution_label(state: TaskState) -> str:
    return STATE_LABELS.get(state, state.value)


def validity_label(validity: Validity | None) -> str:
    if validity is None:
        return ""
    return VALIDITY_LABELS.get(validity, validity.value)


def freshness_label(freshness: Freshness | None) -> str:
    if freshness is None:
        return ""
    return FRESHNESS_LABELS.get(freshness, freshness.value)


def rows_from_analysis_result(result, reference_id: str) -> list[Row]:
    """Convert public read models to the existing GUI row presentation."""
    warning_codes: dict[str, list[str]] = {}
    incidence_codes: dict[str, list[str]] = {}
    for finding in getattr(result, "findings", ()):
        if str(getattr(finding, "scope", "") or "") == "CAPTURE":
            continue
        target = str(getattr(finding, "target", "") or "")
        if not target:
            continue
        code = str(getattr(finding, "code", "") or "")
        codes = []
        if code:
            codes.append(code)
        for evidence_code in getattr(finding, "evidence", ()) or ():
            evidence_code = str(evidence_code)
            if evidence_code and evidence_code not in codes:
                codes.append(evidence_code)
        kind = str(getattr(finding, "kind", "") or "").upper()
        if not codes:
            # Legacy finding with no structured code. Keep a stable,
            # non-message fallback tied to its category.
            codes.append(f"LEGACY_{kind or 'FINDING'}")
        bucket = (
            warning_codes if kind == "WARNING"
            else incidence_codes if kind in {"INCIDENCE", "BLOCKER"}
            else None
        )
        if bucket is not None:
            bucket.setdefault(target, []).extend(codes)
    rows: list[Row] = []
    for entry in result.entries:
        axis_a = OUTCOME_TO_AXIS.get(entry.comparison, "not_comparable")
        incidences = list(entry.findings)
        for code in entry.evidence:
            if code not in incidences:
                incidences.append(code)
        for code in incidence_codes.get(entry.relative_path, ()):
            if code not in incidences:
                incidences.append(code)
        warnings = tuple(dict.fromkeys(
            warning_codes.get(entry.relative_path, ())
        ))
        if entry.comparison == "TYPE_CONFLICT" and "type_conflict" not in incidences:
            incidences.append("type_conflict")
        if getattr(entry, "availability", "AVAILABLE") != "AVAILABLE":
            marker = f"availability:{entry.availability}"
            if marker not in incidences:
                incidences.append(marker)
        perm = "PERMISSIONS" if "PERMISSIONS" in entry.auxiliary else ""
        left_kind = getattr(entry, "left_kind", "") or getattr(entry, "kind", "")
        right_kind = getattr(entry, "right_kind", "") or getattr(entry, "kind", "")
        rows.append(Row(
            path=entry.relative_path,
            owner=reference_id,
            destination=reference_id,
            axis_a=axis_a,
            axis_b="",
            incidences=incidences,
            perm=perm,
            meta_a=RowMeta(
                exists=bool(getattr(entry, "present_in_master", False)),
                kind=left_kind,
            ),
            meta_b=RowMeta(
                exists=bool(getattr(entry, "present_in_reference", False)),
                kind=right_kind,
            ),
            selection_key=make_selection_key(
                reference_id, entry.relative_path
            ),
            warnings=warnings,
            relevant=bool(getattr(entry, "relevant", False)),
        ))
    return rows


def analysis_diagnostic_messages(result) -> tuple[str, ...]:
    """Capture-level diagnostics for presentation.

    Capture findings are root-level, not tied to one entry path. Their full
    message is preserved for the GUI status/detail surface; it is never used
    as an incidence code.
    """
    messages: list[str] = []
    for finding in getattr(result, "findings", ()):
        if str(getattr(finding, "scope", "") or "") != "CAPTURE":
            continue
        message = str(getattr(finding, "message", "") or "")
        if message and message not in messages:
            messages.append(message)
    return tuple(messages)


class EngineAnalysisController(QObject):
    """Polls EngineFacade without blocking the Qt main thread."""

    status_changed = Signal(object)
    result_ready = Signal(object)
    failed = Signal(str)
    cancelled = Signal(object)

    def __init__(self, facade, parent=None, poll_interval_ms: int = 75):
        super().__init__(parent)
        self.facade = facade
        self._timer = QTimer(self)
        self._timer.setInterval(max(10, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll)
        self._handle = None
        self._generation = 0

    @property
    def handle(self):
        return self._handle

    def is_running(self) -> bool:
        return self._handle is not None and self._timer.isActive()

    def start(self, workspace_id: str, reference_id: str):
        self.reset()
        self._generation += 1
        generation = self._generation
        handle = self.facade.start_analysis(StartAnalysis(
            workspace_id, (reference_id,)
        ))
        if generation != self._generation:
            return handle
        self._handle = handle
        self._timer.start()
        self._poll()
        return handle

    def cancel(self):
        if self._handle is None:
            return None
        return self.facade.cancel_analysis(self._handle.analysis_id)

    def reset(self) -> None:
        self._timer.stop()
        self._handle = None
        self._generation += 1

    def _poll(self) -> None:
        handle = self._handle
        if handle is None:
            self._timer.stop()
            return
        generation = self._generation
        try:
            status = self.facade.get_analysis_status(handle.analysis_id)
        except Exception as exc:
            if generation == self._generation:
                self._timer.stop()
                self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        if generation != self._generation:
            return
        self.status_changed.emit(status)
        if status.state not in TERMINAL_STATES:
            return
        self._timer.stop()
        if status.state in (TaskState.COMPLETED, TaskState.PARTIAL):
            try:
                result = self.facade.get_analysis_result(handle.analysis_id)
            except Exception as exc:
                if generation == self._generation:
                    self.failed.emit(f"{type(exc).__name__}: {exc}")
                return
            if generation == self._generation:
                self.result_ready.emit(result)
        elif status.state is TaskState.CANCELLED:
            self.cancelled.emit(status)
        elif status.state is TaskState.FAILED:
            self.failed.emit(status.message or "El análisis falló")
