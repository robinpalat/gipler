"""Panel de resumen (pestaña Inicio).

Dos columnas: izquierda (árbol interactivo de archivos relevantes con
colores semánticos y casillas de SelectionController) y derecha (estado
de comparación, archivos seleccionados y estado de copia agrupado).
"""
from __future__ import annotations

import os

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QModelIndex,
    QPoint,
    QSize,
    QSignalBlocker,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPalette,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QComboBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QSplitter,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from gipler.classification import (
    ClassifiedFile,
    HomeView,
    build_home_classifications,
    classify_row,
    row_incidence_codes,
    row_warning_codes,
)
from gipler.gui import icons
from gipler.gui.activity import AnalysisBusyWidget
from gipler.gui.styles import TOOLBAR_COMBO_WIDTH, make_label_control_pair
from gipler.gui.filter_combo import FilterComboBox
from gipler.gui.git_bar import ElidedLabel
from gipler.gui.file_area import (
    AREA_MARGINS,
    AREA_SPACING,
    FILE_NAME_ROLE,
    IDENTITY_BACKGROUND_HEIGHT,
    IDENTITY_HEIGHT,
    IDENTITY_INNER_PADDING,
    PAGE_CONTENT_MARGINS,
    FileArea,
    row_padding,
)
from gipler.gui.navbutton import ComparisonContextLabel, PageSelector
from gipler.gui.selected_file_presentation import render_selected_file
from gipler.report import entry_origin, tooltip_text
from gipler.gui.home_modes import (
    CONTEXT_ACTION_ROLE,
    CONTEXT_ID_ROLE,
    CONTEXT_REASON_ROLE,
    CONTEXT_STATE_ROLE,
    SYNC_MODE_ROLE,
    ContextualItemDelegate,
)
from gipler.selection import row_ref_for, selection_key_for


SUMMARY_COUNTERS = (
    ("ambito", "Archivos en ámbito", "identical"),
    ("nuevos", "Archivos nuevos", "new_in_dev"),
    ("solo_referencia", "Solo en Reference", "identical"),
    ("modificados", "Archivos modificados", "modified_in_dev"),
    ("indeterminados", "Indeterminados", "identical"),
    ("advertencias", "Advertencias", "ambiguous"),
    ("incidencias", "Incidencias", "ambiguous"),
    ("excluidos", "Excluidos", "identical"),
)
SUMMARY_COLORS = {key: color for key, _label, color in SUMMARY_COUNTERS}
SUMMARY_LEFT_COUNT = 4


def _home_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Home", source)


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)

LEGACY_COPY_COUNTER_LABELS = {
    "contenido": "Contenido pendiente",
    "permisos": "Solo permisos",
    "atributos": "Cambios de atributos",
    "autorizacion": "Requieren autorización",
    "bloqueados": "Bloqueados o no elegibles",
}
ENGINE_COPY_COUNTER_LABELS = {
    "contenido": "Archivos seleccionados",
    "permisos": "Operaciones seguras",
    "atributos": "Requieren autorización",
    "autorizacion": "Bloqueadas o no elegibles",
}


class HomeFileItem(QStandardItem):
    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setEditable(False)


class HomeFileTreeView(QTreeView):
    """Flat Home tree view with item-oriented signals used by Home actions."""

    itemDoubleClicked = Signal(object)
    currentItemChanged = Signal(object, object)
    itemChanged = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.file_model = QStandardItemModel(self)
        self.file_model.setColumnCount(1)
        self.setModel(self.file_model)
        self.setHeaderHidden(True)
        self.header().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.doubleClicked.connect(self._relay_double_click)
        self.selectionModel().currentChanged.connect(
            self._relay_current_item_changed
        )
        self.file_model.itemChanged.connect(self._relay_item_changed)

    def _relay_double_click(self, index: QModelIndex) -> None:
        self.itemDoubleClicked.emit(self.file_model.itemFromIndex(index))

    def _relay_current_item_changed(
        self, current: QModelIndex, previous: QModelIndex
    ) -> None:
        self.currentItemChanged.emit(
            self.file_model.itemFromIndex(current) if current.isValid() else None,
            self.file_model.itemFromIndex(previous)
            if previous.isValid()
            else None,
        )

    def _relay_item_changed(self, item: QStandardItem) -> None:
        self.itemChanged.emit(item)

    def count(self) -> int:
        return self.file_model.rowCount()

    def item(self, row: int) -> QStandardItem | None:
        return self.file_model.item(row, 0)

    def currentItem(self) -> QStandardItem | None:
        index = self.currentIndex()
        return self.file_model.itemFromIndex(index) if index.isValid() else None

    def setCurrentItem(self, item: QStandardItem | None) -> None:
        if item is None:
            self.clearSelection()
            self.setCurrentIndex(QModelIndex())
            return
        self.setCurrentIndex(item.index())

    def addItem(self, item: QStandardItem) -> None:
        item.setEditable(False)
        self.file_model.appendRow(item)

    def clear(self) -> None:
        self.file_model.clear()
        self.file_model.setColumnCount(1)

    def itemAt(self, pos: QPoint) -> QStandardItem | None:
        index = self.indexAt(pos)
        return self.file_model.itemFromIndex(index) if index.isValid() else None

    def visualItemRect(self, item: QStandardItem):
        return self.visualRect(item.index())


class MetricLabel(QLabel):
    """Valor numérico con etiqueta editorial en una sola QLabel."""

    def __init__(self, label: str, value: str = "0", color: str = ""):
        super().__init__(f"{label}: {value}")
        self._metric_label = label
        self._metric_value = str(value)
        self._metric_color = color
        self.setTextFormat(Qt.PlainText)

    def set_value(self, value) -> None:
        self._metric_value = str(value)
        super().setText(f"{self._metric_label}: {self._metric_value}")
        self.update()

    def set_color(self, color: str) -> None:
        self._metric_color = color or ""
        self.update()

    def set_label(self, label: str) -> None:
        self._metric_label = str(label)
        super().setText(f"{self._metric_label}: {self._metric_value}")
        self.update()

    def _is_zero(self) -> bool:
        try:
            return float(str(self._metric_value).strip()) == 0.0
        except ValueError:
            return False

    def effective_color(self) -> QColor:
        base = self.palette().color(self.foregroundRole())
        if not self._metric_color or self._is_zero():
            return base
        return QColor(self._metric_color)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        caption = self._metric_label
        value = self._metric_value
        base_size = self.font().pointSize()
        if base_size <= 0:
            base_size = 10
        caption_font = QFont(self.font())
        caption_font.setPointSize(max(9, base_size - 1))
        caption_font.setWeight(QFont.Weight.Normal)
        value_font = QFont(self.font())
        value_font.setPointSize(base_size + 3)
        value_font.setWeight(QFont.Weight.DemiBold)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.setFont(caption_font)
        painter.drawText(self.rect(), int(Qt.AlignLeft | Qt.AlignVCenter), caption)
        painter.setPen(self.effective_color())
        painter.setFont(value_font)
        painter.drawText(
            self.rect(), int(Qt.AlignRight | Qt.AlignVCenter), value
        )
        painter.end()


