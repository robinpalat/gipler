"""Review and explicit selection of one structural Master directory."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

from gipler.gui.identity import apply_window_icon


def _admin_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Admin", source)


class StructuralDirectoryDialog(QDialog):
    """Select one eligible directory and review its exact scope."""

    def __init__(self, reference_name: str, proposals, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(_admin_text("Excluir directorio estructural"))
        apply_window_icon(self)
        self._proposals = tuple(proposals)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        title = QLabel(f"Reference: {reference_name}")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        layout.addWidget(QLabel(
            _admin_text("Directorios de Master sin correspondencia efectiva en Reference "
            "y sin descendientes efectivos. La exclusión crea una regla I_R "
            "de directorio y conserva las reglas individuales existentes.")
        ))
        self.list = QListWidget()
        for proposal in self._proposals:
            item = QListWidgetItem(proposal.relative_path)
            item.setData(Qt.ItemDataRole.UserRole, proposal)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        self.details = QLabel(_admin_text("Seleccione un directorio para revisar su alcance."))
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)

        buttons = QDialogButtonBox()
        self.apply_button = buttons.addButton(
            _admin_text("Excluir directorio"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        self.list.itemSelectionChanged.connect(self._refresh_details)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.apply_button.setEnabled(False)

    def selected_proposal(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _refresh_details(self) -> None:
        proposal = self.selected_proposal()
        if proposal is None:
            self.apply_button.setEnabled(False)
            self.details.setText(
                _admin_text("Seleccione un directorio para revisar su alcance.")
            )
            return
        self.apply_button.setEnabled(True)
        rules = ", ".join(proposal.membership_rule_paths) or "ninguna"
        self.details.setText(
            f"Ruta: {proposal.relative_path}\n"
            f"Archivos físicos: {proposal.physical_file_count}\n"
            f"Archivos efectivos: {proposal.effective_file_count}\n"
            f"Archivos indeterminados por I_R: "
            f"{proposal.indeterminate_file_count}\n"
            f"Archivos excluidos por E_R: "
            f"{proposal.excluded_file_count}\n"
            f"Reglas Membership existentes: {rules}\n\n"
            "La nueva regla I_R afectará al directorio y a sus descendientes. "
            "Las reglas individuales existentes no se eliminarán."
        )
