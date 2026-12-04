"""Simplified synchronization review dialog.

The dialog presents a vertical review list and one reviewed batch
authorization. It does not offer per-file authorization; the advanced
operation dialog remains the place for granular decisions.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.engine_operations import (
    execution_status_message,
    operation_result_message,
)
from gipler.gui.identity import apply_window_icon


def _copy_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Copy", source, None, n)


class SyncReviewDialog(QDialog):
    """Review one SyncProposal and authorize it as a single batch."""

    def __init__(self, proposal, controller, parent=None):
        super().__init__(parent)
        self.proposal = proposal
        self.controller = controller
        self._execution_active = False
        self._finished = False
        self._result = None
        self._rows: dict[str, tuple[QLabel, QLabel]] = {}
        self._exclusion_rows: list[QLabel] = []
        self.setWindowTitle(_copy_text("Sincronizar"))
        apply_window_icon(self)
        self.setMinimumSize(680, 440)
        self.resize(820, 620)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        self.summary_label = QLabel("")
        self.summary_label.setObjectName("syncSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.summary_label)

        self.detail_label = QLabel("")
        self.detail_label.setObjectName("contextLabel")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(6)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(self.list_host)
        layout.addWidget(self.scroll, 1)

        self.empty_label = QLabel("")
        self.empty_label.setObjectName("emptyState")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(False)
        layout.addWidget(self.empty_label, 1)

        self.status_label = QLabel("")
        self.status_label.setObjectName("contextInfoLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancel_button = QPushButton(_copy_text("Cancelar"))
        self.authorize_button = QPushButton(
            _copy_text("Autorizar sincronización")
        )
        self.authorize_button.setObjectName("syncAuthorizeButton")
        self.cancel_button.clicked.connect(self._cancel_or_close)
        self.authorize_button.clicked.connect(self._authorize)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.authorize_button)
        layout.addLayout(buttons)

        self._populate()
        self._connect_controller()

    # -- construction --------------------------------------------------
    def _populate(self) -> None:
        proposal = self.proposal
        counts = _copy_text(
            "Copias nuevas: %1 · Actualizaciones: %2 · Bloqueadas: %3"
            " · Excluidas: %4"
        ).replace("%1", str(proposal.copy_count)).replace(
            "%2", str(proposal.update_count)
        ).replace("%3", str(proposal.blocked_count)).replace(
            "%4", str(proposal.excluded_count)
        )
        self.summary_label.setText(
            _copy_text("Sincronizar «%1» · %2").replace(
                "%1", proposal.reference_name or _copy_text("Reference")
            ).replace("%2", counts)
        )
        self.detail_label.setText(
            _copy_text(
                "Revise las operaciones. Una sola autorización ejecutará las "
                "operaciones elegibles; las bloqueadas y excluidas no se "
                "ejecutarán."
            )
        )
        for entry in proposal.entries:
            self._add_entry_row(entry)
        for exclusion in proposal.exclusions:
            self._add_exclusion_row(exclusion.relative_path, exclusion.reason)
        if proposal.plan_blockers:
            self._add_exclusion_row(
                "",
                _copy_text("Bloqueos del plan: %1").replace(
                    "%1", "; ".join(proposal.plan_blockers)
                ),
            )
        if not proposal.entries and not proposal.exclusions:
            self.empty_label.setText(
                _copy_text("No hay operaciones elegibles para sincronizar.")
            )
            self.empty_label.setVisible(True)
            self.scroll.setVisible(False)
        self.authorize_button.setEnabled(
            proposal.batch_count > 0 and self.controller is not None
        )
        if proposal.batch_count <= 0 and (
            proposal.entries or proposal.exclusions
        ):
            self.status_label.setText(
                _copy_text(
                    "No hay operaciones autorizables en esta propuesta."
                )
            )

    def _add_entry_row(self, entry) -> None:
        row = QFrame()
        row.setObjectName("syncEntryRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(10, 8, 10, 8)
        row_layout.setSpacing(10)
        text_host = QWidget(row)
        text_layout = QVBoxLayout(text_host)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        name = os.path.basename(entry.relative_path) or entry.relative_path
        name_label = QLabel(name)
        name_label.setObjectName("syncEntryName")
        name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        path_label = QLabel(entry.relative_path)
        path_label.setObjectName("syncEntryPath")
        path_label.setWordWrap(True)
        path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        text_layout.addWidget(name_label)
        text_layout.addWidget(path_label)
        if entry.blockers:
            blockers_label = QLabel("; ".join(entry.blockers))
            blockers_label.setObjectName("syncEntryReason")
            blockers_label.setWordWrap(True)
            text_layout.addWidget(blockers_label)
        action, color = self._action_label(entry)
        action_label = QLabel(action)
        action_label.setObjectName("syncEntryAction")
        action_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        action_label.setMinimumWidth(95)
        if color is not None:
            action_label.setStyleSheet(
                f"color: {color.name()}; font-weight: 600;"
            )
        state = self._state_label(entry)
        state_label = QLabel(state)
        state_label.setObjectName("syncEntryState")
        state_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        state_label.setMinimumWidth(145)
        row_layout.addWidget(text_host, 1)
        row_layout.addWidget(action_label, 0)
        row_layout.addWidget(state_label, 0)
        self._rows[entry.operation_id] = (action_label, state_label)
        self._insert_before_stretch(row)

    def _add_exclusion_row(self, path: str, reason: str) -> None:
        row = QFrame()
        row.setObjectName("syncExcludedRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(10, 8, 10, 8)
        row_layout.setSpacing(10)
        text_host = QWidget(row)
        text_layout = QVBoxLayout(text_host)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        name = os.path.basename(path) or path
        name_label = QLabel(name)
        name_label.setObjectName("syncEntryName")
        path_label = QLabel(path)
        path_label.setObjectName("syncEntryPath")
        path_label.setWordWrap(True)
        text_layout.addWidget(name_label)
        if path:
            text_layout.addWidget(path_label)
        reason_label = QLabel(reason)
        reason_label.setObjectName("syncEntryReason")
        reason_label.setWordWrap(True)
        reason_label.setMinimumWidth(220)
        reason_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row_layout.addWidget(text_host, 1)
        row_layout.addWidget(reason_label, 0)
        self._exclusion_rows.append(reason_label)
        self._insert_before_stretch(row)

    def _insert_before_stretch(self, widget: QWidget) -> None:
        self.list_layout.insertWidget(
            max(0, self.list_layout.count() - 1), widget
        )

    def _action_label(self, entry) -> tuple[str, object | None]:
        palette = self.palette()
        if entry.kind == "COPY_NEW":
            return _copy_text("Copiar"), palette.color(QPalette.ColorRole.Text)
        if entry.kind == "REPLACE_MODIFIED":
            return (
                _copy_text("Actualizar"),
                palette.color(QPalette.ColorRole.Link),
            )
        if entry.kind == "DELETE":
            return _copy_text("Eliminar"), palette.color(QPalette.ColorRole.Link)
        if entry.kind == "INCORPORATE_NEW":
            return _copy_text("Incorporar"), None
        return _copy_text("Operación"), None

    @staticmethod
    def _state_label(entry) -> str:
        if entry.blockers or entry.execution_class == "BLOCKED":
            return _copy_text("Bloqueada · requiere intervención")
        if entry.execution_class == "SAFE":
            return _copy_text("Lista")
        if entry.execution_class == "REQUIRES_AUTHORIZATION":
            return _copy_text("Requiere autorización global")
        return _copy_text("No elegible")

    # -- controller / authorization -----------------------------------
    def _connect_controller(self) -> None:
        controller = self.controller
        if controller is None:
            self.authorize_button.setEnabled(False)
            return
        controller.execution_started.connect(self._on_execution_started)
        controller.execution_status_changed.connect(self._on_execution_status)
        controller.operation_result_updated.connect(self._on_result)
        controller.execution_finished.connect(self._on_finished)
        controller.execution_failed.connect(self._on_failed)
        controller.execution_cancelled.connect(self._on_cancelled)
        controller.execution_cancelling.connect(self._on_cancelling)
        controller.failed.connect(self._on_failed_message)
        controller.invalidated.connect(self._on_invalidated)

    def _authorize(self) -> None:
        if self.controller is None or self._execution_active:
            return
        operation_ids = tuple(
            entry.operation_id for entry in self.proposal.batch_entries
        )
        if not operation_ids:
            return
        self.authorize_button.setEnabled(False)
        self.status_label.setText(
            _copy_text("Autorizando operaciones seleccionadas…")
        )
        if self.controller.authorize_plan(operation_ids) is None:
            self.status_label.setText(
                _copy_text("No se pudieron autorizar las operaciones.")
            )
            self.authorize_button.setEnabled(True)
            return
        for entry in self.proposal.batch_entries:
            self._set_state(entry.operation_id, _copy_text("Autorizada"))
        if self.controller.start_execution() is None:
            self.status_label.setText(
                _copy_text("No se pudo iniciar la ejecución de sincronización.")
            )
            self.authorize_button.setEnabled(True)
            return
        if self._finished:
            return
        self._execution_active = True
        self.progress.setVisible(True)
        self.cancel_button.setText(_copy_text("Cancelar ejecución"))
        self.status_label.setText(_copy_text("Ejecución iniciada…"))

    def _cancel_or_close(self) -> None:
        if self._execution_active and self.controller is not None:
            self.cancel_button.setEnabled(False)
            self.status_label.setText(
                _copy_text("Solicitando cancelación al motor…")
            )
            self.controller.cancel_execution()
            return
        self.reject()

    # -- engine signal handlers ----------------------------------------
    def _on_execution_started(self, _handle) -> None:
        self._execution_active = True
        self.progress.setVisible(True)
        for entry in self.proposal.batch_entries:
            self._set_state(
                entry.operation_id,
                _copy_text("Incluido en la sincronización"),
            )

    def _on_execution_status(self, status) -> None:
        progress = int(
            round(float(getattr(status, "progress", 0.0) or 0.0) * 100)
        )
        self.progress.setValue(max(0, min(100, progress)))
        if getattr(status, "message", ""):
            self.status_label.setText(str(status.message))
        else:
            self.status_label.setText(execution_status_message(status))

    def _on_result(self, result) -> None:
        self._result = result
        self._update_result_rows(result)

    def _on_finished(self, result) -> None:
        self._result = result
        self._finish_with(result, "")

    def _on_failed(self, message: str) -> None:
        self._finish_with(
            self._result,
            _copy_text("Ejecución fallida: %1").replace("%1", message),
        )

    def _on_cancelled(self, status) -> None:
        message = str(getattr(status, "message", "") or "")
        self._finish_with(
            self._result,
            _copy_text("Ejecución cancelada: %1").replace(
                "%1", message or _copy_text("sin publicaciones")
            ),
        )

    def _on_cancelling(self, _result) -> None:
        self.status_label.setText(
            _copy_text("Cancelación solicitada; esperando confirmación del motor…")
        )

    def _on_failed_message(self, message: str) -> None:
        self.status_label.setText(
            _copy_text("Error: %1").replace("%1", message)
        )
        if not self._execution_active:
            self.authorize_button.setEnabled(
                bool(self.proposal.batch_entries)
            )

    def _on_invalidated(self, message: str) -> None:
        if self._execution_active or self._result is not None:
            self.status_label.setText(
                _copy_text(
                    "El plan anterior se invalidó por el reanálisis; "
                    "se conserva el resultado mostrado."
                )
            )
            return
        self.status_label.setText(
            _copy_text("Plan invalidado: %1").replace("%1", message)
        )
        self.authorize_button.setEnabled(False)

    def _finish_with(self, result, fallback: str) -> None:
        self._execution_active = False
        self._finished = True
        self.progress.setValue(100)
        self._update_result_rows(result)
        summary = operation_result_message(result) or fallback
        stale = sum(
            str(item.get("state", "")) == "STALE"
            for item in getattr(result, "results", ()) or ()
            if hasattr(item, "get")
        )
        if stale:
            summary = (
                summary + " " + _copy_text(
                    "Obsoletas: %1."
                ).replace("%1", str(stale))
            ).strip()
        if not summary:
            summary = _copy_text("Ejecución finalizada.")
        self.status_label.setText(summary)
        self.authorize_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText(_copy_text("Cerrar"))

    def _update_result_rows(self, result) -> None:
        if result is None:
            return
        results = {
            str(item.get("operation_id", "")): item
            for item in getattr(result, "results", ()) or ()
            if hasattr(item, "get")
        }
        for operation_id, item in results.items():
            state = str(item.get("state", "") or "")
            if state == "SUCCEEDED":
                text = _copy_text("Publicada")
            elif state == "BLOCKED":
                text = _copy_text("Bloqueada")
            elif state == "CANCELLED":
                text = _copy_text("Cancelada")
            elif state == "STALE":
                text = _copy_text("Obsoleta")
            elif state == "RECONCILIATION_REQUIRED":
                text = _copy_text("Requiere reconciliación")
            elif state == "UNCONFIRMED":
                text = _copy_text("Durabilidad no confirmada")
            elif state.startswith("FAILED"):
                text = _copy_text("Fallida")
            else:
                text = state or _copy_text("Finalizada")
            self._set_state(operation_id, text)

    def _set_state(self, operation_id: str, text: str) -> None:
        row = self._rows.get(operation_id)
        if row is not None:
            row[1].setText(text)
