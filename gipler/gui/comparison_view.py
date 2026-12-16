"""Panel explorador (Fase 2: QTreeView sincronizado)."""
from __future__ import annotations

import os

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QSizePolicy,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from gipler.gui import icons
from gipler.gui.activity import AnalysisBusyWidget
from gipler.gui.git_bar import ElidedLabel
from gipler.gui.roles import MASTER, REFERENCE, SIDE_MASTER, SIDE_REFERENCE, VALID_ROLES

from gipler.gui.models.comparison_tree import (
    ABSENCE_INDICATOR_ROLE,
    TEMPORAL_INDICATOR_ROLE,
    TEMPORAL_TOOLTIP,
)
from gipler.gui.file_area import AREA_MARGINS, FileArea
from gipler.gui.models.filter_model import FilterModel
from gipler.gui.temporal_indicator import (
    TemporalIndicatorDelegate,
)
from gipler.report import entry_origin
from gipler.selection import selection_key_for

MASTER_HEADERS = ("Nombre", "Estado del destino", "Advertencias")
REFERENCE_HEADERS = ("Nombre", "Estado Git", "Advertencias")


def _compare_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Compare", source)


def _home_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Home", source)

class DirectoryHeaderTitle(ElidedLabel):
    """Etiqueta de directorio que se dimensiona a su texto y elide si no cabe."""

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(
            self.fontMetrics().horizontalAdvance(self.full_text()) + 8,
            self.fontMetrics().height(),
        )

    def setText(self, text: str, tooltip: str | None = None) -> None:  # type: ignore[override]
        super().setText(text, tooltip)
        self.updateGeometry()


