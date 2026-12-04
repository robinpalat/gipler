"""Advanced operation-plan review with a vertical, decision-oriented UI.

The engine remains the authority for plan construction, authorization,
revalidation and execution.  This dialog only presents the public plan and
forwards explicit user decisions to the existing controller.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.engine_operations import (
    execution_status_message,
    operation_result_message,
    operation_state_label,
)
from gipler.gui.identity import apply_window_icon


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)


_AUTHORIZATION_LABELS = {
    "PENDING": "Pendiente de autorización",
    "AUTHORIZED": "Autorizada (no ejecutada)",
    "REJECTED": "Rechazada",
    "STALE": "Obsoleta",
    "BLOCKED": "Bloqueada",
}

_BATCH_KINDS = frozenset({"COPY_NEW", "REPLACE_MODIFIED"})
_EXECUTABLE_PLAN_STATES = {"DRAFT", "READY", "AUTHORIZED"}
_TERMINAL_PLAN_STATES = {
    "COMPLETED", "PARTIAL", "FAILED", "CANCELLED", "STALE", "INVALID",
}


def _value(value) -> str:
    return str(getattr(value, "value", value) or "")


def _yes_no(value) -> str:
    if value is None:
        return "—"
    return _copy_text("Sí") if bool(value) else _copy_text("No")


def _journal_label(result: dict) -> str:
    if not result:
        return "—"
    if "journal_confirmed" not in result:
        return "—"
    return (
        _copy_text("Confirmado")
        if result.get("journal_confirmed")
        else _copy_text("No confirmado")
    )


def _reconciliation_label(result: dict) -> str:
    if not result:
        return "—"
    if not result.get("reconciliation_required"):
        return _copy_text("No")
    durable = bool(result.get("reconciliation_recorded"))
    return (
        _copy_text("Pendiente (durable)")
        if durable
        else _copy_text("Pendiente (no durable)")
    )


def _execution_detail(result: dict) -> str:
    if not result:
        return _copy_text("Sin resultado de ejecución.")
    return _copy_text(
        "Estado: %1\nPublicado: %2\nJournal: %3\n"
        "Reconciliación: %4\nDetalle: %5"
    ).replace("%1", str(result.get("state", "—"))).replace(
        "%2", _yes_no(result.get("published"))
    ).replace("%3", _journal_label(result)).replace(
        "%4", _reconciliation_label(result)
    ).replace("%5", str(result.get("detail", "") or "—"))


def _plan_is_actionable(plan) -> bool:
    if plan is None:
        return False
    return _value(getattr(plan, "state", "")) not in _TERMINAL_PLAN_STATES


def _parent_directories_label(operation) -> str:
    parents = tuple(getattr(operation, "parent_directories", ()) or ())
    if not parents:
        return "—"
    return " → ".join(str(item) for item in parents)


def _direction_label(value: str) -> str:
    labels = {
        "MASTER_TO_REFERENCE": "Master → Reference",
        "REFERENCE_TO_MASTER": "Reference → Master",
    }
    return labels.get(str(value), str(value) or "—")


def _root_roles(direction: str) -> tuple[str, str]:
    if str(direction) == "REFERENCE_TO_MASTER":
        return "Reference", "Master"
    return "Master", "Reference"


def _authorization_label(value) -> str:
    text = _value(value)
    return _copy_text(_AUTHORIZATION_LABELS.get(text, text or "—"))


def _action_label(kind: str) -> str:
    return {
        "COPY_NEW": _copy_text("Copiar"),
        "REPLACE_MODIFIED": _copy_text("Actualizar"),
        "INCORPORATE_NEW": _copy_text("Incorporar"),
        "DELETE": _copy_text("Eliminar"),
    }.get(str(kind), _copy_text("Operación"))


def _result_map(result) -> dict[str, dict]:
    if result is None:
        return {}
    return {
        str(item.get("operation_id", "")): item
        for item in getattr(result, "results", ()) or ()
        if hasattr(item, "get")
    }


class OperationRow(QFrame):
    """One operation: primary decision line plus an optional technical detail."""

    def __init__(
        self,
        operation,
        result,
        *,
        selected: bool,
        on_selection,
        on_authorize,
        on_reject,
        parent=None,
    ):
        super().__init__(parent)
        self.operation = operation
        self.result = result or {}
        self.setObjectName("planOperationRow")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(10)
        self.checkbox = QCheckBox()
        self.checkbox.setObjectName("planOperationCheck")
        self.checkbox.setAccessibleName(
            _copy_text("Seleccionar operación")
        )
        self.checkbox.setChecked(bool(selected))
        self.checkbox.stateChanged.connect(
            lambda _state: on_selection(operation.operation_id, self.checkbox.isChecked())
        )
        top.addWidget(self.checkbox, 0, Qt.AlignTop)

        text_host = QWidget(self)
        text_layout = QVBoxLayout(text_host)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        path = str(operation.relative_path)
        name = os.path.basename(path) or path
        self.name_label = QLabel(name)
        self.name_label.setObjectName("planOperationName")
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label = QLabel(path)
        self.path_label.setObjectName("planOperationPath")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setToolTip(path)
        text_layout.addWidget(self.name_label)
        text_layout.addWidget(self.path_label)
        self.blockers_label = QLabel()
        self.blockers_label.setObjectName("planOperationBlockers")
        self.blockers_label.setWordWrap(True)
        self.blockers_label.setVisible(False)
        text_layout.addWidget(self.blockers_label)
        top.addWidget(text_host, 1)

        self.action_label = QLabel(_action_label(operation.kind))
        self.action_label.setObjectName("planOperationAction")
        self.action_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.action_label.setMinimumWidth(95)
        self.action_label.setWordWrap(True)
        self.state_label = QLabel()
        self.state_label.setObjectName("planOperationState")
        self.state_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.state_label.setMinimumWidth(150)
        self.state_label.setWordWrap(True)
        self.detail_button = QPushButton(_copy_text("Ver detalle"))
        self.detail_button.setObjectName("planDetailButton")
        self.detail_button.setCheckable(True)
        self.detail_button.clicked.connect(self._toggle_detail)
        top.addWidget(self.action_label, 0)
        top.addWidget(self.state_label, 0)
        top.addWidget(self.detail_button, 0)
        layout.addLayout(top)

        self.detail_frame = QFrame()
        self.detail_frame.setObjectName("planOperationDetail")
        self.detail_frame.setVisible(False)
        detail_layout = QVBoxLayout(self.detail_frame)
        detail_layout.setContentsMargins(24, 2, 4, 2)
        detail_layout.setSpacing(4)
        self.technical_label = QLabel()
        self.technical_label.setObjectName("planOperationTechnical")
        self.technical_label.setWordWrap(True)
        self.technical_label.setTextFormat(Qt.PlainText)
        self.technical_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail_layout.addWidget(self.technical_label)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(6)
        self.authorize_button = QPushButton(_copy_text("Autorizar"))
        self.reject_button = QPushButton(_copy_text("Rechazar"))
        self.authorize_button.setObjectName("planAuthorizeButton")
        self.reject_button.setObjectName("planRejectButton")
        self.authorize_button.clicked.connect(
            lambda _checked=False: on_authorize(operation.operation_id)
        )
        self.reject_button.clicked.connect(
            lambda _checked=False: on_reject(operation.operation_id)
        )
        actions.addWidget(self.authorize_button)
        actions.addWidget(self.reject_button)
        actions.addStretch(1)
        detail_layout.addLayout(actions)
        layout.addWidget(self.detail_frame)
        self.set_result(result)

    def _toggle_detail(self) -> None:
        visible = self.detail_button.isChecked()
        self.detail_frame.setVisible(visible)
        self.detail_button.setText(
            _copy_text("Ocultar detalle") if visible else _copy_text("Ver detalle")
        )

    def set_selected(self, selected: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(bool(selected))
        self.checkbox.blockSignals(False)

    def set_result(self, result) -> None:
        self.result = result or {}
        operation = self.operation
        blockers = tuple(getattr(operation, "blockers", ()) or ())
        if blockers:
            self.blockers_label.setText(
                _copy_text("Bloqueo: %1").replace(
                    "%1", "; ".join(str(item) for item in blockers)
                )
            )
            self.blockers_label.setVisible(True)
        else:
            self.blockers_label.setVisible(False)
        self.state_label.setText(self._state_text())
        self.technical_label.setText(self._technical_text())

    def set_execution_active(self, active: bool) -> None:
        self._execution_active = bool(active)
        self.state_label.setText(self._state_text())

    def _state_text(self) -> str:
        state = str(self.result.get("state", "") or "")
        if state:
            if state == "SUCCEEDED":
                return _copy_text("Publicada")
            if state == "BLOCKED":
                return _copy_text("Bloqueada")
            if state == "CANCELLED":
                return _copy_text("Cancelada")
            if state == "STALE":
                return _copy_text("Obsoleta")
            if state == "RECONCILIATION_REQUIRED":
                return _copy_text("Requiere reconciliación")
            if state.startswith("FAILED"):
                return _copy_text("Fallida")
            return state
        if getattr(self.operation, "blockers", ()):
            return _copy_text("Bloqueada · requiere intervención")
        if getattr(self, "_execution_active", False) and (
            str(self.operation.authorization_state) == "AUTHORIZED"
        ):
            return _copy_text("En ejecución (lote)")
        return _authorization_label(self.operation.authorization_state)

    def _technical_text(self) -> str:
        operation = self.operation
        result = self.result or {}
        lines = [
            _copy_text("Tipo: %1").replace("%1", str(operation.kind)),
            _copy_text("ID de operación: %1").replace(
                "%1", str(operation.operation_id)
            ),
            _copy_text("Origen: %1").replace(
                "%1", str(operation.source_root_id)
            ),
            _copy_text("Destino: %1").replace(
                "%1", str(operation.destination_root_id)
            ),
            _copy_text("Hash origen: %1").replace(
                "%1", operation.source_hash or "—"
            ),
            _copy_text("Hash destino: %1").replace(
                "%1", operation.destination_hash or "—"
            ),
            _copy_text("Directorios padre: %1").replace(
                "%1", _parent_directories_label(operation)
            ),
        ]
        if result:
            lines.extend((
                _copy_text("Ejecución: %1").replace(
                    "%1", _execution_detail(result)
                ),
                _copy_text("Journal: %1").replace(
                    "%1", _journal_label(result)
                ),
                _copy_text("Reconciliación: %1").replace(
                    "%1", _reconciliation_label(result)
                ),
            ))
        return "\n".join(lines)

    def set_action_state(self, *, can_authorize: bool, can_reject: bool) -> None:
        self.authorize_button.setEnabled(can_authorize)
        self.reject_button.setEnabled(can_reject)
        self.authorize_button.setToolTip(
            _copy_text("Autorizar esta operación (no la ejecuta)")
            if can_authorize
            else _copy_text(
                "Operación no autorizable en su estado o con bloqueos actuales"
            )
        )
        self.reject_button.setToolTip(_copy_text("Rechazar esta operación"))


class OperationPlanDialog(QDialog):
    """Review, select, authorize and execute operations from one plan."""

    HEADERS = (
        "Ruta relativa",
        "Tipo",
        "Autorización",
        "Origen",
        "Destino",
        "ID de operación",
        "Incidencias / bloqueos",
        "Ejecución",
        "Publicado",
        "Journal",
        "Reconciliación",
        "Directorios padre",
        "Acciones",
    )

    def __init__(self, plan=None, controller=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_copy_text("Plan de operaciones"))
        apply_window_icon(self)
        self.plan = None
        self.controller = None
        self._controller_connections = []
        self._execution_result = None
        self._execution_active = False
        self._executed_plan_ids: set[str] = set()
        self._selected_ids: set[str] = set()
        self._rows: dict[str, OperationRow] = {}
        self._last_plan_info = ""

        self.summary = QLabel(_copy_text("Sin plan de operaciones."))
        self.summary.setObjectName("planSummary")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.plan_info = QLabel("")
        self.plan_info.setObjectName("planInfo")
        self.plan_info.setWordWrap(True)
        self.plan_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.plan_info.setVisible(False)
        self.plan_info_toggle = QPushButton(_copy_text("Detalles del plan"))
        self.plan_info_toggle.setObjectName("planInfoToggle")
        self.plan_info_toggle.setCheckable(True)
        self.plan_info_toggle.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.plan_info_toggle.setMaximumWidth(180)
        self.plan_info_toggle.toggled.connect(self.plan_info.setVisible)

        self.status_label = QLabel("")
        self.status_label.setObjectName("contextLabel")
        self.status_label.setWordWrap(True)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(6)
        self.rows_layout.addStretch(1)
        self.scroll.setWidget(self.rows_host)

        self.empty_label = QLabel(_copy_text("No hay operaciones para este plan."))
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setVisible(False)

        self.selection_label = QLabel("")
        self.selection_label.setObjectName("planSelectionLabel")
        self.select_compatible_btn = QPushButton(
            _copy_text("Seleccionar autorizables")
        )
        self.select_compatible_btn.setObjectName("planSelectCompatibleButton")
        self.authorize_selected_btn = QPushButton(
            _copy_text("Autorizar seleccionadas")
        )
        self.authorize_selected_btn.setObjectName("planBatchAuthorizeButton")
        self.reject_selected_btn = QPushButton(
            _copy_text("Rechazar seleccionadas")
        )
        self.reject_selected_btn.setObjectName("planBatchRejectButton")
        self.execute_btn = QPushButton(
            _copy_text("Ejecutar operaciones autorizadas")
        )
        self.cancel_execution_btn = QPushButton(_copy_text("Cancelar ejecución"))
        self.select_compatible_btn.clicked.connect(self._select_compatible)
        self.authorize_selected_btn.clicked.connect(self._authorize_selected)
        self.reject_selected_btn.clicked.connect(self._reject_selected)
        self.execute_btn.clicked.connect(self._start_execution)
        self.cancel_execution_btn.clicked.connect(self._cancel_execution)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        layout.addWidget(self.summary)
        layout.addWidget(self.plan_info_toggle, 0, Qt.AlignLeft)
        layout.addWidget(self.plan_info)
        layout.addWidget(self.status_label)
        layout.addWidget(self.progress)
        layout.addWidget(self.scroll, 1)
        layout.addWidget(self.empty_label)

        selection_row = QHBoxLayout()
        selection_row.setSpacing(8)
        selection_row.addWidget(self.selection_label)
        selection_row.addWidget(self.select_compatible_btn)
        selection_row.addWidget(self.authorize_selected_btn)
        selection_row.addWidget(self.reject_selected_btn)
        selection_row.addStretch(1)
        layout.addLayout(selection_row)

        execution_row = QHBoxLayout()
        execution_row.setSpacing(8)
        execution_row.addWidget(self.execute_btn)
        execution_row.addWidget(self.cancel_execution_btn)
        execution_row.addStretch(1)
        execution_row.addWidget(self.buttons)
        layout.addLayout(execution_row)

        self.resize(1120, 700)
        self.setMinimumSize(760, 480)
        if plan is not None:
            self.set_plan(plan)
        if controller is not None:
            self.set_controller(controller)
        self._update_controls()

    # -- public compatibility / plan rendering -------------------------
    def set_controller(self, controller) -> None:
        for connection in self._controller_connections:
            try:
                connection.disconnect()
            except (RuntimeError, TypeError):
                pass
        self._controller_connections.clear()
        self.controller = controller
        if controller is None:
            self._update_controls()
            self.set_plan(self.plan)
            return
        self._controller_connections.extend((
            controller.plan_updated.connect(self.set_plan),
            controller.operation_authorized.connect(self._on_authorized),
            controller.operation_rejected.connect(self._on_rejected),
            controller.execution_started.connect(self._on_execution_started),
            controller.execution_status_changed.connect(self._on_execution_status),
            controller.operation_result_updated.connect(self._on_operation_result),
            controller.execution_finished.connect(self._on_execution_finished),
            controller.execution_failed.connect(self._on_execution_failed),
            controller.execution_cancelled.connect(self._on_execution_cancelled),
            controller.execution_cancelling.connect(self._on_execution_cancelling),
            controller.failed.connect(self._on_failed),
            controller.invalidated.connect(self._on_invalidated),
            controller.cleared.connect(self._on_cleared),
        ))
        self._update_controls()
        self.set_plan(self.plan)

    def set_plan(self, plan) -> None:
        old_plan_id = self.plan.plan_id if self.plan is not None else ""
        self.plan = plan
        if plan is None or (old_plan_id and plan.plan_id != old_plan_id):
            self._execution_result = None
            self._selected_ids.clear()
        self._clear_rows()
        if plan is None:
            self.summary.setText(_copy_text("Sin plan de operaciones."))
            self.plan_info.setText("")
            self._last_plan_info = ""
            self.plan_info.setVisible(False)
            self.plan_info_toggle.setChecked(False)
            self.empty_label.setText(
                _copy_text("No hay un plan de operaciones activo.")
            )
            self.empty_label.setVisible(True)
            self.scroll.setVisible(False)
            self._update_controls()
            return

        operations = tuple(getattr(plan, "operations", ()) or ())
        state_code = _value(getattr(plan, "state", ""))
        state = operation_state_label(state_code)
        counts = _copy_text(
            "Pendientes: %1 · Autorizadas: %2 · Rechazadas: %3 · Obsoletas: %4"
        ).replace("%1", str(plan.pending_count)).replace(
            "%2", str(plan.authorized_count)
        ).replace("%3", str(plan.rejected_count)).replace(
            "%4", str(plan.stale_count)
        )
        self.summary.setText(
            _copy_text("Plan %1 · Estado: %2 · %3").replace(
                "%1", str(plan.plan_id)
            ).replace("%2", f"{state_code} ({state})").replace("%3", counts)
        )
        direction = _value(
            getattr(plan, "direction", "MASTER_TO_REFERENCE")
        ) or "MASTER_TO_REFERENCE"
        source_role, destination_role = _root_roles(direction)
        source_path = getattr(plan, "source_root_path", "") or "—"
        destination_path = (
            getattr(plan, "destination_root_path", "")
            or getattr(plan, "sync_destination", "")
            or "—"
        )
        warning = ""
        if direction == "REFERENCE_TO_MASTER":
            warning = _copy_text(
                "\nEsta incorporación modifica el Master global y puede afectar "
                "otras Referencias."
            )
        self._last_plan_info = (
            _copy_text(
                "Workspace: %1 · Referencia: %2 · Análisis: %3 · Revisión: %4"
                " · Reglas: %5 · Dirección: %6 · Origen (%7): %8"
                " · Destino (%9): %10"
            ).replace("%10", destination_path).replace(
                "%9", destination_role
            ).replace("%8", source_path).replace("%7", source_role).replace(
                "%6", _direction_label(direction)
            ).replace("%5", str(plan.rules_revision_id or "—")).replace(
                "%4", str(plan.revision_id)
            ).replace("%3", str(plan.analysis_id)).replace(
                "%2", str(plan.reference_id)
            ).replace("%1", str(plan.workspace_id))
            + warning
            + _copy_text(
                "\nLa ejecución solo publica archivos; no modifica Membership "
                "ni acepta un snapshot PSR."
            )
        )
        plan_blockers = tuple(getattr(plan, "blockers", ()) or ())
        if plan_blockers:
            self._last_plan_info += _copy_text("\nBloqueos del plan: %1").replace(
                "%1", "; ".join(str(item) for item in plan_blockers)
            )
        self.plan_info.setText(self._last_plan_info)
        if state_code == "STALE":
            self.status_label.setText(
                _copy_text(
                    "Plan obsoleto: las acciones de autorización, rechazo y "
                    "ejecución están deshabilitadas."
                )
            )

        results = _result_map(self._execution_result)
        for operation in operations:
            result = results.get(operation.operation_id, {})
            row = OperationRow(
                operation,
                result,
                selected=operation.operation_id in self._selected_ids,
                on_selection=self._on_selection_changed,
                on_authorize=self._authorize,
                on_reject=self._reject,
            )
            self._rows[operation.operation_id] = row
            self.rows_layout.insertWidget(
                max(0, self.rows_layout.count() - 1), row
            )
        empty = not operations
        self.scroll.setVisible(not empty)
        self.empty_label.setText(_copy_text("No hay operaciones para este plan."))
        self.empty_label.setVisible(empty)
        self._refresh_action_states()
        self._update_controls()

    def _clear_rows(self) -> None:
        while self.rows_layout.count() > 1:
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows.clear()

    # -- compatibility helpers used by existing tests -----------------
    def rows(self) -> int:
        return len(tuple(getattr(self.plan, "operations", ()) or ()))

    def cell_text(self, row: int, column: int) -> str:
        operations = tuple(getattr(self.plan, "operations", ()) or ())
        if row < 0 or row >= len(operations):
            return ""
        operation = operations[row]
        result = _result_map(self._execution_result).get(
            operation.operation_id, {}
        )
        blockers = tuple(getattr(operation, "blockers", ()) or ())
        messages = list(blockers)
        if blockers:
            messages.insert(0, _copy_text("BLOQUEADA"))
        values = {
            0: operation.relative_path,
            1: operation.kind,
            2: _authorization_label(operation.authorization_state),
            3: operation.source_root_id,
            4: operation.destination_root_id,
            5: operation.operation_id,
            6: "; ".join(str(message) for message in messages),
            7: str(result.get("state", "—") or "—"),
            8: _yes_no(result.get("published")),
            9: _journal_label(result),
            10: _reconciliation_label(result),
            11: _parent_directories_label(operation),
            12: "",
        }
        return str(values.get(column, ""))

    def action_buttons(self, row: int) -> tuple[QPushButton, QPushButton] | None:
        operations = tuple(getattr(self.plan, "operations", ()) or ())
        if row < 0 or row >= len(operations):
            return None
        widget = self._rows.get(operations[row].operation_id)
        if widget is None:
            return None
        return widget.authorize_button, widget.reject_button

    # -- selection / authorization ------------------------------------
    def _on_selection_changed(self, operation_id: str, selected: bool) -> None:
        if selected:
            self._selected_ids.add(operation_id)
        else:
            self._selected_ids.discard(operation_id)
        self._update_controls()

    def _select_compatible(self) -> None:
        operations = tuple(getattr(self.plan, "operations", ()) or ())
        for operation in operations:
            if self._batch_eligible(operation):
                self._selected_ids.add(operation.operation_id)
                row = self._rows.get(operation.operation_id)
                if row is not None:
                    row.set_selected(True)
        self._update_controls()

    def _batch_eligible(self, operation) -> bool:
        return bool(
            getattr(operation, "authorization_state", "") == "PENDING"
            and not tuple(getattr(operation, "blockers", ()) or ())
            and str(getattr(operation, "kind", "")) in _BATCH_KINDS
        )

    def _selected_operations(self) -> tuple:
        operations = tuple(getattr(self.plan, "operations", ()) or ())
        return tuple(
            operation for operation in operations
            if operation.operation_id in self._selected_ids
        )

    def _batch_selection(self) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        allowed: list[str] = []
        excluded: list[tuple[str, str]] = []
        for operation in self._selected_operations():
            if self._batch_eligible(operation):
                allowed.append(operation.operation_id)
            else:
                reason = self._exclusion_reason(operation)
                excluded.append((operation.relative_path, reason))
        return tuple(allowed), tuple(excluded)

    def _exclusion_reason(self, operation) -> str:
        if tuple(getattr(operation, "blockers", ()) or ()):
            return _copy_text("Bloqueada o requiere intervención")
        if str(getattr(operation, "kind", "")) not in _BATCH_KINDS:
            return _copy_text("Tipo no autorizable en lote")
        if getattr(operation, "authorization_state", "") != "PENDING":
            return _copy_text("No está pendiente de autorización")
        return _copy_text("No autorizable")

    def _authorize_selected(self) -> None:
        if self.controller is None or self._execution_active:
            return
        operation_ids, excluded = self._batch_selection()
        if not operation_ids:
            self.status_label.setText(
                _copy_text(
                    "No hay operaciones compatibles seleccionadas para autorizar."
                )
            )
            return
        suffix = ""
        if excluded:
            details = "; ".join(
                f"{path}: {reason}" for path, reason in excluded
            )
            suffix = _copy_text(
                " Excluidas: %1 (%2)."
            ).replace("%1", str(len(excluded))).replace("%2", details)
        self.status_label.setText(
            _copy_text(
                "Autorizando en lote: %1.%2"
            ).replace("%1", str(len(operation_ids))).replace("%2", suffix)
        )
        if self.controller.authorize_plan(operation_ids) is None:
            self.status_label.setText(
                _copy_text("No se pudieron autorizar las operaciones seleccionadas.")
            )
            return
        self.status_label.setText(
            _copy_text(
                "Autorizadas %1. No se ejecutó ninguna."
            ).replace("%1", str(len(operation_ids)))
            + suffix
        )

    def _reject_selected(self) -> None:
        if self.controller is None or self._execution_active:
            return
        operations = self._selected_operations()
        if not operations:
            self.status_label.setText(
                _copy_text("No hay operaciones seleccionadas para rechazar.")
            )
            return
        reason, accepted = QInputDialog.getText(
            self,
            _copy_text("Rechazar operaciones seleccionadas"),
            _copy_text("Motivo del rechazo (opcional):"),
        )
        if not accepted:
            return
        rejected = 0
        for operation in operations:
            if self.controller.reject_operation(
                operation.operation_id, reason or ""
            ) is not None:
                rejected += 1
        self.status_label.setText(
            _copy_text(
                "Rechazadas %1."
            ).replace("%1", str(rejected))
        )

    def _authorize(self, operation_id: str) -> None:
        if self.controller is None:
            self._on_failed(_copy_text("no hay controlador de operaciones configurado"))
            return
        self.controller.authorize_operation(operation_id)

    def _reject(self, operation_id: str) -> None:
        if self.controller is None:
            self._on_failed(_copy_text("no hay controlador de operaciones configurado"))
            return
        reason, accepted = QInputDialog.getText(
            self,
            _copy_text("Rechazar operación"),
            _copy_text("Motivo del rechazo (opcional):"),
        )
        if not accepted:
            return
        self.controller.reject_operation(operation_id, reason or "")

    # -- execution -----------------------------------------------------
    def _start_execution(self) -> None:
        if self.controller is None:
            self._on_failed(_copy_text("no hay controlador de operaciones configurado"))
            return
        self.controller.start_execution()

    def _cancel_execution(self) -> None:
        if self.controller is None:
            self._on_failed(_copy_text("no hay controlador de operaciones configurado"))
            return
        self.status_label.setText(_copy_text("Solicitando cancelación al motor…"))
        self.controller.cancel_execution()

    def _refresh_action_states(self) -> None:
        actionable = _plan_is_actionable(self.plan) and not self._execution_active
        executed = bool(
            self.plan is not None and self.plan.plan_id in self._executed_plan_ids
        )
        for row in self._rows.values():
            row.set_action_state(
                can_authorize=(
                    self.controller is not None
                    and actionable
                    and not executed
                    and row.operation.authorization_state == "PENDING"
                    and not tuple(row.operation.blockers or ())
                ),
                can_reject=(
                    self.controller is not None
                    and actionable
                    and not executed
                    and row.operation.authorization_state in ("PENDING", "AUTHORIZED")
                ),
            )

    def _update_controls(self) -> None:
        plan = self.plan
        state = _value(getattr(plan, "state", "")) if plan is not None else ""
        has_authorized = bool(
            plan is not None and any(
                operation.authorization_state == "AUTHORIZED"
                for operation in plan.operations
            )
        )
        allowed, _excluded = self._batch_selection()
        selected = len(self._selected_ids)
        self.selection_label.setText(
            _copy_text(
                "Seleccionadas: %1 · Autorizables seleccionadas: %2"
            ).replace("%1", str(selected)).replace("%2", str(len(allowed)))
        )
        self.select_compatible_btn.setEnabled(
            plan is not None and not self._execution_active
        )
        self.authorize_selected_btn.setEnabled(
            self.controller is not None
            and bool(allowed)
            and not self._execution_active
            and _plan_is_actionable(plan)
            and plan.plan_id not in self._executed_plan_ids
        )
        self.reject_selected_btn.setEnabled(
            self.controller is not None
            and selected > 0
            and not self._execution_active
            and _plan_is_actionable(plan)
            and plan.plan_id not in self._executed_plan_ids
        )
        self.execute_btn.setEnabled(
            self.controller is not None
            and plan is not None
            and state in _EXECUTABLE_PLAN_STATES
            and has_authorized
            and not self._execution_active
            and plan.plan_id not in self._executed_plan_ids
        )
        self.cancel_execution_btn.setEnabled(
            self.controller is not None and self._execution_active
        )
        self._refresh_action_states()

    # -- engine signals ------------------------------------------------
    def _on_authorized(self, _authorization) -> None:
        self.status_label.setText(
            _copy_text(
                "Autorización confirmada por el motor. La operación no se ha ejecutado."
            )
        )

    def _on_rejected(self, _authorization) -> None:
        self.status_label.setText(
            _copy_text(
                "Rechazo confirmado por el motor. No se ha ejecutado ninguna operación."
            )
        )

    def _on_execution_started(self, _handle) -> None:
        self._execution_active = True
        self.progress.setVisible(True)
        for row in self._rows.values():
            row.set_execution_active(True)
        self.status_label.setText(
            _copy_text("Ejecución iniciada; esperando resultados del motor…")
        )
        self._update_controls()

    def _on_execution_status(self, status) -> None:
        progress = int(
            round(float(getattr(status, "progress", 0.0) or 0.0) * 100)
        )
        self.progress.setValue(max(0, min(100, progress)))
        self.status_label.setText(execution_status_message(status))

    def _on_operation_result(self, result) -> None:
        self._execution_result = result
        self._apply_results()

    def _on_execution_finished(self, result) -> None:
        self._execution_result = result
        self._execution_active = False
        if self.plan is not None:
            self._executed_plan_ids.add(self.plan.plan_id)
        self._apply_results()
        self.status_label.setText(
            operation_result_message(result)
            or _copy_text("Ejecución finalizada; consulte los resultados individuales.")
        )
        self._update_controls()

    def _on_execution_failed(self, message: str) -> None:
        self._execution_active = False
        if self.plan is not None:
            self._executed_plan_ids.add(self.plan.plan_id)
        self._apply_results()
        summary = operation_result_message(self._execution_result)
        self.status_label.setText(
            summary or _copy_text("Ejecución fallida: %1").replace("%1", message)
        )
        self._update_controls()

    def _on_execution_cancelled(self, status) -> None:
        self._execution_active = False
        if self.plan is not None:
            self._executed_plan_ids.add(self.plan.plan_id)
        self._apply_results()
        summary = operation_result_message(self._execution_result)
        self.status_label.setText(
            summary
            or _copy_text(
                "Ejecución cancelada antes de publicar; no se publicaron archivos."
            )
        )
        self._update_controls()

    def _on_execution_cancelling(self, _result) -> None:
        self.status_label.setText(
            _copy_text("Cancelación solicitada; esperando confirmación del motor…")
        )

    def _on_failed(self, message: str) -> None:
        self.status_label.setText(_copy_text("Error: %1").replace("%1", message))
        self._update_controls()

    def _on_invalidated(self, message: str) -> None:
        if self._execution_active or self._execution_result is not None:
            self.status_label.setText(
                _copy_text(
                    "Plan invalidado por el reanálisis; "
                    "se conserva el resultado mostrado."
                )
            )
            return
        self._execution_active = False
        self._execution_result = None
        self.set_plan(None)
        self.status_label.setText(
            _copy_text(
                "Plan invalidado: %1. Las acciones están deshabilitadas."
            ).replace("%1", message)
        )

    def _on_cleared(self) -> None:
        self._execution_active = False
        self._execution_result = None
        self.set_plan(None)
        self.status_label.setText(_copy_text("No hay plan activo."))

    def _apply_results(self) -> None:
        results = _result_map(self._execution_result)
        for operation_id, row in self._rows.items():
            row.set_result(results.get(operation_id, {}))
            row.set_execution_active(self._execution_active)
