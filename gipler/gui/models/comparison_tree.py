"""Árbol de comparación (Fase 2 GUI §3).

Un solo árbol lógico compartido por ambos exploradores. Cada fila de
analysis.analyze() aporta una ruta relativa. Los directorios son
estructurales e independientes de los filtros (permiten directorios
vacíos visibles). Cada archivo conserva eje A y eje B independientes,
propietario, destino e incidencias; la ausencia en Dev o en el
repositorio se representa por el eje A, sin fusionar ejes.
"""
from __future__ import annotations

from PySide6.QtCore import QAbstractItemModel, QCoreApplication, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor

from gipler.gui import icons
from gipler.gui.file_area import FILE_MARKERS_ROLE, FILE_NAME_ROLE
from gipler.report import (
    display_axis_b,
    markers,
    state_detail,
    tooltip_text,
    warnings_text,
)
from gipler.selection import selection_key_for


class Node:
    __slots__ = ("name", "path", "children", "row", "is_dir", "parent", "pos")

    def __init__(self, name: str, path: str, row=None, is_dir: bool = False, parent: "Node | None" = None, pos: int = 0):
        self.name = name
        self.path = path
        self.children: dict[str, Node] = {}
        self.row = row
        self.is_dir = is_dir
        self.parent = parent
        self.pos = pos


# Codificación cromática semántica de los estados (Fase, espec GUI).
# Colores legibles en temas claros y oscuros; mid-interface foreground.
STATE_COLORS = {
    "new_in_dev": "#2e7d32",          # verde
    "modified_in_dev": "#1565c0",     # azul
    "identical": "#5f6368",           # gris neutro
    "missing_in_dev": "#9aa0a6",      # gris atenuado (más claro)
    "ambiguous": "#e8710a",           # naranja (ambiguo/sin determinar)
    "not_comparable": "#8E5CB8",      # violeta (sin hash comparable)
}
TEMPORAL_INDICATOR_ROLE = Qt.UserRole + 2
ABSENCE_INDICATOR_ROLE = Qt.UserRole + 3
TEMPORAL_TOOLTIP = "Fecha de modificación posterior a la última instantánea PSR"

AMBIGUOUS_INCIDENCES = {
    "status_unrecognized",
    "status_development",
    "shared_file",
    "unknown_owner",
    "ambiguous",
}

def color_for_row(row, theme: str = "oscuro") -> str:
    """Prioridad visual: ambigüedad > estados eje A; tonos por tema."""
    if row is None:
        return ""
    from gipler.gui.theme import semantic
    sm = semantic(theme, "")
    incidences = set(row.incidences)
    if (
        row.axis_a == "new_in_dev"
        and getattr(row, "post_baseline_new", False)
    ):
        incidences.discard("shared_file")
    if (
        not row.owner
        or (AMBIGUOUS_INCIDENCES & incidences)
    ):
        return semantic(theme, "ambiguous")
    return semantic(theme, row.axis_a)


