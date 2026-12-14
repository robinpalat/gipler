"""Hierarchical review dialog for initial scope paths."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from gipler.gui import icons
from gipler.gui.identity import apply_window_icon


def _profile_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Profile", source, None, n)


class ScopeReviewDialog(QDialog):
    """Review exact existing paths for an initial scope decision."""

    def __init__(
        self,
        title: str,
        subtitle: str,
        nodes,
        *,
        accept_text: str = "Continuar",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        apply_window_icon(self)
        self._nodes = tuple(nodes)
        self._items_by_path: dict[str, QTreeWidgetItem] = {}
        self._updating = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)
        description = QLabel(subtitle)
        description.setWordWrap(True)
        layout.addWidget(description)

        self.count_label = QLabel("")
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Ruta", "Tipo", "Detalle"])
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.count_label)
        layout.addWidget(self.tree, 2)

        for node in self._nodes:
            self._add_node(None, node)
        self.tree.expandAll()

        row = QHBoxLayout()
        self.select_all_button = QPushButton("Seleccionar todos")
        self.clear_button = QPushButton(_profile_text("Deseleccionar todos"))
        row.addWidget(self.select_all_button)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.details = QLabel(
            _profile_text("Seleccione una ruta para revisar su alcance.")
        )
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.details.setMinimumHeight(80)
        self.details.setMaximumHeight(125)
        layout.addWidget(self.details)

        buttons = QDialogButtonBox()
        self.accept_button = buttons.addButton(
            accept_text, QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        self.select_all_button.clicked.connect(self.select_all)
        self.clear_button.clicked.connect(self.clear_selection)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemSelectionChanged.connect(self._refresh_details)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._refresh_count()
        self.resize(900, 620)

    def _add_node(self, parent_item, node) -> None:
        item = QTreeWidgetItem()
        item.setText(0, node.relative_path.rsplit("/", 1)[-1])
        item.setText(1, "Directorio" if node.is_directory else "Archivo")
        item.setIcon(0, icons.icon("folder" if node.is_directory else "file"))
        item.setToolTip(0, node.relative_path)
        item.setData(0, Qt.ItemDataRole.UserRole, node.relative_path)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, node)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if node.is_candidate:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        item.setFlags(flags)
        item.setCheckState(
            0,
            Qt.CheckState.Checked
            if node.checked_by_default else Qt.CheckState.Unchecked,
        )
        item.setText(2, node.detail or (
            "Candidato" if node.is_candidate else "Contexto"
        ))
        item.setToolTip(2, node.detail or (
            "Ruta de contexto; no se persiste por sí misma."
        ))
        if parent_item is None:
            self.tree.addTopLevelItem(item)
        else:
            parent_item.addChild(item)
        self._items_by_path[node.relative_path] = item
        for child in node.children:
            self._add_node(item, child)

    def _set_checked(self, item: QTreeWidgetItem, checked: bool) -> None:
        self._updating = True
        item.setCheckState(
            0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        )
        self._updating = False

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._updating or column != 0:
            return
        node = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if node is None:
            return
        checked = item.checkState(0) == Qt.CheckState.Checked
        if node.is_directory and node.is_candidate:
            if checked:
                self._set_descendants(item, True)
            else:
                self._set_descendants(item, False)
                self._uncheck_ancestors(item)
        elif not node.is_directory and not checked:
            self._uncheck_ancestors(item)
        self._refresh_count()

    def _set_descendants(self, item: QTreeWidgetItem, checked: bool) -> None:
        for index in range(item.childCount()):
            child = item.child(index)
            node = child.data(0, Qt.ItemDataRole.UserRole + 1)
            if node is not None and node.is_candidate:
                self._set_checked(child, checked)
            self._set_descendants(child, checked)

    def _uncheck_ancestors(self, item: QTreeWidgetItem) -> None:
        parent = item.parent()
        while parent is not None:
            node = parent.data(0, Qt.ItemDataRole.UserRole + 1)
            if (
                node is not None
                and node.is_candidate
                and node.is_directory
                and parent.checkState(0) == Qt.CheckState.Checked
            ):
                self._set_checked(parent, False)
            parent = parent.parent()

    def select_all(self) -> None:
        self._updating = True
        for item in self._items_by_path.values():
            node = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if node is not None and node.is_candidate:
                item.setCheckState(0, Qt.CheckState.Checked)
        self._updating = False
        self._refresh_count()

    def clear_selection(self) -> None:
        self._updating = True
        for item in self._items_by_path.values():
            node = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if node is not None and node.is_candidate:
                item.setCheckState(0, Qt.CheckState.Unchecked)
        self._updating = False
        self._refresh_count()

    def selected_paths(self) -> tuple[str, ...]:
        result: list[str] = []
        for path, item in self._items_by_path.items():
            node = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if (
                node is not None
                and node.is_candidate
                and item.checkState(0) == Qt.CheckState.Checked
            ):
                result.append(path)
        return tuple(sorted(result))

    def _refresh_count(self) -> None:
        selected = self.selected_paths()
        candidates = sum(
            1
            for item in self._items_by_path.values()
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable
        )
        self.count_label.setText(
            _profile_text(
                "Ruta seleccionada: %n de %1 candidatas.",
                len(selected),
            ).replace("%1", str(candidates))
        )
        self._refresh_details()

    def _refresh_details(self) -> None:
        current = self.tree.currentItem()
        if current is None:
            self.details.setText(
                _profile_text("Seleccione una ruta para revisar su alcance.")
            )
            return
        path = current.data(0, Qt.ItemDataRole.UserRole)
        node = current.data(0, Qt.ItemDataRole.UserRole + 1)
        if node is None:
            return
        self.details.setText(
            f"Ruta: {path}\n"
            f"{'Candidata' if node.is_candidate else 'Contexto'}\n"
            f"{node.detail or 'Ruta revisada en la inicialización.'}"
        )