class PanelProxy(FilterModel):
    """Proxy por panel: misma lógica de filtro, cabeceras propias."""

    def __init__(self, headers: tuple[str, ...], parent=None):
        super().__init__(parent)
        self._headers = headers
        self.physical_side = ""
        self.dev_root = ""
        self.repo_root = ""
        self.base_root = ""
        self.absence_indicator_enabled = False

    def data(self, index, role=Qt.DisplayRole):
        if role == ABSENCE_INDICATOR_ROLE:
            if self._shows_absence_indicator(index):
                from gipler.gui.theme import semantic

                theme = getattr(self.sourceModel(), "semantic_theme", "oscuro")
                return QColor(semantic(theme, "new_in_dev"))
            return None
        if role == TEMPORAL_INDICATOR_ROLE:
            if self.physical_side == SIDE_MASTER:
                return None
            return super().data(index, role)
        if role == Qt.ToolTipRole and self.physical_side == SIDE_MASTER and index.isValid():
            text = super().data(index, role)
            suffix = f"\n{TEMPORAL_TOOLTIP}"
            if isinstance(text, str) and text.endswith(suffix):
                return text[: -len(suffix)]
            return text
        if role in (Qt.FontRole, Qt.ForegroundRole) and index.isValid():
            source_index = self.mapToSource(index)
            source = self.sourceModel()
            node = source.node_at(source_index) if hasattr(source, "node_at") else None
            if (
                node is not None
                and node.row is not None
                and not node.is_dir
                and self._is_new_file_missing(node.row, node.path)
            ):
                if role == Qt.FontRole:
                    font = QFont(self.tree_font)
                    font.setStrikeOut(False)
                    font.setBold(True)
                    return font
                from gipler.gui.theme import semantic

                theme = getattr(source, "semantic_theme", "oscuro")
                color_key = (
                    "new_in_dev"
                    if self._shows_absence_indicator(index)
                    else "new_in_dev_missing"
                )
                color = semantic(theme, color_key)
                return QColor(color)
        if role == Qt.FontRole and index.isValid():
            source_index = self.mapToSource(index)
            source = self.sourceModel()
            node = source.node_at(source_index) if hasattr(source, "node_at") else None
            if node is not None and node.row is not None and not node.is_dir:
                root = (
                    self.dev_root
                    if self.physical_side == SIDE_MASTER else self.repo_root
                )
                if root:
                    path = os.path.join(root, *node.path.split("/"))
                    if not os.path.lexists(path):
                        font = QFont(self.tree_font)
                        font.setStrikeOut(True)
                        return font
        if role == Qt.DisplayRole and self._shows_absence_indicator(index):
            return ""
        if (
            role == Qt.DisplayRole
            and index.isValid()
            and index.column() == 0
            and self.physical_side == SIDE_MASTER
        ):
            source = self.sourceModel()
            source_index = self.mapToSource(index)
            node = source.node_at(source_index) if hasattr(source, "node_at") else None
            if node is not None:
                return node.name
        return super().data(index, role)

    def _shows_absence_indicator(self, index) -> bool:
        if (
            not self.absence_indicator_enabled
            or self.physical_side != SIDE_REFERENCE
            or self.git_mode
            or not index.isValid()
            or index.column() != 0
        ):
            return False
        source = self.sourceModel()
        if not hasattr(source, "node_at"):
            return False
        node = source.node_at(self.mapToSource(index))
        if node is None or node.is_dir or node.row is None:
            return False
        row = node.row
        if str(getattr(row, "axis_a", "")) != "new_in_dev":
            return False
        if "excluded" in getattr(row, "incidences", ()):
            return False
        if not self._is_new_file_missing(row, node.path):
            return False
        if not self.dev_root:
            return False
        master_path = os.path.join(self.dev_root, *node.path.split("/"))
        return os.path.lexists(master_path)

    def _is_new_file_missing(self, row, relative_path: str) -> bool:
        if str(getattr(row, "axis_a", "")) != "new_in_dev":
            return False
        root = self.dev_root if self.physical_side == SIDE_MASTER else self.repo_root
        if not root:
            return False
        absolute = os.path.join(root, *relative_path.split("/"))
        return not os.path.lexists(absolute)

    @property
    def tree_font(self):
        from PySide6.QtWidgets import QApplication

        return QApplication.font()

    def headerData(self, section: int, orientation, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and section < len(self._headers):
            return self._headers[section]
        return super().headerData(section, orientation, role)


class ComparisonPanel(QWidget):
    exclude_requested = Signal(str)
    indeterminate_requested = Signal(str)
    copy_requested = Signal(object, str)
    engine_copy_requested = Signal(object, str)
    incorporate_requested = Signal(object)
    plan_tree_requested = Signal(object, str)
    delete_requested = Signal(object, str)
    discard_requested = Signal(object, str)
    select_all_commit_changed = Signal(int)

    def __init__(self, title: str, *, role: str, parent=None):
        super().__init__(parent)
        if role not in VALID_ROLES:
            raise ValueError(f"unknown panel role: {role!r}")
        self.role = role
        self.is_master = role == MASTER
        self.is_reference = role == REFERENCE
        self.directory_header = QFrame()
        self.directory_header.setObjectName("directoryHeader")
        self.directory_header.setFrameShape(QFrame.Shape.NoFrame)
        self.directory_header.setSizePolicy(
            QSizePolicy.Maximum, QSizePolicy.Fixed
        )
        self.header = QHBoxLayout(self.directory_header)
        self.header.setContentsMargins(16, 4, 10, 4)
        self.header.setSpacing(6)
        self.folder_icon = QLabel(self)
        self.folder_icon.setVisible(True)
        self.folder_icon.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self._folder_icon_color = icons.current_color()
        self._folder_icon_pending = False
        self._refresh_folder_icon(force=True)
        self.folder_icon.setAccessibleName(_compare_text("Directorio"))
        self.title_label = DirectoryHeaderTitle(title, self)
        self.title_label.setObjectName("directoryHeaderTitle")
        self.title_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.title_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        header_font = self.title_label.font()
        header_font.setWeight(QFont.Weight.DemiBold)
        header_font.setPointSizeF(header_font.pointSizeF() + 0.5)
        self.title_label.setFont(header_font)
        self.header.addWidget(self.folder_icon, 0, Qt.AlignVCenter)
        self.header.addWidget(self.title_label, 0, Qt.AlignVCenter)
        self._header_extra = None
        self.tree = QTreeView()
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._open_context_menu)
        self.temporal_indicator_delegate = None
        self.checkable_delegate = None
        self.tree.setObjectName(
            "masterTree" if self.is_master else "referenceTree"
        )
        if not self.is_master:
            self.temporal_indicator_delegate = TemporalIndicatorDelegate(
                self.tree
            )
            self.temporal_indicator_delegate.bind_view(self.tree)
            self.tree.setItemDelegateForColumn(
                0, self.temporal_indicator_delegate
            )
        if not self.is_master:
            self.tree.setObjectName("referenceTree")
        self.tree.setColumnWidth(0, 420)
        self.tree.setColumnWidth(1, 170)
        self.tree.setColumnWidth(2, 220)
        header = self.tree.header()
        header.setMinimumSectionSize(70)
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        self._headers = tuple(
            _compare_text(header)
            for header in (MASTER_HEADERS if self.is_master else REFERENCE_HEADERS)
        )
        self.operations_enabled = True
        self.legacy_actions_enabled = True
        self.incorporate_enabled = False
        self.tree_enabled = False
        self.engine_copy_eligible_keys: set[tuple[str, str]] = set()
        self.empty_label = QLabel()
        self.empty_label.setObjectName("emptyStateTitle")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(False)
        self.empty_icon = QLabel()
        self.empty_icon.setAlignment(Qt.AlignCenter)
        self.empty_icon.setObjectName("emptyStateIcon")
        self.empty_icon.setVisible(False)
        self.empty_host = QWidget()
        empty_layout = QVBoxLayout(self.empty_host)
        empty_layout.setContentsMargins(16, 16, 16, 16)
        empty_layout.setSpacing(8)
        empty_layout.addStretch(1)
        empty_layout.addWidget(self.empty_icon, 0, Qt.AlignHCenter)
        empty_layout.addWidget(self.empty_label)
        empty_layout.addStretch(1)
        self.empty_host.setVisible(False)
        self._empty_icon_name = "check"
        self._empty_text = ""
        self._analysis_busy = False
        self.busy_widget = AnalysisBusyWidget(self)
        self.busy_widget.setVisible(False)
        self.content = QWidget()
        self.content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        self._build_commit_controls()
        content_layout.addWidget(self.commit_bar)
        content_layout.addWidget(self.tree, 1)
        content_layout.addWidget(self.empty_host, 1)
        content_layout.addWidget(self.busy_widget, 1)
        self._header_action = None
        self.alternate_host = QWidget(self)
        self.alternate_host.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )
        self.alternate_layout = QVBoxLayout(self.alternate_host)
        self.alternate_layout.setContentsMargins(0, 0, 0, 0)
        self.alternate_layout.setSpacing(0)
        self.alternate_host.setVisible(False)
        self._alternate_widget = None
        self.file_area = FileArea(
            self.directory_header,
            self.content,
            self,
            file_view=self.tree,
            native_header=self.tree.header(),
        )
        self.header_row = self.file_area.identity_row
        self.header_action_host = self.file_area.context_action_host
        self.header_action_layout = self.file_area.context_action_layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*AREA_MARGINS)
        layout.setSpacing(0)
        layout.addWidget(self.file_area, 1)

    def set_commit_bar_action(self, widget: QWidget | None) -> None:
        """Host a contextual action row at the right side of the select-all row.

        The row keeps the checkbox on the left; the widget is added after the
        flexible space so it stays grouped on the right. A hidden widget does
        not reserve horizontal space.
        """
        if widget is self._commit_bar_action:
            return
        layout = self.commit_bar.layout()
        if self._commit_bar_action is not None:
            layout.removeWidget(self._commit_bar_action)
            self._commit_bar_action.setVisible(False)
        self._commit_bar_action = widget
        if widget is not None:
            layout.addWidget(widget, 0)

    def _build_commit_controls(self) -> None:
        self.commit_bar = QWidget()
        self.commit_bar.setFixedHeight(34)
        commit_layout = QHBoxLayout(self.commit_bar)
        commit_layout.setContentsMargins(0, 0, 0, 0)
        self.select_all_commit = QCheckBox(_compare_text("Seleccionar todo"))
        self.select_all_commit.setTristate(True)
        self.select_all_commit.setObjectName("selectionToolButton")
        self.select_all_commit.setCursor(Qt.CursorShape.PointingHandCursor)
        # Mismo lenguaje visual que los controles de selección de Inicio:
        # sólo texto, sin apariencia de casilla verificadora.
        from gipler.gui.styles import palette

        colors = palette()
        self.select_all_commit.setStyleSheet(
            "QCheckBox { background: transparent; "
            f"color: {colors['texto2']}; border: none; "
            "padding: 1px 3px; font-size: 11px; font-weight: 500; } "
            f"QCheckBox:hover {{ color: {colors['acento']}; }} "
            f"QCheckBox:disabled {{ color: {colors['borde']}; }} "
            "QCheckBox::indicator { width: 0px; height: 0px; }"
        )
        commit_layout.addWidget(self.select_all_commit)
        commit_layout.addStretch(1)
        self._commit_bar_action = None
        self.commit_bar.setVisible(False)

        self.select_all_commit.stateChanged.connect(
            self.select_all_commit_changed
        )

    def set_commit_mode(self, enabled: bool) -> None:
        self.commit_bar.setVisible(enabled)

    def set_select_all_state(
        self, visible_eligible: set[str], selected: set[str]
    ) -> None:
        self.select_all_commit.setEnabled(bool(visible_eligible))
        # La etiqueta deriva del mismo modelo: no hay estado booleano propio.
        eligible = set(visible_eligible)
        chosen = set(selected)
        self.select_all_commit.setText(
            _compare_text("Deseleccionar todo")
            if eligible and eligible <= chosen
            else _compare_text("Seleccionar todo")
        )
        self.select_all_commit.blockSignals(True)
        if not visible_eligible:
            self.select_all_commit.setCheckState(Qt.CheckState.Unchecked)
        elif visible_eligible <= selected:
            self.select_all_commit.setCheckState(Qt.CheckState.Checked)
        elif selected & visible_eligible:
            self.select_all_commit.setCheckState(Qt.CheckState.PartiallyChecked)
        else:
            self.select_all_commit.setCheckState(Qt.CheckState.Unchecked)
        self.select_all_commit.blockSignals(False)

    def set_empty_message(
        self, text: str = "", icon_name: str = "check"
    ) -> None:
        self._empty_text = text or ""
        self._empty_icon_name = icon_name or "check"
        self.empty_label.setText(self._empty_text)
        self.empty_icon.setPixmap(
            icons.icon(self._empty_icon_name).pixmap(QSize(26, 26))
        )
        if not self._analysis_busy and self._alternate_widget is None:
            self.empty_label.setVisible(bool(self._empty_text))
            self.empty_icon.setVisible(bool(self._empty_text))
            self.empty_host.setVisible(bool(self._empty_text))
            self.tree.setVisible(not self._empty_text)

    def set_alternate_content(self, widget: QWidget | None) -> None:
        """Host an existing page below the shared directory header."""
        if widget is self._alternate_widget:
            return
        if self._alternate_widget is not None:
            self.alternate_layout.removeWidget(self._alternate_widget)
            self._alternate_widget.setVisible(False)
        self._alternate_widget = widget
        if widget is None:
            self.alternate_host.setVisible(False)
            self.file_area.set_content_widget(self.content)
            self.content.setVisible(True)
            if not self._analysis_busy:
                self.empty_label.setVisible(bool(self._empty_text))
                self.empty_icon.setVisible(bool(self._empty_text))
                self.empty_host.setVisible(bool(self._empty_text))
                self.tree.setVisible(not self._empty_text)
            return
        self.alternate_layout.addWidget(widget)
        self.file_area.set_content_widget(self.alternate_host)
        widget.setVisible(True)
        self.alternate_host.setVisible(True)
        self.content.setVisible(False)

    def has_alternate_content(self) -> bool:
        return self._alternate_widget is not None

    def set_analysis_busy(self, busy: bool) -> None:
        self._analysis_busy = bool(busy)
        self.busy_widget.set_active(self._analysis_busy)
        if self._analysis_busy:
            self.tree.setVisible(False)
            self.empty_label.setVisible(False)
            self.empty_icon.setVisible(False)
            self.empty_host.setVisible(False)
        elif self._alternate_widget is None:
            self.empty_label.setVisible(bool(self._empty_text))
            self.empty_icon.setVisible(bool(self._empty_text))
            self.empty_host.setVisible(bool(self._empty_text))
            self.tree.setVisible(not self._empty_text)

    def set_busy_caption(self, text: str) -> None:
        self.busy_widget.set_caption(text)

    def advance_analysis_activity(self) -> None:
        if self._analysis_busy:
            self.busy_widget.advance_animation()

    def clear(self) -> None:
        self.tree.setModel(None)
        self.set_empty_message("")
        self.set_commit_mode(False)

    def _refresh_folder_icon(self, *, force: bool = False) -> None:
        color = icons.current_color()
        if not force and color == self._folder_icon_color:
            return
        self._folder_icon_color = color
        self.folder_icon.setPixmap(icons.icon("folder").pixmap(QSize(18, 18)))
        empty_icon = getattr(self, "empty_icon", None)
        if empty_icon is not None:
            empty_icon.setPixmap(
                icons.icon(getattr(self, "_empty_icon_name", "check")).pixmap(
                    QSize(26, 26)
                )
            )

    def _refresh_folder_icon_deferred(self) -> None:
        self._folder_icon_pending = False
        self._refresh_folder_icon()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            if self._folder_icon_pending:
                return
            self._folder_icon_pending = True
            QTimer.singleShot(0, self._refresh_folder_icon_deferred)

    def set_title(self, title: str, tooltip: str = "") -> None:
        self.title_label.setText(title)
        self.title_label.setToolTip(tooltip or title)

    def set_reference_mode(self, enabled: bool = True) -> None:
        self.folder_icon.setVisible(enabled)

    def set_operations_enabled(self, enabled: bool) -> None:
        self.operations_enabled = bool(enabled)

    def set_tree_enabled(self, enabled: bool) -> None:
        self.tree_enabled = bool(enabled)

    def set_legacy_actions_enabled(self, enabled: bool) -> None:
        self.legacy_actions_enabled = bool(enabled)

    def set_incorporate_enabled(self, enabled: bool) -> None:
        self.incorporate_enabled = bool(enabled)

    def set_engine_copy_eligibility(
        self, keys: set[tuple[str, str]]
    ) -> None:
        self.engine_copy_eligible_keys = set(keys)

    def set_header_action(self, widget: QWidget) -> None:
        """Place an action beside the directory tag, outside its surface."""
        if self._header_action is widget:
            return
        self._header_action = widget
        self.file_area.set_context_action(widget)
        self.header_action_host = self.file_area.context_action_host
        self.header_action_layout = self.file_area.context_action_layout

    def set_hierarchy_mode(self, auxiliary: bool) -> None:
        self.file_area.set_hierarchy_mode(auxiliary)

    def set_header_extra(self, widget: QWidget, stretch: int = 2) -> None:
        if self._header_extra is not None:
            self.header.removeWidget(self._header_extra)
        self._header_extra = widget
        self.header.addWidget(widget, stretch, Qt.AlignVCenter)

    def set_model(self, model) -> None:
        self.tree.setModel(model)
        if self.temporal_indicator_delegate is not None:
            self.temporal_indicator_delegate.bind_model(model)
        self._apply_widths()

    def _apply_widths(self) -> None:
        """Distribución adaptable una vez el modelo existe.

        Name ocupa todo el espacio restante (Stretch) y las columnas
        auxiliares se ajustan a su contenido y encabezado (ResizeToContents),
        recalculándose al redimensionar la ventana o mover el splitter.
        """
        header = self.tree.header()
        header.setMinimumSectionSize(40)
        # QTreeView activa stretch de la última sección por defecto, lo que
        # competía con Stretch y deformaba la distribución.
        header.setStretchLastSection(False)
        header.setVisible(True)
        if self.is_master:
            self.tree.setColumnHidden(1, True)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        else:
            self.tree.setColumnHidden(1, False)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

    def _resolve(self, index):
        """Ruta relativa resolvida desde el índice proxy (fuente)."""
        model = self.tree.model()
        src = None
        try:
            src = model.mapToSource(index) if hasattr(model, "mapToSource") else index
        except Exception:
            src = index
        src_model = getattr(model, "sourceModel", lambda: model)() if hasattr(model, "sourceModel") else model
        node = src_model.node_at(src)
        return None if node is None else (node.path, node.is_dir, node.row)

    def _open_context_menu(self, pos) -> None:
        index = self.tree.indexAt(pos)
        menu = self._context_menu_for_index(index)
        if menu is not None:
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _context_menu_for_index(self, index) -> QMenu | None:
        if not index.isValid():
            return None
        menu = QMenu(self)
        resolved = self._resolve(index)
        if resolved is None:
            return None
        rel, is_dir, row = resolved
        side = SIDE_MASTER if self.is_master else SIDE_REFERENCE
        if (
            self.operations_enabled
            and self.legacy_actions_enabled
            and not is_dir
            and row is not None
        ):
            copy_action = menu.addAction(
                f"Copiar a {self._copy_target_name(row, side)}"
            )
            copy_key = (
                selection_key_for(row)
                if side == SIDE_MASTER
                else self._reverse_copy_key(row)
            )
            copy_action.setEnabled(copy_key is not None)
            copy_action.triggered.connect(
                lambda: self.copy_requested.emit(row, side)
            )
        if (
            self.operations_enabled
            and not is_dir
            and row is not None
        ):
            key = selection_key_for(row)
            if key is not None and key in self.engine_copy_eligible_keys:
                engine_copy = menu.addAction(
                    f"Copiar a {self._copy_target_name(row, side)}"
                )
                engine_copy.triggered.connect(
                    lambda: self.engine_copy_requested.emit(row, side)
                )
        if (
            self.operations_enabled
            and self.tree_enabled
            and is_dir
            and row is not None
        ):
            tree_action = menu.addAction(_compare_text("Planificar árbol nuevo…"))
            tree_action.triggered.connect(
                lambda: self.plan_tree_requested.emit(row, side)
            )
            menu.addSeparator()
        open_action = menu.addAction(_compare_text("Abrir en explorador"))
        open_action.triggered.connect(lambda: self._open_in_explorer(rel, is_dir))
        origin = entry_origin(row)
        if self.legacy_actions_enabled:
            menu.addAction(_compare_text("Excluir")).triggered.connect(
                lambda: self.exclude_requested.emit(rel)
            )
        elif origin == "master":
            # Lo exclusivo del maestro pertenece al dominio del maestro: se
            # marca como indeterminado (I_M), nunca se excluye (E_R).
            menu.addAction(
                _compare_text("Marcar como indeterminado")
            ).triggered.connect(
                lambda: self.indeterminate_requested.emit(rel)
            )
        elif origin == "reference":
            menu.addAction(_compare_text("Excluir")).triggered.connect(
                lambda: self.exclude_requested.emit(rel)
            )
        # Presente en ambos lados (o desconocido): sin acción de pertenencia.
        if self.operations_enabled and not is_dir and row is not None:
            menu.addSeparator()
            if self._discard_candidate(row):
                discard_action = menu.addAction(_home_text("Descartar cambios de Git…"))
                discard_action.triggered.connect(
                    lambda: self.discard_requested.emit(row, side)
                )
            delete_action = menu.addAction(_home_text("Eliminar…"))
            delete_action.triggered.connect(
                lambda: self.delete_requested.emit(row, side)
            )
        return menu

    def _copy_target_name(self, row, side: str) -> str:
        win = self.window()
        if side == SIDE_REFERENCE:
            root = getattr(win, "meta", {}).get("dev", "")
        elif hasattr(win, "_repo_root_for"):
            root = win._repo_root_for(row.destination)
        else:
            root = ""
        if root:
            name = os.path.basename(os.path.normpath(root))
            if name:
                return name
        return "Maestro" if side == SIDE_REFERENCE else (row.destination or "referencia")

    @staticmethod
    def _reverse_copy_key(row):
        if row.axis_a not in ("modified_in_dev", "missing_in_dev"):
            return None
        if not row.destination or not row.path:
            return None
        return row.destination, row.path

    @staticmethod
    def _discard_candidate(row) -> bool:
        statuses = set(getattr(row, "git_statuses", ()) or ())
        return bool(
            row.axis_b == "tracked_modified"
            or getattr(row, "git_change", "")
            or getattr(row, "git_stage", "")
            or statuses & {"modified_unstaged", "staged"}
        )

    def _explorer_base(self) -> str:
        base_root = getattr(self, "base_root", "")
        if base_root:
            return base_root
        win = self.window()
        meta = getattr(win, "meta", None)
        if not meta:
            return ""
        if self.is_master:
            return meta.get("dev", "")
        proxy = self.tree.model()
        if proxy is not None and getattr(proxy, "physical_side", "") == SIDE_REFERENCE:
            return getattr(proxy, "repo_root", "")
        return meta.get("principal", "")

    def _open_in_explorer(self, rel: str, is_dir: bool) -> None:
        import os
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        base = self._explorer_base()
        target = os.path.join(base, rel)
        if not is_dir:
            target = os.path.dirname(os.path.abspath(target))
        elif is_dir and os.path.isdir(target):
            target = os.path.abspath(target)
        if not os.path.isdir(target):
            self._report_error(f"No existe o no es un directorio: {target}")
            return
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(target)))
        if not ok:
            self._report_error(f"No se pudo abrir: {target}")

    def _report_error(self, message: str) -> None:
        win = self.window()
        if win is not None and hasattr(win, "status"):
            win.status.showMessage(message)
        elif win is not None and win.statusBar() is not None:
            win.statusBar().showMessage(message)
