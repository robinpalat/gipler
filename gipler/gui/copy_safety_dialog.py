"""Diálogo específico de seguridad inmediatamente antes de copiar."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from gipler.copy_preflight import GROUP_DEFINITIONS
from gipler.gui.identity import apply_window_icon


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)


class CopySafetyDialog(QDialog):
    ACTION_CANCEL = "cancel"
    ACTION_REVIEW = "review"
    ACTION_OMIT = "omit"
    ACTION_AUTHORIZE = "authorize"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_copy_text("Validación antes de copiar"))
        apply_window_icon(self)
        self.action = self.ACTION_CANCEL
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([_copy_text("Archivo"), _copy_text("Motivo")])
        self.tree.setRootIsDecorated(True)
        self.tree.setColumnWidth(0, 300)
        self.review_btn = QPushButton(_copy_text("Revisar"))
        self.cancel_btn = QPushButton(_copy_text("Cancelar"))
        self.omit_btn = QPushButton(_copy_text("Omitir afectadas y continuar"))
        self.authorize_btn = QPushButton(_copy_text("Autorizar advertidas y continuar"))
        self.review_btn.clicked.connect(
            lambda: self._finish(self.ACTION_REVIEW)
        )
        self.cancel_btn.clicked.connect(
            lambda: self._finish(self.ACTION_CANCEL)
        )
        self.omit_btn.clicked.connect(lambda: self._finish(self.ACTION_OMIT))
        self.authorize_btn.clicked.connect(
            lambda: self._finish(self.ACTION_AUTHORIZE)
        )
        buttons = QHBoxLayout()
        buttons.addWidget(self.review_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.omit_btn)
        buttons.addWidget(self.authorize_btn)
        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        self.resize(760, 460)

    def _finish(self, action: str) -> None:
        self.action = action
        self.accept()

    def set_data(
        self,
        groups: dict,
        selected_keys,
        *,
        safe_count: int,
        warning_count: int,
    ) -> None:
        selected = set(selected_keys or ())
        blocked_count = sum(
            len(
                [
                    item
                    for item in groups.get(group_id, ())
                    if item.key in selected
                ]
            )
            for group_id in ("permissions", "attributes", "conflicts", "blocked")
        )
        self.summary.setText(
            _copy_text(
                "La revalidación encontró operaciones que requieren atención. "
                "Operaciones seguras listas: %1. "
                "Advertencias autorizables: %2. "
                "Bloqueadas o no aplicables: %3. "
                "Las operaciones bloqueadas no se ejecutarán."
            ).replace("%1", str(safe_count)).replace(
                "%2", str(warning_count)
            ).replace("%3", str(blocked_count))
        )
        self.tree.clear()
        for group_id, title, _severity, indicator in GROUP_DEFINITIONS:
            items = [
                item
                for item in groups.get(group_id, ())
                if item.key in selected
            ]
            if not items:
                continue
            parent = QTreeWidgetItem([f"{indicator} {_copy_text(title)} ({len(items)})", ""])
            parent.setFirstColumnSpanned(True)
            self.tree.addTopLevelItem(parent)
            for item in items:
                child = QTreeWidgetItem(
                    [
                        f"{item.path} · {item.destination_name}",
                        item.details or _copy_text("Sin detalle adicional"),
                    ]
                )
                child.setToolTip(0, item.path)
                child.setToolTip(1, item.details)
                parent.addChild(child)
            parent.setExpanded(group_id in ("warnings", "conflicts", "blocked"))
        self.omit_btn.setEnabled(safe_count > 0)
        self.authorize_btn.setEnabled(warning_count > 0)
        self.review_btn.setDefault(True)
