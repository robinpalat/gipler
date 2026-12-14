"""Review, authorize and monitor one public tree operation."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QCheckBox,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from gipler.gui.engine_operations import operation_state_label
from gipler.gui.engine_tree_operations import (
    tree_direction_label,
    tree_result_message,
    tree_task_label,
)
from gipler.gui.identity import apply_window_icon


def _tree_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.TreeOperations", source, None, n)


class TreeOperationDialog(QDialog):
    """Explicit authorization and non-blocking execution of a tree plan."""

    HEADERS = (
        "Seleccionar",
        "Ruta relativa",
        "Tipo",
        "Rol",
        "Elegibilidad",
        "Selección",
        "Motivo",
        "Hash origen",
        "Operación",
        "Acción",
        "Comparación",
        "Destino",
        "Autorizado",
    )

    def __init__(self, plan=None, controller=None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(_tree_text("Plan de árbol"))
        apply_window_icon(self)
        self.plan = None
        self.controller = None
        self._connections = []
        self._execution_active = False
        self._execution_done = False
        self._building_table = False
        self._selection_checks = {}
        self.summary = QLabel(_tree_text("Sin plan de árbol."))
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.plan_info = QLabel("")
        self.plan_info.setWordWrap(True)
        self.plan_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.selection_label = QLabel("")
        self.selection_label.setWordWrap(True)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("contextLabel")
        self.table = QTableWidget(0, len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(list(self.HEADERS))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(self.HEADERS)):
            header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.authorize_btn = QPushButton(_tree_text("Autorizar selección"))
        self.execute_btn = QPushButton(_tree_text("Ejecutar árbol autorizado"))
        self.cancel_execution_btn = QPushButton("Cancelar ejecución")
        self.select_all_btn = QPushButton("Seleccionar todos")
        self.clear_selection_btn = QPushButton(_tree_text("Deseleccionar todos"))
        controls = QHBoxLayout()
        controls.addWidget(self.select_all_btn)
        controls.addWidget(self.clear_selection_btn)
        controls.addWidget(self.authorize_btn)
        controls.addWidget(self.execute_btn)
        controls.addWidget(self.cancel_execution_btn)
        controls.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        self.authorize_btn.clicked.connect(self._authorize)
        self.execute_btn.clicked.connect(self._execute)
        self.select_all_btn.clicked.connect(self._select_all)
        self.clear_selection_btn.clicked.connect(self._clear_selection)
        self.cancel_execution_btn.clicked.connect(self._cancel)
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(self.plan_info)
        layout.addWidget(self.selection_label)
        layout.addWidget(self.status_label)
        layout.addLayout(controls)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.buttons)
        self.resize(1080, 560)
        if plan is not None:
            self.set_plan(plan)
        if controller is not None:
            self.set_controller(controller)
        self._update_controls()

    def set_controller(self, controller) -> None:
        for connection in self._connections:
            try:
                connection.disconnect()
            except (RuntimeError, TypeError):
                pass
        self._connections.clear()
        self.controller = controller
        if controller is None:
            self._update_controls()
            return
        self._connections.extend((
            controller.plan_updated.connect(self.set_plan),
            controller.selection_changed.connect(self._on_selection_changed),
            controller.execution_started.connect(self._on_started),
            controller.execution_status_changed.connect(self._on_status),
            controller.execution_finished.connect(self._on_finished),
            controller.execution_failed.connect(self._on_failed),
            controller.execution_cancelled.connect(self._on_cancelled),
            controller.execution_cancelling.connect(self._on_cancelling),
            controller.failed.connect(self._on_failed),
            controller.invalidated.connect(self._on_invalidated),
        ))
        self._update_selection_label()
        self._update_controls()

    def set_plan(self, plan) -> None:
        self.plan = plan
        self._execution_done = False
        self._selection_checks.clear()
        self.table.setRowCount(0)
        if plan is None:
            self.summary.setText(_tree_text("Sin plan de árbol."))
            self.plan_info.setText("")
            self.selection_label.setText("")
            self._update_controls()
            return
        direction_code = str(getattr(plan, "direction", "") or "MASTER_TO_REFERENCE")
        direction = tree_direction_label(direction_code)
        mode = (
            "Incorporar a árbol existente"
            if getattr(plan, "root_mode", "NEW_TREE") == "MERGE_EXISTING"
            else "Crear árbol nuevo"
        )
        self.summary.setText(
            f"{mode} · {direction} · "
            f"Estado: {operation_state_label(plan.state)} · "
            f"Archivos: {plan.file_count} · "
            f"Actualizaciones: {getattr(plan, 'update_count', 0)} · "
            f"Eliminaciones: {getattr(plan, 'deletable_count', 0)} · "
            f"Idénticos: {getattr(plan, 'unchanged_count', 0)} · "
            f"Nuevos directorios: {getattr(plan, 'new_directory_count', 0)} · "
            f"Directorios reutilizados: "
            f"{getattr(plan, 'reused_directory_count', 0)} · "
            f"Vacíos: {plan.empty_directory_count} · "
            f"Bloqueados: {plan.blocked_count} · "
            f"Excluidos: {plan.excluded_count} · "
            f"Indeterminados: {plan.indeterminate_count}"
        )
        source_role, dest_role = root_roles(direction_code)
        auth = (
            f"Autorización: {plan.authorization_id}"
            if plan.authorization_id
            else "Sin autorización explícita"
        )
        self.plan_info.setText(
            f"Workspace: {plan.workspace_id} · Referencia: {plan.reference_id} · "
            f"Análisis: {plan.analysis_id}\n"
            f"Origen ({source_role}): {plan.source_root_path}\n"
            f"Destino ({dest_role}): {plan.destination_root_path}\n"
            f"Root relativo: {plan.root_relative_path} · "
            f"Manifiesto: {plan.manifest_digest}\n{auth}\n"
            "La ejecución solo aplica las operaciones autorizadas; no "
            "modifica Membership ni acepta un snapshot PSR. Las eliminaciones "
            "seleccionadas son destructivas."
        )
        if plan.blockers:
            self.plan_info.setText(
                self.plan_info.text() + "\nBloqueos: " + "; ".join(plan.blockers)
            )
        self._building_table = True
        self.table.setRowCount(len(plan.elements))
        for row, element in enumerate(plan.elements):
            check = QCheckBox()
            check.setChecked(
                self.controller is not None
                and self.controller.is_selected(element.relative_path)
            )
            check.setEnabled(
                element.eligibility in {"ELIGIBLE", "DELETABLE"}
                and not self._execution_active
                and not self._execution_done
            )
            check.toggled.connect(
                lambda checked, path=element.relative_path:
                self._on_element_toggled(path, checked)
            )
            self._selection_checks[element.relative_path] = check
            self.table.setCellWidget(row, 0, check)
            destination_state = (
                "reutilizado" if element.reused else
                ("ausente" if element.destination_absent else "existente")
            )
            values = (
                element.relative_path,
                element.kind,
                element.role,
                element.eligibility,
                self._selection_state(plan, element),
                element.reason,
                element.source_hash,
                element.operation_id,
                self._action_label(element),
                element.comparison_outcome,
                destination_state,
                "Sí" if (
                    plan.authorization_id
                    and (
                        element.eligibility == "ELIGIBLE"
                        or element.relative_path in set(
                            getattr(plan, "selected_element_paths", ()) or ()
                        )
                    )
                ) else "No",
            )
            for offset, value in enumerate(values, start=1):
                self.table.setItem(
                    row, offset, QTableWidgetItem(str(value))
                )
        self._building_table = False
        self.table.setVisible(bool(plan.elements))
        self._update_selection_label()
        self._update_controls()

    def rows(self) -> int:
        return self.table.rowCount()

    def cell_text(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        return item.text() if item is not None else ""

    @staticmethod
    def _action_label(element) -> str:
        kind = getattr(element, "operation_kind", "")
        if kind == "REPLACE_MODIFIED":
            return "Actualizar"
        if kind in {"COPY_NEW", "INCORPORATE_NEW"}:
            return "Incorporar"
        if kind == "DELETE":
            return "Eliminar"
        if kind == "NO_OPERATION":
            return "Idéntico"
        if element.eligibility == "BLOCKED":
            return "Conflicto/bloqueado"
        if element.eligibility == "EXCLUDED":
            return "Excluido"
        if element.eligibility == "INDETERMINATE":
            return "Indeterminado"
        return "Sin operación"

    def _selection_state(self, plan, element) -> str:
        path = element.relative_path
        if getattr(element, "operation_kind", "") == "NO_OPERATION":
            return "Idéntico"
        selected = (
            set(getattr(plan, "selected_element_paths", ()) or ())
            if getattr(plan, "authorization_id", "")
            else set(self.controller.selected_paths if self.controller else ())
        )
        dependencies = set(getattr(plan, "dependency_paths", ()) or ())
        if path in dependencies:
            return "Dependencia"
        if path in selected:
            if getattr(element, "operation_kind", "") == "DELETE":
                return "Seleccionado (eliminar)"
            return "Seleccionado"
        if element.eligibility == "ELIGIBLE":
            return "Pendiente"
        if element.eligibility == "DELETABLE":
            return "Pendiente (eliminar)"
        return "No elegible"

    def _on_element_toggled(self, path: str, checked: bool) -> None:
        if self._building_table or self.controller is None:
            return
        self.controller.set_element_selected(path, checked)

    def _select_all(self) -> None:
        if self.controller is not None:
            self.controller.select_all()

    def _clear_selection(self) -> None:
        if self.controller is not None:
            self.controller.clear_selection()

    def _on_selection_changed(self, _paths) -> None:
        self._update_selection_label()
        self._update_controls()

    def _update_selection_label(self) -> None:
        plan = self.plan
        if plan is None or self.controller is None:
            self.selection_label.setText("")
            return
        selected = set(self.controller.selected_paths)
        dependencies = set(getattr(plan, "dependency_paths", ()) or ())
        eligible = {
            item.relative_path for item in plan.elements
            if item.eligibility == "ELIGIBLE"
        }
        pending = eligible - selected - dependencies
        deletable = {
            item.relative_path for item in plan.elements
            if item.eligibility == "DELETABLE"
        }
        pending_deletions = deletable - selected
        selected_scope = selected | dependencies
        selected_elements = [
            item for item in plan.elements
            if item.relative_path in selected_scope
        ]
        incorporate = sum(
            item.kind == "FILE"
            and item.operation_kind in {"COPY_NEW", "INCORPORATE_NEW"}
            for item in selected_elements
        )
        updates = sum(
            item.kind == "FILE"
            and item.operation_kind == "REPLACE_MODIFIED"
            for item in selected_elements
        )
        deletions = sum(
            item.kind == "FILE" and item.operation_kind == "DELETE"
            for item in selected_elements
        )
        new_directories = sum(
            item.kind == "DIRECTORY"
            and item.eligibility == "ELIGIBLE"
            and not item.reused
            for item in selected_elements
        )
        self.selection_label.setText(
            f"Seleccionados: {len(selected)} · "
            f"Acciones: {incorporate} incorporar, {updates} actualizar, "
            f"{deletions} eliminar, "
            + _tree_text(
                "%n directorio nuevo", new_directories
            )
            + f" · Dependencias estructurales: {len(dependencies - selected)} · "
            f"Pendientes elegibles: {len(pending)} · "
            f"Eliminaciones pendientes: {len(pending_deletions)} · "
            f"Conflictos/bloqueados: {plan.blocked_count}"
        )

    def _authorize(self) -> None:
        if self.controller is None:
            return
        if not self.controller.selected_paths:
            self.status_label.setText(
                _tree_text("Seleccione al menos un elemento elegible antes de autorizar.")
            )
            return
        plan = self.controller.authorize()
        if plan is not None:
            self.set_plan(plan)
            self.status_label.setText(
                _tree_text("Árbol autorizado. La ejecución no ha comenzado todavía.")
            )

    def _execute(self) -> None:
        if self.controller is None:
            return
        plan = self.plan
        if plan is not None:
            deletions = [
                item.relative_path for item in plan.elements
                if item.operation_kind == "DELETE"
                and self.controller.is_selected(item.relative_path)
            ]
            if deletions:
                box = QMessageBox(self)
                box.setWindowTitle(_tree_text("Confirmar eliminación"))
                box.setIcon(QMessageBox.Icon.Warning)
                side = (
                    "Reference"
                    if getattr(plan, "direction", "").startswith("MASTER")
                    else "Master"
                )
                box.setText(
                    _tree_text(
                        "Se eliminará %n archivo del lado %1.",
                        len(deletions),
                    ).replace("%1", side)
                )
                box.setInformativeText(
                    _tree_text("El contenido físico desaparecerá del destino. "
                    "Esta acción requiere autorización explícita y no se "
                    "puede deshacer desde Gipler.")
                )
                confirm = box.addButton(
                    _tree_text("Eliminar archivos"), QMessageBox.ButtonRole.DestructiveRole
                )
                cancel = box.addButton(QMessageBox.StandardButton.Cancel)
                box.setDefaultButton(cancel)
                box.setEscapeButton(cancel)
                box.exec()
                if box.clickedButton() is not confirm:
                    return
        self.status_label.setText(_tree_text("Iniciando operación de árbol…"))
        handle = self.controller.start_execution()
        if handle is not None:
            self._execution_active = True
            self._execution_done = False
            self._update_controls()

    def _cancel(self) -> None:
        if self.controller is None:
            return
        self.status_label.setText(_tree_text("Solicitando cancelación…"))
        self.controller.cancel_execution()

    def _on_started(self, _handle) -> None:
        self._execution_active = True
        self._execution_done = False
        self._update_controls()

    def _on_status(self, status) -> None:
        revalidation = getattr(status, "revalidation_state", "")
        self.status_label.setText(
            f"{tree_task_label(status.state)} · "
            f"{getattr(status, 'session_state', '')} · "
            f"{int(round(float(status.progress) * 100))}%"
            + (f" · revalidación: {revalidation}" if revalidation else "")
            + (f" · {status.message}" if status.message else "")
        )

    def _on_finished(self, result) -> None:
        self._execution_active = False
        self._execution_done = True
        text = tree_result_message(result)
        revalidation = getattr(result, "revalidation_state", "")
        if revalidation:
            text += f" Revalidación: {revalidation}."
        self.status_label.setText(text)
        self._update_controls()

    def _on_failed(self, message: str) -> None:
        self._execution_active = False
        self._execution_done = True
        self.status_label.setText(f"Operación de árbol fallida: {message}")
        self._update_controls()

    def _on_cancelling(self, _result) -> None:
        self.status_label.setText(_tree_text("Cancelación solicitada; esperando al motor…"))
        self.cancel_execution_btn.setEnabled(False)

    def _on_cancelled(self, _status) -> None:
        self._execution_active = False
        self._execution_done = True
        self.status_label.setText(
            _tree_text("Árbol cancelado; revise el resultado antes de reintentar.")
        )
        self._update_controls()

    def _on_invalidated(self, message: str) -> None:
        self._execution_active = False
        self._execution_done = True
        self.status_label.setText(f"Plan de árbol invalidado: {message}")
        self._update_controls()

    def _update_controls(self) -> None:
        plan = self.plan
        selected = (
            set(self.controller.selected_paths)
            if self.controller is not None else set()
        )
        authorization_matches = bool(
            plan is not None
            and plan.authorization_id
            and tuple(sorted(plan.selected_element_paths))
            == tuple(sorted(selected))
        )
        can_authorize = bool(
            plan is not None
            and plan.executable
            and not plan.blockers
            and selected
            and not plan.authorization_id
            and not self._execution_active
            and not self._execution_done
        )
        can_execute = bool(
            plan is not None
            and authorization_matches
            and plan.executable
            and not plan.blockers
            and not self._execution_active
            and not self._execution_done
        )
        self.authorize_btn.setEnabled(can_authorize)
        self.execute_btn.setEnabled(can_execute)
        self.cancel_execution_btn.setEnabled(self._execution_active)
        select_enabled = bool(
            plan is not None
            and not self._execution_active
            and not self._execution_done
        )
        self.select_all_btn.setEnabled(select_enabled)
        self.clear_selection_btn.setEnabled(select_enabled)


def _value(value) -> str:
    return str(getattr(value, "value", value) or "")


def root_roles(direction_code: str) -> tuple[str, str]:
    """Return display roles from the stable operation direction code."""
    if str(direction_code) == "REFERENCE_TO_MASTER":
        return "Reference", "Master"
    return "Master", "Reference"