class ComparisonTreeModel(QAbstractItemModel):
    copy_selection_changed = Signal(object, bool)
    commit_selection_changed = Signal(object)

    def __init__(self, rows: list | None = None, destination: str | None = None, parent=None):
        super().__init__(parent)
        self.destination = destination
        self.checked_keys: set[tuple[str, str]] = set()
        self.eligible_keys: set[tuple[str, str]] | None = None
        self.commit_mode = False
        self.commit_selected: set[str] = set()
        self.commit_eligible: set[str] = set()
        self.semantic_theme = "oscuro"
        self._root = Node("", "")
        self._rows: list = []
        self._nodes_by_path: dict[str, Node] = {}
        if rows is not None:
            self.set_rows(rows, destination)

    # -- construcción -------------------------------------------------
    def set_rows(self, rows: list, destination: str | None) -> None:
        self.beginResetModel()
        self.destination = destination
        self._rows = (
            list(rows)
            if destination is None
            else [r for r in rows if r.destination == destination]
        )
        self._build()
        self.endResetModel()

    def update_rows(self, rows: list, destination: str | None = None) -> bool:
        """Actualiza las filas existentes sin reconstruir el árbol si es posible.

        Devuelve ``True`` cuando cambió el conjunto de rutas y fue necesario
        reconstruir la estructura. Las actualizaciones de estado sobre las
        mismas rutas solo emiten ``dataChanged`` para las filas afectadas.
        """
        filtered = (
            list(rows)
            if destination is None
            else [r for r in rows if r.destination == destination]
        )
        current_paths = {r.path for r in self._rows}
        incoming_paths = {r.path for r in filtered}
        if destination != self.destination or current_paths != incoming_paths:
            self.set_rows(filtered, destination)
            return True
        by_path = {r.path: r for r in filtered}
        self._rows = filtered
        changed: list[Node] = []
        for path, new_row in by_path.items():
            node = self._nodes_by_path.get(path)
            if node is None:
                continue
            if node.row != new_row:
                changed.append(node)
            node.row = new_row
        self._emit_nodes_changed(
            changed,
            [
                Qt.DisplayRole,
                Qt.ForegroundRole,
                Qt.ToolTipRole,
                Qt.CheckStateRole,
                TEMPORAL_INDICATOR_ROLE,
                ABSENCE_INDICATOR_ROLE,
            ],
            last_column=self.columnCount() - 1,
        )
        return False

    def _emit_nodes_changed(
        self, nodes: list[Node], roles: list[int], last_column: int = 0
    ) -> None:
        """Emite ``dataChanged`` agrupando nodos hermanos contiguos."""
        if not nodes:
            return
        groups: dict[Node | None, list[int]] = {}
        for node in nodes:
            groups.setdefault(node.parent, []).append(node.pos)
        for parent, positions in groups.items():
            positions.sort()
            if parent is None or parent is self._root:
                parent_index = QModelIndex()
            else:
                parent_index = self.createIndex(parent.pos, 0, parent)
            start = previous = positions[0]
            for position in positions[1:]:
                if position == previous + 1:
                    previous = position
                    continue
                self.dataChanged.emit(
                    self.index(start, 0, parent_index),
                    self.index(previous, last_column, parent_index),
                    roles,
                )
                start = previous = position
            self.dataChanged.emit(
                self.index(start, 0, parent_index),
                self.index(previous, last_column, parent_index),
                roles,
            )

    def _build(self) -> None:
        self._root = Node("", "")
        self._nodes_by_path = {}
        for r in self._rows:
            parts = [p for p in r.path.split("/") if p]
            node = self._root
            cur = ""
            for i, part in enumerate(parts):
                cur = "/".join(parts[: i + 1])
                last = i == len(parts) - 1
                if part not in node.children:
                    node.children[part] = Node(
                        part, cur,
                        row=(r if last else None),
                        is_dir=(not last),
                        parent=node, pos=len(node.children),
                    )
                node = node.children[part]
                if not last:
                    node.is_dir = True
                if last:
                    node.row = r
                    node.is_dir = node.is_dir or self._row_is_dir(r)
                    self._nodes_by_path[cur] = node

    def _node_for(self, index: QModelIndex) -> Node:
        if not index.isValid():
            return self._root
        return index.internalPointer()

    @staticmethod
    def _row_is_dir(row) -> bool:
        for meta in (
            getattr(row, "meta_a", None),
            getattr(row, "meta_b", None),
        ):
            if meta is None or not getattr(meta, "exists", False):
                continue
            if str(getattr(meta, "kind", "") or "").casefold() in {
                "dir", "directory",
            }:
                return True
        return False

    # -- QAbstractItemModel -------------------------------------------
    def hasChildren(self, parent: QModelIndex = QModelIndex()) -> bool:
        return bool(self._node_for(parent).children)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return len(self._node_for(parent).children)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 3  # Nombre | Estado destino/Git | Advertencias

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        node = self._node_for(parent)
        if row < 0 or row >= len(node.children):
            return QModelIndex()
        child = list(node.children.values())[row]
        return self.createIndex(row, column, child)

    def parent(self, index: QModelIndex) -> QModelIndex:
        node = self._node_for(index)
        if node.parent is None or node.parent is self._root:
            return QModelIndex()
        return self.createIndex(node.parent.pos, 0, node.parent)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        node = self._node_for(index)
        if role == Qt.UserRole + 1:
            return node.path
        if role == FILE_NAME_ROLE:
            return node.name
        if role == FILE_MARKERS_ROLE:
            return markers(node.row) if node.row is not None else ""
        if role == TEMPORAL_INDICATOR_ROLE:
            if (
                index.column() == 0
                and node.row is not None
                and not node.is_dir
                and getattr(node.row, "axis_a", "") == "modified_in_dev"
                and getattr(node.row, "temporal_state", "")
                == "MASTER_APPARENTLY_NEWER"
            ):
                from gipler.gui.theme import semantic

                return QColor(semantic(self.semantic_theme, "modified_in_dev"))
            return None
        if role == Qt.ToolTipRole:
            if node.row is not None:
                text = tooltip_text(node.row)
                if (
                    getattr(node.row, "axis_a", "") == "modified_in_dev"
                    and getattr(node.row, "temporal_state", "")
                    == "MASTER_APPARENTLY_NEWER"
                ):
                    text = f"{text}\n" + QCoreApplication.translate(
                        "Gipler.Compare", TEMPORAL_TOOLTIP
                    )
                return text
            return node.path
        if role == Qt.CheckStateRole:
            # Sólo la preparación Git usa casillas; el resto de vistas no
            # expone ningún estado de verificación (ni espacio reservado).
            if (
                self.commit_mode
                and index.column() == 0
                and node.row is not None
                and node.path in self.commit_eligible
            ):
                return (
                    Qt.Checked
                    if node.path in self.commit_selected
                    else Qt.Unchecked
                )
            return None
        if role == Qt.ForegroundRole and index.column() == 0 and node.row is not None:
            color = color_for_row(node.row, self.semantic_theme)
            if color:
                return QColor(color)
            return None
        if role == Qt.DecorationRole and index.column() == 0:
            if node.is_dir:
                return icons.icon("folder")
            return None
        if role == Qt.DisplayRole:
            if index.column() == 0:
                m = markers(node.row) if node.row is not None else ""
                return f"{node.name} {m}" if m else node.name
            if node.row is not None and index.column() == 1:
                detail = state_detail(node.row)
                axis_b = display_axis_b(node.row.axis_b)
                return f"{axis_b} · {detail}" if detail else axis_b
            if node.row is not None and index.column() == 2:
                return warnings_text(node.row)
        return None

    def headerData(self, section: int, orientation, role: int = Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        if role == Qt.TextAlignmentRole:
            # Alineación explícita por sección: izquierda y centrado vertical
            # (Name, Git status, Warnings y cualquier otra cabecera).
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role != Qt.DisplayRole:
            return None
        return tuple(
            QCoreApplication.translate("Gipler.Compare", text)
            for text in ("Nombre", "Estado", "Advertencias")
        )[section]

    def setData(self, index: QModelIndex, value, role: int = Qt.EditRole) -> bool:
        if role != Qt.CheckStateRole or not index.isValid():
            return False
        node = self._node_for(index)
        if node.row is None:
            return False
        if self.commit_mode:
            if node.path not in self.commit_eligible:
                return False
            new_val = getattr(value, "value", value)
            if new_val == 2:
                self.commit_selected.add(node.path)
            else:
                self.commit_selected.discard(node.path)
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
            self.commit_selection_changed.emit(set(self.commit_selected))
            return True
        key = selection_key_for(node.row)
        if key is None:
            return False
        if self.eligible_keys is not None and key not in self.eligible_keys:
            return False
        # Qt pasa el valor como CheckState (enum) o int según la vía:
        # aceptar ambos (value.value == 2 o value == 2).
        new_val = getattr(value, "value", value)
        was_checked = key in self.checked_keys
        if new_val == 2:
            self.checked_keys.add(key)
        else:
            self.checked_keys.discard(key)
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        if was_checked != (new_val == 2):
            self.copy_selection_changed.emit(key, new_val == 2)
        return True

    def flags(self, index: QModelIndex):
        base = super().flags(index)
        base |= Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0 and index.isValid():
            node = self._node_for(index)
            # Fuera de la vista Git no hay casillas: la selección múltiple
            # pertenece a Planificar operaciones y a la preparación Git.
            if (
                self.commit_mode
                and node.row is not None
                and node.path in self.commit_eligible
            ):
                base |= Qt.ItemIsUserCheckable
        return base

    def set_commit_eligible(self, paths) -> None:
        new_eligible = set(paths)
        changed = self.commit_eligible ^ new_eligible
        old_selected = set(self.commit_selected)
        self.commit_eligible = new_eligible
        self.commit_selected.difference_update(
            old_selected - new_eligible
        )
        nodes = [
            self._nodes_by_path[path]
            for path in changed
            if path in self._nodes_by_path
        ]
        self._emit_nodes_changed(
            nodes, [Qt.CheckStateRole]
        )
        if old_selected != self.commit_selected:
            self.commit_selection_changed.emit(
                set(self.commit_selected)
            )

    def clear_commit_selection(self) -> None:
        old_selected = self.commit_selected
        if not old_selected:
            return
        self.commit_selected = set()
        nodes = [
            self._nodes_by_path[path]
            for path in old_selected
            if path in self._nodes_by_path
            and path in self.commit_eligible
        ]
        self._emit_nodes_changed(
            nodes, [Qt.CheckStateRole]
        )
        self.commit_selection_changed.emit(set(self.commit_selected))

    def add_commit_paths(self, paths) -> None:
        added = set(paths) - self.commit_selected
        if not added:
            return
        self.commit_selected.update(added)
        nodes = [
            self._nodes_by_path[path]
            for path in added
            if path in self._nodes_by_path
            and path in self.commit_eligible
        ]
        self._emit_nodes_changed(
            nodes, [Qt.CheckStateRole]
        )
        self.commit_selection_changed.emit(set(self.commit_selected))

    def remove_commit_paths(self, paths) -> None:
        removed = self.commit_selected & set(paths)
        if not removed:
            return
        self.commit_selected.difference_update(removed)
        nodes = [
            self._nodes_by_path[path]
            for path in removed
            if path in self._nodes_by_path
            and path in self.commit_eligible
        ]
        self._emit_nodes_changed(
            nodes, [Qt.CheckStateRole]
        )
        self.commit_selection_changed.emit(set(self.commit_selected))

    def node_at(self, index: QModelIndex) -> Node:
        return self._node_for(index)

    def file_nodes(self) -> list[Node]:
        out: list[Node] = []
        stack = [self._root]
        while stack:
            n = stack.pop()
            if n.row is not None:
                out.append(n)
            stack.extend(n.children.values())
        return out