class SummaryPanel(QFrame):
    open_requested = Signal(object)
    exclude_requested = Signal(object)
    indeterminate_requested = Signal(object)
    explorer_requested = Signal(object)
    copy_selection_changed = Signal(object, bool)
    # (ruta relativa, id de referencia) — decisión de pertenencia, nunca copia.
    assign_requested = Signal(str, str)
    reference_changed = Signal(str)
    inspection_requested = Signal()
    copy_requested = Signal(object)
    incorporate_requested = Signal(object)
    delete_requested = Signal(object)
    discard_requested = Signal(object)
    plan_operations_requested = Signal()
    select_all_requested = Signal()
    select_indeterminate_requested = Signal()
    select_exclude_requested = Signal()
    deselect_all_requested = Signal()
    sync_authorize_requested = Signal()
    sync_exit_requested = Signal()
    plan_select_requested = Signal()
    plan_authorize_requested = Signal()
    plan_reject_requested = Signal()
    plan_execute_requested = Signal()
    plan_exit_requested = Signal()
    plan_authorize_operation_requested = Signal(str)
    plan_reject_operation_requested = Signal(str)

    CLASSIFICATION_ROLE = Qt.UserRole + 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.counters: dict[str, object] = {}
        self._admin_count_override: tuple[int | None, int | None] | None = None
        self._engine_copy_mode = False
        self._sync_running = False
        self._plan_running = False
        self._plan_result_states: dict[str, str] = {}
        # Acción original de cada operación para poder restablecerla.
        self._plan_original_kinds: dict[str, str] = {}
        self._plan_result_identities: dict[tuple[object, ...], str] = {}
        self._selected_row = None
        self._selected_dev_meta: dict = {}
        self._selected_repo_meta: dict = {}
        self.file_info = QLabel(_home_text("Sin archivo seleccionado"))
        self.file_info.setWordWrap(True)
        self.file_info.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.file_info.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse
        )
        self.file_info.setTextFormat(Qt.RichText)
        self.file_info.linkActivated.connect(self._copy_integrity_value)
        base_point = self.font().pointSizeF()
        if base_point <= 0:
            base_point = 10.0
        content_font = QFont(self.file_info.font())
        content_font.setPointSizeF(max(8.0, base_point - 1.2))
        self.file_info.setFont(content_font)
        file_info_policy = QSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred
        )
        file_info_policy.setHeightForWidth(True)
        self.file_info.setSizePolicy(file_info_policy)
        self.list = HomeFileTreeView()
        self.checkable_delegate = ContextualItemDelegate(self.list)
        self.list.setItemDelegate(self.checkable_delegate)
        self.checkable_delegate.bind_view(self.list)
        self.list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._open_menu)
        self.list.itemDoubleClicked.connect(self._on_item_double)
        self.list.currentItemChanged.connect(self._on_item_changed)
        self.list.itemChanged.connect(self._on_copy_check_changed)
        self.dev_root = ""
        self.repo_roots: dict[str, str] = {}
        self._rows: list = []
        self._analysis = None
        self._classifications: tuple[ClassifiedFile, ...] = ()
        self._ops_cache: list = []
        self._selected_copy_keys: set[tuple[str, str]] = set()
        self._eligible_copy_keys: set[tuple[str, str]] = set()
        self._scoped_rows: list = []
        self._syncing_checks = False
        self._copy_report = None
        self._execution_locked = False
        self._section_icons: list[tuple[QLabel, str]] = []
        self._selection_tools_available = True
        self._home_mode = "HOME"
        self._sync_proposal = None
        self._sync_items: dict[str, HomeFileItem] = {}
        self._sync_snapshot = None
        self._plan_view = None
        self._plan_items: dict[str, HomeFileItem] = {}
        self._plan_selected_ids: set[str] = set()
        self._plan_snapshot = None

        self.btn_execute = None
        self.btn_sync = None
        self.btn_safe = None

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(*AREA_MARGINS)
        left_layout.setSpacing(AREA_SPACING)

        self.repository_selector = QComboBox()
        self.repository_selector.currentIndexChanged.connect(self._on_repository_changed)

        self.view_selector = FilterComboBox()
        for label, key in (
            ("Archivos relevantes", HomeView.RELEVANT),
            ("Faltantes en maestro", HomeView.MISSING_IN_MASTER),
            ("Faltantes en referencia", HomeView.MISSING_IN_REFERENCE),
            ("Excluidos", HomeView.EXCLUDED),
            ("Indeterminados", HomeView.INDETERMINATE),
            ("Advertencias", HomeView.WARNINGS),
            ("Incidencias", HomeView.INCIDENCES),
            ("Bloqueos de copia", HomeView.COPY_BLOCKED),
            ("Mostrar todo", HomeView.ALL),
        ):
            self.view_selector.addItem(_home_text(label), str(key))
        self.view_selector.setCurrentIndex(0)
        self.view_selector.currentIndexChanged.connect(self._on_view_changed)

        self.repository_selector.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.view_selector.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.repository_selector.setFixedWidth(TOOLBAR_COMBO_WIDTH)
        self.view_selector.setFixedWidth(TOOLBAR_COMBO_WIDTH)

        context = QFrame()
        context.setObjectName("inicioContext")
        context.setFrameShape(QFrame.Shape.NoFrame)
        context.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        context_layout = QHBoxLayout(context)
        context_layout.setContentsMargins(10, 8, 10, 8)
        context_layout.setSpacing(12)
        repository_label = QLabel(_home_text("Directorio de referencia"))
        repository_label.setBuddy(self.repository_selector)
        repository_label.setAccessibleName(_home_text("Etiqueta de repositorio"))
        repository_label.setObjectName("contextLabel")
        self.repository_selector.setAccessibleName(_home_text("Directorio de referencia de Inicio"))
        context_layout.addWidget(make_label_control_pair(
            repository_label, self.repository_selector, context
        ))
        view_label = QLabel(_home_text("Vista"))
        view_label.setBuddy(self.view_selector)
        view_label.setAccessibleName(_home_text("Etiqueta de tipo de vista"))
        view_label.setObjectName("contextLabel")
        self.view_selector.setAccessibleName(_home_text("Tipo de vista de Inicio"))
        context_layout.addWidget(make_label_control_pair(
            view_label, self.view_selector, context
        ))
        self.page_selector = PageSelector()
        # Alias de compatibilidad con la presentación previa.
        self.btn_inspection = self.page_selector.option_button("diferencias")
        self.btn_inspection.setAccessibleName(
            _home_text("Abrir el espacio de inspección de Diferencias")
        )
        self.btn_inspection.setToolTip(
            _home_text("Abrir el espacio de inspección de Diferencias")
        )
        # El selector Inicio/Diferencias va tras el botón de espacio de
        # trabajo, que set_toolbar_action inserta en la posición 0.
        context_layout.insertWidget(0, self.page_selector, 0, Qt.AlignVCenter)
        context_layout.addStretch(1)
        self.selectors = context
        self.context_layout = context_layout
        self._toolbar_action = None

        self.empty_state = QLabel(
            _home_text("El directorio maestro está vacío.")
        )
        self.empty_state.setObjectName("profileEmptyState")
        self.empty_state.setWordWrap(True)
        self.empty_state.setAlignment(Qt.AlignCenter)
        self.empty_state.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.empty_state.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.empty_state.setObjectName("emptyStateTitle")
        self.empty_state.setVisible(False)
        self.empty_state_detail = QLabel()
        self.empty_state_detail.setObjectName("emptyStateTitle")
        self.empty_state_detail.setAlignment(Qt.AlignCenter)
        self.empty_state_detail.setWordWrap(True)
        self.empty_state_detail.setVisible(False)
        self.empty_state_icon = QLabel()
        self.empty_state_icon.setAlignment(Qt.AlignCenter)
        self.empty_state_icon.setObjectName("profileEmptyStateIcon")
        self.empty_state_icon.setVisible(False)
        self._empty_icon_name = "search"
        self.empty_state_box = QWidget()
        empty_layout = QVBoxLayout(self.empty_state_box)
        empty_layout.setContentsMargins(16, 16, 16, 16)
        empty_layout.setSpacing(8)
        empty_layout.addStretch(1)
        empty_layout.addWidget(self.empty_state_icon, 0, Qt.AlignHCenter)
        empty_layout.addWidget(self.empty_state)
        empty_layout.addWidget(self.empty_state_detail)
        empty_layout.addStretch(1)
        self.empty_state_box.setVisible(False)
        left_layout.addWidget(self.empty_state_box, 1)
        self._analysis_busy = False
        self._analysis_completed = False
        self._master_has_entries = True
        self.busy_widget = AnalysisBusyWidget(self)
        self.busy_widget.setObjectName("homeAnalysisBusy")
        self.busy_widget.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )
        self.busy_widget.setVisible(False)
        left_layout.addWidget(self.busy_widget, 1)

        self._visual_theme = ""
        self._visual_theme_pending = ""
        self._assignment_targets = []
        self.legacy_actions_enabled = True
        self.incorporate_enabled = False
        self._destination_names: dict[str, str] = {}
        self._assign_buttons = {}
        self._assign_combos = {}
        self.assign_box = QFrame()
        self.assign_box.setObjectName("pendingAssignments")
        self.assign_box.setFrameShape(QFrame.Shape.NoFrame)
        self.assign_box.setMaximumHeight(260)
        assign_layout = QVBoxLayout(self.assign_box)
        assign_layout.setContentsMargins(12, 10, 12, 10)
        assign_layout.setSpacing(6)
        self.assign_title = QLabel(_home_text("Archivos nuevos pendientes de asignación"))
        self.assign_title.setObjectName("sectionTitle")
        assign_layout.addWidget(self.assign_title)
        self.assign_rows = QWidget()
        self.assign_rows_layout = QVBoxLayout(self.assign_rows)
        self.assign_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.assign_rows_layout.setSpacing(4)
        self.assign_rows_scroll = QScrollArea()
        self.assign_rows_scroll.setWidgetResizable(True)
        self.assign_rows_scroll.setWidget(self.assign_rows)
        self.assign_rows_scroll.setMaximumHeight(180)
        self.assign_rows_scroll.setMinimumHeight(0)
        self.assign_rows_scroll.setFrameShape(QFrame.Shape.NoFrame)
        assign_layout.addWidget(self.assign_rows_scroll)
        self.assign_box.setVisible(False)
        self.assign_separator = QWidget()
        self.assign_separator.setFixedHeight(1)
        self.assign_separator.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Fixed
        )
        self.assign_separator.setBackgroundRole(QPalette.ColorRole.Mid)
        self.assign_separator.setAutoFillBackground(True)
        self.assign_separator.setVisible(False)
        left_layout.addWidget(self.assign_box)
        left_layout.addWidget(self.assign_separator)
        self.selection_tools = QWidget()
        self.selection_tools.setObjectName("selectionTools")
        self.selection_tools.setFixedHeight(22)
        selection_tools_layout = QHBoxLayout(self.selection_tools)
        # Mismo margen derecho que el toolbar inferior al que acompaña.
        selection_tools_layout.setContentsMargins(0, 0, 12, 0)
        selection_tools_layout.setSpacing(8)
        selection_tools_layout.addStretch(1)
        self.btn_select_all = QPushButton(_home_text("Seleccionar todo"))
        self.btn_select_all.setObjectName("selectionToolButton")
        self.btn_select_all.setFlat(True)
        self.btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(
            lambda _checked=False: self.select_all_requested.emit()
        )
        self.selection_tools_separator = QFrame()
        self.selection_tools_separator.setObjectName("selectionToolSeparator")
        self.selection_tools_separator.setFrameShape(QFrame.Shape.NoFrame)
        self.selection_tools_separator.setFixedSize(1, 12)
        self.btn_deselect_all = QPushButton(_home_text("Deseleccionar todo"))
        self.btn_deselect_all.setObjectName("selectionToolButton")
        self.btn_deselect_all.setFlat(True)
        self.btn_deselect_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_deselect_all.clicked.connect(
            lambda _checked=False: self.deselect_all_requested.emit()
        )
        self.btn_select_indeterminate = QPushButton(
            _home_text("Seleccionar para indeterminar")
        )
        self.btn_select_indeterminate.setObjectName("selectionToolButton")
        self.btn_select_indeterminate.setFlat(True)
        self.btn_select_indeterminate.setCursor(
            Qt.CursorShape.PointingHandCursor
        )
        self.btn_select_indeterminate.setVisible(False)
        self.btn_select_indeterminate.clicked.connect(
            lambda _checked=False: self.select_indeterminate_requested.emit()
        )
        self.btn_select_exclude = QPushButton(
            _home_text("Seleccionar para excluir")
        )
        self.btn_select_exclude.setObjectName("selectionToolButton")
        self.btn_select_exclude.setFlat(True)
        self.btn_select_exclude.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_exclude.setVisible(False)
        self.btn_select_exclude.clicked.connect(
            lambda _checked=False: self.select_exclude_requested.emit()
        )
        self.btn_plan_authorize = QPushButton(
            _copy_text("Autorizar seleccionadas")
        )
        self.btn_plan_authorize.setObjectName("selectionToolButton")
        self.btn_plan_authorize.setFlat(True)
        self.btn_plan_authorize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_plan_authorize.setVisible(False)
        self.btn_plan_authorize.clicked.connect(
            self.plan_authorize_requested.emit
        )
        selection_tools_layout.addWidget(self.btn_select_all, 0, Qt.AlignVCenter)
        selection_tools_layout.addWidget(
            self.btn_select_indeterminate, 0, Qt.AlignVCenter
        )
        selection_tools_layout.addWidget(
            self.btn_select_exclude, 0, Qt.AlignVCenter
        )
        selection_tools_layout.addWidget(
            self.btn_plan_authorize, 0, Qt.AlignVCenter
        )
        selection_tools_layout.addWidget(
            self.selection_tools_separator, 0, Qt.AlignVCenter
        )
        selection_tools_layout.addWidget(self.btn_deselect_all, 0, Qt.AlignVCenter)
        left.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        # Margen inferior reducido: el bloque de botones queda más próximo al
        # pie sin mover los controles superiores (el espacio lo absorbe la
        # sección de detalle, que es la elástica).
        right_layout.setContentsMargins(14, 6, 14, 6)
        right_layout.setSpacing(12)

        self._right_layout = right_layout
        self._all_in_order = False
        self._details_hidden = False
        self._all_order_action_state: dict[QPushButton, bool] | None = None
        self.workspace_identity_widget = QWidget(self)
        identity_layout = QHBoxLayout(self.workspace_identity_widget)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(0)
        self.workspace_identity_label = ComparisonContextLabel(
            self.workspace_identity_widget,
            alignment=Qt.AlignmentFlag.AlignLeft,
            horizontal_padding=IDENTITY_INNER_PADDING,
            trailing_padding=0,
        )
        self.workspace_identity_label.setFixedHeight(IDENTITY_HEIGHT)
        self.workspace_identity_label.BACKGROUND_HEIGHT = (
            IDENTITY_BACKGROUND_HEIGHT
        )
        identity_layout.addWidget(
            self.workspace_identity_label, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.file_area = FileArea(
            self.workspace_identity_widget,
            self.list,
            left,
            headers=(_home_text("Nombre"), _home_text("Advertencias")),
        )
        self.workspace_identity_row = self.file_area.identity_row
        self.workspace_identity_action_host = (
            self.file_area.context_action_host
        )
        self.workspace_identity_action_layout = (
            self.file_area.context_action_layout
        )
        self.list_header = self.file_area.header
        self.list_header_name = self.list_header.labels[
            _home_text("Nombre")
        ]
        self.list_header_warnings = self.list_header.labels[
            _home_text("Advertencias")
        ]
        self.list_header_divider = self.file_area.header_divider
        self.list_header_area = self.file_area.content_host
        self.top_area = self.file_area
        left_layout.insertWidget(0, self.file_area)

        status_section = QFrame()
        status_section.setObjectName("statusSection")
        status_section.setFrameShape(QFrame.Shape.NoFrame)
        status_section.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        status_layout = QVBoxLayout(status_section)
        status_layout.setContentsMargins(14, 8, 14, 12)
        status_layout.setSpacing(8)
        self.status_header = self._section_header(
            "tag", _home_text("Resumen de Inicio")
        )
        status_layout.addWidget(self.status_header)
        status_layout.addWidget(self._section_separator())
        self.counters_box = QWidget()
        metrics_layout = QHBoxLayout(self.counters_box)
        metrics_layout.setContentsMargins(0, 0, 0, 0)
        metrics_layout.setSpacing(12)
        left_metrics = QWidget()
        left_metrics_layout = QVBoxLayout(left_metrics)
        left_metrics_layout.setContentsMargins(0, 0, 0, 0)
        left_metrics_layout.setSpacing(6)
        right_metrics = QWidget()
        right_metrics_layout = QVBoxLayout(right_metrics)
        right_metrics_layout.setContentsMargins(0, 0, 0, 0)
        right_metrics_layout.setSpacing(6)
        metrics_separator = QWidget()
        metrics_separator.setFixedWidth(1)
        metrics_separator.setMinimumHeight(40)
        metrics_separator.setBackgroundRole(QPalette.ColorRole.Mid)
        metrics_separator.setAutoFillBackground(True)
        metrics_layout.addWidget(left_metrics, 1)
        metrics_layout.addWidget(metrics_separator)
        metrics_layout.addWidget(right_metrics, 1)
        for index, (key, label, color_key) in enumerate(SUMMARY_COUNTERS):
            color = self._semantic_color(color_key)
            metric = MetricLabel(_home_text(label), "0", color)
            self.counters[key] = (label, metric)
            if index < SUMMARY_LEFT_COUNT:
                left_metrics_layout.addWidget(metric)
            else:
                right_metrics_layout.addWidget(metric)
        status_layout.addWidget(self.counters_box)
        right_layout.addWidget(status_section)
        self._status_gap = QSpacerItem(
            0, 10, QSizePolicy.Minimum, QSizePolicy.Fixed
        )
        right_layout.addItem(self._status_gap)

        file_section = QFrame()
        self.file_section = file_section
        file_section.setObjectName("fileSection")
        file_section.setFrameShape(QFrame.Shape.NoFrame)
        file_section.setSizePolicy(
            QSizePolicy.Preferred, QSizePolicy.Expanding
        )
        file_layout = QVBoxLayout(file_section)
        file_layout.setContentsMargins(14, 8, 14, 8)
        file_layout.setSpacing(5)
        file_layout.addWidget(
            self._section_header("file-text", _home_text("Archivo seleccionado"))
        )
        file_layout.addWidget(self._section_separator())
        self.file_info_scroll = QScrollArea()
        self.file_info_scroll.setWidgetResizable(True)
        self.file_info_scroll.setWidget(self.file_info)
        self.file_info_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.file_info_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff
        )
        self.file_info_scroll.setMaximumHeight(16777215)
        self.file_info_scroll.setMinimumHeight(180)
        self.file_info_scroll.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )
        file_layout.addWidget(self.file_info_scroll)
        right_layout.addWidget(file_section, 1)
        self._file_gap = QSpacerItem(
            0, 16, QSizePolicy.Minimum, QSizePolicy.Fixed
        )
        right_layout.addItem(self._file_gap)

        copy_section = QFrame()
        self.copy_section = copy_section
        copy_section.setObjectName("copySection")
        copy_section.setFrameShape(QFrame.Shape.NoFrame)
        copy_section.setSizePolicy(
            QSizePolicy.Preferred, QSizePolicy.Preferred
        )
        copy_layout = QVBoxLayout(copy_section)
        copy_layout.setContentsMargins(14, 8, 14, 12)
        copy_layout.setSpacing(8)
        copy_layout.addWidget(
            self._section_header("copy", _home_text("Estado de copia"))
        )
        copy_layout.addWidget(self._section_separator())
        self.copy_counters_box = QWidget()
        copy_metrics_layout = QHBoxLayout(self.copy_counters_box)
        copy_metrics_layout.setContentsMargins(0, 0, 0, 0)
        copy_metrics_layout.setSpacing(12)
        copy_left_metrics = QWidget()
        self._copy_left_layout = QVBoxLayout(copy_left_metrics)
        self._copy_left_layout.setContentsMargins(0, 0, 0, 0)
        self._copy_left_layout.setSpacing(6)
        copy_right_metrics = QWidget()
        self._copy_right_layout = QVBoxLayout(copy_right_metrics)
        self._copy_right_layout.setContentsMargins(0, 0, 0, 0)
        self._copy_right_layout.setSpacing(6)
        copy_metrics_separator = QWidget()
        copy_metrics_separator.setFixedWidth(1)
        copy_metrics_separator.setMinimumHeight(40)
        copy_metrics_separator.setBackgroundRole(QPalette.ColorRole.Mid)
        copy_metrics_separator.setAutoFillBackground(True)
        copy_metrics_layout.addWidget(copy_left_metrics, 1)
        copy_metrics_layout.addWidget(copy_metrics_separator)
        copy_metrics_layout.addWidget(copy_right_metrics, 1)
        self.copy_counters: dict[str, MetricLabel] = {}
        for key, label in LEGACY_COPY_COUNTER_LABELS.items():
            metric = MetricLabel(_home_text(label), "0", "")
            self.copy_counters[key] = metric
        self._layout_copy_counters()
        copy_layout.addWidget(self.copy_counters_box)
        self.copy_empty_label = QLabel("", self)
        self.copy_empty_label.setObjectName("copySummary")
        self.copy_empty_label.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Fixed
        )
        self.copy_empty_label.setFixedHeight(
            max(1, self.copy_empty_label.fontMetrics().height())
        )
        self.copy_empty_label.setVisible(True)
        copy_layout.addWidget(self.copy_empty_label)
        right_layout.addWidget(copy_section)

        self.foot = QWidget()
        foot_layout = QHBoxLayout(self.foot)
        foot_layout.setContentsMargins(0, 0, 0, 0)
        foot_layout.setSpacing(6)
        self.btn_safe = QPushButton(_home_text("Seleccionar seguras visibles"))
        self.btn_sync = QPushButton(_home_text("Sincronizar"))
        self.btn_execute = QPushButton(_home_text("Ejecutar copia (0)"))
        self.btn_execute.setEnabled(False)
        self.btn_plan_operations = QPushButton(_home_text("Planificar operaciones…"))
        self.btn_plan_operations.setObjectName("enginePlanOperationsButton")
        self.btn_plan_operations.setToolTip(
            _home_text("Preparar un plan con el nuevo motor; no ejecuta ninguna copia")
        )
        self.btn_plan_operations.clicked.connect(
            lambda _checked=False: self.plan_operations_requested.emit()
        )
        self.btn_sync.setVisible(False)
        self.btn_plan_operations.setVisible(False)
        foot_layout.addWidget(self.btn_safe)
        foot_layout.addWidget(self.btn_sync)
        foot_layout.addWidget(self.btn_execute)
        foot_layout.addWidget(self.btn_plan_operations)
        right_layout.addWidget(self.foot)
        self._end_stretch = QSpacerItem(
            0, 0, QSizePolicy.Minimum, QSizePolicy.Expanding
        )
        right.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 68)
        split.setStretchFactor(1, 32)
        split.setHandleWidth(1)
        self._panel_splitter = split
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(*PAGE_CONTENT_MARGINS)
        content_layout.setSpacing(0)
        content_layout.addWidget(split)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(context)
        outer.addWidget(content, 1)

        self.mode_action_bar = QFrame()
        self.mode_action_bar.setObjectName("modeActionBar")
        self.mode_action_bar.setFrameShape(QFrame.Shape.NoFrame)
        self.mode_action_bar.setFixedHeight(50)
        self.mode_action_bar.setVisible(False)
        mode_layout = QHBoxLayout(self.mode_action_bar)
        mode_layout.setContentsMargins(12, 6, 12, 6)
        mode_layout.setSpacing(8)
        self.mode_status_label = ElidedLabel("", self.mode_action_bar)
        self.mode_status_label.setObjectName("modeStatusLabel")
        self.mode_status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # La etiqueta de modo no se muestra: las barras operativas contienen
        # únicamente sus botones. Se conserva el objeto (oculto y fuera del
        # layout) para los mensajes internos de estado, sin reservar espacio.
        self.mode_status_label.setVisible(False)
        # Espaciador expansible antes del grupo de botones: el espacio libre
        # queda a la izquierda y los controles se agrupan a la derecha.
        mode_layout.addStretch(1)
        self.sync_mode_controls = QWidget(self.mode_action_bar)
        sync_controls = QHBoxLayout(self.sync_mode_controls)
        sync_controls.setContentsMargins(0, 0, 0, 0)
        sync_controls.setSpacing(8)
        self.sync_authorize_button = QPushButton(
            _copy_text("Autorizar sincronización")
        )
        self.sync_authorize_button.setObjectName("modePrimaryButton")
        self.sync_exit_button = QPushButton(_copy_text("Salir"))
        self.sync_exit_button.setObjectName("modeExitButton")
        self.sync_authorize_button.clicked.connect(
            self.sync_authorize_requested.emit
        )
        self.sync_exit_button.clicked.connect(self.sync_exit_requested.emit)
        sync_controls.addWidget(self.sync_authorize_button, 0)
        sync_controls.addWidget(self.sync_exit_button, 0)
        sync_controls.addStretch(1)
        mode_layout.addWidget(self.sync_mode_controls, 0)

        self.plan_mode_controls = QWidget(self.mode_action_bar)
        plan_controls = QHBoxLayout(self.plan_mode_controls)
        plan_controls.setContentsMargins(0, 0, 0, 0)
        plan_controls.setSpacing(6)
        self.plan_reject_button = QPushButton(
            _copy_text("Rechazar seleccionadas")
        )
        self.plan_reject_button.setObjectName("modeExitButton")
        self.plan_execute_button = QPushButton(
            _copy_text("Ejecutar operaciones autorizadas")
        )
        self.plan_execute_button.setObjectName("modePrimaryButton")
        self.plan_exit_button = QPushButton(_copy_text("Salir"))
        self.plan_exit_button.setObjectName("modeExitButton")
        plan_controls.addWidget(self.plan_reject_button)
        plan_controls.addWidget(self.plan_execute_button)
        plan_controls.addWidget(self.plan_exit_button)
        plan_controls.addStretch(1)
        mode_layout.addWidget(self.plan_mode_controls, 0)
        self.plan_mode_controls.setVisible(False)
        self.plan_select_button = self.btn_select_all
        self.plan_authorize_button = self.btn_plan_authorize
        self.plan_reject_button.clicked.connect(
            self.plan_reject_requested.emit
        )
        self.plan_execute_button.clicked.connect(
            self.plan_execute_requested.emit
        )
        self.plan_exit_button.clicked.connect(self.plan_exit_requested.emit)
        left_layout.addWidget(self.selection_tools)
        left_layout.addWidget(self.mode_action_bar)
        self._apply_visual_style()

    @staticmethod
    def _section_separator() -> QFrame:
        separator = QFrame()
        separator.setObjectName("sectionSeparator")
        separator.setFrameShape(QFrame.Shape.NoFrame)
        separator.setFixedHeight(1)
        separator.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        return separator

    def set_toolbar_action(self, widget: QWidget) -> None:
        """Place a global action at the left edge of the reference toolbar."""
        if widget is self._toolbar_action:
            return
        if self._toolbar_action is not None:
            self.context_layout.removeWidget(self._toolbar_action)
            self._toolbar_action.setVisible(False)
        self._toolbar_action = widget
        self.context_layout.insertWidget(0, widget, 0, Qt.AlignVCenter)

    def set_workspace_identity_action(self, widget: QWidget) -> None:
        """Place a contextual action outside the identity background."""
        self.file_area.set_context_action(widget)
        self.workspace_identity_action_host = (
            self.file_area.context_action_host
        )
        self.workspace_identity_action_layout = (
            self.file_area.context_action_layout
        )

    def _section_header(self, icon_name: str, title: str) -> QWidget:
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        icon_label = QLabel()
        icon_label.setFixedSize(16, 16)
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setPixmap(
            icons.icon(icon_name).pixmap(QSize(16, 16))
        )
        title_label = QLabel(title)
        title_label.setObjectName("sectionTitle")
        layout.addWidget(icon_label, 0, Qt.AlignVCenter)
        layout.addWidget(title_label, 0, Qt.AlignVCenter)
        layout.addStretch(1)
        self._section_icons.append((icon_label, icon_name))
        return header

    def _secondary_text_color(self) -> QColor:
        primary = self.palette().color(QPalette.ColorRole.Text)
        muted = self.palette().color(QPalette.ColorRole.PlaceholderText)
        return QColor(
            round(primary.red() * 0.65 + muted.red() * 0.35),
            round(primary.green() * 0.65 + muted.green() * 0.35),
            round(primary.blue() * 0.65 + muted.blue() * 0.35),
        )

    def _semantic_color(self, key: str) -> str:
        from gipler.gui import theme

        return theme.semantic(theme.load_preference(), key)

    def _apply_visual_style(self) -> None:
        from gipler.gui import theme

        palette = theme.PALETTES.get(
            theme.load_preference(), theme.PALETTES["oscuro"]
        )
        self.setStyleSheet(
            f"""
QFrame#inicioContext {{ background: {palette['panel2']}; border: none; border-radius: 0px; }}
QFrame#pendingAssignments {{ background: transparent; border: none; border-radius: 0px; }}
QFrame#statusSection, QFrame#fileSection, QFrame#selectedSection, QFrame#copySection {{ background: transparent; border: none; }}
QFrame#sectionSeparator {{ background: {palette['borde']}; border: none; }}
QLabel#sectionTitle {{ color: {palette['texto']}; font-size: 13px; font-weight: 700; }}
QLabel#contextLabel {{ color: {palette['texto2']}; font-size: 11px; padding: 4px 8px; }}
QPushButton#selectionToolButton {{ background: transparent; color: {palette['texto2']}; border: none; padding: 1px 3px; font-size: 11px; font-weight: 500; }}
QPushButton#selectionToolButton:hover {{ color: {palette['acento']}; }}
QPushButton#selectionToolButton:disabled {{ color: {palette['borde']}; }}
QFrame#selectionToolSeparator {{ background: {palette['borde']}; border: none; }}
QPushButton#inspectionAccessButton {{ background: transparent; color: {palette['texto2']}; border: 1px solid {palette['borde']}; border-radius: 6px; padding: 6px 10px; font-size: 11px; font-weight: 600; }}
QPushButton#inspectionAccessButton:hover {{ color: {palette['acento']}; border-color: {palette['acento']}; }}
"""
        )
        self.list.setStyleSheet(
            f"""
QTreeView {{ background: transparent; border: none; outline: none; }}
{row_padding('QTreeView[fileAreaContent="true"]::item')}
QTreeView::item {{ background: transparent; }}
QTreeView::item:selected {{ background: {palette['seleccion']}; }}
QTreeView::item:hover {{ background: {palette['panel2']}; }}
QSplitter::handle {{ background: {palette['borde']}; }}
"""
        )
        detail_list_style = f"""
QListWidget {{ background: transparent; border: none; outline: none; color: {palette['texto2']}; }}
QListWidget::item {{ padding: 2px 6px; background: transparent; }}
"""
        combo_style = f"""
QComboBox {{ background: {palette['tabla']}; color: {palette['texto']}; border: 1px solid {palette['borde']}; border-radius: 6px; padding: 6px 8px; }}
QComboBox:hover {{ border-color: {palette['acento']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
"""
        self.repository_selector.setStyleSheet(combo_style)
        self.view_selector.setStyleSheet(
            combo_style + FilterComboBox.DOWN_ARROW_HIDDEN
        )
        secondary = self._secondary_text_color().name()
        self.file_info.setStyleSheet(
            f"QLabel {{ background: transparent; color: {secondary}; }}"
        )
        positive = self._blend_color(
            QColor(self._semantic_color("new_in_dev")),
            QColor(palette["texto2"]),
            0.35,
        ).name()
        empty_secondary = palette["texto2"]
        self.empty_state_box.setStyleSheet(
            f"""
QLabel#emptyStateTitle {{ color: {empty_secondary}; font-size: 13px; font-weight: 600; background: transparent; }}
QLabel#emptyStateTitle[positive="true"] {{ color: {positive}; }}
QLabel#emptyStateIcon, QLabel#profileEmptyStateIcon {{ background: transparent; }}
"""
        )
        if self.empty_state.text():
            positive_state = bool(self.empty_state.property("positive"))
            self.empty_state_icon.setPixmap(
                icons.icon(
                    self._empty_icon_name,
                    self._empty_icon_color(positive_state),
                ).pixmap(QSize(28, 28))
            )
        self.btn_safe.setStyleSheet(
            f"""
QPushButton {{ background: transparent; color: {palette['acento']}; border: 1px solid {palette['borde']}; border-radius: 6px; padding: 7px 12px; }}
QPushButton:hover {{ border-color: {palette['acento']}; }}
QPushButton:disabled {{ color: {palette['texto2']}; border-color: {palette['borde']}; }}
"""
        )
        self.btn_sync.setStyleSheet(
            f"""
QPushButton {{ background: {palette['panel2']}; color: {palette['texto']}; border: 1px solid {palette['borde']}; border-radius: 6px; padding: 7px 12px; }}
QPushButton:hover {{ border-color: {palette['acento']}; }}
QPushButton:disabled {{ color: {palette['texto2']}; }}
"""
        )
        self.btn_execute.setStyleSheet(
            f"""
QPushButton {{ background: {palette['acento']}; color: #FFFFFF; border: 1px solid {palette['acento']}; border-radius: 6px; padding: 7px 12px; }}
QPushButton:disabled {{ background: {palette['panel2']}; color: {palette['texto2']}; border-color: {palette['borde']}; }}
"""
        )
        self.btn_plan_operations.setStyleSheet(
            f"""
QPushButton {{ background: transparent; color: {palette['acento']}; border: 1px solid {palette['borde']}; border-radius: 6px; padding: 7px 12px; }}
QPushButton:hover {{ border-color: {palette['acento']}; }}
QPushButton:disabled {{ color: {palette['texto2']}; border-color: {palette['borde']}; }}
"""
        )
        for key, (_label, metric) in self.counters.items():
            metric.set_color(self._semantic_color(SUMMARY_COLORS[key]))
        for key, metric in self.copy_counters.items():
            metric.set_color(self._copy_counter_color(key))
        for icon_label, icon_name in self._section_icons:
            icon_label.setPixmap(
                icons.icon(icon_name).pixmap(QSize(16, 16))
            )
        self._render_selected_file()
        if self._copy_report is not None:
            self._refresh_copy_counters(self._selected_copy_keys)
        from gipler.gui.theme import load_preference

        self._visual_theme = load_preference()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            if getattr(self, "_updating_visual_style", False):
                return
            from gipler.gui.theme import load_preference

            current = load_preference()
            if current == self._visual_theme:
                return
            if not self.isVisible():
                # Evita reestilizar widgets ya cerrados/ocultos de ventanas
                # anteriores; se aplicará al volver a mostrarse.
                self._visual_theme_pending = current
                return
            self._visual_theme = current
            self._updating_visual_style = True
            try:
                self._apply_visual_style()
            finally:
                self._updating_visual_style = False

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        pending = self._visual_theme_pending
        if pending and pending != self._visual_theme:
            self._visual_theme_pending = ""
            self._updating_visual_style = True
            try:
                self._apply_visual_style()
            finally:
                self._updating_visual_style = False

    # API ---------------------------------------------------------
    def _set_assign_box_visible(self, visible: bool) -> None:
        self.assign_box.setVisible(visible)
        self.assign_separator.setVisible(visible)

    def set_empty_state(self, visible: bool) -> None:
        self.empty_state.setVisible(visible)
        self.empty_state_detail.setVisible(bool(visible and self.empty_state_detail.text()))
        self.empty_state_icon.setVisible(visible)
        self.empty_state_box.setVisible(visible)
        self.list.setVisible(not visible)
        self._refresh_selection_tools_visibility()
        if visible:
            self._set_assign_box_visible(False)

    def set_analysis_completed(self, completed: bool) -> None:
        self._analysis_completed = bool(completed)

    def set_master_has_entries(self, has_entries: bool) -> None:
        self._master_has_entries = bool(has_entries)

    @staticmethod
    def _blend_color(first: QColor, second: QColor, ratio: float) -> QColor:
        ratio = max(0.0, min(1.0, float(ratio)))
        return QColor(
            round(first.red() * (1.0 - ratio) + second.red() * ratio),
            round(first.green() * (1.0 - ratio) + second.green() * ratio),
            round(first.blue() * (1.0 - ratio) + second.blue() * ratio),
        )

    def _empty_icon_color(self, positive: bool) -> str:
        from gipler.gui.theme import PALETTES, load_preference, semantic

        theme = load_preference()
        palette = PALETTES.get(theme, PALETTES["oscuro"])
        secondary = QColor(palette["texto2"])
        if not positive:
            return secondary.name()
        positive_color = QColor(semantic(theme, "new_in_dev"))
        return self._blend_color(positive_color, secondary, 0.35).name()

    def set_empty_message(
        self,
        text: str,
        icon_name: str = "search",
        *,
        detail: str = "",
        positive: bool = False,
    ) -> None:
        self.empty_state.setText(text)
        self.empty_state_detail.setText(detail)
        self.empty_state_detail.setVisible(bool(detail and self.empty_state_box.isVisible()))
        self._empty_icon_name = icon_name
        color = self._empty_icon_color(positive)
        self.empty_state_icon.setPixmap(
            icons.icon(icon_name, color).pixmap(QSize(28, 28))
        )
        self.empty_state.setProperty("positive", bool(positive))
        self.empty_state.style().unpolish(self.empty_state)
        self.empty_state.style().polish(self.empty_state)

    def _apply_details_hidden(self, hidden: bool) -> None:
        hidden = bool(hidden)
        if hidden == self._details_hidden:
            return
        self._details_hidden = hidden
        splitter_sizes = (
            self._panel_splitter.sizes()
            if getattr(self, "_panel_splitter", None) is not None
            else []
        )
        self.file_section.setVisible(not hidden)
        self.copy_section.setVisible(not hidden)
        if hidden:
            if self._all_order_action_state is None:
                self._all_order_action_state = {
                    button: not button.isHidden()
                    for button in (
                        self.btn_sync,
                        self.btn_plan_operations,
                        self.btn_safe,
                        self.btn_execute,
                    )
                }
            self.btn_sync.setVisible(False)
            self.btn_plan_operations.setVisible(False)
            self.foot.setVisible(
                not (self.btn_safe.isHidden() and self.btn_execute.isHidden())
            )
        else:
            self.foot.setVisible(True)
            if self._all_order_action_state is not None:
                for button, was_visible in self._all_order_action_state.items():
                    button.setVisible(was_visible)
                self._all_order_action_state = None
        file_index = self._right_layout.indexOf(self.file_section)
        if file_index >= 0:
            self._right_layout.setStretch(file_index, 0 if hidden else 1)
        gaps = (
            (self._status_gap, self.file_section),
            (self._file_gap, self.copy_section),
        )
        for gap, before in gaps:
            present = any(
                self._right_layout.itemAt(index) is gap
                for index in range(self._right_layout.count())
            )
            if hidden and present:
                self._right_layout.removeItem(gap)
            elif not hidden and not present:
                index = self._right_layout.indexOf(before)
                if index >= 0:
                    self._right_layout.insertItem(index, gap)
        end_present = any(
            self._right_layout.itemAt(index) is self._end_stretch
            for index in range(self._right_layout.count())
        )
        if hidden and not end_present:
            self._right_layout.addItem(self._end_stretch)
        elif not hidden and end_present:
            self._right_layout.removeItem(self._end_stretch)
        self._right_layout.invalidate()
        if (
            splitter_sizes
            and self.isVisible()
            and all(size > 0 for size in splitter_sizes)
        ):
            self._panel_splitter.setSizes(splitter_sizes)

    def _details_should_hide(self, all_in_order: bool = False) -> bool:
        view = self.view_selector.currentData() if hasattr(
            self, "view_selector"
        ) else str(HomeView.RELEVANT)
        return bool(
            str(view) != str(HomeView.RELEVANT)
            or all_in_order
            or self._analysis_busy
            or not self._analysis_completed
        )

    def _set_all_in_order(self, active: bool) -> None:
        active = bool(active)
        if active == self._all_in_order:
            return
        self._all_in_order = active
        self._apply_details_hidden(self._details_should_hide(active))

    def set_analysis_busy(self, active: bool) -> None:
        active = bool(active)
        if active == self._analysis_busy:
            if active:
                self.busy_widget.set_active(True)
            return
        self._analysis_busy = active
        self.busy_widget.set_active(active)
        if active:
            self._apply_details_hidden(True)
            blocker = QSignalBlocker(self.list)
            self.list.clear()
            del blocker
            self.list.setVisible(False)
            self.empty_state.setVisible(False)
            self.empty_state_detail.setVisible(False)
            self.empty_state_icon.setVisible(False)
            self.empty_state_box.setVisible(False)
            self._refresh_selection_tools_visibility()
            self._set_assign_box_visible(False)
            return
        self.list.setVisible(True)
        self._render_classifications()
        self._apply_details_hidden(
            self._details_should_hide(self._all_in_order)
        )
        self._refresh_selection_tool_state()

    def set_busy_caption(self, text: str) -> None:
        self.busy_widget.set_caption(text)

    def advance_analysis_activity(self) -> None:
        self.busy_widget.advance_animation()

    def set_selection_tools_available(self, available: bool) -> None:
        self._selection_tools_available = bool(available)
        self._refresh_selection_tools_visibility()

    def _refresh_selection_tools_visibility(self) -> None:
        """La fila de selección múltiple existe sólo en Planificar."""
        self.selection_tools.setVisible(self._home_mode == "PLAN")
        self._refresh_selection_tool_state()

    def set_selected(self, row, dev_m: dict, repo_m: dict) -> None:
        self._selected_row = row
        self._selected_dev_meta = dict(dev_m or {})
        self._selected_repo_meta = dict(repo_m or {})
        self.file_info.setTextFormat(Qt.RichText)
        self.file_info_scroll.setMinimumHeight(60 if row is None else 180)
        self.file_info_scroll.setMaximumHeight(60 if row is None else 16777215)
        self._render_selected_file()

    def _render_selected_file(self) -> None:
        row = self._selected_row
        if row is None:
            self.file_info.setText("<span>" + _home_text("Sin archivo seleccionado") + "</span>")
            return
        dev_m = self._selected_dev_meta
        repo_m = self._selected_repo_meta
        dev_path = os.path.join(self.dev_root, row.path) if self.dev_root else ""
        repo_root = self.repo_roots.get(row.destination, "")
        repo_path = os.path.join(repo_root, row.path) if repo_root else ""
        from gipler.gui.theme import load_preference
        from gipler.report import markers

        destination_name = self._presentation_destination_name(row.destination)
        reference_name = self._presentation_reference_name(row, destination_name)
        primary = self.palette().color(QPalette.ColorRole.Text).name()
        icon_color = self.palette().color(
            QPalette.ColorRole.PlaceholderText
        ).name()
        self.file_info.setText(
            render_selected_file(
                row,
                dev_m,
                repo_m,
                dev_path=dev_path,
                reference_path=repo_path,
                dev_name=self._workspace_display_name(),
                reference_name=reference_name,
                destination_name=destination_name,
                destination_names=self._destination_names,
                theme=load_preference(),
                primary_color=primary,
                icon_color=icon_color,
                marker=markers(row),
            )
        )

    def _workspace_display_name(self) -> str:
        if self.dev_root:
            name = os.path.basename(os.path.normpath(self.dev_root))
            if name:
                return name
        profile = getattr(self.window(), "profile", None)
        name = str(getattr(profile, "name", "") or "").strip()
        if name:
            return name
        return _home_text("Directorio maestro")

    def _presentation_destination_name(self, destination_id: str) -> str:
        destination = str(destination_id or "")
        configured = str(self._destination_names.get(destination, "") or "").strip()
        if configured:
            return configured
        root = self.repo_roots.get(destination, "")
        if root:
            name = os.path.basename(os.path.normpath(root))
            if name:
                return name
        return _home_text("Referencia")

    def _presentation_reference_name(self, row, destination_name: str) -> str:
        owner = str(getattr(row, "owner", "") or "").strip()
        configured = {
            str(name).strip()
            for name in self._destination_names.values()
            if str(name).strip()
        }
        if owner in configured:
            return owner
        return destination_name

    @staticmethod
    def _row_for_item(item: HomeFileItem | None):
        return item.data(Qt.UserRole) if item is not None else None

    def _on_item_changed(self, item: HomeFileItem | None) -> None:
        if item is None:
            return
        if self._home_mode == "PLAN":
            self._inspect_plan_item(item)
            return
        row = self._row_for_item(item)
        if row is not None:
            self.inspect_row(row)
            return
        self._inspect_classification(self._classification_for_item(item))

    def _inspect_plan_item(self, item: HomeFileItem) -> None:
        operation_id = str(item.data(CONTEXT_ID_ROLE) or "")
        if self._plan_view is None or not operation_id:
            return
        operation = next(
            (
                candidate for candidate in self._plan_view.operations
                if candidate.operation_id == operation_id
            ),
            None,
        )
        if operation is None:
            return
        self._selected_row = None
        self._selected_dev_meta = {}
        self._selected_repo_meta = {}
        self.file_info.setTextFormat(Qt.PlainText)
        lines = [
            str(operation.relative_path),
            _copy_text("Acción: %1").replace("%1", self._sync_action(operation.kind)),
            _copy_text("Estado: %1").replace("%1", self._plan_state(operation)),
            _copy_text("ID: %1").replace("%1", str(operation.operation_id)),
            _copy_text("Origen: %1").replace("%1", str(operation.source_root_id)),
            _copy_text("Destino: %1").replace("%1", str(operation.destination_root_id)),
        ]
        blockers = tuple(getattr(operation, "blockers", ()) or ())
        if blockers:
            lines.append(_copy_text("Motivo: %1").replace("%1", "; ".join(blockers)))
        self.file_info.setText("\n".join(lines))

    def _on_copy_check_changed(self, item: HomeFileItem) -> None:
        if self._syncing_checks:
            return
        if self._home_mode == "PLAN":
            operation_id = str(item.data(CONTEXT_ID_ROLE) or "")
            if operation_id:
                if item.checkState() == Qt.Checked:
                    self._plan_selected_ids.add(operation_id)
                else:
                    self._plan_selected_ids.discard(operation_id)
            self._refresh_plan_controls()
            return
        row = self._row_for_item(item)
        if row is None:
            return
        key = selection_key_for(row)
        if key is None or key not in self._eligible_copy_keys:
            self.sync_operational_state(
                self._selected_copy_keys, self._eligible_copy_keys, self._ops_cache
            )
            return
        checked = item.checkState() == Qt.Checked
        if checked == (key in self._selected_copy_keys):
            return
        if checked:
            self._selected_copy_keys.add(key)
        else:
            self._selected_copy_keys.discard(key)
        self.copy_selection_changed.emit(row, checked)

    def sync_operational_state(
        self,
        selected_keys: set[tuple[str, str]],
        eligible_keys: set[tuple[str, str]],
        ops_cache: list,
    ) -> None:
        self._selected_copy_keys = set(selected_keys)
        self._eligible_copy_keys = set(eligible_keys)
        self._ops_cache = list(ops_cache or [])
        self._syncing_checks = True
        blocker = QSignalBlocker(self.list)
        for index in range(self.list.count()):
            item = self.list.item(index)
            row = self._row_for_item(item)
            if row is None:
                continue
            # En el modo normal no hay casillas: la selección múltiple vive
            # en Planificar operaciones y en la preparación Git.
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
        del blocker
        self._syncing_checks = False
        self._refresh_counter_values()
        self._refresh_selection_and_status()

    def inspect_row(self, row) -> None:
        """Inspección (no selección de copia): actualiza el panel técnico."""
        from gipler.gui.inspector import Inspector

        dev_path = os.path.join(self.dev_root, row.path) if self.dev_root else ""
        repo_root = self.repo_roots.get(row.destination, "")
        repo_path = os.path.join(repo_root, row.path) if repo_root else ""
        dev_meta = (
            self._metadata_with_time(dev_path)
            if dev_path
            else {"exists": False, "availability": "no_location"}
        )
        repo_meta = (
            self._metadata_with_time(repo_path)
            if repo_path
            else {"exists": False, "availability": "no_destination"}
        )
        self.set_selected(row, dev_meta, repo_meta)

    @staticmethod
    def _metadata_with_time(path: str) -> dict:
        from gipler.gui.inspector import Inspector

        metadata = Inspector._meta(path)
        if metadata.get("exists"):
            try:
                metadata["mtime"] = float(os.lstat(path).st_mtime)
            except OSError:
                pass
        return metadata

    def _blocked_keys(self, destination: str | None) -> set[tuple[str, str]]:
        keys = {
            (operation.destination, operation.path)
            for operation in self._ops_cache
            if getattr(operation, "status", None) == "bloqueada"
        }
        if self._copy_report is not None:
            for group_id in ("conflicts", "blocked"):
                for item in self._copy_report.groups.get(group_id, ()):
                    if item.destination == destination and item.key is not None:
                        keys.add(item.key)
        return keys

    def _set_copy_state(
        self,
        selected_keys: set[tuple[str, str]] | None,
        eligible_keys: set[tuple[str, str]] | None,
        ops_cache: list | None,
    ) -> None:
        if selected_keys is not None:
            self._selected_copy_keys = set(selected_keys)
        if eligible_keys is not None:
            self._eligible_copy_keys = set(eligible_keys)
        if ops_cache is not None:
            self._ops_cache = list(ops_cache)

    def update_from_analysis(
        self,
        analysis,
        ops_cache: list | None = None,
        selected_keys: set[tuple[str, str]] | None = None,
        eligible_keys: set[tuple[str, str]] | None = None,
    ) -> None:
        """Proyecta Inicio desde el inventario maestro y la referencia activa."""
        self._analysis = analysis
        inventory = getattr(analysis, "inventory", None)
        if inventory is not None:
            self._master_has_entries = bool(
                getattr(inventory, "included", ())
            )
        self._set_copy_state(selected_keys, eligible_keys, ops_cache)
        source_id = self.repository_selector.currentData()
        if not source_id and getattr(analysis, "sources", ()):
            source_id = analysis.sources[0].id
        self._classifications = build_home_classifications(
            analysis,
            str(source_id or ""),
            blocked_keys=self._blocked_keys(
                str(source_id) if source_id else None
            ),
        )
        self._rows = [
            item.row for item in self._classifications if item.row is not None
        ]
        if not self._analysis_busy:
            self._render_classifications()

    def update_from(
        self,
        rows: list,
        ops_cache: list | None = None,
        selected_keys: set[tuple[str, str]] | None = None,
        eligible_keys: set[tuple[str, str]] | None = None,
    ) -> None:
        """Compatibilidad para consumidores que sólo disponen de Row."""
        self._analysis = None
        self._rows = list(rows or [])
        self._set_copy_state(selected_keys, eligible_keys, ops_cache)
        source_id = self.repository_selector.currentData()
        if not source_id and self._rows:
            source_id = self._rows[0].destination
        blocked = self._blocked_keys(str(source_id) if source_id else None)
        classifications = []
        for row in self._rows:
            if source_id and row.destination != source_id:
                continue
            classifications.append(
                classify_row(
                    row,
                    source_id=str(source_id) if source_id else row.destination,
                    excluded="excluded" in getattr(row, "incidences", ()),
                    blocked_keys=blocked,
                )
            )
        self._classifications = tuple(classifications)
        if not self._analysis_busy:
            self._render_classifications()

    def _classification_for_item(self, item: HomeFileItem | None):
        if item is None:
            return None
        return item.data(self.CLASSIFICATION_ROLE)

    def _classification_identity(self, classification) -> tuple[str, str] | None:
        if classification is None:
            return None
        return classification.source_id, classification.path

    def _classification_tooltip(self, item: ClassifiedFile) -> str:
        lines = [item.path]
        lines.append(
            _home_text("Maestro: %1 · Referencia: %2").replace(
                "%1", _home_text("sí") if item.present_in_master else _home_text("no")
            ).replace(
                "%2", _home_text("sí") if item.present_in_reference else _home_text("no")
            )
        )
        lines.append(
            _home_text("Comparación: %1").replace("%1", item.comparison)
        )
        if item.excluded:
            lines.append(_home_text("Excluido"))
        if item.indeterminate:
            lines.append(_home_text("Indeterminado"))
        if item.warnings:
            lines.append(_home_text("Advertencias: %1").replace("%1", ", ".join(item.warnings)))
        if item.incidences:
            lines.append(_home_text("Incidencias: %1").replace("%1", ", ".join(item.incidences)))
        if item.copy_blockers:
            lines.append(_home_text("Bloqueos de copia: %1").replace("%1", ", ".join(item.copy_blockers)))
        return "\n".join(lines)

    def _classification_color(self, item: ClassifiedFile) -> str:
        if item.row is not None:
            from gipler.gui.models.comparison_tree import color_for_row

            return color_for_row(item.row)
        from gipler.gui.theme import load_preference, semantic

        if item.excluded or item.indeterminate:
            return semantic(load_preference(), "ambiguous")
        if item.present_in_master and not item.present_in_reference:
            return semantic(load_preference(), "missing_in_dev")
        return ""

    @staticmethod
    def _is_directory_classification(item: ClassifiedFile) -> bool:
        return str(getattr(item, "kind", "") or "").casefold() in (
            "dir",
            "directory",
        )

    def _summary_counts(self) -> dict[str, object]:
        """Count each Home summary category with its own explicit unit.

        Scope, new, only-reference and modified use unique file paths from
        the actual comparison rows.  Excluded/indeterminate use administrative
        paths when the engine provides them.  Warning/incidence/blocked keep
        the established classification predicates.
        """
        items = list(self._classifications)
        files = [
            item
            for item in items
            if item.row is not None
            and not self._is_directory_classification(item)
            and not item.excluded
            and not item.indeterminate
        ]

        def count_paths(predicate) -> int:
            return len({
                item.path for item in files if predicate(item)
            })

        counts: dict[str, object] = {
            "ambito": count_paths(lambda _item: True),
            "nuevos": count_paths(
                lambda item: item.comparison == "new_in_dev"
            ),
            "solo_referencia": count_paths(
                lambda item: item.comparison == "missing_in_dev"
            ),
            "modificados": count_paths(
                lambda item: item.comparison == "modified_in_dev"
            ),
            "advertencias": sum(
                1 for item in items if item.matches(HomeView.WARNINGS)
            ),
            "incidencias": sum(
                1 for item in items if item.matches(HomeView.INCIDENCES)
            ),
            "bloqueos_copia": sum(
                1 for item in items if item.matches(HomeView.COPY_BLOCKED)
            ),
        }
        counts["excluidos"] = sum(
            1 for item in items if item.matches(HomeView.EXCLUDED)
        )
        counts["indeterminados"] = sum(
            1 for item in items if item.matches(HomeView.INDETERMINATE)
        )
        if self._admin_count_override is not None:
            excluded, indeterminate = self._admin_count_override
            counts["excluidos"] = "—" if excluded is None else excluded
            counts["indeterminados"] = (
                "—" if indeterminate is None else indeterminate
            )
        return counts

    def _refresh_counter_values(self) -> None:
        counts = self._summary_counts()
        for key, (_label, metric) in self.counters.items():
            metric.set_value(counts[key])

    def _empty_message_for_view(self, view: str) -> str:
        if (
            str(view) == str(HomeView.RELEVANT)
            and self._analysis_completed
            and not self._analysis_busy
            and self._master_has_entries
        ):
            return _home_text("Todo en orden")
        if not self._master_has_entries:
            return _home_text("El directorio maestro está vacío.")
        messages = {
            str(HomeView.RELEVANT): "No hay archivos relevantes que mostrar.",
            str(HomeView.MISSING_IN_MASTER): "No hay archivos faltantes en el maestro.",
            str(HomeView.MISSING_IN_REFERENCE): "No hay archivos faltantes en la referencia.",
            str(HomeView.EXCLUDED): "No hay archivos excluidos.",
            str(HomeView.INDETERMINATE): "No hay archivos indeterminados.",
            str(HomeView.WARNINGS): "No hay advertencias.",
            str(HomeView.INCIDENCES): "No hay incidencias.",
            str(HomeView.COPY_BLOCKED): "No hay bloqueos de copia.",
            str(HomeView.ALL): "No hay archivos que mostrar.",
        }
        return _home_text(messages.get(str(view), "No hay archivos que mostrar."))

    def _render_classifications(self) -> None:
        if self._home_mode != "HOME" or self._analysis_busy:
            return
        selected_item = self.list.currentItem()
        selected_classification = self._classification_for_item(selected_item)
        selected_identity = self._classification_identity(
            selected_classification
        )
        selected_row = self._row_for_item(selected_item)
        if selected_identity is None:
            selected_identity = row_ref_for(selected_row)
        self._refresh_counter_values()
        self._syncing_checks = True
        blocker = QSignalBlocker(self.list)
        self.list.clear()
        self._selected_row = None
        self._selected_dev_meta = {}
        self._selected_repo_meta = {}
        self.file_info.setText(_home_text("Sin archivo seleccionado"))
        view = self.view_selector.currentData() or str(HomeView.RELEVANT)
        visible: list[ClassifiedFile] = []
        seen: set[tuple[str, str]] = set()
        for classification in self._classifications:
            identity = self._classification_identity(classification)
            if identity is None or identity in seen:
                continue
            if not classification.matches(view):
                continue
            seen.add(identity)
            visible.append(classification)
        blank = not visible
        if blank:
            positive = (
                str(view) == str(HomeView.RELEVANT)
                and self._analysis_completed
                and not self._analysis_busy
                and self._master_has_entries
            )
            if positive:
                self.set_empty_message(
                    "",
                    "check-circle-2",
                    detail=_home_text(
                        "No hay archivos relevantes pendientes de revisión"
                    ),
                    positive=True,
                )
            else:
                self.set_empty_message(self._empty_message_for_view(view))
            self.set_empty_state(True)
        else:
            self.set_empty_state(False)
            for classification in visible:
                identity = self._classification_identity(classification)
                row = classification.row
                widget = HomeFileItem(classification.path)
                widget.setData(row, Qt.UserRole)
                widget.setData(classification, self.CLASSIFICATION_ROLE)
                widget.setData(classification.path, FILE_NAME_ROLE)
                widget.setFlags(
                    widget.flags() & ~Qt.ItemIsUserCheckable
                )
                widget.setToolTip(self._classification_tooltip(classification))
                color = self._classification_color(classification)
                if color:
                    widget.setForeground(QColor(color))
                self.list.addItem(widget)
                if identity == selected_identity:
                    self.list.setCurrentItem(widget)
        positive_state = (
            blank
            and str(view) == str(HomeView.RELEVANT)
            and self._analysis_completed
            and not self._analysis_busy
            and self._master_has_entries
        )
        self._set_all_in_order(positive_state)
        self._apply_details_hidden(self._details_should_hide(positive_state))
        del blocker
        self._syncing_checks = False
        if selected_identity is not None and self.list.currentItem() is not None:
            current = self._classification_for_item(self.list.currentItem())
            self._inspect_classification(current)
        self._refresh_selection_and_status()

    @classmethod
    def _matches_view(
        cls,
        item,
        view: str,
        blocked_keys: set[tuple[str, str]] | None = None,
    ) -> bool:
        if isinstance(item, ClassifiedFile):
            return item.matches(view)
        classification = classify_row(
            item,
            source_id=getattr(item, "destination", ""),
            excluded="excluded" in getattr(item, "incidences", ()),
            blocked_keys=blocked_keys,
        )
        return classification.matches(view)

    @classmethod
    def _is_relevant(
        cls,
        item,
        blocked_keys: set[tuple[str, str]] | None = None,
    ) -> bool:
        return cls._matches_view(item, HomeView.RELEVANT, blocked_keys)

    def _inspect_classification(self, classification) -> None:
        if classification is None:
            self.file_info.setText(_home_text("Sin archivo seleccionado"))
            return
        row = classification.row
        if row is not None:
            self.inspect_row(row)
            return
        self._selected_row = None
        self._selected_dev_meta = {}
        self._selected_repo_meta = {}
        self.file_info.setTextFormat(Qt.PlainText)
        lines = [
            classification.path,
            _home_text("Presente en maestro: %1").replace(
                "%1", _home_text("sí") if classification.present_in_master else _home_text("no")
            ),
            _home_text("Presente en referencia: %1").replace(
                "%1", _home_text("sí") if classification.present_in_reference else _home_text("no")
            ),
            _home_text("Comparación: %1").replace("%1", classification.comparison),
        ]
        if classification.excluded:
            lines.append(_home_text("Excluido"))
        if classification.indeterminate:
            lines.append(_home_text("Indeterminado"))
        self.file_info.setText("\n".join(lines))

    # -- contextual plan mode -----------------------------------------
    def enter_plan_mode(self, plan) -> None:
        if self._home_mode != "HOME":
            return
        current = self.list.currentItem()
        identity = self._classification_identity(
            self._classification_for_item(current)
        )
        scroll = self.list.verticalScrollBar().value()
        self._plan_snapshot = (identity, scroll)
        self._home_mode = "PLAN"
        self._plan_running = False
        self._plan_view = plan
        # Todas las operaciones se muestran sin verificar: la selección
        # inicial está vacía y no hereda clics ni casillas previas.
        self._plan_selected_ids.clear()
        self._plan_original_kinds = {
            str(operation.operation_id): str(operation.kind)
            for operation in (getattr(plan, "operations", ()) or ())
        }
        self.repository_selector.setEnabled(False)
        self.view_selector.setEnabled(False)
        self.btn_sync.setEnabled(False)
        self.btn_plan_operations.setEnabled(False)
        self._refresh_selection_tools_visibility()
        self.checkable_delegate.set_context_mode("PLAN")
        self.sync_mode_controls.setVisible(False)
        self.plan_mode_controls.setVisible(True)
        self.btn_plan_authorize.setVisible(True)
        self.btn_select_indeterminate.setVisible(True)
        self.btn_select_exclude.setVisible(True)
        # Un único toggle sustituye a los dos botones de selección.
        self.btn_deselect_all.setVisible(False)
        self.selection_tools_separator.setVisible(False)
        self._render_plan_items(plan)
        self.mode_action_bar.setVisible(True)
        self.mode_status_label.setText(
            _copy_text("Plan"),
            _copy_text("Plan de operaciones en revisión."),
        )
        self._refresh_plan_controls()

    def exit_plan_mode(self) -> None:
        if self._home_mode != "PLAN":
            return
        identity, scroll = self._plan_snapshot or (None, 0)
        self._home_mode = "HOME"
        self._plan_running = False
        self._plan_view = None
        self._plan_items.clear()
        self._plan_selected_ids.clear()
        self.checkable_delegate.set_context_mode("")
        self._render_classifications()
        self.repository_selector.setEnabled(True)
        self.view_selector.setEnabled(True)
        self.mode_action_bar.setVisible(False)
        self.sync_mode_controls.setVisible(True)
        self.plan_mode_controls.setVisible(False)
        self.btn_select_all.setText(_home_text("Seleccionar todo"))
        self.btn_plan_authorize.setVisible(False)
        self.btn_select_indeterminate.setVisible(False)
        self.btn_select_exclude.setVisible(False)
        self.btn_deselect_all.setText(_home_text("Deseleccionar todo"))
        self.btn_deselect_all.setVisible(True)
        self.selection_tools_separator.setVisible(True)
        self.btn_sync.setEnabled(True)
        self.btn_plan_operations.setEnabled(True)
        self._home_mode = "HOME"
        self._refresh_selection_tools_visibility()
        self._refresh_selection_tool_state()
        self._plan_snapshot = None
        if identity is not None:
            for index in range(self.list.count()):
                item = self.list.item(index)
                classification = self._classification_for_item(item)
                if self._classification_identity(classification) == identity:
                    self.list.setCurrentItem(item)
                    break
        self.list.verticalScrollBar().setValue(int(scroll or 0))

    def set_plan_view(self, plan) -> None:
        if self._home_mode != "PLAN":
            return
        self._plan_view = plan
        for operation in (getattr(plan, "operations", ()) or ()):
            self._plan_original_kinds.setdefault(
                str(operation.operation_id), str(operation.kind)
            )
        selected = set(self._plan_selected_ids)
        self._render_plan_items(plan)
        self._plan_selected_ids = {
            operation_id for operation_id in selected
            if operation_id in self._plan_items
        }
        for operation_id, item in self._plan_items.items():
            item.setCheckState(
                Qt.Checked if operation_id in self._plan_selected_ids
                else Qt.Unchecked
            )
        self._refresh_plan_controls()

    @staticmethod
    def _operation_kind_text(kind) -> str:
        return str(getattr(kind, "value", kind) or "")

    def _plan_operation_identity(self, operation) -> tuple[object, ...]:
        plan = self._plan_view
        return (
            str(getattr(plan, "workspace_id", "") or ""),
            str(getattr(plan, "reference_id", "") or ""),
            str(getattr(operation, "relative_path", "") or ""),
            self._operation_kind_text(getattr(operation, "kind", "")),
            str(getattr(operation, "source_root_id", "") or ""),
            str(getattr(operation, "destination_root_id", "") or ""),
            str(getattr(operation, "source_hash", "") or ""),
            str(getattr(operation, "destination_hash", "") or ""),
            bool(getattr(operation, "destination_absent", True)),
        )

    @staticmethod
    def _plan_result_text(state: str) -> str:
        if state == "SUCCEEDED":
            return _copy_text("Publicada")
        if state == "BLOCKED":
            return _copy_text("Bloqueada")
        if state == "CANCELLED":
            return _copy_text("Cancelada")
        if state == "STALE":
            return _copy_text("Obsoleta")
        if state.startswith("FAILED"):
            return _copy_text("Fallida")
        return state or _copy_text("Finalizada")

    def _apply_plan_result_states(self) -> None:
        plan = self._plan_view
        if plan is None:
            return
        for operation in getattr(plan, "operations", ()) or ():
            operation_id = str(getattr(operation, "operation_id", "") or "")
            text = self._plan_result_states.get(operation_id)
            if text is None:
                text = self._plan_result_identities.get(
                    self._plan_operation_identity(operation)
                )
            if not text:
                continue
            row = self._plan_items.get(operation_id)
            if row is not None:
                row.setData(text, CONTEXT_STATE_ROLE)

    def _render_plan_items(self, plan) -> None:
        self.list.clear()
        blocker = QSignalBlocker(self.list)
        self._plan_items.clear()
        for operation in getattr(plan, "operations", ()) or ():
            path = str(operation.relative_path)
            item = HomeFileItem(path)
            item.setData(path, FILE_NAME_ROLE)
            item.setData("PLAN", SYNC_MODE_ROLE)
            item.setData(self._sync_action(operation.kind), CONTEXT_ACTION_ROLE)
            item.setData(self._plan_state(operation), CONTEXT_STATE_ROLE)
            item.setData(
                "; ".join(operation.blockers or ()), CONTEXT_REASON_ROLE
            )
            item.setData(operation.operation_id, CONTEXT_ID_ROLE)
            self._apply_operation_color(item, path)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(
                Qt.Checked if operation.operation_id in self._plan_selected_ids
                else Qt.Unchecked
            )
            item.setToolTip(self._operation_tooltip(path, operation))
            self.list.addItem(item)
            self._plan_items[operation.operation_id] = item
        del blocker
        self._apply_plan_result_states()
        self._refresh_plan_controls()

    @staticmethod
    def _plan_state(operation) -> str:
        auth = str(getattr(operation, "authorization_state", ""))
        if getattr(operation, "blockers", ()):
            return _copy_text("Bloqueada")
        if auth == "AUTHORIZED":
            return _copy_text("Autorizada")
        if auth == "REJECTED":
            return _copy_text("Rechazada")
        if auth == "STALE":
            return _copy_text("Obsoleta")
        return _copy_text("Sin autorización")

    @staticmethod
    def _operation_tooltip(path: str, operation) -> str:
        lines = [path, str(operation.kind), str(operation.operation_id)]
        blockers = tuple(getattr(operation, "blockers", ()) or ())
        if blockers:
            lines.append("; ".join(str(item) for item in blockers))
        return "\n".join(lines)

    def _apply_operation_color(self, item: HomeFileItem, path: str) -> None:
        for classification in self._classifications:
            if str(getattr(classification, "path", "")) != str(path):
                continue
            color = self._classification_color(classification)
            if color:
                item.setForeground(QColor(color))
            return

    def plan_selected_ids(self) -> tuple[str, ...]:
        return tuple(
            operation_id for operation_id in self._plan_items
            if self._plan_items[operation_id].checkState() == Qt.Checked
        )

    def select_plan_authorizable(self) -> None:
        if self._home_mode != "PLAN" or self._plan_view is None:
            return
        blocker = QSignalBlocker(self.list)
        for operation in self._plan_view.operations:
            if (
                operation.authorization_state == "PENDING"
                and not tuple(operation.blockers or ())
                and str(operation.kind) in {"COPY_NEW", "REPLACE_MODIFIED"}
            ):
                item = self._plan_items.get(operation.operation_id)
                if item is not None:
                    item.setCheckState(Qt.Checked)
                    self._plan_selected_ids.add(operation.operation_id)
        del blocker
        self._refresh_plan_controls()

    def _plan_kind_ids(self, kind_value: str) -> set[str]:
        view = self._plan_view
        return {
            str(operation.operation_id)
            for operation in (getattr(view, "operations", ()) or ())
            if str(operation.kind) == kind_value
            and str(operation.operation_id) in self._plan_items
        }

    def _replace_plan_selection(self, operation_ids) -> None:
        """Única escritura de la selección de operaciones del plan."""
        if self._home_mode != "PLAN":
            return
        selected = set(operation_ids or ())
        blocker = QSignalBlocker(self.list)
        self._plan_selected_ids = selected
        for operation_id, item in self._plan_items.items():
            if item.flags() & Qt.ItemIsUserCheckable:
                item.setCheckState(
                    Qt.Checked if operation_id in selected else Qt.Unchecked
                )
        del blocker
        self._refresh_plan_controls()

    def set_plan_items_checked(self, checked: bool) -> None:
        if self._home_mode != "PLAN":
            return
        self._replace_plan_selection(
            self._plan_eligible_ids() if checked else set()
        )

    def _plan_eligible_ids(self) -> set[str]:
        return {
            operation_id
            for operation_id, item in self._plan_items.items()
            if item.flags() & Qt.ItemIsUserCheckable
        }

    def _update_plan_toggle_label(self) -> None:
        """El toggle se deriva de la selección real, sin estado propio."""
        if self._home_mode != "PLAN":
            return
        eligible = self._plan_eligible_ids()
        selected = set(self._plan_selected_ids)
        self.btn_select_all.setText(
            _home_text("Deseleccionar todo")
            if eligible and eligible <= selected
            else _home_text("Seleccionar todo")
        )

    def _refresh_plan_controls(self) -> None:
        if not hasattr(self, "plan_authorize_button"):
            return
        self._update_plan_toggle_label()
        # Disponibilidad independiente según los elementos elegibles reales.
        self.btn_select_indeterminate.setEnabled(
            bool(
                self._plan_kind_ids("COPY_NEW")
                or self._plan_kind_ids("INDETERMINATE")
            )
            and not self._plan_running
        )
        self.btn_select_exclude.setEnabled(
            bool(
                self._plan_kind_ids("UNDECIDED")
                or self._plan_kind_ids("EXCLUDE")
            )
            and not self._plan_running
        )
        if self._plan_running:
            self.plan_select_button.setEnabled(False)
            self.plan_authorize_button.setEnabled(False)
            self.plan_reject_button.setEnabled(False)
            self.plan_execute_button.setEnabled(False)
            self._refresh_selection_tool_state()
            return
        selected = set(self.plan_selected_ids())
        self._plan_selected_ids = selected
        view = self._plan_view
        operations = {
            operation.operation_id: operation
            for operation in (getattr(view, "operations", ()) or ())
        }
        compatible = [
            operation_id for operation_id in selected
            if operation_id in operations
            and operations[operation_id].authorization_state == "PENDING"
            and not tuple(operations[operation_id].blockers or ())
            and str(operations[operation_id].kind) in {
                "COPY_NEW", "REPLACE_MODIFIED", "INDETERMINATE", "EXCLUDE",
            }
        ]
        self.plan_select_button.setEnabled(bool(operations))
        self.plan_authorize_button.setEnabled(bool(compatible))
        self.plan_reject_button.setEnabled(
            any(
                operations[operation_id].authorization_state
                in ("PENDING", "AUTHORIZED")
                for operation_id in selected if operation_id in operations
            )
        )
        self.plan_execute_button.setEnabled(
            any(
                operation.authorization_state == "AUTHORIZED"
                for operation in (getattr(view, "operations", ()) or ())
            )
        )
        self.plan_exit_button.setEnabled(True)
        self._refresh_selection_tool_state()

    def set_plan_running(self, active: bool) -> None:
        self._plan_running = bool(active)
        self.plan_select_button.setEnabled(False if active else True)
        self.plan_authorize_button.setEnabled(False)
        self.plan_reject_button.setEnabled(False)
        self.plan_execute_button.setEnabled(False)
        self.plan_exit_button.setEnabled(True)
        self.plan_exit_button.setText(
            _copy_text("Cancelar ejecución") if active else _copy_text("Salir")
        )
        if active:
            self.mode_status_label.setText(_copy_text("Ejecución del plan en curso…"))
        else:
            self.mode_status_label.setText(_copy_text("Plan"))
        self._refresh_selection_tool_state()

    def set_plan_finished(self, result=None, message: str = "") -> None:
        if self._home_mode != "PLAN":
            return
        self._plan_running = False
        self.update_plan_results(result)
        self.plan_select_button.setEnabled(True)
        self.plan_authorize_button.setEnabled(False)
        self.plan_reject_button.setEnabled(False)
        self.plan_execute_button.setEnabled(False)
        self.plan_exit_button.setEnabled(True)
        self.plan_exit_button.setText(_copy_text("Salir"))
        self.mode_status_label.setText(
            message or _copy_text("Plan finalizado; puede salir del modo.")
        )
        self._refresh_selection_tool_state()

    def update_plan_results(self, result) -> None:
        if self._home_mode != "PLAN":
            return
        results = {
            str(item.get("operation_id", "")): item
            for item in getattr(result, "results", ()) or ()
            if hasattr(item, "get")
        }
        for operation_id, item in results.items():
            state = str(item.get("state", "") or "")
            kind = str(item.get("kind", "") or "")
            detail = str(item.get("detail", "") or "")
            if kind in ("INDETERMINATE", "EXCLUDE"):
                # Resultado real de pertenencia: aplicada, bloqueada,
                # obsoleta o fallida con su motivo.
                text = (
                    detail
                    if state == "SUCCEEDED" and detail
                    else (
                        f"{self._plan_result_text(state)}: {detail}"
                        if detail
                        else self._plan_result_text(state)
                    )
                )
            else:
                text = self._plan_result_text(state)
            self._plan_result_states[operation_id] = text
            operation = next(
                (
                    candidate
                    for candidate in getattr(
                        self._plan_view, "operations", ()
                    ) or ()
                    if str(getattr(candidate, "operation_id", "")) == operation_id
                ),
                None,
            )
            if operation is not None:
                self._plan_result_identities[
                    self._plan_operation_identity(operation)
                ] = text
            row = self._plan_items.get(operation_id)
            if row is not None:
                row.setData(text, CONTEXT_STATE_ROLE)
        self.list.viewport().update()

    def set_plan_cancelling(self) -> None:
        self._plan_running = True
        self.plan_select_button.setEnabled(False)
        self.plan_authorize_button.setEnabled(False)
        self.plan_reject_button.setEnabled(False)
        self.plan_execute_button.setEnabled(False)
        self.plan_exit_button.setEnabled(False)
        self.plan_exit_button.setText(_copy_text("Cancelando…"))
        self.mode_status_label.setText(
            _copy_text("Cancelación solicitada; esperando al motor…")
        )
        self._refresh_selection_tool_state()

    def set_plan_status(self, text: str) -> None:
        if self._home_mode == "PLAN" and text:
            self.mode_status_label.setText(text)

    # -- contextual sync mode -----------------------------------------
    def enter_sync_mode(self, proposal) -> None:
        if self._home_mode != "HOME":
            return
        current = self.list.currentItem()
        current_classification = self._classification_for_item(current)
        identity = self._classification_identity(current_classification)
        scroll = self.list.verticalScrollBar().value()
        self._sync_snapshot = (identity, scroll)
        self._home_mode = "SYNC"
        self._sync_running = False
        self._sync_proposal = proposal
        self.sync_mode_controls.setVisible(True)
        self.plan_mode_controls.setVisible(False)
        self._sync_items.clear()
        self.repository_selector.setEnabled(False)
        self.view_selector.setEnabled(False)
        self.btn_sync.setEnabled(False)
        self.btn_plan_operations.setEnabled(False)
        self._refresh_selection_tools_visibility()
        self._refresh_selection_tool_state()
        self.checkable_delegate.set_context_mode("SYNC")
        self._render_sync_items(proposal)
        self.mode_action_bar.setVisible(True)
        self.mode_status_label.setText(
            _copy_text("Sync"),
            _copy_text(
                "Revisión de sincronización: seleccione Autorizar para "
                "ejecutar las operaciones elegibles."
            ),
        )
        self.sync_authorize_button.setEnabled(proposal.batch_count > 0)
        self.sync_exit_button.setEnabled(True)
        self.sync_authorize_button.setVisible(True)
        self.sync_exit_button.setText(_copy_text("Salir"))
        self._refresh_selection_tool_state()

    def exit_sync_mode(self) -> None:
        if self._home_mode != "SYNC":
            return
        identity, scroll = self._sync_snapshot or (None, 0)
        self._home_mode = "HOME"
        self._sync_running = False
        self._sync_proposal = None
        self._sync_items.clear()
        self.checkable_delegate.set_context_mode("")
        self._render_classifications()
        self.repository_selector.setEnabled(True)
        self.view_selector.setEnabled(True)
        self.mode_action_bar.setVisible(False)
        self.sync_mode_controls.setVisible(True)
        self.plan_mode_controls.setVisible(False)
        self.sync_authorize_button.setEnabled(False)
        self.sync_exit_button.setEnabled(True)
        self.btn_sync.setEnabled(True)
        self.btn_plan_operations.setEnabled(True)
        self._refresh_selection_tools_visibility()
        self._refresh_selection_tool_state()
        self._sync_snapshot = None
        if identity is not None:
            for index in range(self.list.count()):
                item = self.list.item(index)
                classification = self._classification_for_item(item)
                if self._classification_identity(classification) == identity:
                    self.list.setCurrentItem(item)
                    break
        self.list.verticalScrollBar().setValue(int(scroll or 0))

    def set_sync_running(self, active: bool) -> None:
        active = bool(active)
        self._sync_running = active
        self.sync_authorize_button.setEnabled(False if active else (
            self._sync_proposal is not None
            and self._sync_proposal.batch_count > 0
        ))
        self.sync_exit_button.setEnabled(True)
        self.sync_exit_button.setText(
            _copy_text("Cancelar ejecución") if active else _copy_text("Salir")
        )
        if active:
            self.mode_status_label.setText(
                _copy_text("Sincronización en ejecución…")
            )
        elif self._sync_proposal is not None:
            self.mode_status_label.setText(
                _copy_text("Sincronización finalizada; puede salir del modo.")
            )
        self._refresh_selection_tool_state()

    def set_sync_cancelling(self) -> None:
        self._sync_running = True
        self.sync_authorize_button.setEnabled(False)
        self.sync_exit_button.setEnabled(False)
        self.sync_exit_button.setText(_copy_text("Cancelando…"))
        self.mode_status_label.setText(
            _copy_text("Cancelación solicitada; esperando al motor…")
        )
        self._refresh_selection_tool_state()

    def update_sync_results(self, result) -> None:
        if self._home_mode != "SYNC":
            return
        results = {
            str(item.get("operation_id", "")): item
            for item in getattr(result, "results", ()) or ()
            if hasattr(item, "get")
        }
        for operation_id, item in results.items():
            row = self._sync_items.get(operation_id)
            if row is None:
                continue
            state = str(item.get("state", "") or "")
            if state == "SUCCEEDED":
                text = _copy_text("Publicada")
            elif state == "BLOCKED":
                text = _copy_text("Bloqueada")
            elif state == "CANCELLED":
                text = _copy_text("Cancelada")
            elif state == "STALE":
                text = _copy_text("Obsoleta")
            elif state.startswith("FAILED"):
                text = _copy_text("Fallida")
            else:
                text = state or _copy_text("Finalizada")
            row.setData(text, CONTEXT_STATE_ROLE)
        self.list.viewport().update()

    def set_sync_status(self, text: str) -> None:
        if self._home_mode == "SYNC" and text:
            self.mode_status_label.setText(text)

    def set_sync_finished(self, result=None, message: str = "") -> None:
        if self._home_mode != "SYNC":
            return
        self._sync_running = False
        self.update_sync_results(result)
        self.sync_authorize_button.setEnabled(False)
        self.sync_exit_button.setEnabled(True)
        self.sync_exit_button.setText(_copy_text("Salir"))
        self.mode_status_label.setText(
            message or _copy_text("Sincronización finalizada; puede salir del modo.")
        )
        self._refresh_selection_tool_state()

    def _render_sync_items(self, proposal) -> None:
        self.list.clear()
        blocker = QSignalBlocker(self.list)
        for entry in proposal.entries:
            path = str(entry.relative_path)
            item = HomeFileItem(path)
            item.setData(path, FILE_NAME_ROLE)
            item.setData("SYNC", SYNC_MODE_ROLE)
            item.setData(self._sync_action(entry.kind), CONTEXT_ACTION_ROLE)
            item.setData(self._sync_state(entry), CONTEXT_STATE_ROLE)
            item.setData("; ".join(entry.blockers), CONTEXT_REASON_ROLE)
            item.setData(entry.operation_id, CONTEXT_ID_ROLE)
            self._apply_operation_color(item, path)
            # Sincronizar reviews one batch; individual selection belongs
            # to Planificar operaciones.
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
            item.setToolTip(self._sync_tooltip(path, entry))
            self.list.addItem(item)
            if entry.operation_id:
                self._sync_items[entry.operation_id] = item
        for exclusion in proposal.exclusions:
            path = str(exclusion.relative_path)
            item = HomeFileItem(path)
            item.setData(path, FILE_NAME_ROLE)
            item.setData("SYNC", SYNC_MODE_ROLE)
            item.setData("—", CONTEXT_ACTION_ROLE)
            item.setData(_copy_text("Excluida"), CONTEXT_STATE_ROLE)
            item.setData(str(exclusion.reason), CONTEXT_REASON_ROLE)
            self._apply_operation_color(item, path)
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
            item.setToolTip(f"{path}\n{exclusion.reason}")
            self.list.addItem(item)
        for blocker_text in proposal.plan_blockers:
            item = HomeFileItem(_copy_text("Plan"))
            item.setData("SYNC", SYNC_MODE_ROLE)
            item.setData("—", CONTEXT_ACTION_ROLE)
            item.setData(_copy_text("Bloqueada"), CONTEXT_STATE_ROLE)
            item.setData(str(blocker_text), CONTEXT_REASON_ROLE)
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
            item.setToolTip(str(blocker_text))
            self.list.addItem(item)
        del blocker

    @staticmethod
    def _sync_action(kind: str) -> str:
        return {
            "COPY_NEW": _copy_text("Copiar"),
            "REPLACE_MODIFIED": _copy_text("Actualizar"),
            "INCORPORATE_NEW": _copy_text("Incorporar"),
            "DELETE": _copy_text("Eliminar"),
            "INDETERMINATE": _copy_text("Indeterminar"),
            "EXCLUDE": _copy_text("Excluir"),
            "UNDECIDED": _copy_text("Pendiente"),
        }.get(str(kind), _copy_text("Operación"))

    @staticmethod
    def _sync_state(entry) -> str:
        if entry.blockers:
            return _copy_text("Bloqueada")
        if entry.execution_class == "SAFE":
            return _copy_text("Listo")
        if entry.execution_class == "REQUIRES_AUTHORIZATION":
            # La autorización se representa con el botón inferior; la
            # etiqueta individual era redundante.
            return ""
        return _copy_text("No elegible")

    @staticmethod
    def _sync_tooltip(path: str, entry) -> str:
        reason = "; ".join(entry.blockers)
        return path + (f"\n{reason}" if reason else "")

    def _refresh_current_view(self) -> None:
        if self._analysis is not None:
            self.update_from_analysis(self._analysis, self._ops_cache)
        else:
            self.update_from(self._rows, self._ops_cache)

    def _on_repository_changed(self, _index: int) -> None:
        # El panel puede usarse sin la ventana principal: refresca su propia
        # vista antes de notificar el cambio de referencia.
        self._refresh_current_view()
        reference_id = self.repository_selector.currentData()
        if reference_id:
            self.reference_changed.emit(str(reference_id))

    def _on_view_changed(self, _index: int) -> None:
        self._render_classifications()

    def set_location_roots(self, dev_root: str, repo_roots: dict[str, str]) -> None:
        self.dev_root = dev_root
        self.repo_roots = dict(repo_roots)

    def set_engine_admin_counts(
        self, excluded: int | None, indeterminate: int | None
    ) -> None:
        """Use administrative E_R and I_R/X_R views for two Home counters.

        ``None`` means the administrative data could not be determined and
        the metric is shown as unknown instead of a misleading zero.
        """
        self._admin_count_override = (excluded, indeterminate)
        self._refresh_counter_values()

    def clear_engine_admin_counts(self) -> None:
        if self._admin_count_override is None:
            return
        self._admin_count_override = None
        self._refresh_counter_values()

    def _layout_copy_counters(self, engine_mode: bool | None = None) -> None:
        if engine_mode is None:
            engine_mode = self._engine_copy_mode
        for layout in (self._copy_left_layout, self._copy_right_layout):
            while layout.count():
                layout.takeAt(0)
        if engine_mode:
            left_keys = ("contenido", "permisos")
            right_keys = ("atributos", "autorizacion")
        else:
            left_keys = ("contenido", "permisos", "atributos")
            right_keys = ("autorizacion", "bloqueados")
        for key in left_keys:
            self._copy_left_layout.addWidget(self.copy_counters[key])
        for key in right_keys:
            self._copy_right_layout.addWidget(self.copy_counters[key])

    def _copy_integrity_value(self, link: str) -> None:
        prefix = "copy-sha256:"
        if not link.startswith(prefix):
            return
        value = link[len(prefix):]
        if not value:
            return
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(value)

    def set_engine_copy_mode(self, enabled: bool) -> None:
        """Separate legacy selection/copy controls from engine operations."""
        enabled = bool(enabled)
        if enabled == self._engine_copy_mode:
            return
        self._engine_copy_mode = enabled
        self.btn_safe.setVisible(not enabled)
        self.btn_execute.setVisible(not enabled)
        self.btn_sync.setVisible(enabled)
        self.btn_plan_operations.setVisible(enabled)
        labels = (
            ENGINE_COPY_COUNTER_LABELS if enabled
            else LEGACY_COPY_COUNTER_LABELS
        )
        for key, label in labels.items():
            self.copy_counters[key].set_label(_home_text(label))
        self._layout_copy_counters(enabled)
        self.copy_counters["bloqueados"].setVisible(not enabled)
        if enabled:
            self.copy_counters["contenido"].setToolTip(
                _home_text("Archivos marcados en la Reference activa")
            )
            for key in ("permisos", "atributos", "autorizacion"):
                self.copy_counters[key].setToolTip(
                    _home_text("Clasificación del último plan preparado")
                )
        else:
            for metric in self.copy_counters.values():
                metric.setToolTip("")
        self._refresh_selection_and_status()

    def set_engine_copy_counts(
        self,
        selected: int | None,
        safe: int | None,
        authorization: int | None,
        blocked: int | None,
    ) -> None:
        if not self._engine_copy_mode:
            return
        values = {
            "contenido": selected,
            "permisos": safe,
            "atributos": authorization,
            "autorizacion": blocked,
        }
        for key, value in values.items():
            self.copy_counters[key].set_value(
                "—" if value is None else int(value)
            )

    # -- archivos nuevos pendientes de asignación ----------------------
    def set_legacy_actions_enabled(self, enabled: bool) -> None:
        self.legacy_actions_enabled = bool(enabled)

    def set_incorporate_enabled(self, enabled: bool) -> None:
        self.incorporate_enabled = bool(enabled)

    def set_assignment_targets(self, targets) -> None:
        """Referencias activas del perfil, siempre obtenidas dinámicamente."""
        self._assignment_targets = [
            (str(source_id), str(name)) for source_id, name in targets
        ]

    def set_pending_assignments(self, entries) -> None:
        self._assign_buttons.clear()
        self._assign_combos.clear()
        while self.assign_rows_layout.count():
            item = self.assign_rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        entries = list(entries or ())
        self.assign_title.setText(
            _home_text("Archivos nuevos pendientes de asignación (%1)").replace(
                "%1", str(len(entries))
            )
        )
        if not entries:
            self._set_assign_box_visible(False)
            return
        from gipler.gui.theme import load_preference, semantic

        color = semantic(load_preference(), "new_in_dev")
        for entry in entries:
            path = entry.path
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 2, 0, 2)
            row_layout.setSpacing(6)
            button = QPushButton("+")
            button.setFixedSize(22, 22)
            button.setFlat(True)
            button.setToolTip(_home_text("Asignar a"))
            button.setAccessibleName(_home_text("Asignar %1 a una referencia").replace("%1", path))
            button.setObjectName("assignPlusButton")
            button.clicked.connect(
                lambda _checked=False, p=path, b=button: self._open_assign_menu(
                    p, b
                )
            )
            name = QLabel(path)
            name.setStyleSheet(f"color: {color};")
            name.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row_layout.addWidget(button)
            row_layout.addWidget(name, 1)
            self.assign_rows_layout.addWidget(row)
            self._assign_buttons[path] = button
        self._set_assign_box_visible(True)

    def build_assign_menu(self, path: str) -> QMenu:
        menu = QMenu(self)
        header = menu.addAction(_home_text("Asignar a"))
        header.setEnabled(False)
        menu.addSeparator()
        if not self._assignment_targets:
            empty = menu.addAction(_home_text("Sin referencias activas"))
            empty.setEnabled(False)
        else:
            for source_id, source_name in self._assignment_targets:
                action = menu.addAction(source_name)
                action.setData(source_id)
                action.triggered.connect(
                    lambda _checked=False, p=path, s=source_id: self.assign_path(
                        p, s
                    )
                )
        return menu

    def _open_assign_menu(self, path: str, button: QPushButton) -> None:
        menu = self.build_assign_menu(path)
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))

    def assign_path(self, path: str, source_id: str) -> None:
        if not source_id:
            return
        self.assign_requested.emit(path, str(source_id))

    def pending_paths(self) -> list[str]:
        return list(self._assign_buttons)

    def _assignment_selected(self, path: str, combo: QComboBox) -> None:
        source_id = combo.currentData() or ""
        if not source_id:
            return
        blocker = QSignalBlocker(combo)
        combo.setCurrentIndex(0)
        del blocker
        self.assign_requested.emit(path, str(source_id))

    def set_destinations(
        self, destinations: list[tuple[str, str]], selected: str | None = None
    ) -> None:
        self._destination_names = {
            str(destination_id): str(label)
            for destination_id, label in destinations
        }
        self.repository_selector.blockSignals(True)
        self.repository_selector.clear()
        for destination_id, label in destinations:
            self.repository_selector.addItem(label, destination_id)
        index = self.repository_selector.findData(selected)
        if index < 0 and self.repository_selector.count():
            index = 0
        self.repository_selector.setCurrentIndex(index)
        self.repository_selector.blockSignals(False)
        self._refresh_current_view()

    def _open_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        menu = self.context_menu_for(item)
        if menu is None:
            return
        self.list.setCurrentItem(item)
        menu.exec(self.list.viewport().mapToGlobal(pos))

    def context_menu_for(self, item: HomeFileItem | None) -> QMenu | None:
        if self._home_mode == "PLAN" and item is not None:
            return self._plan_context_menu(item)
        row = self._row_for_item(item)
        classification = self._classification_for_item(item)
        if row is None and classification is None:
            return None
        menu = QMenu(self)
        if row is not None and self.legacy_actions_enabled:
            copy_action = menu.addAction(
                _home_text("Copiar a %1").replace(
                    "%1", self._destination_name(row.destination)
                )
            )
            copy_action.setEnabled(selection_key_for(row) is not None)
            copy_action.triggered.connect(lambda: self.copy_requested.emit(row))
        select_action = menu.addAction(_home_text("Seleccionar"))
        select_action.triggered.connect(lambda: self.list.setCurrentItem(item))
        open_action = menu.addAction(_home_text("Abrir en explorador"))
        target = row if row is not None else classification
        open_action.triggered.connect(
            lambda: self.explorer_requested.emit(target)
        )
        if (
            self.incorporate_enabled
            and row is not None
            and getattr(row, "axis_a", "") == "missing_in_dev"
        ):
            incorporate = menu.addAction(_home_text("Incorporar a Master…"))
            incorporate.triggered.connect(
                lambda: self.incorporate_requested.emit(row)
            )
        if not self.legacy_actions_enabled:
            # Dominios separados: lo exclusivo del maestro no se excluye (E_R);
            # se marca como indeterminado (I_M). Lo compartido no ofrece una
            # exclusión ambigua que oculte ambos dominios.
            origin = entry_origin(row)
            if origin == "master":
                indeterminate_action = menu.addAction(
                    _home_text("Marcar como indeterminado")
                )
                indeterminate_action.triggered.connect(
                    lambda: self.indeterminate_requested.emit(target)
                )
            elif origin == "reference":
                exclude_action = menu.addAction(_home_text("Excluir"))
                exclude_action.triggered.connect(
                    lambda: self.exclude_requested.emit(target)
                )
        else:
            exclude_action = menu.addAction(_home_text("Excluir"))
            exclude_action.triggered.connect(
                lambda: self.exclude_requested.emit(target)
            )
        if row is not None and self.legacy_actions_enabled:
            menu.addSeparator()
            if self._discard_candidate(row):
                discard_action = menu.addAction(_home_text("Descartar cambios de Git…"))
                discard_action.triggered.connect(
                    lambda: self.discard_requested.emit(row)
                )
            delete_action = menu.addAction(_home_text("Eliminar…"))
            delete_action.triggered.connect(
                lambda: self.delete_requested.emit(row)
            )
        return menu

    def _plan_context_menu(self, item: HomeFileItem) -> QMenu:
        operation_id = str(item.data(CONTEXT_ID_ROLE) or "")
        operation = next(
            (
                candidate for candidate in (getattr(self._plan_view, "operations", ()) or ())
                if candidate.operation_id == operation_id
            ),
            None,
        )
        menu = QMenu(self)
        if operation is None:
            return menu
        authorize = menu.addAction(_copy_text("Autorizar"))
        authorize.setEnabled(
            operation.authorization_state == "PENDING"
            and not tuple(operation.blockers or ())
            and str(operation.kind) in {"COPY_NEW", "REPLACE_MODIFIED"}
        )
        authorize.triggered.connect(
            lambda _checked=False: self.plan_authorize_operation_requested.emit(
                operation_id
            )
        )
        reject = menu.addAction(_copy_text("Rechazar"))
        reject.setEnabled(
            operation.authorization_state in ("PENDING", "AUTHORIZED")
        )
        reject.triggered.connect(
            lambda _checked=False: self.plan_reject_operation_requested.emit(
                operation_id
            )
        )
        return menu

    def _destination_name(self, destination_id: str) -> str:
        root = self.repo_roots.get(destination_id, "")
        if root:
            name = os.path.basename(os.path.normpath(root))
            if name:
                return name
        return self._destination_names.get(destination_id, destination_id)

    @staticmethod
    def _discard_candidate(row) -> bool:
        statuses = set(getattr(row, "git_statuses", ()) or ())
        return bool(
            row.axis_b == "tracked_modified"
            or getattr(row, "git_change", "")
            or getattr(row, "git_stage", "")
            or statuses & {"modified_unstaged", "staged"}
        )

    def _copy_counter_color(self, key: str) -> str:
        from gipler.gui import theme

        if key in ("autorizacion", "bloqueados"):
            preference = theme.load_preference()
            return "#C0504D" if preference == "oscuro" else "#B42318"
        return ""

    def _copy_blocked_count(self, destination: str | None) -> int:
        if self._copy_report is None:
            return 0
        return sum(
            1
            for group_id in ("conflicts", "blocked")
            for item in self._copy_report.groups.get(group_id, ())
            if item.destination == destination
        )

    def _refresh_copy_counters(self, selected_keys) -> None:
        if self._engine_copy_mode:
            return
        selected = set(selected_keys or ())
        report = self._copy_report
        if report is None:
            counts = {
                "contenido": 0,
                "permisos": 0,
                "atributos": 0,
                "autorizacion": 0,
                "bloqueados": 0,
            }
        else:
            counts = {
                "contenido": len(selected & report.safe_keys),
                "permisos": len(selected & report.permission_keys),
                "atributos": len(selected & getattr(report, "attribute_keys", frozenset())),
                "autorizacion": len(selected & report.warning_keys),
                "bloqueados": len(
                    selected & (report.conflict_keys | report.blocked_keys)
                ),
            }
        for key, metric in self.copy_counters.items():
            metric.set_value(counts[key])
            metric.set_color(self._copy_counter_color(key))
        self.copy_empty_label.setVisible(True)

    def _refresh_selection_and_status(self) -> None:
        self._refresh_copy_counters(self._selected_copy_keys)
        self._update_execute_label(self._ops_cache)
        self._refresh_selection_tool_state()

    def visible_selectable_keys(self) -> set[tuple[str, str]]:
        source_id = str(self.repository_selector.currentData() or "")
        keys: set[tuple[str, str]] = set()
        for index in range(self.list.count()):
            item = self.list.item(index)
            row = self._row_for_item(item)
            if row is None:
                continue
            key = selection_key_for(row)
            if key is None or key not in self._eligible_copy_keys:
                continue
            if source_id and key[0] != source_id:
                continue
            classification = self._classification_for_item(item)
            if (
                classification is not None
                and str(getattr(classification, "kind", "")).casefold()
                in ("dir", "directory")
            ):
                continue
            keys.add(key)
        return keys

    def _refresh_selection_tool_state(self) -> None:
        if not hasattr(self, "btn_select_all"):
            return
        running = (
            (self._home_mode == "SYNC" and self._sync_running)
            or (self._home_mode == "PLAN" and self._plan_running)
        )
        if running:
            self.btn_select_all.setEnabled(False)
            self.btn_deselect_all.setEnabled(False)
            return
        if self._home_mode == "SYNC":
            self.btn_select_all.setEnabled(False)
            self.btn_deselect_all.setEnabled(False)
            return
        if self._home_mode == "PLAN":
            self.btn_select_all.setEnabled(self.list.count() > 0)
            self.btn_deselect_all.setEnabled(
                any(
                    self.list.item(i).checkState() == Qt.Checked
                    for i in range(self.list.count())
                )
            )
            return
        visible = self.visible_selectable_keys()
        self.btn_select_all.setEnabled(bool(visible))
        self.btn_deselect_all.setEnabled(
            bool(visible & set(self._selected_copy_keys))
        )

    def set_copy_report(self, report) -> None:
        self._copy_report = report
        if self._analysis is not None:
            self._refresh_current_view()
        else:
            self._refresh_counter_values()
        self._refresh_selection_and_status()

    def _update_execute_label(self, ops_cache: list | None = None) -> None:
        if self.btn_execute is None:
            return
        selected = set(self._selected_copy_keys)
        if self._copy_report is not None:
            n_exec = len(selected & self._copy_report.executable_keys)
        else:
            n_exec = sum(
                1
                for operation in (ops_cache or [])
                if getattr(operation, "status", None) == "copiable"
            )
        self.btn_execute.setText(
            _home_text("Ejecutar copia (%1)").replace("%1", str(n_exec))
        )
        self.btn_execute.setEnabled(
            bool(selected)
            and not self._execution_locked
            and not getattr(self.window(), "is_executing", False)
        )

    def set_execution_locked(self, locked: bool) -> None:
        self._execution_locked = bool(locked)
        self._update_execute_label(self._ops_cache)

    def _on_item_double(self, item: HomeFileItem) -> None:
        row = self._row_for_item(item)
        if row is not None:
            self.open_requested.emit(row)