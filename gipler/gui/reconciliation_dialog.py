"""Reconciliation resolution dialog.

Thin Qt presentation over the engine recovery API. It never reimplements
recovery logic: pending executions and incidents are inspected, the engine
planner proposes actions, and the engine executor performs the selected one
after an explicit confirmation.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from gipler.gui.error_presentation import error_code, error_detail
from gipler_engine.contracts.results import EXECUTABLE_RECOVERY_ACTIONS
from gipler.gui.identity import apply_window_icon


def recon_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Reconciliation", source, None, n)


_BLOCKING_STATES = {"ACTIVE", "CANCELLING", "UNKNOWN", "INTERRUPTED"}


class ReconciliationDialog(QDialog):
    """Inspect and resolve pending operation reconciliations."""

    block_cleared = Signal()

    def __init__(self, facade, workspace_id: str, parent=None):
        super().__init__(parent)
        self.facade = facade
        self.workspace_id = str(workspace_id or "")
        self._plan = None
        self._incident_intent = ""
        self._incident_views: dict[str, object] = {}
        self._execution_attempted = False
        self._cleared_reported = False
        self._recovery_assessments: dict[str, object] = {}
        self.setWindowTitle(recon_text("Resolver reconciliación"))
        apply_window_icon(self)
        self.setMinimumSize(760, 560)
        self._build_ui()
        self.refresh()

    # -- construction ---------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        layout.addWidget(QLabel(recon_text(
            "Ejecuciones pendientes de reconciliación:"
        )))
        self.pending_list = QListWidget()
        self.pending_list.setMaximumHeight(96)
        layout.addWidget(self.pending_list)

        layout.addWidget(QLabel(recon_text("Incidentes detectados:")))
        self.incident_list = QListWidget()
        self.incident_list.setMaximumHeight(120)
        self.incident_list.currentItemChanged.connect(
            self._on_incident_selected
        )
        layout.addWidget(self.incident_list)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_label.setMinimumHeight(48)
        layout.addWidget(self.detail_label)

        layout.addWidget(QLabel(recon_text("Acciones de recuperación:")))
        self.action_list = QListWidget()
        self.action_list.currentItemChanged.connect(
            lambda *_: self._update_buttons()
        )
        layout.addWidget(self.action_list)

        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        self.result_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.result_label)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton(recon_text("Actualizar"))
        self.refresh_button.clicked.connect(self.refresh)
        self.validate_button = QPushButton(recon_text("Validar plan"))
        self.validate_button.clicked.connect(self.validate_plan)
        self.execute_button = QPushButton(recon_text("Ejecutar acción…"))
        self.execute_button.clicked.connect(self.execute_action)
        self.close_button = QPushButton(recon_text("Cerrar"))
        self.close_button.clicked.connect(self.accept)
        self.recover_button = QPushButton(recon_text("Recuperar ejecución…"))
        self.recover_button.setEnabled(False)
        self.recover_button.clicked.connect(self.recover_execution)
        self.pending_list.currentItemChanged.connect(self._on_pending_selected)
        buttons.addWidget(self.refresh_button)
        buttons.addStretch(1)
        buttons.addWidget(self.recover_button)
        buttons.addWidget(self.validate_button)
        buttons.addWidget(self.execute_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

    # -- helpers --------------------------------------------------------
    def _query(self, intent_id: str = "", *, explicit_roots: bool = False):
        from gipler_engine.contracts.commands import OpenWorkspace
        from gipler_engine.contracts.queries import RecoveryIncidentQuery

        master_root = ""
        reference_root = ""
        if explicit_roots and intent_id and self.workspace_id:
            view = self._incident_views.get(intent_id)
            reference_id = str(getattr(view, "reference_id", "") or "")
            workspace = self.facade.open_workspace(
                OpenWorkspace(self.workspace_id)
            )
            master_root = str(workspace.master_root or "")
            reference = next(
                (
                    item for item in workspace.references
                    if item.reference_id == reference_id
                ),
                None,
            )
            if reference is not None:
                reference_root = str(reference.analysis_root or "")
        return RecoveryIncidentQuery(
            intent_id=intent_id,
            workspace_id=self.workspace_id,
            master_root=master_root,
            reference_root=reference_root,
        )

    def _set_result(self, text: str) -> None:
        self.result_label.setText(text)

    def _scoped_pending(self, records) -> tuple:
        return tuple(
            record for record in records
            if str(getattr(record, "state", "")) in _BLOCKING_STATES
            and str(getattr(record, "workspace_id", "") or "")
            in ("", self.workspace_id)
        )

    # -- data loading ----------------------------------------------------
    def refresh(self) -> None:
        self._plan = None
        self._incident_intent = ""
        self._incident_views = {}
        self.pending_list.clear()
        self.incident_list.clear()
        self.action_list.clear()
        self.detail_label.setText("")
        errors: list[str] = []

        pending = ()
        try:
            pending = self.facade.list_unresolved_executions()
        except Exception as exc:  # noqa: BLE001
            errors.append(
                recon_text("No se pudieron leer las ejecuciones pendientes: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )

        page = None
        try:
            page = self.facade.list_recovery_incidents(self._query())
        except Exception as exc:  # noqa: BLE001
            errors.append(
                recon_text("No se pudieron leer los incidentes: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )

        scoped = self._scoped_pending(pending)
        self._recovery_assessments = {}
        for record in pending:
            path = str(getattr(record, "relative_path", "") or "")
            execution_id = str(getattr(record, "execution_id", "") or "")
            assessment = None
            try:
                assessment = self.facade.assess_execution_recovery(
                    execution_id
                )
            except Exception:  # noqa: BLE001 - la lista sigue siendo legible
                assessment = None
            if assessment is not None:
                self._recovery_assessments[execution_id] = assessment
            marker = (
                recon_text(" · recuperable")
                if assessment is not None and assessment.recoverable
                else ""
            )
            label = (
                f"{getattr(record, 'state', '')} · "
                f"{getattr(record, 'reference_id', '') or '—'} · "
                f"{path or getattr(record, 'plan_id', '') or '—'} · "
                f"{execution_id}{marker}"
            )
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, execution_id)
            tooltip = str(getattr(record, "message", "") or "")
            if assessment is not None and assessment.reason:
                tooltip = f"{tooltip}\n{assessment.reason}".strip()
            item.setToolTip(tooltip)
            if record not in scoped:
                item.setForeground(Qt.GlobalColor.darkGray)
            self.pending_list.addItem(item)

        incidents = page.incidents if page is not None else ()
        for incident in incidents:
            conditions = ", ".join(
                str(getattr(condition, "value", condition))
                for condition in incident.conditions
            )
            label = (
                f"{incident.relative_path or incident.intent_id}"
                + (f" · {conditions}" if conditions else "")
            )
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, incident.intent_id)
            self.incident_list.addItem(item)
            self._incident_views[incident.intent_id] = incident

        self.summary_label.setText(
            recon_text(
                "%n ejecución(es) pendiente(s) · %1 incidente(s)",
                len(scoped),
            ).replace("%1", str(len(incidents)))
        )
        if errors:
            self._set_result("\n".join(errors))
        self._check_resolution(scoped, page)
        self._update_buttons()
        if self.incident_list.count():
            self.incident_list.setCurrentRow(0)

    def _check_resolution(self, scoped_pending, page) -> None:
        incidents_total = page.total if page is not None else None
        resolved = not scoped_pending and incidents_total == 0
        if not resolved or not self._execution_attempted or self._cleared_reported:
            return
        self._cleared_reported = True
        self._set_result(recon_text(
            "No quedan ejecuciones pendientes en este espacio de trabajo: "
            "el bloqueo está resuelto."
        ))
        self.block_cleared.emit()

    # -- incident/plan rendering ----------------------------------------
    def _on_incident_selected(self, current, _previous=None) -> None:
        if current is None:
            return
        intent_id = str(current.data(Qt.ItemDataRole.UserRole) or "")
        self._incident_intent = intent_id
        self._plan = None
        self.action_list.clear()
        view = self._incident_views.get(intent_id)
        self._render_detail(view)
        try:
            self._plan = self.facade.plan_recovery_actions(
                self._query(intent_id, explicit_roots=True)
            )
        except Exception as exc:  # noqa: BLE001
            self._set_result(
                recon_text("No se pudo planificar la recuperación: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )
            self._update_buttons()
            return
        self._render_plan()

    def _render_detail(self, view) -> None:
        if view is None:
            self.detail_label.setText("")
            return
        lines = [
            recon_text("Intención: ") + str(view.intent_id),
            recon_text("Ruta: ") + (view.relative_path or "—"),
            recon_text("Estado: ") + (view.intent_status or "—"),
            recon_text("Condiciones: ") + (
                ", ".join(
                    str(getattr(item, "value", item))
                    for item in view.conditions
                ) or "—"
            ),
        ]
        lines.append(
            recon_text("Raíces actuales: maestro %1 · referencia %2")
            .replace("%1", view.master_root or "—")
            .replace("%2", view.reference_root or "—")
        )
        lines.append(
            recon_text("Raíces de la ejecución: maestro %1 · referencia %2")
            .replace("%1", view.historical_master_root or "—")
            .replace("%2", view.historical_reference_root or "—")
        )
        if view.historical_verified:
            lines.append(recon_text(
                "Procedencia verificada: las raíces coinciden con la "
                "ejecución registrada."
            ))
        else:
            lines.append(
                recon_text("Procedencia NO verificada: ")
                + (view.historical_error or recon_text("sin evidencia"))
            )
        if not view.physical_verified:
            lines.append(recon_text(
                "Identidad física de las raíces (dispositivo/inodo): no "
                "registrada en la ejecución."
            ))
        if view.uncertainties:
            lines.append(
                recon_text("Incógnitas: ") + ", ".join(view.uncertainties)
            )
        if view.context_error:
            lines.append(
                recon_text("Contexto: ") + view.context_error
            )
        elif not view.context_verified:
            lines.append(recon_text(
                "Contexto: no verificado contra la configuración del espacio."
            ))
        self.detail_label.setText("\n".join(lines))

    def _render_plan(self) -> None:
        plan = self._plan
        self.action_list.clear()
        if plan is None:
            self._update_buttons()
            return
        for action in plan.actions:
            admissible = bool(getattr(action, "admissible", False))
            kind = getattr(action.action_type, "value", action.action_type)
            certainty = getattr(
                action.certainty, "value", action.certainty
            )
            executable = action.action_type in EXECUTABLE_RECOVERY_ACTIONS
            label = (
                f"{kind} · {action.target or '—'} · {certainty}"
                + ("" if admissible else
                   recon_text(" · no admisible: ") + (action.reason or ""))
            )
            if admissible and not executable:
                label += recon_text(" · informativa")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, action)
            tips = []
            if action.reason:
                tips.append(recon_text("Motivo: ") + action.reason)
            if action.risks:
                tips.append(
                    recon_text("Riesgos: ") + "; ".join(action.risks)
                )
            if action.preconditions:
                tips.append(
                    recon_text("Precondiciones: ")
                    + "; ".join(action.preconditions)
                )
            if tips:
                item.setToolTip("\n".join(tips))
            if not admissible:
                item.setForeground(Qt.GlobalColor.darkGray)
            self.action_list.addItem(item)
        self._set_result(
            recon_text("Plan %1 · estado %2 · admisibles %3/%4")
            .replace("%1", plan.plan_id)
            .replace("%2", str(getattr(plan.state, "value", plan.state)))
            .replace("%3", str(len(plan.admissible_action_ids)))
            .replace("%4", str(len(plan.actions)))
        )
        self._update_buttons()

    def _selected_action(self):
        item = self.action_list.currentItem()
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def _update_buttons(self) -> None:
        has_plan = self._plan is not None
        self.validate_button.setEnabled(has_plan)
        action = self._selected_action()
        executable = (
            action is not None
            and action.action_type in EXECUTABLE_RECOVERY_ACTIONS
        )
        self.execute_button.setEnabled(
            has_plan and executable
            and bool(getattr(action, "admissible", False))
        )
        item = self.pending_list.currentItem()
        execution_id = (
            str(item.data(Qt.ItemDataRole.UserRole) or "")
            if item is not None else ""
        )
        assessment = self._recovery_assessments.get(execution_id)
        self.recover_button.setEnabled(
            assessment is not None and bool(assessment.recoverable)
        )

    def _on_pending_selected(self, current, _previous=None) -> None:
        if current is not None:
            execution_id = str(
                current.data(Qt.ItemDataRole.UserRole) or ""
            )
            assessment = self._recovery_assessments.get(execution_id)
            if assessment is not None:
                if assessment.recoverable:
                    self._set_result(
                        recon_text("Recuperable: ") + assessment.reason
                    )
                else:
                    self._set_result(
                        recon_text("No verificable: ") + assessment.reason
                    )
        self._update_buttons()

    def recover_execution(self) -> None:
        item = self.pending_list.currentItem()
        execution_id = (
            str(item.data(Qt.ItemDataRole.UserRole) or "")
            if item is not None else ""
        )
        assessment = self._recovery_assessments.get(execution_id)
        if not execution_id or assessment is None or not assessment.recoverable:
            self._set_result(recon_text("Seleccione una ejecución recuperable."))
            return
        answer = QMessageBox.question(
            self,
            recon_text("Recuperar ejecución"),
            recon_text(
                "¿Marcar la ejecución %1 como pendiente de reconciliación? "
                "Su propietario registrado ya no está activo."
            ).replace("%1", execution_id),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.facade.recover_abandoned_execution(execution_id)
        except Exception as exc:  # noqa: BLE001
            self._set_result(
                recon_text("No se pudo recuperar la ejecución: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )
            return
        self.refresh()
        self._set_result(
            recon_text(
                "Ejecución %1 marcada como pendiente de reconciliación."
            ).replace("%1", execution_id)
        )

    # -- operations ------------------------------------------------------
    def validate_plan(self) -> None:
        if self._plan is None:
            return
        try:
            self._plan = self.facade.validate_recovery_action_plan(
                self._plan,
                self._query(self._incident_intent, explicit_roots=True),
            )
        except Exception as exc:  # noqa: BLE001
            self._set_result(
                recon_text("La validación del plan falló: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )
            return
        self._render_plan()
        self._set_result(
            recon_text("Plan validado: estado %1 · admisibles %2/%3")
            .replace("%1", str(getattr(self._plan.state, "value", self._plan.state)))
            .replace("%2", str(len(self._plan.admissible_action_ids)))
            .replace("%3", str(len(self._plan.actions)))
        )

    def execute_action(self) -> None:
        action = self._selected_action()
        if self._plan is None or action is None:
            self._set_result(recon_text("Seleccione una acción del plan."))
            return
        if not getattr(action, "admissible", False):
            self._set_result(
                recon_text("La acción no es admisible: ") + (action.reason or "")
            )
            return
        if action.action_type not in EXECUTABLE_RECOVERY_ACTIONS:
            self._set_result(recon_text(
                "Esta acción es informativa; no se ejecuta."
            ))
            return
        kind = getattr(action.action_type, "value", action.action_type)
        risks = "\n".join(f"• {item}" for item in action.risks) or recon_text(
            "sin riesgos declarados"
        )
        context = self._plan.context
        answer = QMessageBox.question(
            self,
            recon_text("Confirmar acción de recuperación"),
            recon_text(
                "¿Ejecutar «%1» sobre «%2»?\n\n"
                "Raíz maestra: %3\nRaíz de referencia: %4\n\n"
                "Riesgos:\n%5\n\n"
                "La acción puede modificar archivos del espacio de trabajo."
            )
            .replace("%1", str(kind))
            .replace("%2", action.target or "—")
            .replace("%3", context.master_root or "—")
            .replace("%4", context.reference_root or "—")
            .replace("%5", risks),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        from gipler_engine.contracts.commands import ExecuteRecoveryAction

        self._execution_attempted = True
        try:
            result = self.facade.execute_recovery_action(ExecuteRecoveryAction(
                plan=self._plan,
                action_id=action.action_id,
                confirmation=action.action_id,
                workspace_id=context.workspace_id,
                master_root=context.master_root,
                reference_root=context.reference_root,
            ))
        except Exception as exc:  # noqa: BLE001
            self._set_result(
                recon_text("La ejecución de recuperación falló: ")
                + f"{error_code(exc)}: {error_detail(exc)}"
            )
            return
        state = getattr(result.state, "value", result.state)
        message = result.message or result.error or ""
        state_message = (
            recon_text("Resultado: %1%2")
            .replace("%1", str(state))
            .replace("%2", f" · {message}" if message else "")
        )
        self.refresh()
        if self._cleared_reported:
            self._set_result(
                state_message + " · " + recon_text("bloqueo resuelto.")
            )
        else:
            self._set_result(state_message + " · " + recon_text(
                "aún quedan pendientes en este espacio de trabajo."
            ))
