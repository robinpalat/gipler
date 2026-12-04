"""Diálogo de revisión de operaciones (Fase 4).

Tabla de resultados reales de build_operations(). Botón Ejecutar
deshabilitado (Fase 5); Cancelar discards ops_cache conservando la
selección. Sin escrituras.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout

from gipler.copy_policy import describe_blockers
from gipler.gui.identity import apply_window_icon


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)


_STATUS_LABELS = {
    "copiable": "Copiable",
    "bloqueada": "Bloqueada",
    "identica": "Idéntica",
    "no_aplica": "No aplica",
    "requiere_asignacion": "Requiere asignación",
}


class OperationsDialog(QDialog):
    HEADER = ["Ruta", "Origen", "Destino", "Estado", "Advertencias"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_copy_text("Revisión de operaciones (preparación, sin ejecutar)"))
        apply_window_icon(self)
        self.table = QTableWidget(0, len(self.HEADER))
        self.table.setHorizontalHeaderLabels([_copy_text(h) for h in self.HEADER])
        self.table.setColumnWidth(0, 260)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 220)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.rejected.connect(self.reject)
        self.exec_btn = QPushButton(_copy_text("Ejecutar"), self)
        self.exec_btn.setToolTip(_copy_text("Autoriza y ejecuta solo las operaciones copiables revisadas"))
        self.exec_btn.setEnabled(False)  # Fase 5: se habilita tras preparar
        self.accepted_authorization = False
        self.exec_btn.clicked.connect(self._on_execute)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.exec_btn)
        layout.addWidget(self.buttons)

    def _on_execute(self) -> None:
        self.accepted_authorization = True
        self.accept()

    def set_operations(self, ops: list) -> None:
        self.table.setRowCount(len(ops))
        n_copiable = 0
        for r, o in enumerate(ops):
            warn = "; ".join(describe_blockers(o.blockers)) if o.blockers else ""
            if o.status == "copiable":
                n_copiable += 1
            values = (
                o.path,
                o.src,
                o.dst,
                _copy_text(_STATUS_LABELS.get(o.status, o.status)),
                warn,
            )
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                if c == 3:
                    item.setData(Qt.UserRole, o.status)
                self.table.setItem(r, c, item)
        self.exec_btn.setEnabled(n_copiable > 0 and self.exec_btn is not None)
        self.exec_btn.setText(
            _copy_text("Ejecutar (%1 copiables)").replace("%1", str(n_copiable))
        )

    def summary(self) -> str:
        counts = {"copiable": 0, "bloqueada": 0, "identica": 0}
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 3)
            if item:
                code = item.data(Qt.UserRole) or item.text()
                if code in counts:
                    counts[code] += 1
        return ", ".join(f"{k}={v}" for k, v in counts.items())
