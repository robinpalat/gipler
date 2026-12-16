"""Ventana principal (Fases 1-5 spec GUI QT 1.0 + rediseño de usabilidad).

Distribución:
- Barra superior: navegación, actualización, espacio de trabajo y configuración.
- Barra contextual con vista, filtros, búsqueda y estado operativo.
- Zona principal dominante: Dev | Repositorio | Inspector (QSplitter).
- Barra inferior informativa.
"""

from __future__ import annotations

import logging
import os
import time

from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMainWindow,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QModelIndex, QTimer
from PySide6.QtGui import QAction, QActionGroup
from gipler.format_distribution import display_extension
from gipler.git_integration import GitError
from gipler.git_presentation import present_git_error
from gipler.gui.error_presentation import show_error, show_git_presentation, show_warning
from gipler.gui.activity import ActivityDots
from gipler.gui.comparison_view import ComparisonPanel
from gipler.gui.filter_combo import FilterComboBox
from gipler.gui.file_area import PAGE_CONTENT_MARGINS
from gipler.gui.identity import application_icon, apply_window_icon
from gipler.gui.navbutton import PageSelector
from gipler.gui.models.format_model import FormatExtensionModel, split_distribution
from gipler.selection import (
    make_selection_key,
    selection_key_for,
    selection_keys_for_path,
)
from gipler.gui.roles import MASTER, NO_REFERENCE, REFERENCE
from gipler.gui.summary_panel import SummaryPanel
from gipler.gui.status_bar import PaddedStatusBar, PanelFooter
from gipler.gui.post_execution_refresh import PostExecutionRefreshCoordinator
from gipler.gui.scope_initialization import ReferenceScopeInitializer
from gipler_engine.domain.membership.evaluator import covers_path
from gipler_engine.contracts.commands import SetOperationAction
from gipler_engine.domain.operations.plan import OperationKind
from gipler_engine.domain.shared.paths import normalize_relative_path
from gipler.gui.styles import (
    TOOLBAR_COMBO_WIDTH,
    make_context_icon_button,
    make_context_label,
    make_label_control_pair,
)
from gipler.gui.models.comparison_tree import ComparisonTreeModel
from gipler.gui.models.filter_model import FilterModel, visible_file_count
from gipler.gui.psr_perspective import (
    PERSPECTIVE_ACTUAL,
    PERSPECTIVE_LABELS,
    PERSPECTIVE_PSR_MASTER,
    PERSPECTIVE_PSR_REFERENCE,
    PSR_AXIS_A_LABELS,
    perspective_available,
    perspective_context_text,
    perspective_titles,
    perspective_unavailable_message,
    relation_for,
    rows_from_psr_relation,
)
from gipler_engine.contracts.queries import (
    PsrComparisonQuery,
    ReferenceSnapshotQuery,
)
from gipler_engine.contracts.results import (
    AcceptanceState,
    Freshness,
    ItemResultStatus,
    ShutdownReport,
    SnapshotState,
    TaskState,
    Validity,
)

AXIS_A = (
    "todos",
    "new_in_dev",
    "modified_in_dev",
    "identical",
    "missing_in_dev",
    "not_comparable",
    "diferencias",
    "excluidos",
    "indeterminados",
    "git",
    "formatos",
)
AXIS_A_LABELS = {
    "todos": "Todos",
    "new_in_dev": "Nuevo en maestro",
    "modified_in_dev": "Modificado en maestro",
    "identical": "Idéntico",
    "missing_in_dev": "Faltante en maestro",
    "not_comparable": "No comparable",
    "diferencias": "Diferencias",
    "excluidos": "Excluidos",
    "indeterminados": "Indeterminados",
    "git": "Git",
    "formatos": "Formatos",
}
AXIS_B = (
    "todos",
    "archivos",
    "directorios",
    "enlaces",
    "permisos",
    "incidencias",
)
AXIS_B_LABELS = {
    "todos": "Todos",
    "archivos": "Archivos",
    "directorios": "Directorios",
    "enlaces": "Enlaces simbólicos",
    "permisos": "Con diferencias de permisos",
    "incidencias": "Con incidencias",
}
_PERMISSION_FILTER_VIEWS = frozenset({
    "todos", "modified_in_dev", "identical", "not_comparable", "diferencias",
})
GIT_AXIS_B = (
    "todos",
    "pendientes",
    "unstaged_changes",
    "modified_unstaged",
    "staged",
    "untracked",
    "ignored",
    "conflicts",
    "tracked_clean",
)
GIT_AXIS_B_LABELS = {
    "todos": "Todos los estados",
    "pendientes": "Pendientes",
    "unstaged_changes": "Cambios sin preparar",
    "modified_unstaged": "Modificados sin preparar",
    "staged": "Preparados",
    "untracked": "Sin seguimiento",
    "ignored": "Ignorados",
    "conflicts": "Conflictos",
    "tracked_clean": "Tracked sin cambios",
}

def _nav_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Navigation", source, None, n)


def _admin_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Admin", source, None, n)


def _profile_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Profile", source, None, n)


def _workspace_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Workspace", source, None, n)


def _compare_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Compare", source)


def _git_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Git", source, None, n)


def _home_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Home", source, None, n)


def _copy_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Copy", source, None, n)


def _tree_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.TreeOperations", source, None, n)

CONFLICT_COMMIT_BLOCK = (
    "Commit bloqueado: hay conflictos sin resolver. Resuelva los conflictos "
    "y prepare los archivos explícitamente antes de confirmar."
)


class ProfileSwitchDialog(QDialog):
    """Diálogo sencillo para seleccionar y abrir otro perfil existente."""

    def __init__(self, window: "GiplerWindow"):
        super().__init__(window)
        self.window = window
        self.profile_id: str | None = None
        self.setWindowTitle(_workspace_text("Cambiar espacio de trabajo"))
        apply_window_icon(self)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.addWidget(
            QLabel(_workspace_text("Seleccione el espacio de trabajo que desea abrir."))
        )
        self.profiles = QListWidget()
        self.profiles.setAccessibleName(_workspace_text("Espacios de trabajo disponibles"))
        layout.addWidget(self.profiles, 1)
        self.active_label = QLabel("")
        self.active_label.setObjectName("contextLabel")
        layout.addWidget(self.active_label)
        buttons = QHBoxLayout()
        self.open_button = QPushButton(_workspace_text("Abrir"))
        cancel_button = QPushButton("Cancelar")
        buttons.addWidget(self.open_button)
        buttons.addWidget(cancel_button)
        layout.addLayout(buttons)
        self.open_button.clicked.connect(self._open)
        cancel_button.clicked.connect(self.reject)
        self.profiles.itemDoubleClicked.connect(lambda _item: self._open())
        self._refresh()

    def _refresh(self) -> None:
        from gipler.profile import list_profiles

        self.profiles.clear()
        active_id = self.window.profile.id if self.window.profile else None
        active_name = self.window.profile.name if self.window.profile else None
        for profile in list_profiles():
            label = (
                f"{profile.name} (activo)"
                if profile.id == active_id
                else profile.name
            )
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, profile.id)
            if profile.id == active_id:
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            self.profiles.addItem(item)
        self.active_label.setText(
            f"Espacio de trabajo activo: {active_name}"
            if active_name
            else "Espacio de trabajo activo: ninguno"
        )
        if self.profiles.count():
            self.profiles.setCurrentRow(0)

    def _open(self) -> None:
        item = self.profiles.currentItem()
        if item is None:
            return
        profile_id = item.data(Qt.UserRole)
        active_id = self.window.profile.id if self.window.profile else None
        if profile_id == active_id:
            self.reject()
            return
        self.profile_id = profile_id
        self.accept()


class ProfileAdminDialog(QDialog):
    """Configuración del espacio de trabajo activo."""

    def __init__(self, window: "GiplerWindow"):
        super().__init__(window)
        self.window = window
        self.profile = window.profile
        self.setWindowTitle(f"Espacio de trabajo — {self.profile.name}")
        apply_window_icon(self)
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self._apply_section_style()

        perfil_section = self._section("Espacio de trabajo")
        self.name_label = QLabel(self.profile.name)
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        perfil_section.layout().addWidget(self.name_label)
        rename_button = QPushButton(_workspace_text("Renombrar…"))
        rename_button.clicked.connect(self._rename)
        perfil_section.layout().addWidget(rename_button, 0, Qt.AlignLeft)
        layout.addWidget(perfil_section)

        work_section = self._section("Directorio maestro")
        self.work_label = QLabel(self.profile.work_dir)
        self.work_label.setWordWrap(True)
        self.work_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        work_section.layout().addWidget(self.work_label)
        change_button = QPushButton(_workspace_text("Cambiar…"))
        change_button.clicked.connect(self._change_work_dir)
        work_section.layout().addWidget(change_button, 0, Qt.AlignLeft)
        layout.addWidget(work_section)

        refs_section = self._section("Directorios de referencia")
        self.refs_list = QListWidget()
        self.refs_list.setAccessibleName(_workspace_text("Referencias configuradas"))
        refs_section.layout().addWidget(self.refs_list, 1)
        refs_buttons = QHBoxLayout()
        add_button = QPushButton(_workspace_text("Agregar…"))
        manage_button = QPushButton(_workspace_text("Administrar…"))
        add_button.clicked.connect(self._add_source)
        manage_button.clicked.connect(self._manage_sources)
        refs_buttons.addWidget(add_button)
        refs_buttons.addWidget(manage_button)
        refs_buttons.addStretch(1)
        refs_section.layout().addLayout(refs_buttons)
        layout.addWidget(refs_section, 1)

        close_button = QPushButton("Cerrar")
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button, 0, Qt.AlignRight)

        self._refresh()

    def _apply_section_style(self) -> None:
        from gipler.gui.theme import PALETTES, load_preference

        p = PALETTES.get(load_preference(), PALETTES["oscuro"])
        self.setStyleSheet(
            f"QFrame#adminSection {{ background: {p['panel2']}; "
            f"border: 1px solid {p['borde']}; border-radius: 10px; }}"
        )

    def _section(self, title: str) -> QFrame:
        section = QFrame()
        section.setObjectName("adminSection")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(12, 10, 12, 10)
        section_layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("sectionTitle")
        section_layout.addWidget(title_label)
        return section

    def _refresh(self) -> None:
        self.profile = self.window.profile
        self.name_label.setText(self.profile.name)
        self.work_label.setText(self.profile.work_dir)
        self._refill_refs()

    def _refill_refs(self) -> None:
        self.refs_list.clear()
        for source in sorted(self.window.profile.sources, key=lambda item: item.order):
            label = source.name if source.enabled else f"{source.name} (desactivada)"
            label += self.window._reference_scope_suffix(source.id)
            if source.kind == "reference_directory":
                label += (
                    f" — línea de base: {source.baseline.established_at}"
                    if source.baseline is not None
                    else " — sin línea de base"
                )
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, source.id)
            self.refs_list.addItem(item)

    def _rename(self) -> None:
        self.window._rename_active_profile()
        self._refresh()

    def _change_work_dir(self) -> None:
        self.window._change_profile_work_dir()
        self._refresh()

    def _add_source(self) -> None:
        source_id = self.window._configure_source(self, None)
        if source_id is None:
            return
        self._save_and_refresh()

    def _manage_sources(self) -> None:
        self.window._manage_sources()
        self._refresh()

    def _save_and_refresh(self) -> None:
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import ProfileError, load_profile, save_profile

        try:
            save_profile(self.window.profile)
        except (ProfileError, OSError) as exc:
            self.window.profile = load_profile(self.window.profile.id)
            show_error(self, "No se pudo guardar", exc)
            return
        self._refresh()
        self.window.reanalyze()


class GiplerWindow(QMainWindow):
    def __init__(self, profile, parent=None, engine_facade=None,
                 engine_container=None, engine_startup_error: str = "",
                 defer_analysis: bool = False):
        super().__init__(parent)
        self.profile = profile
        self.engine_startup_error = str(engine_startup_error or "")
        self._engine_startup_notice = None
        self._engine_container = engine_container
        self.engine_facade = (
            engine_container.facade if engine_container is not None
            else engine_facade
        )
        self._workspace_adapter = None
        self._engine_workspace_revision = ""
        self._engine_autostart_suspended = False
        if engine_container is not None:
            from gipler.gui.workspace_context import WorkspaceContextAdapter
            self._workspace_adapter = WorkspaceContextAdapter(
                engine_container.facade, profile.id
            )
        self._engine_controller = None
        self._engine_busy = False
        self._analysis_activity_active = False
        self._activity_timer = QTimer(self)
        self._activity_timer.setInterval(120)
        self._activity_timer.timeout.connect(self._advance_analysis_activity)
        self._engine_result = None
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        self._engine_psr_requires_new_analysis = False
        self._engine_perspective = PERSPECTIVE_ACTUAL
        self._snapshot_acceptance_in_progress = False
        self._snapshot_acceptance_handle = None
        self._snapshot_acceptance_state = None
        self._snapshot_acceptance_target = None
        self._snapshot_acceptance_timer = QTimer(self)
        self._snapshot_acceptance_timer.setInterval(200)
        self._snapshot_acceptance_timer.timeout.connect(
            self._poll_snapshot_acceptance
        )
        self._pending_shutdown_containers = []
        self._shutdown_in_progress = False
        self._workspace_switch_active = False
        self._workspace_switch_generation = 0
        self._workspace_switch_thread = None
        self._workspace_switch_worker = None
        self._engine_operations_controller = None
        self._operation_plan_dialog = None
        self._sync_review_dialog = None
        self._sync_mode_active = False
        self._sync_mode_proposal = None
        self._sync_cancel_requested = False
        self._plan_mode_active = False
        self._plan_mode_view = None
        self._plan_cancel_requested = False
        self._preserve_operation_dialog = False
        self._post_execution_refresh = PostExecutionRefreshCoordinator(self)
        self._quick_sync_active = False
        self._quick_sync_context: dict | None = None
        self._engine_plan_indicators: dict[str, int] | None = None
        self._engine_plan_selection_keys: frozenset[tuple[str, str]] = frozenset()
        self._last_operation_message = ""
        self._engine_tree_controller = None
        self._tree_operation_dialog = None
        from gipler.profile_analysis import analyze_profile, placeholder_analysis

        self.profile_analysis = (
            placeholder_analysis(profile)
            if defer_analysis
            else analyze_profile(profile)
        )
        self.rows = [
            row
            for source_rows in self.profile_analysis.rows_by_source.values()
            for row in source_rows
        ]
        self.meta = {
            "dev": profile.work_dir,
            **{
                source.id: (
                    self.profile_analysis.comparison_roots.get(source.id)
                    or self.profile_analysis.destination_roots.get(source.id, "")
                )
                for source in profile.sources
            },
        }
        self.snapshot = self.profile_analysis.snapshot
        references = self._reference_sources()
        self._destination = references[0].id if references else NO_REFERENCE
        from gipler.gui.selection import SelectionController
        self.selection_ctrl = SelectionController()
        self._eligible_copy_keys: set[tuple[str, str]] | None = None
        self._engine_eligible_keys: set[tuple[str, str]] = set()
        self._engine_reverse_eligible_keys: set[tuple[str, str]] = set()
        self._copy_base_ops: list = []
        self._copy_report = None
        self._copy_snapshot_identity = None
        self._temp_cleanup_active = False
        self._temp_cleanup_thread = None
        self._temp_cleanup_worker = None
        self._temp_cleanup_directory = ""
        self.ops_cache: list = []
        # Identidad de la revisión: la autorización queda ligada al conjunto
        # exacto de operaciones revisado. Una revisión nueva la invalida.
        self._prepared_token: object | None = None
        self._authorized_token: object | None = None
        self.is_executing = False
        self._copy_thread = None
        self._copy_worker = None
        self._exclusion_migration_dialog = None
        self._settings_dialog = None
        self._profile_admin_pages: dict[str, QWidget] = {}
        self.git_bars = {}
        self._active_git_bar = None
        self._git_state_dirty = False
        self._view_mode = "todos"
        self._comparison_axis_b = "todos"
        self._format_filter = "todos"
        self._format_view_state = None
        self.format_left_model = None
        self.format_right_model = None
        self.git_tree_model = None
        self._git_files = {}
        self._git_filter = None
        self._git_commit_selection = set()
        self._git_bulk_update = False
        self._build_ui()
        self._build_models()
        self._sync_git_bars()
        self._apply_initial_theme()
        self._connect_sync()
        self._setup_engine_analysis()
        self.apply_filters()
        self._update_counter()
        self._update_summary()
        self.expand_changes()
        if (
            self._workspace_adapter is not None
            and hasattr(self.engine_facade, "open_workspace")
        ):
            self._validate_engine_reference_selection()
        if self._engine_analysis_active():
            self._clear_engine_comparison()
            self._start_engine_analysis_if_idle()
        if self.engine_startup_error:
            self._show_engine_startup_warning()

    def _show_engine_startup_warning(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        message = (
            "Gipler se inició en modo legacy porque el motor no pudo "
            "inicializarse. Las operaciones del motor (planificación, "
            "ejecución de árbol, PSR y journal) no están disponibles. "
            f"Motivo: {self.engine_startup_error}"
        )
        self.status.showMessage(message, 0)
        self.setWindowTitle(
            f"Gipler — {self.profile.name} — Modo legacy"
        )
        box = QMessageBox(self)
        box.setWindowTitle(_nav_text("Motor no disponible"))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(_nav_text("Gipler se inició en modo legacy."))
        box.setInformativeText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setModal(False)
        box.show()
        self._engine_startup_notice = box

    # -- modelos --------------------------------------------------------
    def _build_models(self) -> None:
        from gipler.gui.comparison_view import MASTER_HEADERS, REFERENCE_HEADERS, PanelProxy

        self.tree_model = ComparisonTreeModel(self.rows, self._destination)
        self.tree_model.checked_keys = self.selection_ctrl.keys
        self.tree_model.copy_selection_changed.connect(
            self._on_tree_copy_selection_changed
        )
        self.proxy = PanelProxy(
            tuple(
                QCoreApplication.translate("Gipler.Compare", header)
                for header in MASTER_HEADERS
            )
        )
        self.repo_proxy = PanelProxy(
            tuple(
                QCoreApplication.translate("Gipler.Compare", header)
                for header in REFERENCE_HEADERS
            )
        )
        self.proxy.physical_side = MASTER
        self.proxy.dev_root = self.meta.get("dev", "")
        self.repo_proxy.physical_side = REFERENCE
        self.repo_proxy.dev_root = self.meta.get("dev", "")
        self.repo_proxy.repo_root = self._repo_root_for(self._destination)
        self.repo_proxy.absence_indicator_enabled = True
        for p in (self.proxy, self.repo_proxy):
            p.setSourceModel(self.tree_model)
            p.sort(0, Qt.AscendingOrder)
        self.dev_panel.set_model(self.proxy)
        self.dev_panel.set_empty_message("")
        self.dest_panel.set_model(self.repo_proxy)

    def _connect_sync(self):
        self.dev_panel.plan_tree_requested.connect(self._plan_tree_from_row)
        self.dest_panel.plan_tree_requested.connect(self._plan_tree_from_row)
        self.dev_panel.tree.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.dest_panel.tree.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.dev_panel.tree.doubleClicked.connect(self._on_double_clicked)
        self.dest_panel.tree.doubleClicked.connect(self._on_double_clicked)
        self.dev_panel.exclude_requested.connect(lambda p: self.exclude_path(p, self._path_is_dir(p)))
        self.dest_panel.exclude_requested.connect(lambda p: self.exclude_path(p, self._path_is_dir(p)))
        self.dev_panel.indeterminate_requested.connect(self._mark_indeterminate)
        self.dest_panel.indeterminate_requested.connect(self._mark_indeterminate)
        self.dev_panel.copy_requested.connect(
            lambda row, side: self._copy_row_to_destination(
                row, direction="to_reference"
            )
        )
        self.dest_panel.copy_requested.connect(
            lambda row, side: self._copy_row_to_destination(
                row, direction="to_dev"
            )
        )
        self.dev_panel.engine_copy_requested.connect(
            lambda row, side: self._prepare_engine_context_copy(
                row, "MASTER_TO_REFERENCE"
            )
        )
        self.dest_panel.engine_copy_requested.connect(
            lambda row, side: self._prepare_engine_context_copy(
                row, "REFERENCE_TO_MASTER"
            )
        )
        self.dev_panel.incorporate_requested.connect(
            self._incorporate_reference_to_master
        )
        self.dest_panel.incorporate_requested.connect(
            self._incorporate_reference_to_master
        )
        self.dev_panel.delete_requested.connect(self._delete_row)
        self.dest_panel.delete_requested.connect(self._delete_row)
        self.dev_panel.discard_requested.connect(self._discard_row)
        self.dest_panel.discard_requested.connect(self._discard_row)

    def _path_is_dir(self, rel: str) -> bool:
        paths = {n.path for n in self.tree_model.file_nodes()}
        if rel in paths:
            # ¿Es hoja con row (archivo) o directorio con hijos?
            return any(p.startswith(rel + "/") for p in paths)
        return True

    # -- navegación sincronizada -----------------------------------------
    def _sync_navigate(self, index) -> None:
        if not index.isValid():
            return
        for panel in (self.dev_panel, self.dest_panel):
            panel.tree.setRootIndex(index)

    def _sync_navigate_from(self, source_panel, proxy_index) -> None:
        """Navega ambos paneles a la carpeta del índice proxy dado
        (los proxies de Dev y Repo son instancias distintas)."""
        if not proxy_index.isValid():
            return
        source_proxy = self.proxy if source_panel is self.dev_panel else self.repo_proxy
        src_idx = source_proxy.mapToSource(proxy_index)
        for panel, prox in ((self.dev_panel, self.proxy), (self.dest_panel, self.repo_proxy)):
            panel.tree.setRootIndex(prox.mapFromSource(src_idx))

    def _on_selection_changed(self, selected, deselected) -> None:
        from PySide6.QtCore import QItemSelectionModel

        if not selected:
            return
        idx = selected.indexes()[0]
        if self._view_mode == "git":
            if idx.model() is self.repo_proxy and self.git_tree_model is not None:
                node = self.git_tree_model.node_at(self.repo_proxy.mapToSource(idx))
                if node is not None and node.row is not None:
                    self.inicio_panel.inspect_row(node.row)
            return
        # idx es un índice proxy del panel que emitió; traducir a la
        # fuente común y re-mapear a cada proxy (Dev y Repo son
        # instancias distintas desde las cabeceras por panel).
        if idx.model() is self.proxy:
            src_idx = self.proxy.mapToSource(idx)
        elif idx.model() is self.repo_proxy:
            src_idx = self.repo_proxy.mapToSource(idx)
        else:
            return
        for panel, prox in ((self.dev_panel, self.proxy), (self.dest_panel, self.repo_proxy)):
            selex = panel.tree.selectionModel()
            if selex is None:
                continue
            target = prox.mapFromSource(src_idx)
            if target is None or not target.isValid():
                continue
            # La selección simple representa exclusivamente la fila actual:
            # se reemplaza la anterior en lugar de acumularla.
            selected_indexes = selex.selection().indexes()
            already = (
                selex.currentIndex() == target
                and len(selected_indexes) <= 1
                and (not selected_indexes or selected_indexes[0] == target)
            )
            if already:
                continue
            selex.setCurrentIndex(
                target,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Current,
            )
        row = self._current_row(idx)
        if row is not None:
            self.inicio_panel.inspect_row(row)

    def _repo_root_for(self, destination: str) -> str:
        m = self.meta or {}
        if self.profile_analysis is not None:
            return (
                self.profile_analysis.comparison_roots.get(destination)
                or self.profile_analysis.destination_roots.get(destination, "")
            )
        if destination == "principal":
            return m.get("principal", "")
        if destination == "addons":
            return m.get("addons", "")
        return ""

    def _current_row(self, proxy_index):
        from gipler.report import Row as RowCls

        if not proxy_index.isValid():
            return None
        if proxy_index.model() not in (self.proxy, self.repo_proxy):
            return None
        prox = self.repo_proxy if proxy_index.model() is self.repo_proxy else self.proxy
        node = self.tree_model.node_at(prox.mapToSource(proxy_index))
        return node.row if node else None

    def _on_double_clicked(self, index) -> None:
        if self._view_mode == "git":
            if index.model() is self.repo_proxy:
                self.dest_panel.tree.setRootIndex(index)
            return
        node = self._source_node(index)
        if node is None:
            return
        if node.is_dir and node.children:
            sender = self.sender()
            src_panel = self.dev_panel if sender == self.dev_panel.tree else self.dest_panel
            source_proxy = self.proxy if src_panel is self.dev_panel else self.repo_proxy
            if index.model() is self.dest_panel.tree.model():
                source_proxy = self.repo_proxy
            elif self.dev_panel.tree.model() is not None:
                source_proxy = self.proxy
            src_idx = source_proxy.mapToSource(index)
            for panel, prox in ((self.dev_panel, self.proxy), (self.dest_panel, self.repo_proxy)):
                panel.tree.setRootIndex(prox.mapFromSource(src_idx))
        else:
            self.open_comparison(node.row)

    def open_comparison(self, row) -> None:
        """Abre una ventana independiente de comparación del archivo."""
        from gipler.gui.comparison_window import ComparisonWindow

        win = ComparisonWindow(
            row,
            self.meta.get("dev", ""),
            self._repo_root_for(row.destination),
            parent=self,
        )
        win.show()
        win.raise_()
        win.activateWindow()

    def _source_node(self, proxy_index):
        if not proxy_index.isValid() or proxy_index.model() not in (self.proxy, self.repo_proxy):
            return None
        prox = self.repo_proxy if proxy_index.model() is self.repo_proxy else self.proxy
        src_idx = prox.mapToSource(proxy_index)
        return self.tree_model.node_at(src_idx)

    def go_up(self) -> None:
        for panel in (self.dev_panel, self.dest_panel):
            panel.tree.setRootIndex(panel.tree.rootIndex().parent() if panel.tree.rootIndex().isValid() else panel.tree.rootIndex())

    # -- filtros -----------------------------------------------------------
    def _on_axis_a_index_changed(self, index: int) -> None:
        mode = self.axis_a_box.itemData(index) or self.axis_a_box.itemText(index)
        previous = self._view_mode
        if previous not in ("git", "formatos"):
            self._comparison_axis_b = self.axis_b_box.currentData() or "todos"
        if mode in ("excluidos", "indeterminados"):
            if previous == "formatos":
                self._exit_format_view()
            else:
                self._exit_git_view()
            self._view_mode = mode
            self._set_axis_b_options(mode)
            self._apply_inspection_mode(mode)
            self._update_counter()
            return
        if mode == "formatos":
            if previous == "git":
                self._exit_git_view()
            self._view_mode = mode
            self._set_axis_b_options(mode)
            self._enter_format_view()
            self._update_counter()
            return
        if previous == "formatos":
            self._exit_format_view()
        self._view_mode = mode
        if mode == "git":
            if not self._enter_git_view():
                self._view_mode = previous
                self.axis_a_box.blockSignals(True)
                self.axis_a_box.setCurrentIndex(
                    self.axis_a_box.findData(previous)
                )
                self.axis_a_box.blockSignals(False)
                if previous == "formatos":
                    self._enter_format_view()
                return
        else:
            self._exit_git_view()
        self._set_axis_b_options(mode)
        self._apply_inspection_mode(mode)
        self.apply_filters()
        self._refresh_active_git_bar()

    def _on_axis_b_index_changed(self, _index: int) -> None:
        value = self.axis_b_box.currentData() or "todos"
        if self._view_mode == "git":
            self._git_filter = value
        elif self._view_mode == "formatos":
            self._format_filter = value
        else:
            self._comparison_axis_b = value
        self.apply_filters()

    def _rebuild_filter_menu(self) -> None:
        """Mirror the existing axis B options in the icon-only filter menu."""
        menu = getattr(self, "filter_menu", None)
        if menu is None:
            return
        menu.clear()
        for index in range(self.axis_b_box.count()):
            action = menu.addAction(self.axis_b_box.itemText(index))
            action.setCheckable(True)
            action.setChecked(index == self.axis_b_box.currentIndex())
            action.triggered.connect(
                lambda _checked=False, idx=index: self._select_axis_b_index(idx)
            )

    def _select_axis_b_index(self, index: int) -> None:
        if 0 <= index < self.axis_b_box.count():
            self.axis_b_box.setCurrentIndex(index)

    def _normal_filter_keys(self, view: str) -> tuple[str, ...]:
        keys = list(AXIS_B)
        if view not in _PERMISSION_FILTER_VIEWS:
            keys.remove("permisos")
        return tuple(keys)

    def _populate_axis_b_options(self, view: str = "todos") -> None:
        for key in self._normal_filter_keys(view):
            self.axis_b_box.addItem(_nav_text(AXIS_B_LABELS.get(key, key)), key)

    def _format_distribution(self):
        if self.profile_analysis is None:
            return ()
        from gipler.format_distribution import distribution_for_analysis

        return distribution_for_analysis(
            self.profile_analysis, self._destination
        )

    def _format_filter_keys(self) -> tuple[str, ...]:
        distribution = self._format_distribution()
        return ("todos",) + tuple(
            row.extension for row in distribution
        )

    def _sync_format_filter_options(self) -> None:
        keys = self._format_filter_keys()
        current_keys = tuple(
            self.axis_b_box.itemData(index)
            for index in range(self.axis_b_box.count())
        )
        if current_keys != keys:
            self.axis_b_box.blockSignals(True)
            self.axis_b_box.clear()
            for key in keys:
                self.axis_b_box.addItem(
                    (
                        "Todos los formatos" if key == "todos"
                        else display_extension(key)
                    ),
                    key,
                )
            if self._format_filter not in keys:
                self._format_filter = "todos"
            self.axis_b_box.setCurrentIndex(
                max(0, self.axis_b_box.findData(self._format_filter))
            )
            self.axis_b_box.blockSignals(False)
        elif self.axis_b_box.currentData() != self._format_filter:
            self._format_filter = self.axis_b_box.currentData() or "todos"

    def _set_axis_b_options(self, mode: str) -> None:
        self.axis_b_box.blockSignals(True)
        self.axis_b_box.clear()
        if mode == "git":
            for key in GIT_AXIS_B:
                self.axis_b_box.addItem(GIT_AXIS_B_LABELS[key], key)
            selected = self._git_filter or "pendientes"
        elif mode == "formatos":
            for key in self._format_filter_keys():
                self.axis_b_box.addItem(
                    (
                        "Todos los formatos" if key == "todos"
                        else display_extension(key)
                    ),
                    key,
                )
            selected = self._format_filter
            keys = [self.axis_b_box.itemData(i) for i in range(self.axis_b_box.count())]
            if selected not in keys:
                selected = "todos"
                self._format_filter = "todos"
        else:
            self._populate_axis_b_options(mode)
            keys = [self.axis_b_box.itemData(i) for i in range(self.axis_b_box.count())]
            selected = self._comparison_axis_b
            if selected not in keys:
                selected = "todos"
                self._comparison_axis_b = "todos"
        selected_index = self.axis_b_box.findData(selected)
        self.axis_b_box.setCurrentIndex(
            selected_index if selected_index >= 0 else 0
        )
        self.axis_b_box.blockSignals(False)

    def _enter_format_view(self) -> None:
        if self._format_view_state is None:
            self._format_view_state = self._capture_comparison_panel_state()
        self.dev_panel.set_title(
            "Maestro", tooltip=self.meta.get("dev", "")
        )
        # El filtro se ofrece como botón iconográfico con menú; el combo
        # interno permanece oculto como soporte de su lógica.
        self.filter_label.setVisible(False)
        self.axis_b_box.setVisible(False)
        self.context_label.setVisible(False)
        self.sync_toolbar_controls.setVisible(False)
        self._deactivate_git_bar()
        self.git_bar_stack.setVisible(False)
        self._refresh_format_view()

    def _exit_format_view(self) -> None:
        state = self._format_view_state
        self._format_view_state = None
        if state is not None:
            self._restore_comparison_panel_state(state)
        self.filter_label.setVisible(False)
        self.axis_b_box.setVisible(False)
        self.context_label.setVisible(False)
        self._refresh_active_git_bar()

    def _capture_comparison_panel_state(self) -> dict:
        def panel_state(panel: ComparisonPanel) -> dict:
            tree = panel.tree
            return {
                "model": tree.model(),
                "title": panel.title_label.full_text(),
                "title_tooltip": panel.title_label.toolTip(),
                "context_menu": tree.contextMenuPolicy(),
                "selection_mode": tree.selectionMode(),
                "focus_policy": tree.focusPolicy(),
                "sorting": tree.isSortingEnabled(),
                "stretch_last": tree.header().stretchLastSection(),
            }

        return {
            "dev": panel_state(self.dev_panel),
            "dest": panel_state(self.dest_panel),
        }

    def _restore_comparison_panel_state(self, state: dict) -> None:
        for panel, key in ((self.dev_panel, "dev"), (self.dest_panel, "dest")):
            saved = state[key]
            panel.set_model(saved["model"])
            panel.set_title(saved["title"], tooltip=saved["title_tooltip"])
            tree = panel.tree
            tree.setContextMenuPolicy(saved["context_menu"])
            tree.setSelectionMode(saved["selection_mode"])
            tree.setFocusPolicy(saved["focus_policy"])
            tree.setSortingEnabled(saved["sorting"])
            tree.header().setStretchLastSection(saved["stretch_last"])
            tree.setRootIndex(QModelIndex())

    def _refresh_format_view(self) -> None:
        if self._view_mode != "formatos":
            return
        self._sync_format_filter_options()
        master_rows: tuple[tuple[str, int], ...] = ()
        reference_rows: tuple[tuple[str, int], ...] = ()
        if self.profile_analysis is not None:
            distribution = self._format_distribution()
            if self._format_filter != "todos":
                distribution = tuple(
                    row for row in distribution
                    if row.extension == self._format_filter
                )
            master_rows, reference_rows = split_distribution(distribution)
        self.format_left_model = FormatExtensionModel(master_rows, self)
        self.format_right_model = FormatExtensionModel(reference_rows, self)
        for panel, model in (
            (self.dev_panel, self.format_left_model),
            (self.dest_panel, self.format_right_model),
        ):
            panel.set_empty_message("")
            panel.set_model(model)
            tree = panel.tree
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            tree.setSelectionMode(
                QAbstractItemView.SelectionMode.NoSelection
            )
            tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tree.setSortingEnabled(False)
            tree.setRootIndex(QModelIndex())
            header = tree.header()
            header.setStretchLastSection(False)
            header.setSectionResizeMode(
                0, QHeaderView.ResizeMode.Stretch
            )
            header.setSectionResizeMode(
                1, QHeaderView.ResizeMode.ResizeToContents
            )
            tree.setColumnHidden(1, False)

    def _toggle_search(self, visible: bool) -> None:
        self.search_edit.setVisible(visible)
        if visible:
            self.search_edit.setFocus()
        else:
            self.search_edit.clear()
        # Reactiva la distribución (en el siguiente ciclo, cuando el layout
        # ya conoce la nueva visibilidad) para que la lupa conserve su
        # posición al abrir y cerrar el campo.
        QTimer.singleShot(0, self.filter_bar.layout().activate)

    def _git_rows(self, files, destination: str):
        from types import SimpleNamespace

        rows = []
        for item in files:
            statuses = item.statuses
            if "untracked" in statuses:
                axis_a = "new_in_dev"
            elif "modified_unstaged" in statuses:
                axis_a = "modified_in_dev"
            elif "conflicts" in statuses:
                axis_a = "ambiguous"
            else:
                axis_a = "identical"
            rows.append(
                SimpleNamespace(
                    path=item.path,
                    destination=destination,
                    axis_a=axis_a,
                    axis_b=item.status_code,
                    incidences=[],
                    owner="git",
                    git_statuses=statuses,
                    git_change="",
                    git_stage="",
                )
            )
        return rows

    def _enter_git_view(self) -> bool:
        # Grid/Git conserva su presentación original.
        self.dest_panel.set_hierarchy_mode(auxiliary=True)
        root = self._repo_root_for(self._destination)
        if not root or not os.path.lexists(os.path.join(root, ".git")):
            # Sin vista Git se conserva la indentación compacta.
            self.dest_panel.set_hierarchy_mode(auxiliary=False)
            self.status.showMessage(
                _git_text("La referencia activa no es un repositorio Git.")
            )
            return False
        bar = self.git_bars.get(self._destination)
        files = bar.files if bar is not None and bar.files is not None else ()
        rows = self._git_rows(files, self._destination)
        self._git_files = {item.path: item for item in files}
        self.git_tree_model = ComparisonTreeModel(rows, destination=None)
        self.git_tree_model.semantic_theme = self.tree_model.semantic_theme
        self.git_tree_model.commit_mode = True
        eligible = {
            path
            for path, item in self._git_files.items()
            if item.statuses & {"staged", "modified_unstaged", "untracked"}
        }
        self.git_tree_model.set_commit_eligible(eligible)
        if self._git_commit_selection:
            self.git_tree_model.add_commit_paths(
                self._git_commit_selection & eligible
            )
        self.git_tree_model.commit_selection_changed.connect(
            self._on_commit_selection_changed
        )
        self.repo_proxy.git_mode = True
        self.repo_proxy.setSourceModel(self.git_tree_model)
        self.repo_proxy.dev_root = ""
        self.repo_proxy.repo_root = root
        self.repo_proxy.physical_side = REFERENCE
        self.repo_proxy.absence_indicator_enabled = False
        self.dev_panel.clear()
        self.dest_panel.set_model(self.repo_proxy)
        self.dest_panel.set_commit_mode(True)
        bar = self.git_bars.get(self._destination)
        if bar is not None:
            bar.set_stage_available(False)
            bar.set_unstage_available(False)
        self.search_edit.setEnabled(False)
        self.search_button.setEnabled(False)
        self.search_edit.setVisible(False)
        self._update_commit_ui()
        self._refresh_active_git_bar()
        if bar is not None:
            dirty = self._git_state_dirty
            self._git_state_dirty = False
            # Si ya hay una consulta en curso sólo se encola cuando el estado
            # está invalidado por una modificación conocida.
            if not bar.controller.busy or dirty:
                bar.refresh_status()
        self.status.showMessage(
            _git_text("Vista Git: repositorio de la referencia activa (solo lectura).")
        )
        return True

    def _refresh_git_eligibility(self, files=None) -> None:
        """Sincroniza filas, selección y controles con el último snapshot."""
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        bar = self.git_bars.get(self._destination)
        if files is None and bar is not None:
            files = bar.files
            if not bar.controller.busy:
                bar.refresh_status()
        if files is None:
            return
        self._apply_git_files(files)

    def _on_git_files_ready(self, destination: str, status, files, error: str) -> None:
        if destination != self._destination:
            return
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        if error or files is None:
            # GitBar owns the localized observation notification; here only
            # clear/refresh the visible file rows.
            self._apply_git_files(())
            return
        self._apply_git_files(files)

    def _apply_git_files(self, files) -> None:
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        self._git_files = {item.path: item for item in files}
        rows = self._git_rows(files, self._destination)
        self.git_tree_model.update_rows(rows, destination=None)
        self.expand_changes()
        eligible = {
            path
            for path, item in self._git_files.items()
            if item.statuses & {"staged", "modified_unstaged", "untracked"}
        }
        self._git_bulk_update = True
        try:
            self.git_tree_model.set_commit_eligible(eligible)
        finally:
            self._git_bulk_update = False
        self._update_commit_ui()

    def _exit_git_view(self) -> None:
        self._git_context_text = ""
        if self.git_tree_model is not None:
            self._git_filter = self.axis_b_box.currentData()
            self._git_commit_selection = set(
                self.git_tree_model.commit_selected
            )
        self.repo_proxy.git_mode = False
        self.repo_proxy.setSourceModel(self.tree_model)
        self.repo_proxy.dev_root = self.meta.get("dev", "")
        self.repo_proxy.repo_root = self._repo_root_for(self._destination)
        self.repo_proxy.absence_indicator_enabled = (
            self._engine_perspective == PERSPECTIVE_ACTUAL
        )
        self.dev_panel.set_model(self.proxy)
        self.dev_panel.set_empty_message("")
        self.dest_panel.set_model(self.repo_proxy)
        self.dest_panel.set_commit_mode(False)
        bar = self.git_bars.get(self._destination)
        if bar is not None:
            bar.set_stage_available(False)
            bar.set_unstage_available(False)
        self.search_edit.setEnabled(True)
        self.search_button.setEnabled(True)
        self.search_edit.setVisible(self.search_button.isChecked())
        self.git_tree_model = None
        self._git_files = {}
        self._refresh_active_git_bar()
        self._schedule_splitter_restore()
        self.dest_panel.set_hierarchy_mode(auxiliary=False)

    def _visible_git_paths(self) -> set[str]:
        if self._view_mode != "git" or self.git_tree_model is None:
            return set()
        paths: set[str] = set()
        proxy = self.repo_proxy
        source = proxy.sourceModel()

        def walk(parent) -> None:
            for row in range(proxy.rowCount(parent)):
                index = proxy.index(row, 0, parent)
                node = source.node_at(proxy.mapToSource(index))
                if node is not None and node.row is not None:
                    paths.add(node.path)
                walk(index)

        walk(QModelIndex())
        return paths

    def _visible_eligible_paths(self) -> set[str]:
        if self.git_tree_model is None:
            return set()
        return {
            path
            for path in self._visible_git_paths()
            if path in self.git_tree_model.commit_eligible
        }

    def _update_commit_ui(self) -> None:
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        selected = set(self.git_tree_model.commit_selected)
        visible_eligible = self._visible_eligible_paths()
        bar = self.git_bars.get(self._destination)
        ready = bool(
            bar is not None and bar.available and not bar.controller.busy
        )
        conflicts = bool(
            bar is not None and bar.status is not None and bar.status.unmerged
        )
        stageable = {
            path
            for path in selected
            if (item := self._git_files.get(path)) is not None
            and not item.conflict
            and (item.unstaged or item.untracked)
        }
        unstageable = {
            path
            for path in selected
            if (item := self._git_files.get(path)) is not None
            and not item.conflict
            and item.staged
        }
        if bar is not None:
            bar.set_stage_available(bool(stageable) and not conflicts)
            bar.set_unstage_available(bool(unstageable) and not conflicts)
        self.dest_panel.set_select_all_state(visible_eligible, selected)
        # El pie de página es la única presentación del contador.
        self._update_counter()

    def _on_commit_selection_changed(self, _paths) -> None:
        if self._git_bulk_update:
            return
        self._update_commit_ui()

    def _on_select_all_commit_changed(self, state: int) -> None:
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        visible_eligible = self._visible_eligible_paths()
        self._git_bulk_update = True
        try:
            # El checkbox es trivalente: el primer clic produce
            # PartiallyChecked, que también significa «seleccionar todo».
            if int(state) == int(Qt.CheckState.Unchecked.value):
                # Deseleccionar todo: ninguna selección puede quedar oculta
                # por el filtro activo.
                self.git_tree_model.remove_commit_paths(
                    set(self.git_tree_model.commit_selected)
                )
            else:
                self.git_tree_model.add_commit_paths(visible_eligible)
        finally:
            self._git_bulk_update = False
        self._update_commit_ui()

    def _on_git_stage_requested(self) -> None:
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        bar = self.git_bars.get(self._destination)
        if bar is None:
            return
        if bar.controller.busy:
            self.status.showMessage(_git_text("Espere a que termine la operación Git en curso."))
            return
        if bar.status is not None and bar.status.unmerged:
            self.status.showMessage(CONFLICT_COMMIT_BLOCK)
            return
        selected = set(self.git_tree_model.commit_selected)
        paths = sorted(
            path
            for path in selected
            if (item := self._git_files.get(path)) is not None
            and not item.conflict
            and (item.unstaged or item.untracked)
        )
        if not paths:
            self.status.showMessage(
                "Seleccione archivos modificados o nuevos para preparar."
            )
            return
        self._git_commit_selection = selected
        bar.controller.stage_paths(paths)

    def _on_git_unstage_requested(self) -> None:
        if self._view_mode != "git" or self.git_tree_model is None:
            return
        bar = self.git_bars.get(self._destination)
        if bar is None:
            return
        if bar.controller.busy:
            self.status.showMessage(_git_text("Espere a que termine la operación Git en curso."))
            return
        if bar.status is not None and bar.status.unmerged:
            self.status.showMessage(CONFLICT_COMMIT_BLOCK)
            return
        selected = set(self.git_tree_model.commit_selected)
        paths = sorted(
            path
            for path in selected
            if (item := self._git_files.get(path)) is not None
            and not item.conflict
            and item.staged
        )
        if not paths:
            self.status.showMessage(
                "Seleccione archivos preparados para retirar del staging."
            )
            return
        self._git_commit_selection = selected
        bar.controller.unstage_paths(paths)

    def _on_git_commit_finished(self, result) -> None:
        # GitBar owns the single user-facing notification for operation
        # results. MainWindow only updates its selection state here.
        if result.kind == "commit":
            if result.ok:
                self._git_commit_selection = set()
            return
        if result.kind in ("stage", "unstage"):
            if self._view_mode != "git" or self.git_tree_model is None:
                return
            if result.ok:
                self._git_commit_selection = set(
                    self.git_tree_model.commit_selected
                )

    def apply_filters(self) -> None:
        if self._view_mode in ("excluidos", "indeterminados"):
            self._update_counter()
            return
        a = self.axis_a_box.currentData() or self.axis_a_box.currentText()
        b = self.axis_b_box.currentData() or self.axis_b_box.currentText()
        txt = self.search_edit.text()
        if a == "formatos":
            self._refresh_format_view()
            self._update_counter()
            return
        if a == "git":
            self.repo_proxy.set_criteria(
                axis_a=None,
                axis_b=None if b in ("todos", "incidencias") else b,
                incidences=False,
                search="",
                owner="",
                exclude_identical=False,
            )
            self.expand_changes()
            self._update_counter()
            self._update_commit_ui()
            return
        differences_only = a == "diferencias"
        kind_filter = b if b in ("archivos", "directorios", "enlaces") else None
        self.proxy.git_mode = False
        self.repo_proxy.git_mode = False
        for p in (self.proxy, self.repo_proxy):
            p.set_criteria(
                axis_a=None if a == "todos" or differences_only else a,
                axis_b=None,
                incidences=b == "incidencias",
                search=txt,
                owner="",
                exclude_identical=differences_only,
                kind_filter=kind_filter,
                only_permissions=b == "permisos",
            )
        self.expand_changes()
        self._update_counter()

    def _analysis_completed_for_empty_state(self) -> bool:
        if self._engine_busy:
            return False
        if self._engine_analysis_supported():
            result = self._engine_result
            if result is None:
                return False
            validity = getattr(result, "validity", None)
            if validity is not Validity.COMPLETE:
                return False
            freshness = getattr(result, "freshness", None)
            if freshness is not None and freshness is not Freshness.CURRENT:
                return False
            return True
        return self.profile_analysis is not None

    def _comparison_empty_message(self, visible_count: int) -> str:
        if visible_count > 0:
            return ""
        if self._destination == NO_REFERENCE:
            return ""
        if not self._analysis_completed_for_empty_state():
            return ""
        axis_a = self.axis_a_box.currentData() or "todos"
        axis_b = self.axis_b_box.currentData() or "todos"
        if (
            axis_a not in ("diferencias", "todos")
            or axis_b != "todos"
            or bool(self.search_edit.text().strip())
        ):
            return _nav_text("No hay archivos que coincidan con este filtro")
        return _nav_text("No se encontraron diferencias")

    def _update_counter(self) -> None:
        on_inspection = self.stacked.currentWidget() is getattr(
            self, "compare_page", None
        )
        if (
            on_inspection
            and getattr(self, "_inspection_view", "todos") != "todos"
        ):
            not_applicable = _nav_text(
                "Directorio no aplicable en esta vista"
            )
            if self._inspection_view == "excluidos":
                self.master_footer.set_message(not_applicable)
                self.reference_footer.set_message(self._active_view_label())
            else:
                self.master_footer.set_message(self._master_footer_message())
                self.reference_footer.set_message(not_applicable)
            return
        if self._view_mode == "formatos":
            counter = _nav_text("%1 visibles · %2 seleccionados").replace(
                "%1", str(visible_file_count(self.proxy))
            ).replace("%2", str(len(self.selection_ctrl)))
            self.master_footer.set_message(self._master_footer_message())
            self.reference_footer.set_message(
                f"{self._active_view_label()} · {counter}"
            )
            return
        if self._view_mode == "git":
            n = visible_file_count(self.repo_proxy)
            proxy = self.repo_proxy
            selected_paths = (
                self.git_tree_model.commit_selected
                if self.git_tree_model is not None
                else set()
            )
            self.dest_panel.set_empty_message(
                _nav_text("No hay archivos que coincidan con este filtro")
                if n == 0
                else "",
                "search",
            )
            self.dev_panel.set_empty_message(
                _nav_text(
                    "No aplicable\nEl directorio maestro no participa en "
                    "esta vista Git"
                ),
                "commit",
            )
        else:
            n = visible_file_count(self.proxy)
            proxy = self.proxy
            selected_keys = self.selection_ctrl.keys
            message = self._comparison_empty_message(n)
            if message:
                icon = (
                    "check"
                    if message == _nav_text("No se encontraron diferencias")
                    else "search"
                )
                self.dev_panel.set_empty_message(message, icon)
                self.dest_panel.set_empty_message(message, icon)
            else:
                self.dev_panel.set_empty_message("")
                self.dest_panel.set_empty_message("")
        source = proxy.sourceModel()
        selected_visible = 0

        def count_selected(parent=QModelIndex()):
            nonlocal selected_visible
            for row_index in range(proxy.rowCount(parent)):
                index = proxy.index(row_index, 0, parent)
                source_index = proxy.mapToSource(index)
                node = source.node_at(source_index)
                if node.row is not None:
                    if self._view_mode == "git":
                        selected_visible += node.row.path in selected_paths
                    else:
                        key = selection_key_for(node.row)
                        selected_visible += key is not None and key in selected_keys
                count_selected(index)

        count_selected()
        text = _nav_text("%1 visibles · %2 seleccionados").replace(
            "%1", str(n)
        ).replace("%2", str(selected_visible))
        tooltip = _nav_text(
            "Elementos visibles y seleccionados en la vista actual"
        )
        if self._view_mode != "git":
            self._sync_context_text = text
            self._sync_context_tooltip = tooltip
            self.context_label.setText(text)
            self.context_label.setToolTip(tooltip)
        selected = (
            len(selected_paths)
            if self._view_mode == "git" and self.git_tree_model is not None
            else len(self.selection_ctrl)
        )
        message = (
            _nav_text(
                "Vista: %1 · %n archivo visible · seleccionados: %3", n
            ).replace("%1", self._destination).replace(
                "%3", str(selected)
            )
        )
        counter = _nav_text("%1 visibles · %2 seleccionados").replace(
            "%1", str(n)
        ).replace("%2", str(selected))
        if self._view_mode == "git":
            git_context = str(getattr(self, "_git_context_text", "") or "")
            reference_message = "Git" + (
                f" · {git_context}" if git_context else ""
            ) + f" · {counter}"
        else:
            reference_message = f"{self._active_view_label()} · {counter}"
        if on_inspection:
            # El pie de cada panel sustituye al mensaje global en Diferencias.
            master_message = self._master_footer_message()
            if self._view_mode == "git":
                master_message = _nav_text("Repositorio Git no aplicable")
            self.master_footer.set_message(master_message)
            self.reference_footer.set_message(reference_message)
        else:
            self.status.showMessage(message)

    def _active_view_label(self) -> str:
        key = (
            self._inspection_view
            if self._inspection_view in ("excluidos", "indeterminados")
            else self._view_mode
        )
        return _nav_text(AXIS_A_LABELS.get(key, key))

    def _master_footer_message(self) -> str:
        """Identidad y disponibilidad reales del directorio maestro."""
        root = ""
        if self.profile is not None:
            root = str(self.meta.get("dev", "") or self.profile.work_dir)
        name = os.path.basename(os.path.normpath(root)) if root else ""
        parts: list[str] = []
        if name:
            parts.append(_nav_text("Maestro: %1").replace("%1", name))
        if root:
            parts.append(
                _nav_text("disponible")
                if os.path.isdir(root)
                else _nav_text("no disponible")
            )
        count = self._master_file_count()
        if count is not None:
            parts.append(_nav_text("Archivos: %1").replace("%1", str(count)))
        return " · ".join(parts)

    def _master_file_count(self) -> int | None:
        """Archivos del maestro según el análisis vigente (None si no hay)."""
        result = self._engine_result
        if result is None:
            return None
        count = 0
        for entry in getattr(result, "entries", ()) or ():
            if not getattr(entry, "present_in_master", False):
                continue
            kind = str(
                getattr(entry, "left_kind", "") or getattr(entry, "kind", "")
            ).lower()
            if kind in ("file", "regular"):
                count += 1
        return count

    def set_destination(self, dest: str) -> None:
        # Legacy callers used the old visible sentinel as input.
        if dest in (None, "sin determinar"):
            dest = NO_REFERENCE
        valid = self._reference_ids() | {NO_REFERENCE}
        if dest not in valid:
            return
        destination_changed = dest != self._destination
        if destination_changed and self._snapshot_acceptance_active():
            self.status.showMessage(
                _profile_text("Espere a que termine la aceptación del snapshot antes de "
                "cambiar de Reference.")
            )
            return
        if destination_changed:
            if not self._leave_operation_mode_for_navigation():
                return
            if self._engine_busy:
                self.cancel_engine_analysis()
            self._invalidate_engine_operations("reference changed")
            self._engine_result = None
            self._clear_engine_comparison()
            self._git_filter = None
            self._git_commit_selection = set()
            bar = getattr(self, "git_bars", {}).get(self._destination)
            if bar is not None:
                bar.set_stage_available(False)
                bar.set_unstage_available(False)
                bar.cancel_commit()
        self._destination = dest
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        self._engine_psr_requires_new_analysis = False
        self.repo_proxy.repo_root = self._repo_root_for(dest)
        self.tree_model.set_rows(self.rows, dest)
        self.proxy.apply()
        self.repo_proxy.apply()
        self._update_counter()
        self._update_summary()
        if destination_changed and getattr(
            self, "_inspection_view", "todos"
        ) != "todos":
            self._refresh_profile_admin_pages()
        self.expand_changes()
        if self._engine_perspective == PERSPECTIVE_ACTUAL:
            self.dest_panel.set_title(
                self._reference_title(dest),
                tooltip=self._repo_root_for(dest),
            )
        if dest == NO_REFERENCE:
            empty_text = _nav_text("No hay directorios de referencia configurados.")
            if self._view_mode != "formatos":
                self.dev_panel.set_empty_message(empty_text)
                self.dest_panel.set_empty_message(empty_text)
        else:
            self.dev_panel.set_empty_message("")
            self.dest_panel.set_empty_message("")
        self._refresh_active_git_bar()
        self._update_git_option()
        if self._view_mode == "git":
            if not self._enter_git_view():
                self._view_mode = "todos"
                self._set_axis_b_options("todos")
                self.axis_a_box.blockSignals(True)
                self.axis_a_box.setCurrentIndex(
                    self.axis_a_box.findData("todos")
                )
                self.axis_a_box.blockSignals(False)
            self.apply_filters()
        self._update_accept_snapshot_button()
        self._update_scope_pending_notice()
        if destination_changed:
            self._start_engine_analysis_if_idle()

    # -- Git contextual -------------------------------------------------
    def _reference_title(self, destination: str) -> str:
        if destination == NO_REFERENCE:
            return "Sin referencia"
        root = self._repo_root_for(destination)
        if root:
            name = os.path.basename(os.path.normpath(root))
            return name or root
        return "Repositorio"

    def _reference_scope_suffix(self, reference_id: str) -> str:
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or adapter.view is None:
            return ""
        reference = next(
            (item for item in adapter.view.references
             if item.reference_id == reference_id),
            None,
        )
        scope = reference.initial_scope if reference is not None else None
        if scope is None:
            return ""
        if scope.state in ("PENDING", "REVIEW_REQUIRED"):
            return " *"
        return ""

    def _reference_sources(self):
        if self.profile is None:
            return []
        return [
            source
            for source in sorted(self.profile.sources, key=lambda item: item.order)
            if source.enabled
        ]

    def _reference_ids(self) -> set[str]:
        return {source.id for source in self._reference_sources()}

    def _git_destinations(self) -> dict[str, tuple[str, bool]]:
        if self.profile is not None:
            return {
                source.id: (self._repo_root_for(source.id), source.enabled)
                for source in sorted(self.profile.sources, key=lambda item: item.order)
            }
        return {
            "principal": (self._repo_root_for("principal"), True),
            "addons": (self._repo_root_for("addons"), True),
        }

    def _sync_git_bars(self) -> None:
        """Create/update one independent header control per physical reference."""
        if not hasattr(self, "git_bar_stack"):
            return
        from gipler.gui.git_bar import GitBar

        wanted = self._git_destinations()
        for destination in list(self.git_bars):
            if destination in wanted:
                continue
            bar = self.git_bars.pop(destination)
            if self._active_git_bar is bar:
                self._active_git_bar = None
            bar.deactivate()
            bar.controller.shutdown()
            self.git_bar_stack.removeWidget(bar)
            bar.deleteLater()
        for destination, (root, enabled) in wanted.items():
            bar = self.git_bars.get(destination)
            if bar is None:
                bar = GitBar(root, self)
                bar.message.connect(self.status.showMessage)
                bar.repository_changed.connect(self._on_git_repository_changed)
                bar.stage_requested.connect(self._on_git_stage_requested)
                bar.unstage_requested.connect(self._on_git_unstage_requested)
                bar.controller.operation_finished.connect(
                    self._on_git_commit_finished
                )
                bar.status_changed.connect(
                    lambda status, dest=destination: self._on_git_status_changed(
                        dest, status
                    )
                )
                bar.context_changed.connect(
                    lambda text, _tooltip, dest=destination: (
                        self._on_git_context_changed(dest, text)
                    )
                )
                bar.files_ready.connect(
                    lambda status, files, error, dest=destination: (
                        self._on_git_files_ready(dest, status, files, error)
                    )
                )
                self.git_bars[destination] = bar
                self.git_bar_stack.addWidget(bar)
            else:
                bar.set_repository(root)
            bar.setEnabled(enabled)
            if not enabled:
                bar.deactivate()
                bar.setVisible(False)
        self._refresh_active_git_bar()

    def _on_git_context_changed(self, destination: str, text: str) -> None:
        """Descripción de rama/estado Git en la barra inferior contextual."""
        if destination != self._destination:
            return
        self._git_context_text = str(text or "")
        if (
            self._view_mode == "git"
            and self.stacked.currentWidget() is getattr(self, "compare_page", None)
        ):
            self._update_counter()

    def _on_git_status_changed(self, destination: str, status) -> None:
        if destination == self._destination:
            self._refresh_active_git_bar()
            self._update_git_option(status)

    def _update_git_option(self, status=None) -> None:
        root = self._repo_root_for(self._destination)
        available = bool(root and os.path.lexists(os.path.join(root, ".git")))
        index = self.axis_a_box.findData("git")
        if index >= 0:
            self.axis_a_box.model().item(index).setEnabled(available)
        if not available and self._view_mode == "git":
            self._view_mode = "todos"
            self._exit_git_view()
            self._set_axis_b_options("todos")
            self.axis_a_box.blockSignals(True)
            self.axis_a_box.setCurrentIndex(
                self.axis_a_box.findData("todos")
            )
            self.axis_a_box.blockSignals(False)
            self.apply_filters()
            self.status.showMessage(
                _git_text("La referencia activa no tiene un repositorio Git disponible.")
            )

    def _update_comparison_context(self) -> None:
        if not hasattr(self, "comparison_context_label"):
            return
        master_root = str(self.meta.get("dev", "") or "")
        if not master_root and self.profile is not None:
            master_root = self.profile.work_dir
        master_name = (
            os.path.basename(os.path.normpath(master_root))
            if master_root else ""
        )
        if not master_name:
            master_name = (
                self.profile.name if self.profile is not None else "Maestro"
            )
        destination = getattr(self, "_destination", "")
        reference_root = (
            self._repo_root_for(destination)
            if destination
            else ""
        )
        reference_name = (
            self._reference_title(destination)
            if destination else "Sin referencia"
        )
        self.comparison_context_label.set_context(
            master_name,
            reference_name,
            master_root,
            reference_root,
        )

    def _refresh_active_git_bar(self) -> None:
        if not hasattr(self, "git_bar_stack"):
            return
        self._update_comparison_context()
        on_compare = self.stacked.currentWidget() is getattr(
            self, "compare_page", None
        )
        admin_mode = on_compare and getattr(
            self, "_inspection_view", "todos"
        ) != "todos"
        if hasattr(self, "sync_toolbar_controls"):
            show_sync_tools = self._view_mode not in ("git", "formatos")
            self.contextual_spacer.setVisible(True)
            self.sync_toolbar_controls.setVisible(show_sync_tools)
        if admin_mode:
            self._deactivate_git_bar()
            self._set_git_toolbar_visible(False)
            self._restore_sync_context()
            return
        if self._view_mode != "git" or not on_compare:
            self._deactivate_git_bar()
            self._set_git_toolbar_visible(False)
            self._restore_sync_context()
            return
        bar = self.git_bars.get(self._destination)
        if bar is None or not bar.isEnabled():
            self._deactivate_git_bar()
            self._set_git_toolbar_visible(False)
            self._restore_sync_context()
            return
        if self._active_git_bar is not bar:
            self._deactivate_git_bar()
            self._active_git_bar = bar
            bar.activate()
        bar.refresh_context()
        if self._git_state_dirty:
            self._git_state_dirty = False
            bar.refresh_status()
        self.git_bar_stack.setCurrentWidget(bar)
        self._set_git_toolbar_visible(bar.available and bar.isEnabled())
        self._schedule_splitter_restore()

    def _set_git_toolbar_visible(self, visible: bool) -> None:
        """Show/hide the bottom Git toolbar together with its content."""
        toolbar = getattr(self, "git_toolbar", None)
        if toolbar is not None:
            toolbar.setVisible(bool(visible))
        self.git_bar_stack.setVisible(bool(visible))

    def _restore_sync_context(self) -> None:
        self.context_label.setText(
            getattr(self, "_sync_context_text", "0 visibles · 0 seleccionados")
        )
        self.context_label.setToolTip(getattr(self, "_sync_context_tooltip", ""))

    def _deactivate_git_bar(self) -> None:
        if self._active_git_bar is not None:
            self._active_git_bar.deactivate()
            self._active_git_bar = None

    def _on_git_repository_changed(self, repository: str) -> None:
        self.status.showMessage(
            _git_text("Repositorio Git actualizado; recalculando la comparación…")
        )
        self.reanalyze()

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        app = QApplication.instance()
        if app is not None:
            # Identidad de escritorio: create_application() fija el nombre
            # del archivo .desktop antes de construir QApplication.
            app.setApplicationName("Gipler")
        self.setWindowTitle("Gipler")
        apply_window_icon(self)
        self.resize(1440, 900)
        self.statusBar().showMessage(_nav_text("Análisis no ejecutado (Fase 1)"))

        self._reanalyzing = False
        # Inicio es la página principal; la inspección se abre desde su
        # toolbar de referencias. No hay pestañas ni barra de navegación.
        self.nav_buttons: dict[str, QPushButton] = {}
        self.admin_buttons: dict[str, QPushButton] = {}
        self._inspection_view = "todos"
        self.global_refresh_button = make_context_icon_button(
            "refresh",
            _nav_text("Actualizar análisis"),
            self,
            icon_palette_key="texto2",
        )
        self.global_refresh_button.setObjectName("globalIconButton")
        self.global_refresh_button.clicked.connect(self._global_reanalyze)
        self.workspace_button = make_context_icon_button(
            "workspace",
            _nav_text("Espacio de trabajo: %1").replace("%1", self.profile.name),
            self,
            icon_palette_key="texto2",
        )
        self.workspace_button.setObjectName("globalIconButton")
        self.workspace_button.clicked.connect(self._show_workspace_menu)

        # Barra contextual con la misma composición
        # visual que la barra de contexto de Inicio (ver SummaryPanel).
        filter_row = QFrame()
        filter_row.setObjectName("referenceControls")
        filter_row.setFrameShape(QFrame.Shape.NoFrame)
        fr = QHBoxLayout(filter_row)
        fr.setContentsMargins(10, 8, 10, 8)
        fr.setSpacing(12)
        self.axis_a_box = FilterComboBox()
        for key in AXIS_A:
            self.axis_a_box.addItem(_nav_text(AXIS_A_LABELS.get(key, key)), key)
        if self.profile is not None:
            index = self.axis_a_box.findData("diferencias")
            if index >= 0:
                self.axis_a_box.setCurrentIndex(index)
        self.axis_a_box.setToolTip(
            _nav_text(
                "Diferencias oculta archivos idénticos sin eliminarlos del análisis. "
                "Seleccione «identical» o «todos» para consultarlos."
            )
        )
        self.axis_a_box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.axis_a_box.setFixedWidth(TOOLBAR_COMBO_WIDTH)
        self.axis_b_box = QComboBox(filter_row)
        self.axis_b_box.setVisible(False)
        self.axis_b_box.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.axis_b_box.setFixedWidth(TOOLBAR_COMBO_WIDTH)
        self._populate_axis_b_options()
        self.axis_b_box.setAccessibleName(_nav_text("Filtro de archivos"))
        self.axis_b_box.setToolTip(_nav_text("Filtrar los archivos por estado"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(_nav_text("Buscar por nombre o ruta…"))
        self.search_edit.setFixedWidth(180)
        self.search_edit.setVisible(False)
        self.inspection_page_selector = PageSelector(filter_row)
        # Alias de compatibilidad con la presentación previa.
        self.inspection_back_button = self.inspection_page_selector.option_button(
            "inicio"
        )
        self.inspection_back_button.setToolTip(_nav_text("Volver a Inicio"))
        self.inspection_back_button.setAccessibleName(_nav_text("Volver a Inicio"))
        self.reference_selector = QComboBox()
        self.reference_selector.setAccessibleName(
            _home_text("Directorio de referencia")
        )
        self.reference_selector.setToolTip(
            _home_text("Directorio de referencia")
        )
        self.reference_selector.setSizePolicy(
            QSizePolicy.Fixed, QSizePolicy.Fixed
        )
        self.reference_selector.setFixedWidth(TOOLBAR_COMBO_WIDTH)
        self.reference_selector.currentIndexChanged.connect(
            lambda _index: self._select_reference(
                str(self.reference_selector.currentData() or "")
            )
        )
        self.inspection_view_selector = self.axis_a_box
        # Internal perspective state. The visible access is the Reference
        # snapshot button; the old toolbar selector is intentionally hidden.
        self.perspective_box = QComboBox(self)
        for key in (
            PERSPECTIVE_ACTUAL,
            PERSPECTIVE_PSR_REFERENCE,
            PERSPECTIVE_PSR_MASTER,
        ):
            self.perspective_box.addItem(PERSPECTIVE_LABELS[key], key)
        self.perspective_box.setEnabled(False)
        self.perspective_box.setVisible(False)
        self.psr_context_label = make_context_label("")
        self.psr_context_label.setParent(filter_row)
        self.psr_context_label.setMinimumWidth(0)
        self.psr_context_label.setMaximumWidth(480)
        self.psr_context_label.setSizePolicy(
            QSizePolicy.Maximum, QSizePolicy.Fixed
        )
        self.psr_context_label.setVisible(False)
        self.accept_snapshot_button = QPushButton(
            _profile_text("Aceptar snapshot…"), filter_row
        )
        self.accept_snapshot_button.setObjectName("engineAcceptSnapshotButton")
        self.accept_snapshot_button.setAccessibleName(
            _profile_text("Aceptar el estado actual de la Reference como snapshot PSR")
        )
        self.accept_snapshot_button.setToolTip(
            _profile_text("Guardar una fotografía PSR del estado físico actual de la "
            "Reference seleccionada. No copia ni sincroniza archivos.")
        )
        self.accept_snapshot_button.setVisible(False)
        self.accept_snapshot_button.setEnabled(False)
        self.accept_snapshot_button.clicked.connect(
            self._start_reference_snapshot_acceptance_ui
        )
        self.cancel_snapshot_button = QPushButton(
            _profile_text("Cancelar aceptación"), filter_row
        )
        self.cancel_snapshot_button.setObjectName(
            "engineCancelSnapshotButton"
        )
        self.cancel_snapshot_button.setAccessibleName(
            _profile_text("Cancelar la aceptación del snapshot PSR en curso")
        )
        self.cancel_snapshot_button.setVisible(False)
        self.cancel_snapshot_button.setEnabled(False)
        self.cancel_snapshot_button.clicked.connect(
            self._cancel_reference_snapshot_acceptance_ui
        )
        self.perspective_box.currentIndexChanged.connect(
            self._on_perspective_changed
        )
        self.accept_snapshot_action = QAction(
            _profile_text("Aceptar estado actual de Reference…"), self
        )
        self.accept_snapshot_action.triggered.connect(
            self._start_reference_snapshot_acceptance_ui
        )
        self.initialize_scope_action = QAction(
            _profile_text("Inicializar ámbito de Reference…"), self
        )
        self.initialize_scope_action.triggered.connect(
            self._initialize_reference_scope
        )
        self.cancel_snapshot_action = QAction(
            _profile_text("Cancelar aceptación"), self
        )
        self.cancel_snapshot_action.triggered.connect(
            self._cancel_reference_snapshot_acceptance_ui
        )
        self.psr_access_button = make_context_icon_button(
            "snapshot",
            "Acciones de Reference: estado actual y snapshots PSR",
            filter_row,
            icon_palette_key="texto2",
        )
        self.psr_access_button.setObjectName("globalIconButton")
        self.psr_access_button.setAccessibleName(
            _profile_text("Acciones de la Reference activa y snapshots PSR")
        )
        self.psr_access_button.setVisible(False)
        self.psr_access_button.clicked.connect(self._show_psr_menu)
        self.scope_pending_button = QPushButton(
            _profile_text("Inicializar ámbito"), filter_row
        )
        self.scope_pending_button.setObjectName("workspaceAddButton")
        self.scope_pending_button.setVisible(False)
        self.scope_pending_button.setToolTip(
            _profile_text("La Reference activa está pendiente de inicialización del ámbito.")
        )
        self.scope_pending_button.clicked.connect(
            self._initialize_reference_scope
        )
        reference_label = QLabel(_home_text("Directorio de referencia"))
        reference_label.setBuddy(self.reference_selector)
        reference_label.setAccessibleName(
            _home_text("Directorio de referencia")
        )
        reference_label.setObjectName("contextLabel")
        view_label = QLabel(_nav_text("Vista"))
        view_label.setBuddy(self.axis_a_box)
        view_label.setAccessibleName(_nav_text("Etiqueta de tipo de vista"))
        view_label.setObjectName("contextLabel")
        self.view_label = view_label
        filter_label = QLabel(_nav_text("Filtro"), filter_row)
        filter_label.setBuddy(self.axis_b_box)
        filter_label.setAccessibleName(_nav_text("Etiqueta de filtro de archivos"))
        filter_label.setObjectName("contextLabel")
        filter_label.setVisible(False)
        self.filter_label = filter_label
        self.filter_menu = QMenu(self)
        self.filter_menu.aboutToShow.connect(self._rebuild_filter_menu)
        self.axis_a_box.filter_button.setMenu(self.filter_menu)
        self.filter_button = self.axis_a_box.filter_button
        self.inspection_workspace_button = make_context_icon_button(
            "workspace",
            _nav_text("Espacio de trabajo: %1").replace(
                "%1", self.profile.name if self.profile is not None else ""
            ),
            filter_row,
            icon_palette_key="texto2",
        )
        self.inspection_workspace_button.setObjectName("globalIconButton")
        self.inspection_workspace_button.clicked.connect(
            self._show_workspace_menu
        )
        self.visible_counter = make_context_label(_nav_text("%1 visibles · %2 seleccionados").replace("%1", "0").replace("%2", "0"))
        self.context_label = self.visible_counter
        self._sync_context_text = self.visible_counter.text()
        self._sync_context_tooltip = _nav_text(
            "Elementos visibles y seleccionados en la vista actual"
        )
        self.search_button = make_context_icon_button(
            "search", _nav_text("Buscar por nombre o ruta"), self
        )
        self.search_button.setCheckable(True)
        self.search_button.setAccessibleName(_nav_text("Mostrar u ocultar búsqueda"))
        self.search_button.toggled.connect(self._toggle_search)
        fr.addWidget(self.inspection_workspace_button)
        fr.addWidget(self.inspection_page_selector)
        fr.addWidget(
            make_label_control_pair(
                reference_label, self.reference_selector, filter_row
            )
        )
        fr.addWidget(
            make_label_control_pair(view_label, self.axis_a_box, filter_row)
        )
        self.filter_bar = filter_row
        self.sync_toolbar_controls = QWidget(filter_row)
        sync_controls_layout = QHBoxLayout(self.sync_toolbar_controls)
        sync_controls_layout.setContentsMargins(0, 0, 0, 0)
        sync_controls_layout.setSpacing(12)
        # El campo precede a la lupa: al aparecer, el grupo crece hacia la
        # izquierda y la lupa conserva su posición (el grupo está anclado a la
        # derecha por el espaciador expansible anterior).
        sync_controls_layout.addWidget(self.search_edit)
        sync_controls_layout.addWidget(self.search_button)
        self.contextual_spacer = QWidget(filter_row)
        self.contextual_spacer.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Fixed
        )
        self.axis_a_box.currentIndexChanged.connect(self._on_axis_a_index_changed)
        self.axis_b_box.currentIndexChanged.connect(self._on_axis_b_index_changed)
        self.search_edit.textChanged.connect(self._on_search_text_changed)

        # Zona principal: QStackedWidget (Inicio | comparación).
        self.stacked = QStackedWidget()
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        self.inicio_panel = SummaryPanel()
        self.inicio_panel.setMaximumHeight(100000)
        self.inicio_panel.set_toolbar_action(self.workspace_button)
        self.inicio_panel.set_workspace_identity_action(
            self.global_refresh_button
        )
        self.home_filter_button = self.inicio_panel.view_selector.filter_button
        self.home_filter_button.setMenu(self.filter_menu)
        # Misma altura exterior que el combo Vista en ambas páginas.
        self.inicio_panel.page_selector.match_height(
            self.inicio_panel.view_selector
        )
        self.inspection_page_selector.match_height(self.axis_a_box)
        self.comparison_context_label = self.inicio_panel.workspace_identity_label
        self.inicio_panel.open_requested.connect(self.open_comparison)
        self.inicio_panel.exclude_requested.connect(
            lambda row: self.exclude_path(
                row.path, self._path_is_dir(row.path)
            )
        )
        self.inicio_panel.indeterminate_requested.connect(
            self._mark_indeterminate
        )
        self.inicio_panel.explorer_requested.connect(self._open_relevant_in_explorer)
        self.inicio_panel.copy_selection_changed.connect(
            self._on_home_copy_selection_changed
        )
        self.inicio_panel.assign_requested.connect(self._assign_new_file)
        self.inicio_panel.reference_changed.connect(
            self._select_reference
        )
        self.inicio_panel.inspection_requested.connect(self._show_diferencias)
        self.inicio_panel.page_selector.page_selected.connect(
            self._on_page_selected
        )
        self.inspection_page_selector.page_selected.connect(
            self._on_page_selected
        )
        self.differences_button = self.inicio_panel.btn_inspection
        self.inspection_view_selector = None
        self.inicio_panel.copy_requested.connect(self._copy_row_to_destination)
        self.inicio_panel.incorporate_requested.connect(
            self._incorporate_reference_to_master
        )
        self.inicio_panel.plan_operations_requested.connect(
            self._prepare_engine_operations
        )
        self.inicio_panel.sync_authorize_requested.connect(
            self._authorize_sync_mode
        )
        self.inicio_panel.sync_exit_requested.connect(
            self._exit_sync_mode
        )
        self.inicio_panel.plan_select_requested.connect(
            self._select_plan_authorizable
        )
        self.inicio_panel.select_indeterminate_requested.connect(
            self._select_plan_for_indeterminate
        )
        self.inicio_panel.select_exclude_requested.connect(
            self._select_plan_for_exclude
        )
        self.inicio_panel.plan_authorize_requested.connect(
            self._authorize_plan_selected
        )
        self.inicio_panel.plan_reject_requested.connect(
            self._reject_plan_selected
        )
        self.inicio_panel.plan_execute_requested.connect(
            self._execute_plan_authorized
        )
        self.inicio_panel.plan_exit_requested.connect(
            self._exit_plan_mode
        )
        self.inicio_panel.plan_authorize_operation_requested.connect(
            self._authorize_plan_operation
        )
        self.inicio_panel.plan_reject_operation_requested.connect(
            self._reject_plan_operation
        )
        self.inicio_panel.select_all_requested.connect(
            self._select_all_visible_files
        )
        self.inicio_panel.deselect_all_requested.connect(
            self._deselect_all_visible_files
        )
        self.inicio_panel.delete_requested.connect(
            lambda row: self._delete_row(row, "home")
        )
        self.inicio_panel.discard_requested.connect(
            lambda row: self._discard_row(row, "home")
        )
        self.btn_execute = self.inicio_panel.btn_execute
        self.btn_plan_operations = self.inicio_panel.btn_plan_operations
        self.btn_execute.clicked.connect(self._execute_from_panel)
        self.btn_safe = self.inicio_panel.btn_safe
        self.btn_safe.clicked.connect(self.select_safe_visible)
        self.btn_sync = self.inicio_panel.btn_sync
        self.btn_sync.clicked.connect(self._on_sync_requested)
        splitter = QSplitter(Qt.Horizontal)
        self.dev_panel = ComparisonPanel(_nav_text("Dev"), role=MASTER)
        self.dest_panel = ComparisonPanel(_nav_text("Repositorio"), role=REFERENCE)
        self.dest_panel.set_reference_mode(True)
        self.dest_panel.set_header_action(self.psr_access_button)
        self.git_bar_stack = QStackedWidget()
        self.git_bar_stack.setSizePolicy(
            QSizePolicy.Maximum, QSizePolicy.Fixed
        )
        self.git_bar_stack.setVisible(False)
        # Barra Git integrada en el panel de referencia: bajo el encabezado y
        # sobre «Seleccionar todos». Sin marco flotante; los controles se
        # agrupan a la derecha ocupando el ancho disponible del panel.
        self.git_toolbar = QWidget(self.dest_panel)
        self.git_toolbar.setVisible(False)
        git_toolbar_layout = QHBoxLayout(self.git_toolbar)
        git_toolbar_layout.setContentsMargins(0, 0, 0, 0)
        git_toolbar_layout.setSpacing(8)
        git_toolbar_layout.addWidget(self.git_bar_stack, 0)
        # Fila única: «Seleccionar todos» a la izquierda y los controles Git
        # agrupados a la derecha dentro de la misma barra del panel.
        self.dest_panel.set_commit_bar_action(self.git_toolbar)
        self.dest_panel.select_all_commit_changed.connect(
            self._on_select_all_commit_changed
        )
        self.dest_panel.set_title(
            self._reference_title(self._destination),
            tooltip=self._repo_root_for(self._destination),
        )
        # Cada panel y su pie viven en el mismo sector del splitter: la
        # división inferior coincide por construcción con la superior.
        self.master_footer = PanelFooter()
        self.reference_footer = PanelFooter()
        master_pane = QWidget()
        master_layout = QVBoxLayout(master_pane)
        master_layout.setContentsMargins(0, 0, 0, 0)
        master_layout.setSpacing(0)
        master_layout.addWidget(self.dev_panel, 1)
        master_layout.addWidget(self.master_footer, 0)
        reference_pane = QWidget()
        reference_layout = QVBoxLayout(reference_pane)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_layout.setSpacing(0)
        reference_layout.addWidget(self.dest_panel, 1)
        reference_layout.addWidget(self.reference_footer, 0)
        self.master_pane = master_pane
        self.reference_pane = reference_pane
        splitter.addWidget(master_pane)
        splitter.addWidget(reference_pane)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setHandleWidth(1)
        self.splitter = splitter
        # Posición elegida por el usuario: se conserva entre vistas. Algunas
        # vistas (Git) elevan el ancho mínimo del panel derecho y QSplitter
        # desplazaría el separador sin devolverlo; aquí se recuerda y restaura.
        self._splitter_sizes: list[int] | None = None
        # Proporción del divisor: 50/50 salvo ajuste manual (persistido).
        from gipler.config import load_differences_splitter_ratio

        self._splitter_ratio = load_differences_splitter_ratio()
        self._splitter_applying = False
        splitter.splitterMoved.connect(self._remember_splitter_sizes)
        splitter.splitterMoved.connect(self._remember_splitter_ratio)
        splitter.installEventFilter(self)
        self.comparison_content = splitter
        self.admin_master_panel = ComparisonPanel(_nav_text("Dev"), role=MASTER)
        self.admin_reference_panel = ComparisonPanel(
            self._reference_title(self._destination), role=REFERENCE
        )
        self.admin_reference_panel.set_reference_mode(True)
        admin_splitter = QSplitter(Qt.Horizontal)
        admin_splitter.addWidget(self.admin_master_panel)
        admin_splitter.addWidget(self.admin_reference_panel)
        admin_splitter.setStretchFactor(0, 1)
        admin_splitter.setStretchFactor(1, 1)
        self.admin_inspection_splitter = admin_splitter
        self.inspection_content_stack = QStackedWidget()
        self.inspection_content_stack.addWidget(splitter)
        self.inspection_content_stack.addWidget(admin_splitter)
        central_layout.addWidget(filter_row)
        filter_row.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        fr.addWidget(self.contextual_spacer)
        fr.addWidget(self.scope_pending_button)
        # El contador ya se presenta en la etiqueta dinámica inferior; aquí
        # sólo permanece el control de búsqueda.
        self.context_label.setVisible(False)
        fr.addWidget(self.sync_toolbar_controls)
        inspection_content = QWidget()
        inspection_content_layout = QVBoxLayout(inspection_content)
        inspection_content_layout.setContentsMargins(*PAGE_CONTENT_MARGINS)
        inspection_content_layout.setSpacing(0)
        inspection_content_layout.addWidget(self.inspection_content_stack)
        central_layout.addWidget(inspection_content, 1)
        self.inspection_content_stack.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding
        )
        central_layout.setStretch(1, 1)
        self.bottom_splitter = QSplitter(Qt.Horizontal)
        self.bottom_splitter.addWidget(central)
        central.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        compare_page = QWidget()
        compare_layout = QVBoxLayout(compare_page)
        compare_layout.setContentsMargins(0, 0, 0, 0)
        compare_layout.addWidget(central)
        self.compare_page = compare_page
        self.stacked.addWidget(self.inicio_panel)
        self.stacked.addWidget(compare_page)
        if self.profile is not None:
            self._refresh_profile_admin_pages()
        self.setCentralWidget(self.stacked)
        # Leyenda cromática compartida (discreta).
        x = 1

        legend = QWidget()
        leg = QHBoxLayout(legend)
        from gipler.gui.theme import PALETTES

        self.legend_labels: dict[str, QLabel] = {}
        for label, theme_key in (
            ("Nuevo en Dev (verde)", "new_in_dev"),
            ("Modificado (azul)", "modified_in_dev"),
            ("Ambiguo/advertencias (naranja)", "ambiguous"),
            ("Idéntico (gris)", "identical"),
            ("No comparable (violeta)", "not_comparable"),
            ("* sincronizado con diferencia Git", ""),
            ("⌀ diferencia de permisos Dev→repo", ""),
        ):
            lab = QLabel(_nav_text(label))
            lab._actual_text = label
            lab._historical_text = {
                "Nuevo en Dev (verde)": "Añadido (verde)",
                "Modificado (azul)": "Contenido diferente (azul)",
                "Ambiguo/advertencias (naranja)": "Advertencias (naranja)",
                "Idéntico (gris)": "Sin cambios (gris)",
                "No comparable (violeta)": "No comparable (violeta)",
                "* sincronizado con diferencia Git": "",
                "⌀ diferencia de permisos Dev→repo": "⌀ diferencia de permisos",
            }.get(label, label)
            self.legend_labels[label] = lab
            leg.addWidget(lab)
        self.statusBar().addPermanentWidget(legend)

        self.status = PaddedStatusBar()
        for footer in (self.master_footer, self.reference_footer):
            footer.label.setFont(self.status.font())
        self.status.set_message_target(self.reference_footer)
        self.analysis_activity = ActivityDots(self.status)
        self.status.addPermanentWidget(self.analysis_activity, 0)
        self.analysis_activity.set_active(False)
        self.analysis_activity.setVisible(False)
        self.setStatusBar(self.status)
        self.status.showMessage(_nav_text("Listo"))
        self._show_inicio()

    def _teardown_engine_controllers(self, reason: str = "engine context changed") -> None:
        analysis = self._engine_controller
        if analysis is not None:
            try:
                if analysis.is_running():
                    analysis.cancel()
            except Exception:
                pass
            try:
                analysis.reset()
            except Exception:
                pass
            try:
                analysis.deleteLater()
            except Exception:
                pass
        operations = self._engine_operations_controller
        if operations is not None:
            try:
                if operations.is_executing:
                    operations.cancel_execution()
            except Exception:
                pass
            try:
                operations.invalidate(reason)
            except Exception:
                pass
            try:
                operations.reset()
            except Exception:
                pass
            try:
                operations.deleteLater()
            except Exception:
                pass
        tree_operations = self._engine_tree_controller
        if tree_operations is not None:
            try:
                if tree_operations.is_executing:
                    tree_operations.cancel_execution()
            except Exception:
                pass
            try:
                tree_operations.invalidate(reason)
            except Exception:
                pass
            try:
                tree_operations.reset()
            except Exception:
                pass
            try:
                tree_operations.deleteLater()
            except Exception:
                pass
        if self._tree_operation_dialog is not None:
            try:
                self._tree_operation_dialog.close()
            except Exception:
                pass
            self._tree_operation_dialog = None
        if self._sync_review_dialog is not None:
            try:
                self._sync_review_dialog.close()
            except Exception:
                pass
            self._sync_review_dialog = None
        if getattr(self, "_sync_mode_active", False):
            try:
                self.inicio_panel.exit_sync_mode()
            except Exception:
                pass
            self._sync_mode_active = False
            self._sync_mode_proposal = None
        if getattr(self, "_plan_mode_active", False):
            try:
                self.inicio_panel.exit_plan_mode()
            except Exception:
                pass
            self._plan_mode_active = False
            self._plan_mode_view = None
        if hasattr(self, "_post_execution_refresh"):
            self._post_execution_refresh.analysis_finished()
        self._engine_controller = None
        self._engine_operations_controller = None
        self._engine_tree_controller = None
        self._engine_busy = False
        self._set_analysis_activity(False)
        self._engine_result = None
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        self._engine_psr_requires_new_analysis = False
        self._engine_perspective = PERSPECTIVE_ACTUAL
        if hasattr(self, "perspective_box"):
            self.perspective_box.blockSignals(True)
            target = self.perspective_box.findData(PERSPECTIVE_ACTUAL)
            self.perspective_box.setCurrentIndex(target if target >= 0 else 0)
            self.perspective_box.blockSignals(False)
            self.perspective_box.setEnabled(False)
        if hasattr(self, "psr_context_label"):
            self.psr_context_label.clear()
            self.psr_context_label.setVisible(False)
        if hasattr(self, "accept_snapshot_button"):
            self.accept_snapshot_button.setEnabled(False)
            self.accept_snapshot_button.setVisible(False)
        if (
            hasattr(self, "cancel_snapshot_button")
            and not self._snapshot_acceptance_active()
        ):
            self.cancel_snapshot_button.setVisible(False)
            self.cancel_snapshot_button.setEnabled(False)
        if hasattr(self, "axis_a_box"):
            self._set_axis_a_perspective(False)
        if hasattr(self, "dev_panel"):
            self._set_perspective_titles(None, PERSPECTIVE_ACTUAL)
        if self._operation_plan_dialog is not None:
            self._operation_plan_dialog.close()
            self._operation_plan_dialog = None
        if hasattr(self, "btn_plan_operations"):
            self.btn_plan_operations.setEnabled(False)

    def _invalidate_engine_context(self, reason: str) -> None:
        self._teardown_engine_controllers(reason)

    def _activate_engine_container(self, container) -> None:
        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _workspace_text("Espere a que termine la aceptación del snapshot antes de "
                "cambiar de Workspace.")
            )
            return
        self._teardown_engine_controllers("engine workspace changed")
        self._engine_container = container
        self.engine_facade = container.facade if container is not None else None
        self._workspace_adapter = None
        self._engine_workspace_revision = ""
        if container is not None:
            from gipler.gui.workspace_context import WorkspaceContextAdapter
            self._workspace_adapter = WorkspaceContextAdapter(
                container.facade, self.profile.id
            )
        self._engine_result = None
        self._engine_busy = False
        if container is not None:
            self._setup_engine_analysis()
            if hasattr(container.facade, "open_workspace"):
                self._validate_engine_reference_selection()
            self._refresh_profile_admin_pages()
            self._update_scope_pending_notice()
            if self._engine_analysis_active():
                self._clear_engine_comparison()
                self._start_engine_analysis_if_idle()
        elif hasattr(self, "btn_plan_operations"):
            self.btn_plan_operations.setEnabled(False)

    def _setup_engine_analysis(self) -> None:
        if (
            self._engine_controller is not None
            or self._engine_operations_controller is not None
            or self._engine_tree_controller is not None
        ):
            self._teardown_engine_controllers("engine controllers reinitialized")
        if self.engine_facade is None:
            if hasattr(self, "perspective_box"):
                self.perspective_box.setEnabled(False)
            if hasattr(self, "btn_plan_operations"):
                self.btn_plan_operations.setEnabled(False)
            return
        from gipler.gui.engine_analysis import EngineAnalysisController
        from gipler.gui.engine_operations import EngineOperationsController
        from gipler.gui.engine_tree_operations import (
            EngineTreeOperationsController,
        )

        controller = EngineAnalysisController(self.engine_facade, self)
        self._engine_controller = controller
        controller.status_changed.connect(
            lambda status, source=controller: self._on_engine_status(
                status, source
            )
        )
        controller.result_ready.connect(
            lambda result, source=controller: self._on_engine_result(
                result, source
            )
        )
        controller.failed.connect(
            lambda message, source=controller: self._on_engine_failed(
                message, source
            )
        )
        controller.cancelled.connect(
            lambda status, source=controller: self._on_engine_cancelled(
                status, source
            )
        )
        operations = EngineOperationsController(self.engine_facade, self)
        self._engine_operations_controller = operations
        operations.failed.connect(
            lambda message, source=operations: self._on_engine_operations_failed(
                message, source
            )
        )
        operations.invalidated.connect(
            lambda message, source=operations: self._on_engine_operations_invalidated(
                message, source
            )
        )
        operations.plan_updated.connect(
            lambda plan, source=operations: self._on_engine_plan_updated(
                plan, source
            )
        )
        operations.execution_started.connect(
            lambda handle, source=operations: self._on_engine_execution_started(
                handle, source
            )
        )
        operations.operation_result_updated.connect(
            lambda result, source=operations: self._on_engine_operation_result(
                result, source
            )
        )
        operations.execution_failed.connect(
            lambda message, source=operations: self._on_engine_execution_failed(
                message, source
            )
        )
        operations.execution_finished.connect(
            lambda result, source=operations: self._on_engine_execution_finished(
                result, source
            )
        )
        operations.execution_cancelling.connect(
            lambda status, source=operations: self._on_engine_execution_cancelling(
                status, source
            )
        )
        operations.execution_uncertain.connect(
            lambda status, source=operations: self._on_engine_execution_uncertain(
                status, source
            )
        )
        operations.reconciliation_required.connect(
            self._on_reconciliation_required
        )
        operations.execution_cancelled.connect(
            lambda status, source=operations: self._on_engine_execution_cancelled(
                status, source
            )
        )
        tree_operations = EngineTreeOperationsController(self.engine_facade, self)
        self._engine_tree_controller = tree_operations
        tree_operations.failed.connect(
            lambda message, source=tree_operations: self._on_tree_operation_message(
                f"Árbol: {message}", source
            )
        )
        tree_operations.invalidated.connect(
            lambda message, source=tree_operations: self._on_tree_operation_message(
                f"Plan de árbol invalidado: {message}", source
            )
        )
        tree_operations.execution_finished.connect(
            lambda result, source=tree_operations: self._on_tree_operation_finished(
                result, source
            )
        )
        tree_operations.execution_failed.connect(
            lambda message, source=tree_operations: self._on_tree_operation_finished(
                None, source, message
            )
        )
        tree_operations.execution_cancelled.connect(
            lambda status, source=tree_operations: self._on_tree_operation_finished(
                None, source, "cancelado"
            )
        )
        if hasattr(self, "perspective_box"):
            self.perspective_box.setEnabled(
                self._engine_analysis_supported()
            )
        self._sync_perspective_controls()
        self._update_accept_snapshot_button()

    def _show_engine_operation_dialog(self, plan) -> None:
        from gipler.gui.operation_plan_dialog import OperationPlanDialog

        if self._operation_plan_dialog is not None:
            self._operation_plan_dialog.close()
            self._operation_plan_dialog = None
        dialog = OperationPlanDialog(
            plan, self._engine_operations_controller, self
        )
        dialog.finished.connect(self._on_operation_plan_dialog_finished)
        self._operation_plan_dialog = dialog
        dialog.show()

    def _prepare_engine_context_copy(self, row, direction: str) -> None:
        if not self._require_operational_perspective("Copiar"):
            return
        if not self._engine_analysis_supported():
            return
        result = self._engine_result
        controller = self._engine_operations_controller
        if result is None or controller is None:
            self.status.showMessage(
                _copy_text("Ejecute primero un análisis nuevo antes de copiar esta fila.")
            )
            return
        if getattr(result, "reference_id", "") != self._destination:
            self.status.showMessage(
                _copy_text("El análisis no corresponde a la referencia activa.")
            )
            return
        key = selection_key_for(row)
        eligible = (
            self._engine_eligible_keys
            if direction == "MASTER_TO_REFERENCE"
            else self._engine_reverse_eligible_keys
        )
        if key is None or key not in eligible:
            self.status.showMessage(
                _copy_text("La fila ya no es elegible para una operación contextual.")
            )
            return
        path = str(getattr(row, "path", "") or "")
        if not path:
            self.status.showMessage(
                _copy_text("La fila no tiene una ruta operativa válida.")
            )
            return
        controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )
        plan = controller.prepare_plan(
            selection=(path,), direction=direction
        )
        if plan is None:
            self.status.showMessage(
                _copy_text("No se pudo preparar el plan contextual; revise el estado del motor.")
            )
            return
        if not plan.operations:
            self.status.showMessage(
                _copy_text("No hay una operación válida para esta fila en la dirección solicitada.")
            )
            return
        self._show_engine_operation_dialog(plan)
        self.status.showMessage(
            _copy_text("Plan contextual preparado. Autorice la operación individualmente.")
        )

    def _select_all_visible_files(self) -> None:
        if self._plan_mode_active:
            # Toggle único sobre el mismo modelo de selección del plan.
            panel = self.inicio_panel
            eligible = panel._plan_eligible_ids()
            if eligible and eligible <= set(panel._plan_selected_ids):
                self._restore_plan_actions()
                panel._replace_plan_selection(set())
            else:
                panel._replace_plan_selection(eligible)
            return
        if (
            self._engine_analysis_supported()
            and not self._perspective_allows_operations()
        ):
            self.status.showMessage(
                _copy_text("La selección operativa no está disponible en una perspectiva histórica.")
            )
            return
        keys = self.inicio_panel.visible_selectable_keys()
        keys &= self._active_eligible_keys()
        keys = {key for key in keys if key[0] == self._destination}
        if not keys:
            self.status.showMessage(
                _copy_text("No hay archivos elegibles visibles para seleccionar.")
            )
            return
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.keys.update(keys)
        self._after_selection_change(before)
        if set(self.selection_ctrl.keys) != before:
            self.status.showMessage(
                _nav_text(
                    "Seleccionado: %n archivo elegible visible.",
                    len(keys),
                )
            )

    def _deselect_all_visible_files(self) -> None:
        if self._plan_mode_active:
            self.inicio_panel.set_plan_items_checked(False)
            return
        if (
            self._engine_analysis_supported()
            and not self._perspective_allows_operations()
        ):
            self.status.showMessage(
                _copy_text("La selección operativa no está disponible en una perspectiva histórica.")
            )
            return
        keys = self.inicio_panel.visible_selectable_keys()
        keys &= self._active_eligible_keys()
        keys = {key for key in keys if key[0] == self._destination}
        visible_selected = keys & set(self.selection_ctrl.keys)
        if not visible_selected:
            self.status.showMessage(
                _copy_text("No hay selecciones elegibles visibles para desmarcar.")
            )
            return
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.keys.difference_update(visible_selected)
        self._after_selection_change(before)
        self.status.showMessage(
            _nav_text(
                "Desmarcado: %n archivo elegible visible.",
                len(visible_selected),
            )
        )

    def _engine_selected_keys(self) -> set[tuple[str, str]]:
        return {
            key for key in self.selection_ctrl.keys
            if key[0] == self._destination
        }

    def _engine_selected_eligible_keys(self) -> set[tuple[str, str]]:
        return self._engine_selected_keys() & set(self._engine_eligible_keys)

    def _engine_operation_reason(
        self, *, quick_sync: bool = False, require_selection: bool = True
    ) -> str:
        if not self._engine_analysis_supported():
            if quick_sync or self._engine_operations_controller is None:
                return (
                    "La sincronización rápida solo está disponible en modo motor."
                )
        if self._engine_perspective != PERSPECTIVE_ACTUAL:
            return "La perspectiva histórica PSR no admite operaciones."
        controller = self._engine_operations_controller
        if controller is None:
            return "Operations del motor no está disponible en esta sesión."
        if controller.is_executing or self._quick_sync_active:
            return "Hay una ejecución de operaciones en curso."
        if quick_sync and self._operation_plan_dialog is not None:
            return "Cierre el diálogo de planificación antes de sincronizar."
        result = self._engine_result
        if result is None:
            return "Ejecute primero un análisis nuevo del motor."
        if getattr(result, "reference_id", "") != self._destination:
            return "El análisis no corresponde a la Reference activa; actualícelo."
        if getattr(result, "validity", None) is not Validity.COMPLETE:
            return "El análisis debe estar completo para operar."
        if getattr(result, "freshness", None) is not Freshness.CURRENT:
            return "El análisis debe actualizarse antes de operar."
        if getattr(result, "scope_state", "LEGACY") not in (
            "LEGACY", "COMPLETE",
        ):
            return "El ámbito de la Reference no está listo para operar."
        if quick_sync and not self._engine_destination_ready(result.reference_id):
            return (
                "La Reference activa no tiene un destino de sincronización "
                "disponible."
            )
        if require_selection:
            selected = self._engine_selected_keys()
            if not selected:
                return "Marque al menos un archivo elegible."
            if not (selected & self._engine_eligible_keys):
                return (
                    "La selección no contiene archivos elegibles para "
                    "Master → Reference."
                )
        return ""

    def _clear_engine_plan_indicators(self) -> None:
        self._engine_plan_indicators = None
        self._engine_plan_selection_keys = frozenset()
        self._refresh_engine_copy_indicators()

    def _remember_engine_plan(self, plan, selected_keys) -> None:
        if plan is None:
            return
        operations = tuple(getattr(plan, "operations", ()) or ())
        safe = sum(
            1 for operation in operations
            if getattr(operation, "execution_class", "") == "SAFE"
        )
        authorization = sum(
            1 for operation in operations
            if getattr(operation, "execution_class", "") == "REQUIRES_AUTHORIZATION"
        )
        blocked = sum(
            1 for operation in operations
            if getattr(operation, "execution_class", "") == "BLOCKED"
        )
        selected = frozenset(selected_keys or ())
        plan_paths = {
            operation.relative_path for operation in operations
        }
        blocked += len({
            path for _reference_id, path in selected
            if path not in plan_paths
        })
        self._engine_plan_indicators = {
            "safe": safe,
            "authorization": authorization,
            "blocked": blocked,
        }
        self._engine_plan_selection_keys = selected
        self._refresh_engine_copy_indicators()

    def _refresh_engine_copy_indicators(self) -> None:
        if not hasattr(self, "inicio_panel"):
            return
        if not self._engine_analysis_supported():
            return
        selected_count = len(self._engine_selected_keys())
        current = frozenset(self._engine_selected_keys())
        values = self._engine_plan_indicators
        if values is None or current != self._engine_plan_selection_keys:
            safe = authorization = blocked = None
        else:
            safe = values["safe"]
            authorization = values["authorization"]
            blocked = values["blocked"]
        self.inicio_panel.set_engine_copy_counts(
            selected_count, safe, authorization, blocked
        )

    def _confirm_quick_sync(
        self, reference_name: str, safe: int, pending: int, blocked: int
    ) -> bool:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(_home_text("Sincronizar"))
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            _copy_text(
                "Se ejecutará %n operación segura de Master a %1.",
                safe,
            ).replace("%1", reference_name)
        )
        details = []
        if pending:
            details.append(
                _copy_text(
                    "Hay %n operación que requiere autorización y no se "
                    "ejecutará automáticamente.",
                    pending,
                )
            )
        if blocked:
            details.append(
                _copy_text(
                    "Hay %n operación bloqueada o no elegible que no se "
                    "ejecutará.",
                    blocked,
                )
            )
        if details:
            box.setInformativeText(" ".join(details))
        confirm = box.addButton(
            _home_text("Sincronizar"), QMessageBox.ButtonRole.AcceptRole
        )
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(confirm)
        box.exec()
        return box.clickedButton() is confirm

    def _show_quick_sync_result(self, text: str) -> None:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(self, _home_text("Sincronizar"), text)

    def _prepare_post_execution_refresh(self, _result=None, _message: str = "") -> None:
        """Invalidate operation presentation state before the new analysis."""
        self._quick_sync_active = False
        self._quick_sync_context = None
        self._clear_engine_plan_indicators()
        # Las modificaciones físicas ya terminaron: el estado Git mostrado
        # deja de ser fiable y se actualiza una sola vez por operación.
        self._mark_git_state_dirty()

    def _mark_git_state_dirty(self) -> None:
        """Invalida el estado Git tras modificar archivos (sin reanalizar)."""
        self._git_state_dirty = True
        bar = getattr(self, "_active_git_bar", None)
        if bar is not None:
            bar.refresh_status()

    def _finish_quick_sync(self, result, message: str = "") -> bool:
        if not self._quick_sync_active:
            return False
        from gipler.gui.engine_operations import operation_result_message

        context = self._quick_sync_context or {}
        safe_ids = set(context.get("safe_ids", ()) or ())
        items = tuple(
            item for item in (getattr(result, "results", ()) or ())
            if hasattr(item, "get")
            and (
                not safe_ids
                or str(item.get("operation_id", "")) in safe_ids
            )
        )
        safe_result = None
        if items:
            from types import SimpleNamespace

            safe_result = SimpleNamespace(
                results=items,
                status=getattr(result, "status", None),
            )
        uncertain = (
            getattr(result, "status", None) is ItemResultStatus.UNCONFIRMED
            or "persistencia incierta" in str(message or "").casefold()
            or "resultado pendiente de confirmación" in str(message or "").casefold()
        )
        if uncertain:
            message_text = str(message or "").strip()
            detail = (
                operation_result_message(safe_result)
                if getattr(result, "status", None) is ItemResultStatus.UNCONFIRMED
                else ""
            )
            if detail:
                if (
                    "persistencia incierta" in message_text.casefold()
                    or "resultado pendiente" in message_text.casefold()
                ):
                    summary = (
                        f"{message_text}\n\n{detail}" if message_text else detail
                    )
                else:
                    summary = detail
            else:
                summary = message_text or (
                    "Resultado pendiente de confirmación durable."
                )
        else:
            summary = (
                operation_result_message(safe_result)
                or message
                or "Ejecución finalizada sin resultados."
            )
        pending = int(context.get("pending", 0) or 0)
        blocked = int(context.get("blocked", 0) or 0)
        lines = [summary]
        if pending:
            lines.append(
                f"Pendientes de autorización (no ejecutadas): {pending}."
            )
        if blocked:
            lines.append(
                f"Bloqueadas o no elegibles (no ejecutadas): {blocked}."
            )
        self._show_quick_sync_result("\n\n".join(lines))
        self.status.showMessage(summary)
        self._quick_sync_active = False
        self._quick_sync_context = None
        self._clear_engine_plan_indicators()
        try:
            self._global_reanalyze()
        except Exception:
            self.status.showMessage(
                summary + " · Actualice el análisis manualmente."
            )
        return True

    def _quick_sync_engine_operations(self) -> None:
        reason = self._engine_operation_reason(quick_sync=True)
        if reason:
            self.status.showMessage(_home_text("Sincronizar: %1").replace("%1", reason))
            return
        from PySide6.QtWidgets import QMessageBox

        result = self._engine_result
        controller = self._engine_operations_controller
        controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )
        valid = self._engine_selected_eligible_keys()
        selected_paths = tuple(sorted({
            path for _reference_id, path in valid
        }))
        plan = controller.prepare_plan(
            selection=selected_paths,
            direction="MASTER_TO_REFERENCE",
        )
        if plan is None:
            self.status.showMessage(
                _copy_text("No se pudo preparar la sincronización; revise el estado del motor.")
            )
            return
        selected_keys = self._engine_selected_keys()
        self._remember_engine_plan(plan, selected_keys)
        operations = tuple(plan.operations)
        safe_ops = [
            operation for operation in operations
            if getattr(operation, "execution_class", "") == "SAFE"
        ]
        pending_ops = [
            operation for operation in operations
            if getattr(operation, "execution_class", "")
            == "REQUIRES_AUTHORIZATION"
        ]
        blocked_ops = [
            operation for operation in operations
            if getattr(operation, "execution_class", "") == "BLOCKED"
        ]
        plan_paths = {operation.relative_path for operation in operations}
        blocked_count = len(blocked_ops) + len({
            path for _reference_id, path in selected_keys
            if path not in plan_paths
        })
        if not safe_ops:
            text = "No hay operaciones seguras para ejecutar automáticamente."
            if pending_ops:
                text += " " + _copy_text(
                    "Hay %n operación que requiere autorización y puede "
                    "revisarse con «Planificar operaciones…».",
                    len(pending_ops),
                )
            if blocked_count:
                text += " " + _copy_text(
                    "Hay %n operación bloqueada o no elegible.",
                    blocked_count,
                )
            QMessageBox.information(self, _home_text("Sincronizar"), text)
            self.status.showMessage(text)
            return
        if not self._confirm_quick_sync(
            self._reference_title(self._destination),
            len(safe_ops),
            len(pending_ops),
            blocked_count,
        ):
            self.status.showMessage(_copy_text("Sincronización cancelada; no se ejecutó nada."))
            return
        for operation in safe_ops:
            if controller.authorize_operation(operation.operation_id) is None:
                self.status.showMessage(
                    _copy_text("No se pudieron autorizar las operaciones seguras; "
                    "no se ejecutó nada.")
                )
                return
        self._quick_sync_active = True
        self._quick_sync_context = {
            "safe": len(safe_ops),
            "pending": len(pending_ops),
            "blocked": blocked_count,
            "plan_id": plan.plan_id,
            "reference_id": result.reference_id,
            "safe_ids": tuple(
                operation.operation_id for operation in safe_ops
            ),
        }
        if controller.start_execution() is None:
            self._quick_sync_active = False
            self._quick_sync_context = None
            self.status.showMessage(
                _copy_text("No se pudo iniciar la ejecución de sincronización.")
            )
            return
        if self._quick_sync_active:
            self.status.showMessage(
                _copy_text(
                    "Sincronizando %n operación segura…",
                    len(safe_ops),
                )
            )
        self._sync_perspective_controls()

    def _on_sync_requested(self) -> None:
        if not self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La sincronización rápida no está disponible en modo legacy.")
            )
            return
        reason = self._engine_operation_reason(
            quick_sync=True, require_selection=False
        )
        if reason:
            self.status.showMessage(_home_text("Sincronizar: %1").replace("%1", reason))
            return
        self._open_sync_review()

    def _open_sync_review(self) -> None:
        from gipler.gui.sync_flow import SyncPreparation

        if self._sync_mode_active:
            return
        if self._plan_mode_active:
            self.status.showMessage(
                _copy_text("Salga del modo de plan antes de sincronizar.")
            )
            return
        result = self._engine_result
        controller = self._engine_operations_controller
        proposal = SyncPreparation(controller).prepare(
            result,
            reference_name=self._reference_title(self._destination),
        )
        if proposal is None:
            self.status.showMessage(
                _copy_text(
                    "No se pudo preparar la sincronización; "
                    "revise el estado del motor."
                )
            )
            return
        self._sync_mode_active = True
        self._sync_cancel_requested = False
        self._sync_mode_proposal = proposal
        self.inicio_panel.enter_sync_mode(proposal)
        self.status.showMessage(
            _copy_text("Modo de sincronización activo.")
        )

    def _authorize_sync_mode(self) -> None:
        if not self._sync_mode_active or self._sync_mode_proposal is None:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        operation_ids = tuple(
            entry.operation_id
            for entry in self._sync_mode_proposal.batch_entries
        )
        if not operation_ids:
            self.inicio_panel.set_sync_status(
                _copy_text("No hay operaciones elegibles para autorizar.")
            )
            return
        if controller.authorize_plan(operation_ids) is None:
            self.inicio_panel.set_sync_status(
                _copy_text("No se pudieron autorizar las operaciones.")
            )
            return
        self.inicio_panel.set_sync_running(True)
        if controller.start_execution() is None:
            self.inicio_panel.set_sync_running(False)
            self.inicio_panel.set_sync_status(
                _copy_text("No se pudo iniciar la ejecución de sincronización.")
            )
            return

    def _exit_sync_mode(self) -> bool:
        if not self._sync_mode_active:
            return True
        controller = self._engine_operations_controller
        if controller is not None and controller.is_executing:
            if self._sync_cancel_requested:
                self.status.showMessage(
                    _copy_text("Cancelación de sincronización ya solicitada.")
                )
                return False
            self._sync_cancel_requested = True
            result = controller.cancel_execution()
            if controller.is_executing:
                if result is None:
                    self._sync_cancel_requested = False
                    self.status.showMessage(
                        _copy_text("No se pudo solicitar la cancelación.")
                    )
                else:
                    self.inicio_panel.set_sync_cancelling()
                    self.status.showMessage(
                        _copy_text("Cancelación de sincronización solicitada.")
                    )
            return False
        self.inicio_panel.exit_sync_mode()
        self._sync_mode_active = False
        self._sync_mode_proposal = None
        self._sync_cancel_requested = False
        if controller is not None:
            controller.clear_plan()
        self._clear_engine_plan_indicators()
        self._sync_perspective_controls()
        self.status.showMessage(_copy_text("Modo de sincronización cerrado."))
        return True

    def _on_engine_execution_started(self, _handle, _source=None) -> None:
        if _source is not None and _source is not self._engine_operations_controller:
            return
        if self._sync_mode_active:
            self.inicio_panel.set_sync_running(True)
        if self._plan_mode_active:
            self.inicio_panel.set_plan_running(True)

    def _leave_sync_mode_for_navigation(self) -> bool:
        if not self._sync_mode_active:
            return True
        return self._leave_operation_mode_for_navigation()

    def _enter_plan_mode(self, plan) -> None:
        if self._sync_mode_active or self._plan_mode_active:
            return
        self._plan_mode_active = True
        self._plan_cancel_requested = False
        self._plan_mode_view = plan
        self.inicio_panel.enter_plan_mode(plan)
        self.status.showMessage(
            _copy_text("Modo de plan de operaciones activo.")
        )

    def _on_engine_plan_updated(self, plan, _source=None) -> None:
        if _source is not None and _source is not self._engine_operations_controller:
            return
        if not self._plan_mode_active or plan is None:
            return
        self._plan_mode_view = plan
        self.inicio_panel.set_plan_view(plan)

    def _select_plan_authorizable(self) -> None:
        if not self._plan_mode_active:
            return
        self.inicio_panel.select_plan_authorizable()

    def _refresh_plan_mode_view(self, plan) -> None:
        self._plan_mode_view = plan
        self.inicio_panel.set_plan_view(plan)

    def _restore_plan_actions(self) -> None:
        """Devuelve cada operación a su acción original (sin reconstruir)."""
        facade = getattr(self, "engine_facade", None)
        plan = self._plan_mode_view
        if facade is None or plan is None:
            return
        originals = self.inicio_panel._plan_original_kinds
        current = {
            str(operation.operation_id): str(operation.kind)
            for operation in plan.operations
        }
        changed = False
        for operation_id, original in originals.items():
            if current.get(operation_id, original) == original:
                continue
            try:
                plan = facade.set_operation_action(SetOperationAction(
                    plan.plan_id, operation_id, original,
                ))
                changed = True
            except Exception:  # noqa: BLE001 - se conserva el plan válido
                continue
        if changed:
            self._refresh_plan_mode_view(plan)

    def _select_plan_for_indeterminate(self) -> None:
        self._apply_plan_selector(OperationKind.INDETERMINATE)

    def _select_plan_for_exclude(self) -> None:
        self._apply_plan_selector(OperationKind.EXCLUDE)

    def _apply_plan_selector(self, target: OperationKind) -> None:
        """Reemplaza la selección y aplica la acción elegida sobre las filas.

        No añade filas: cambia la acción de las operaciones existentes.
        """
        if not self._plan_mode_active or self._plan_mode_view is None:
            return
        facade = getattr(self, "engine_facade", None)
        controller = self._engine_operations_controller
        if facade is None or controller is None or controller.is_executing:
            return
        self._restore_plan_actions()
        plan = self._plan_mode_view
        if target is OperationKind.INDETERMINATE:
            candidates = [
                str(operation.operation_id)
                for operation in plan.operations
                if str(operation.kind) == OperationKind.COPY_NEW.value
            ]
            selected: set[str] = set()
            for operation_id in candidates:
                try:
                    plan = facade.set_operation_action(SetOperationAction(
                        plan.plan_id, operation_id, target.value,
                    ))
                    selected.add(operation_id)
                except Exception:  # noqa: BLE001 - incompatible: no se fuerza
                    continue
            self._refresh_plan_mode_view(plan)
            self.inicio_panel._replace_plan_selection(selected)
            return
        if target is OperationKind.EXCLUDE:
            # Los nuevos de la referencia están pendientes: se excluyen las
            # mismas filas al pulsar el selector.
            selected: set[str] = set()
            for operation in plan.operations:
                operation_id = str(operation.operation_id)
                kind = str(operation.kind)
                if kind == OperationKind.EXCLUDE.value:
                    selected.add(operation_id)
                elif kind == OperationKind.UNDECIDED.value:
                    try:
                        plan = facade.set_operation_action(
                            SetOperationAction(
                                plan.plan_id, operation_id,
                                OperationKind.EXCLUDE.value,
                            )
                        )
                        selected.add(operation_id)
                    except Exception:  # noqa: BLE001 - no se fuerza
                        continue
            self._refresh_plan_mode_view(plan)
        selected = {
            str(operation.operation_id)
            for operation in plan.operations
            if str(operation.kind) == target.value
        }
        self.inicio_panel._replace_plan_selection(selected)

    def _authorize_plan_selected(self) -> None:
        if not self._plan_mode_active or self._plan_mode_view is None:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        selected = set(self.inicio_panel.plan_selected_ids())
        allowed = tuple(
            operation.operation_id
            for operation in self._plan_mode_view.operations
            if operation.operation_id in selected
            and operation.authorization_state == "PENDING"
            and not tuple(operation.blockers or ())
            and str(operation.kind) in {
                "COPY_NEW", "REPLACE_MODIFIED", "INDETERMINATE", "EXCLUDE",
            }
        )
        if not allowed:
            self.inicio_panel.set_plan_status(
                _copy_text("No hay operaciones compatibles seleccionadas.")
            )
            return
        # El lote del motor admite copias/actualizaciones; las decisiones de
        # pertenencia se autorizan por la API individual existente.
        batch = tuple(
            operation.operation_id
            for operation in self._plan_mode_view.operations
            if operation.operation_id in allowed
            and str(operation.kind) in {"COPY_NEW", "REPLACE_MODIFIED"}
        )
        membership = tuple(
            operation_id for operation_id in allowed if operation_id not in batch
        )
        if batch and controller.authorize_plan(batch) is None:
            self.inicio_panel.set_plan_status(
                _copy_text("No se pudieron autorizar las operaciones seleccionadas.")
            )
            return
        for operation_id in membership:
            if controller.authorize_operation(operation_id) is None:
                self.inicio_panel.set_plan_status(
                    _copy_text("No se pudieron autorizar las operaciones seleccionadas.")
                )
                return
        message = _copy_text(
            "Autorizadas %1. No se ejecutó ninguna."
        ).replace("%1", str(len(allowed)))
        excluded = selected - set(allowed)
        if excluded:
            names = [
                operation.relative_path
                for operation in self._plan_mode_view.operations
                if operation.operation_id in excluded
            ]
            message += " " + _copy_text("Excluidas: %1.").replace(
                "%1", ", ".join(names)
            )
        self.inicio_panel.set_plan_status(message)

    def _reject_plan_selected(self) -> None:
        if not self._plan_mode_active or self._plan_mode_view is None:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        selected = set(self.inicio_panel.plan_selected_ids())
        if not selected:
            self.inicio_panel.set_plan_status(
                _copy_text("No hay operaciones seleccionadas para rechazar.")
            )
            return
        from PySide6.QtWidgets import QInputDialog

        reason, accepted = QInputDialog.getText(
            self,
            _copy_text("Rechazar operaciones seleccionadas"),
            _copy_text("Motivo del rechazo (opcional):"),
        )
        if not accepted:
            return
        rejected: list[str] = []
        failed: list[str] = []
        operations = {
            operation.operation_id: operation
            for operation in self._plan_mode_view.operations
        }
        for operation_id in selected:
            if controller.reject_operation(operation_id, reason or "") is None:
                failed.append(operations[operation_id].relative_path)
            else:
                rejected.append(operation_id)
        text = _copy_text("Rechazadas %1 · Fallidas %2.").replace(
            "%1", str(len(rejected))
        ).replace("%2", str(len(failed)))
        if failed:
            text += " " + _copy_text("Fallidas: %1").replace(
                "%1", ", ".join(failed)
            )
        self.inicio_panel.set_plan_status(text)

    def _authorize_plan_operation(self, operation_id: str) -> None:
        if not self._plan_mode_active:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        if controller.authorize_operation(operation_id) is None:
            self.inicio_panel.set_plan_status(
                _copy_text("No se pudo autorizar la operación.")
            )

    def _reject_plan_operation(self, operation_id: str) -> None:
        if not self._plan_mode_active:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        from PySide6.QtWidgets import QInputDialog

        reason, accepted = QInputDialog.getText(
            self,
            _copy_text("Rechazar operación"),
            _copy_text("Motivo del rechazo (opcional):"),
        )
        if not accepted:
            return
        if controller.reject_operation(operation_id, reason or "") is None:
            self.inicio_panel.set_plan_status(
                _copy_text("No se pudo rechazar la operación.")
            )

    def _execute_plan_authorized(self) -> None:
        if not self._plan_mode_active or self._plan_mode_view is None:
            return
        controller = self._engine_operations_controller
        if controller is None or controller.is_executing:
            return
        self.inicio_panel.set_plan_running(True)
        if controller.start_execution() is None:
            self.inicio_panel.set_plan_running(False)
            self.inicio_panel.set_plan_status(
                _copy_text("No se pudo iniciar la ejecución del plan.")
            )

    def _exit_plan_mode(self) -> bool:
        if not self._plan_mode_active:
            return True
        controller = self._engine_operations_controller
        if controller is not None and controller.is_executing:
            if self._plan_cancel_requested:
                self.status.showMessage(
                    _copy_text("Cancelación del plan ya solicitada.")
                )
                return False
            self._plan_cancel_requested = True
            result = controller.cancel_execution()
            if controller.is_executing:
                if result is None:
                    self._plan_cancel_requested = False
                    self.status.showMessage(
                        _copy_text("No se pudo solicitar la cancelación.")
                    )
                else:
                    self.inicio_panel.set_plan_cancelling()
                    self.status.showMessage(
                        _copy_text("Cancelación del plan solicitada.")
                    )
            return False
        self.inicio_panel.exit_plan_mode()
        self._plan_mode_active = False
        self._plan_mode_view = None
        self._plan_cancel_requested = False
        if controller is not None:
            controller.clear_plan()
        self._clear_engine_plan_indicators()
        self._sync_perspective_controls()
        self.status.showMessage(_copy_text("Modo de plan de operaciones cerrado."))
        return True

    def _leave_operation_mode_for_navigation(self) -> bool:
        controller = self._engine_operations_controller
        if (
            (self._sync_mode_active or self._plan_mode_active)
            and controller is not None
            and controller.is_executing
        ):
            self.status.showMessage(
                _copy_text("Cancele la ejecución antes de cambiar de vista o workspace.")
            )
            return False
        if self._sync_mode_active:
            return self._exit_sync_mode()
        if self._plan_mode_active:
            return self._exit_plan_mode()
        return True

    def _prepare_engine_operations(self) -> None:
        if not self._require_operational_perspective("Planificar operaciones"):
            return
        if self._sync_mode_active or self._plan_mode_active:
            self.status.showMessage(
                _copy_text("Salga del modo operativo activo antes de planificar.")
            )
            return
        reason = self._engine_operation_reason(require_selection=False)
        if reason:
            self.status.showMessage(f"Planificar operaciones: {reason}")
            return
        result = self._engine_result
        controller = self._engine_operations_controller
        controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )
        # Se muestran todas las operaciones elegibles: la verificación
        # inicial está vacía y no depende de clics ni selecciones previas.
        # El plan incluye operaciones físicas y decisiones de pertenencia.
        plan = controller.prepare_plan(selection=(), membership_actions=True)
        if plan is None:
            self.status.showMessage(
                _copy_text("No se pudo preparar el plan de operaciones; revise el estado del motor.")
            )
            return
        if not plan.operations:
            self.status.showMessage(
                _copy_text("No hay operaciones planificables con el estado actual.")
            )
        self._remember_engine_plan(plan, ())
        self._enter_plan_mode(plan)
        self.status.showMessage(
            _copy_text(
                "Plan de operaciones preparado. Revise y autorice las operaciones."
            )
        )

    @staticmethod
    def _normalize_side(side: str) -> str:
        # Legacy callers/tests used the old physical-side labels.
        if side == "dev":
            return MASTER
        if side == "repo":
            return REFERENCE
        return side

    def _plan_tree_from_row(self, row, side: str) -> None:
        side = self._normalize_side(side)
        if not self._require_operational_perspective("Planificar árbol"):
            return
        if self.engine_facade is None or self._engine_tree_controller is None:
            self.status.showMessage(
                _tree_text("Operaciones de árbol no disponibles en esta sesión.")
            )
            return
        result = self._engine_result
        if result is None:
            self.status.showMessage(
                _tree_text("Ejecute primero un análisis nuevo antes de planificar un árbol.")
            )
            return
        if getattr(result, "reference_id", "") != self._destination:
            self.status.showMessage(
                _tree_text("El último análisis no corresponde a la referencia activa.")
            )
            return
        path = str(getattr(row, "path", "") or "")
        if not path:
            self.status.showMessage(_tree_text("Seleccione un directorio del árbol."))
            return
        direction = (
            "MASTER_TO_REFERENCE" if side == MASTER else "REFERENCE_TO_MASTER"
        )
        controller = self._engine_tree_controller
        controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )
        plan = controller.prepare_plan(path, direction)
        if plan is None:
            self.status.showMessage(
                _tree_text("No se pudo preparar el plan de árbol; revise el estado del motor.")
            )
            return
        from gipler.gui.tree_operation_dialog import TreeOperationDialog

        if self._tree_operation_dialog is not None:
            self._tree_operation_dialog.close()
            self._tree_operation_dialog = None
        dialog = TreeOperationDialog(plan, controller, self)
        dialog.finished.connect(self._on_tree_operation_dialog_finished)
        self._tree_operation_dialog = dialog
        dialog.show()
        if plan.blockers or not plan.executable:
            self.status.showMessage(
                _tree_text("Plan de árbol bloqueado: el destino debe ser un root ausente "
                "y el manifiesto debe ser elegible.")
            )
        else:
            self.status.showMessage(
                _tree_text("Plan de árbol preparado. Autorice el árbol antes de ejecutar.")
            )

    def _on_tree_operation_dialog_finished(self, _result: int) -> None:
        self._tree_operation_dialog = None

    def _on_tree_operation_message(self, message: str, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_tree_controller
        ):
            return
        self.status.showMessage(message)

    def _on_tree_operation_finished(
        self, result, _source=None, message: str = ""
    ) -> None:
        if (
            _source is not None
            and _source is not self._engine_tree_controller
        ):
            return
        if result is not None:
            from gipler.gui.engine_tree_operations import tree_result_message
            text = tree_result_message(result)
        else:
            text = f"Operación de árbol finalizada: {message or 'sin resultado'}"
        self.status.showMessage(text)
        if self._engine_controller is not None and not self._engine_busy:
            self._start_engine_analysis()

    def _confirm_incorporation_to_master(self, relative_path: str) -> bool:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(_copy_text("Incorporar a Master"))
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            f"¿Incorporar «{relative_path}» desde la Reference a Master?"
        )
        box.setInformativeText(
            _copy_text("Master es global. La incorporación crea el archivo en Master y "
            "puede hacer que la ruta aparezca como nueva en otras References. "
            "No modifica las reglas de Membership ni acepta un snapshot PSR.\n\n"
            "Seleccione esta acción solo si desea conservar el archivo en el "
            "espacio maestro.")
        )
        add = box.addButton(
            "Incorporar a Master", QMessageBox.ButtonRole.AcceptRole
        )
        cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is add

    def _incorporate_reference_to_master(self, row) -> None:
        if not self._require_operational_perspective("Incorporar a Master"):
            return
        if not self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La incorporación a Master solo está disponible en modo motor.")
            )
            return
        if row is None or getattr(row, "axis_a", "") != "missing_in_dev":
            self.status.showMessage(
                _copy_text("Solo las rutas nuevas de Reference son elegibles para incorporar a Master.")
            )
            return
        result = self._engine_result
        controller = self._engine_operations_controller
        if result is None or controller is None:
            self.status.showMessage(
                _copy_text("Ejecute primero un análisis nuevo antes de incorporar a Master.")
            )
            return
        if getattr(result, "reference_id", "") != self._destination:
            self.status.showMessage(
                _copy_text("El análisis no corresponde a la referencia activa.")
            )
            return
        path = getattr(row, "path", "")
        if not path or not self._confirm_incorporation_to_master(path):
            return
        controller.set_context(
            result.workspace_id,
            result.reference_id,
            result.analysis_id,
            result.revision_id,
        )
        plan = controller.prepare_plan(
            selection=(path,),
            direction="REFERENCE_TO_MASTER",
        )
        if plan is None:
            self.status.showMessage(
                _copy_text("No se pudo preparar la incorporación; revise el estado del motor.")
            )
            return
        from gipler.gui.operation_plan_dialog import OperationPlanDialog

        if self._operation_plan_dialog is not None:
            self._operation_plan_dialog.close()
            self._operation_plan_dialog = None
        dialog = OperationPlanDialog(plan, controller, self)
        dialog.finished.connect(self._on_operation_plan_dialog_finished)
        self._operation_plan_dialog = dialog
        dialog.show()
        self.status.showMessage(
            _copy_text("Plan de incorporación a Master preparado. Autorice la operación.")
        )

    def _on_engine_operations_failed(self, message: str, _source=None) -> None:
        if _source is not None and _source is not self._engine_operations_controller:
            return
        self.status.showMessage(f"Operations: {message}")
        controller = self._engine_operations_controller
        running = bool(controller is not None and controller.is_executing)
        if self._sync_mode_active:
            self.inicio_panel.set_sync_running(running)
            self.inicio_panel.set_sync_status(f"Operations: {message}")
        if self._plan_mode_active:
            self.inicio_panel.set_plan_running(running)
            self.inicio_panel.set_plan_status(f"Operations: {message}")

    def _on_engine_operation_result(self, result, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_operations_controller
        ):
            return
        from gipler.gui.engine_operations import operation_result_message

        message = operation_result_message(result) or (
            "Operación finalizada; actualice el análisis para reflejar el "
            "nuevo estado."
        )
        self._last_operation_message = message
        self.status.showMessage(message)
        if self._sync_mode_active:
            self.inicio_panel.update_sync_results(result)
        if self._plan_mode_active:
            self.inicio_panel.update_plan_results(result)

    def _on_engine_execution_failed(self, message: str, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_operations_controller
        ):
            return
        from gipler.gui.engine_operations import operation_result_message

        result = None
        if self._engine_operations_controller is not None:
            result = self._engine_operations_controller.execution_result
        if self._quick_sync_active and self._finish_quick_sync(
            result, f"Ejecución fallida: {message}"
        ):
            return
        operation_message = operation_result_message(result) or (
            f"Ejecución fallida: {message}"
        )
        self._last_operation_message = operation_message
        self._sync_cancel_requested = False
        self._plan_cancel_requested = False
        if self._sync_mode_active:
            self.inicio_panel.set_sync_finished(result, operation_message)
        if self._plan_mode_active:
            self.inicio_panel.set_plan_finished(result, operation_message)
        self._post_execution_refresh.request(
            result, f"Ejecución fallida: {message}"
        )
        self.status.showMessage(operation_message)

    def _on_engine_execution_finished(self, result, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_operations_controller
        ):
            return
        if self._quick_sync_active and self._finish_quick_sync(result):
            return
        self._sync_cancel_requested = False
        self._plan_cancel_requested = False
        if self._sync_mode_active:
            self.inicio_panel.set_sync_finished(
                result, _copy_text("Sincronización completada; el análisis se actualizará.")
            )
        if self._plan_mode_active:
            self.inicio_panel.set_plan_finished(
                result, _copy_text("Plan completado; el análisis se actualizará.")
            )
        self._post_execution_refresh.request(result)

    def _on_engine_execution_cancelling(self, _result, _source=None) -> None:
        if _source is not None and _source is not self._engine_operations_controller:
            return
        if self._sync_mode_active:
            self.inicio_panel.set_sync_cancelling()
        if self._plan_mode_active:
            self.inicio_panel.set_plan_cancelling()
        self.status.showMessage(
            _copy_text("Cancelación solicitada; esperando confirmación del motor…")
        )

    def _on_engine_execution_uncertain(self, status, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_operations_controller
        ):
            return
        controller = self._engine_operations_controller
        result = controller.execution_result if controller is not None else None
        message = (
            "Persistencia incierta: "
            + str(
                getattr(status, "message", "")
                or "el journal no confirmó el estado terminal."
            )
        )
        if self._quick_sync_active and self._finish_quick_sync(result, message):
            return
        self._last_operation_message = message
        self._sync_cancel_requested = False
        self._plan_cancel_requested = False
        if self._sync_mode_active:
            self.inicio_panel.set_sync_finished(result, message)
        if self._plan_mode_active:
            self.inicio_panel.set_plan_finished(result, message)
        self._post_execution_refresh.request(result, message)
        self.status.showMessage(message)

    def _on_engine_execution_cancelled(self, status, _source=None) -> None:
        if (
            _source is not None
            and _source is not self._engine_operations_controller
        ):
            return
        message = (
            "Ejecución cancelada: "
            + str(getattr(status, "message", "") or "sin publicaciones.")
        )
        if self._quick_sync_active and self._finish_quick_sync(None, message):
            return
        controller = self._engine_operations_controller
        result = controller.execution_result if controller is not None else None
        self._last_operation_message = message
        self._sync_cancel_requested = False
        self._plan_cancel_requested = False
        if self._sync_mode_active:
            self.inicio_panel.set_sync_finished(result, message)
        if self._plan_mode_active:
            self.inicio_panel.set_plan_finished(result, message)
        self._post_execution_refresh.request(result, message)

    def _on_engine_operations_invalidated(
        self, message: str, _source=None
    ) -> None:
        if _source is not None and _source is not self._engine_operations_controller:
            return
        self.status.showMessage(f"Plan de operaciones invalidado: {message}")

    def _on_operation_plan_dialog_finished(self, _result: int) -> None:
        self._operation_plan_dialog = None

    def _invalidate_engine_operations(self, reason: str) -> None:
        preserve = getattr(self, "_preserve_operation_dialog", False)
        if self._engine_operations_controller is not None:
            self._engine_operations_controller.invalidate(
                reason, keep_execution_result=preserve
            )
        if self._operation_plan_dialog is not None and not preserve:
            self._operation_plan_dialog.close()
            self._operation_plan_dialog = None
        if self._sync_review_dialog is not None and not preserve:
            self._sync_review_dialog.close()
            self._sync_review_dialog = None
        self._clear_engine_plan_indicators()

    def _engine_analysis_supported(self) -> bool:
        return bool(
            self.engine_facade is not None
            and hasattr(self.engine_facade, "start_analysis")
        )

    def _authority_active(self) -> bool:
        facade = getattr(self, "engine_facade", None)
        if (
            facade is not None
            and getattr(facade, "authority", None) is not None
        ):
            return True
        try:
            from gipler.profile import engine_config_root
            from gipler_engine.authority.config import (
                AuthorityConfigError,
                resolve_authority_config,
            )
            from gipler_engine.authority.runtime import (
                active_runtime_instances,
            )

            config_root = engine_config_root()
            if resolve_authority_config(
                config_root=config_root
            ).enabled:
                return True
            instances = active_runtime_instances(config_root)
            return any(
                instance.alive is not False for instance in instances
            )
        except AuthorityConfigError:
            # An invalid shared configuration must also block legacy effects.
            return True
        except Exception:
            return True

    def _engine_analysis_active(self) -> bool:
        return bool(
            self._engine_analysis_supported()
            and self._engine_controller is not None
        )

    def _clear_engine_comparison(self) -> None:
        if not self._engine_analysis_supported():
            return
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        if hasattr(self, "psr_context_label"):
            self.psr_context_label.clear()
            self.psr_context_label.setToolTip("")
            self.psr_context_label.setVisible(False)
        self.rows = []
        if hasattr(self, "tree_model"):
            self.tree_model.set_rows([], self._destination)
            self.proxy.apply()
            self.repo_proxy.apply()
            self._update_counter()
            self.expand_changes()

    def _start_engine_analysis_if_idle(self) -> None:
        if (
            not self._snapshot_acceptance_active()
            and self._engine_analysis_active()
            and not self._engine_busy
            and not self._engine_autostart_suspended
            and self._destination != NO_REFERENCE
        ):
            self._start_engine_analysis()

    def _start_engine_analysis(self) -> bool:
        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _profile_text("Espere a que termine la aceptación del snapshot.")
            )
            return False
        if self.profile is None or self._destination == NO_REFERENCE:
            self.status.showMessage(_profile_text("Seleccione una referencia antes de analizar."))
            return False
        try:
            self._invalidate_engine_operations("new analysis started")
            if (
                self._engine_tree_controller is not None
                and self._engine_tree_controller.execution_result is None
            ):
                self._engine_tree_controller.invalidate("new analysis started")
            self._engine_result = None
            self._engine_psr_view = None
            self._engine_psr_loaded_analysis_id = ""
            self._engine_psr_requires_new_analysis = False
            self._clear_engine_comparison()
            self._sync_perspective_controls()
            self._engine_busy = True
            if hasattr(self, "inicio_panel"):
                self.inicio_panel.set_analysis_completed(False)
            self._update_accept_snapshot_button()
            self.global_refresh_button.setEnabled(True)
            self.global_refresh_button.setToolTip(
                _nav_text("Cancelar el análisis en ejecución")
            )
            self._engine_controller.start(self.profile.id, self._destination)
            if self._engine_busy:
                self._set_analysis_activity(True)
                self.status.showMessage(_nav_text("Análisis en cola…"))
            return True
        except Exception as exc:
            self._engine_busy = False
            self._set_analysis_activity(False)
            self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
            self.status.showMessage(f"No se pudo iniciar el análisis: {exc}")
            return False

    def cancel_engine_analysis(self) -> None:
        if self._engine_controller is None or not self._engine_busy:
            return
        try:
            result = self._engine_controller.cancel()
            if result is not None:
                self.status.showMessage(_nav_text("Cancelación solicitada…"))
        except Exception as exc:
            self.status.showMessage(f"No se pudo cancelar el análisis: {exc}")

    # -- PSR snapshot acceptance --------------------------------------
    def _snapshot_acceptance_active(self) -> bool:
        return bool(
            getattr(self, "_snapshot_acceptance_in_progress", False)
            or getattr(self, "_snapshot_acceptance_handle", None) is not None
        )

    def _update_accept_snapshot_button(self, view=None) -> None:
        self._apply_accept_snapshot_state(view)
        button = getattr(self, "accept_snapshot_button", None)
        if button is None:
            return
        # The old toolbar button remains only as an internal state holder.
        button.setVisible(False)
        cancel = getattr(self, "cancel_snapshot_button", None)
        if cancel is not None:
            cancel.setVisible(False)
        accept_action = getattr(self, "accept_snapshot_action", None)
        if accept_action is not None:
            accept_action.setEnabled(button.isEnabled())
        cancel_action = getattr(self, "cancel_snapshot_action", None)
        if cancel_action is not None:
            cancel_action.setEnabled(
                self._snapshot_acceptance_active()
                and self._snapshot_acceptance_state
                is not AcceptanceState.CANCELLING
            )
        access = getattr(self, "psr_access_button", None)
        if access is not None:
            target = self._selected_reference_for_acceptance(view)
            visible = target is not None and self._engine_analysis_supported()
            access.setVisible(visible)
            if visible:
                access.setToolTip(
                    f"Acciones de Reference «{target[2]}»: estado actual y "
                    "snapshots PSR"
                )
            access.setEnabled(visible and not self._engine_busy)

    def _apply_accept_snapshot_state(self, view=None) -> None:
        button = getattr(self, "accept_snapshot_button", None)
        if button is None:
            return
        cancel = getattr(self, "cancel_snapshot_button", None)
        if self._snapshot_acceptance_active():
            target = getattr(self, "_snapshot_acceptance_target", None)
            if target is None:
                button.setVisible(False)
            else:
                button.setVisible(True)
                button.setToolTip(
                    f"Aceptación de snapshot de «{target[2]}» en curso."
                )
            button.setEnabled(False)
            if cancel is not None:
                cancel.setVisible(True)
                cancel.setEnabled(
                    self._snapshot_acceptance_state
                    is not AcceptanceState.CANCELLING
                )
            return
        if cancel is not None:
            cancel.setVisible(False)
            cancel.setEnabled(False)
        target = self._selected_reference_for_acceptance(view)
        if target is None:
            button.setVisible(False)
            button.setEnabled(False)
            button.setToolTip(
                _profile_text("Seleccione una Reference activa para aceptar un snapshot PSR.")
            )
            return
        _workspace_id, _reference_id, name, root, _revision = target
        button.setVisible(True)
        button.setEnabled(
            not self._engine_busy
            and not self._copy_operation_active()
            and not getattr(self, "_temp_cleanup_active", False)
        )
        if self._engine_busy:
            button.setToolTip(
                f"Espere a que termine el análisis antes de aceptar un "
                f"snapshot de «{name}»."
            )
            return
        if (
            self._copy_operation_active()
            or getattr(self, "_temp_cleanup_active", False)
        ):
            button.setToolTip(
                f"Espere a que termine la operación en curso antes de aceptar "
                f"un snapshot de «{name}»."
            )
            return
        button.setToolTip(
            f"Aceptar el estado físico actual de «{name}» como snapshot PSR.\n"
            f"Raíz: {root}\n"
            "No copia, modifica ni restaura archivos; tampoco sincroniza."
        )

    def _selected_reference_for_acceptance(self, view=None):
        facade = self.engine_facade
        if facade is None or not all(
            hasattr(facade, name)
            for name in (
                "start_reference_snapshot_acceptance",
                "get_reference_snapshot_acceptance_status",
                "get_reference_snapshot_acceptance_result",
                "cancel_reference_snapshot_acceptance",
            )
        ):
            return None
        destination = self._destination
        if not destination or destination not in self._reference_ids():
            return None
        adapter = getattr(self, "_workspace_adapter", None)
        current_view = view
        if current_view is None and adapter is not None:
            current_view = adapter.view
        workspace_id = (
            getattr(current_view, "workspace_id", "")
            or getattr(adapter, "workspace_id", "")
            or (self.profile.id if self.profile is not None else "")
        )
        revision_id = getattr(current_view, "revision_id", "")
        if current_view is not None:
            reference = next(
                (item for item in current_view.references
                 if item.reference_id == destination),
                None,
            )
            if (
                reference is None
                or not reference.enabled
                or str(reference.status).upper() != "ACTIVE"
            ):
                return None
            return (
                workspace_id,
                reference.reference_id,
                reference.name,
                reference.analysis_root,
                revision_id,
            )
        source = (
            self.profile.source(destination)
            if self.profile is not None else None
        )
        if source is None or not source.enabled:
            return None
        return (workspace_id, source.id, source.name, source.root, revision_id)

    def _confirm_snapshot_acceptance(self, name: str, root: str) -> bool:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(_profile_text("Aceptar snapshot PSR"))
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(
            f"¿Aceptar el estado físico actual de «{name}» como nuevo "
            "snapshot PSR?"
        )
        box.setInformativeText(
            f"Se capturará la Reference en:\n{root}\n\n"
            "La nueva fotografía pasará a ser el snapshot activo. El snapshot "
            "activo anterior pasará a ser el anterior.\n\n"
            "Esta acción no copia, modifica ni restaura archivos, y no "
            "sincroniza Master y Reference."
        )
        cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        accept = box.addButton(
            _copy_text("Aceptar snapshot"), QMessageBox.ButtonRole.AcceptRole
        )
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is accept

    def _start_reference_snapshot_acceptance_ui(self) -> None:
        if self._snapshot_acceptance_active():
            self.status.showMessage(_profile_text("Ya hay una aceptación de snapshot en curso."))
            return
        if self._copy_operation_active() or self._temp_cleanup_active:
            self.status.showMessage(
                _profile_text("Espere a que termine la operación en curso antes de aceptar "
                "un snapshot.")
            )
            return
        target = self._selected_reference_for_acceptance()
        if target is None:
            self.status.showMessage(
                _profile_text("Seleccione una Reference activa para aceptar un snapshot PSR.")
            )
            return
        workspace_id, reference_id, name, root, revision_id = target
        if not self._confirm_snapshot_acceptance(name, root):
            return
        from gipler_engine.contracts.commands import AcceptReferenceSnapshot

        command = AcceptReferenceSnapshot(
            workspace_id, reference_id, revision_id
        )
        self._snapshot_acceptance_in_progress = True
        self._snapshot_acceptance_state = AcceptanceState.QUEUED
        self._snapshot_acceptance_target = (workspace_id, reference_id, name)
        self._set_actions_enabled(False)
        self._update_accept_snapshot_button()
        self.status.showMessage(
            f"Capturando y aceptando snapshot PSR de «{name}»…"
        )
        try:
            self._snapshot_acceptance_handle = (
                self.engine_facade.start_reference_snapshot_acceptance(command)
            )
        except Exception as exc:
            self._clear_snapshot_acceptance_ui()
            self._set_actions_enabled(True)
            title, message, detail = self._snapshot_acceptance_error_details(exc)
            self.status.showMessage(_profile_text("No se pudo iniciar la aceptación."))
            self._show_snapshot_acceptance_error(title, message, detail)
            return
        self._snapshot_acceptance_state = AcceptanceState.QUEUED
        self._snapshot_acceptance_timer.start()
        self._update_accept_snapshot_button()

    def _cancel_reference_snapshot_acceptance_ui(self) -> None:
        handle = getattr(self, "_snapshot_acceptance_handle", None)
        if handle is None:
            return
        if self._snapshot_acceptance_state is AcceptanceState.CANCELLING:
            return
        try:
            result = self.engine_facade.cancel_reference_snapshot_acceptance(
                handle
            )
        except Exception as exc:
            self.status.showMessage(
                f"No se pudo solicitar la cancelación: {exc}"
            )
            return
        message = result.message or (
            "Cancelación solicitada." if result.accepted
            else "La cancelación no fue aceptada."
        )
        if result.accepted:
            self._snapshot_acceptance_state = AcceptanceState.CANCELLING
        self.status.showMessage(message)
        self._update_accept_snapshot_button()

    def _poll_snapshot_acceptance(self) -> None:
        handle = getattr(self, "_snapshot_acceptance_handle", None)
        if handle is None:
            self._stop_snapshot_acceptance_polling()
            return
        try:
            status = (
                self.engine_facade
                .get_reference_snapshot_acceptance_status(handle)
            )
        except Exception as exc:
            self._stop_snapshot_acceptance_polling()
            self._clear_snapshot_acceptance_ui()
            self._set_actions_enabled(True)
            title, message, detail = self._snapshot_acceptance_error_details(exc)
            self.status.showMessage(_profile_text("No se pudo consultar la aceptación."))
            self._show_snapshot_acceptance_error(title, message, detail)
            return
        state = status.state
        self._snapshot_acceptance_state = state
        if state in {
            AcceptanceState.COMPLETED,
            AcceptanceState.FAILED,
            AcceptanceState.CANCELLED,
        }:
            self._stop_snapshot_acceptance_polling()
            self._read_snapshot_acceptance_result(handle, state)
            return
        labels = {
            AcceptanceState.QUEUED: "Aceptación de snapshot en cola…",
            AcceptanceState.RUNNING: (
                "Capturando y aceptando snapshot PSR…"
            ),
            AcceptanceState.CANCELLING: "Cancelando aceptación de snapshot…",
        }
        self.status.showMessage(labels.get(state, status.message or ""))
        self._update_accept_snapshot_button()

    def _read_snapshot_acceptance_result(self, handle, state) -> None:
        try:
            result = (
                self.engine_facade
                .get_reference_snapshot_acceptance_result(handle)
            )
        except Exception as exc:
            self._clear_snapshot_acceptance_ui()
            self._set_actions_enabled(True)
            title, message, detail = self._snapshot_acceptance_error_details(exc)
            self.status.showMessage(_profile_text("No se pudo recuperar el resultado."))
            self._show_snapshot_acceptance_error(title, message, detail)
            return
        if state is AcceptanceState.COMPLETED:
            if result.acceptance is None:
                self._on_snapshot_acceptance_failed(NotImplementedError(
                    "la aceptación completada no contiene resultado"
                ))
                return
            self._on_snapshot_acceptance_finished(result.acceptance)
            return
        if state is AcceptanceState.FAILED:
            self._on_snapshot_acceptance_failed(
                self._snapshot_acceptance_result_exception(result)
            )
            return
        self._on_snapshot_acceptance_cancelled()

    @staticmethod
    def _snapshot_acceptance_result_exception(result) -> Exception:
        from gipler_engine.contracts.errors import (
            Conflict,
            ConfigurationCorrupted,
            NotFound,
            OperationCancelled,
            StaleRevision,
            ValidationError,
        )

        error_type = result.error_type or "Error"
        message = result.error_message or "aceptación de snapshot fallida"
        classes = {
            "Conflict": Conflict,
            "ConfigurationCorrupted": ConfigurationCorrupted,
            "NotFound": NotFound,
            "OperationCancelled": OperationCancelled,
            "StaleRevision": StaleRevision,
            "ValidationError": ValidationError,
            "OSError": OSError,
        }
        exception_type = classes.get(error_type)
        if exception_type is not None:
            return exception_type(message)
        return RuntimeError(f"{error_type}: {message}")

    def _stop_snapshot_acceptance_polling(self) -> None:
        timer = getattr(self, "_snapshot_acceptance_timer", None)
        if timer is not None:
            timer.stop()

    def _clear_snapshot_acceptance_ui(self) -> None:
        self._stop_snapshot_acceptance_polling()
        self._snapshot_acceptance_handle = None
        self._snapshot_acceptance_state = None
        self._snapshot_acceptance_target = None
        self._snapshot_acceptance_in_progress = False
        cancel = getattr(self, "cancel_snapshot_button", None)
        if cancel is not None:
            cancel.setVisible(False)
            cancel.setEnabled(False)
        self._update_accept_snapshot_button()

    def _snapshot_acceptance_matches_current_context(self) -> bool:
        target = getattr(self, "_snapshot_acceptance_target", None)
        if target is None or self.profile is None:
            return False
        return target[0] == self.profile.id and target[1] == self._destination

    def _on_snapshot_acceptance_finished(self, result) -> None:
        target = getattr(self, "_snapshot_acceptance_target", None)
        matches = self._snapshot_acceptance_matches_current_context()
        self._clear_snapshot_acceptance_ui()
        self._set_actions_enabled(True)
        if not matches:
            name = target[2] if target is not None else "la Reference"
            self.status.showMessage(
                f"Snapshot PSR aceptado para «{name}»; la vista actual cambió "
                "y no se actualizó el análisis."
            )
            self._show_snapshot_acceptance_result(result)
            return
        self._after_snapshot_accepted(result)

    def _on_snapshot_acceptance_failed(self, exc: Exception) -> None:
        self._clear_snapshot_acceptance_ui()
        self._set_actions_enabled(True)
        title, message, detail = self._snapshot_acceptance_error_details(exc)
        self.status.showMessage(_profile_text("Aceptación de snapshot fallida."))
        self._show_snapshot_acceptance_error(title, message, detail)

    def _on_snapshot_acceptance_cancelled(self) -> None:
        self._clear_snapshot_acceptance_ui()
        self._set_actions_enabled(True)
        self.status.showMessage(_profile_text("Aceptación de snapshot cancelada."))

    def _snapshot_acceptance_error_details(
        self, exc: Exception
    ) -> tuple[str, str, str]:
        from gipler_engine.contracts.errors import (
            Conflict,
            ConfigurationCorrupted,
            NotFound,
            StaleRevision,
            ValidationError,
        )

        if isinstance(exc, StaleRevision):
            return (
                "Configuración modificada",
                "La configuración del Workspace cambió durante la aceptación. "
                "Actualice la vista y vuelva a intentarlo.",
                str(exc),
            )
        if isinstance(exc, Conflict):
            return (
                "Snapshot no compatible",
                "La raíz física o el snapshot activo cambiaron durante la "
                "aceptación. Revise la Reference y vuelva a intentarlo.",
                str(exc),
            )
        if isinstance(exc, NotFound):
            return (
                "Reference no disponible",
                "La Reference seleccionada ya no existe en el Workspace.",
                str(exc),
            )
        if isinstance(exc, ConfigurationCorrupted):
            return (
                "Almacén PSR no verificable",
                "El almacén PSR no superó la verificación de integridad. "
                "No se modificó el snapshot activo.",
                str(exc),
            )
        if isinstance(exc, ValidationError):
            return (
                "Captura no aceptable",
                "No se pudo aceptar el snapshot porque la captura no es "
                "completa, válida, segura o compatible con la raíz aceptada.",
                str(exc),
            )
        if isinstance(exc, OSError):
            return (
                "Error de acceso",
                "No se pudo leer la Reference para completar la captura.",
                str(exc),
            )
        return (
            "Aceptación fallida",
            "No se pudo completar la aceptación del snapshot PSR.",
            f"{type(exc).__name__}: {exc}",
        )

    def _after_snapshot_accepted(self, result) -> None:
        if result.accepted:
            self._engine_psr_view = None
            self._engine_psr_loaded_analysis_id = ""
            self._engine_psr_requires_new_analysis = True
            message = (
                "Snapshot PSR aceptado. Actualice el análisis para consultar "
                "las perspectivas con el nuevo snapshot."
            )
            if self._engine_perspective != PERSPECTIVE_ACTUAL:
                message = self._revert_to_actual(message)
        else:
            message = (
                "El snapshot activo ya representaba este estado; no hubo "
                "cambios."
            )
        self.status.showMessage(message)
        self._show_snapshot_acceptance_result(result)

    def _show_snapshot_acceptance_result(self, result) -> None:
        from PySide6.QtWidgets import QMessageBox

        snapshot = result.snapshot
        previous = snapshot.previous_snapshot_id or ""
        if result.accepted:
            title = "Snapshot PSR aceptado"
            text = (
                f"Se aceptó un nuevo snapshot para «{snapshot.reference_id}»."
            )
            detail = (
                f"Snapshot activo: {snapshot.snapshot_id}\n"
                f"Entradas: {snapshot.entry_count}\n"
                f"Snapshot anterior: {previous or 'ninguno'}\n\n"
                "No se copiaron, modificaron ni restauraron archivos. "
                "Actualice el análisis para usar el nuevo snapshot en las "
                "perspectivas históricas."
            )
        else:
            title = "Sin cambios en el snapshot"
            text = (
                "El estado físico actual ya coincide con el snapshot activo."
            )
            detail = (
                f"Snapshot activo: {snapshot.snapshot_id}\n"
                "No se creó una nueva fotografía ni se alteró la retención."
            )
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(text)
        box.setDetailedText(detail)
        box.exec()

    def _show_snapshot_acceptance_error(
        self, title: str, message: str, detail: str = ""
    ) -> None:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(message)
        if detail:
            box.setDetailedText(detail)
        box.exec()

    # -- PSR perspectives ---------------------------------------------
    def _initialize_reference_scope(self) -> None:
        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _profile_text("Espere a que termine la aceptación del snapshot.")
            )
            return
        if self._engine_busy:
            self.status.showMessage(
                _profile_text("Espere a que termine el análisis actual antes de inicializar "
                "el ámbito.")
            )
            return
        if not self._engine_analysis_supported() or self.engine_facade is None:
            self.status.showMessage(
                _profile_text("El motor no está disponible para inicializar el ámbito.")
            )
            return
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or self._destination == NO_REFERENCE:
            self.status.showMessage(_profile_text("Seleccione una Reference activa."))
            return
        try:
            view = adapter.view or adapter.refresh()
            reference = next(
                item for item in view.references
                if item.reference_id == self._destination
            )
        except Exception as exc:
            self.status.showMessage(
                f"No se pudo consultar la Reference: {type(exc).__name__}: {exc}"
            )
            return
        initializer = ReferenceScopeInitializer(
            self, adapter, self.engine_facade
        )
        if not initializer.run(
            view.workspace_id, reference.reference_id, reference.name
        ):
            self.status.showMessage(
                _profile_text("Inicialización de ámbito cancelada; configuración no modificada.")
            )
            return
        self._invalidate_after_scope_change()
        self.status.showMessage(
            f"Ámbito inicial completado para «{reference.name}»."
        )

    def _invalidate_after_scope_change(self) -> None:
        adapter = getattr(self, "_workspace_adapter", None)
        try:
            view = adapter.refresh() if adapter is not None else None
            if view is not None:
                self._engine_workspace_revision = view.revision_id
        except Exception:
            pass
        self._invalidate_engine_context("scope configuration changed")
        if self.engine_facade is not None:
            self._setup_engine_analysis()
        self._refresh_profile_admin_pages()
        self._update_scope_pending_notice()
        self._clear_engine_comparison()
        self._start_engine_analysis_if_idle()

    def _update_scope_pending_notice(self) -> None:
        button = getattr(self, "scope_pending_button", None)
        if button is None:
            return
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or self._destination == NO_REFERENCE:
            button.setVisible(False)
            return
        try:
            view = adapter.view or adapter.refresh()
            reference = next(
                (item for item in view.references
                 if item.reference_id == self._destination),
                None,
            )
        except Exception:
            button.setVisible(False)
            return
        scope = (
            getattr(reference, "initial_scope", None)
            if reference is not None else None
        )
        if scope is None or scope.state in ("COMPLETE", "LEGACY"):
            button.setVisible(False)
            return
        if scope.state == "REVIEW_REQUIRED":
            button.setText(_profile_text("Revisar ámbito"))
            button.setToolTip(
                _profile_text("El ámbito de la Reference requiere revisión antes del análisis.")
            )
        else:
            button.setText(_profile_text("Inicializar ámbito"))
            button.setToolTip(
                _profile_text("La Reference está pendiente de inicialización del ámbito.")
            )
        button.setVisible(True)

    def _build_psr_menu(self) -> QMenu:
        menu = QMenu(self)
        group = QActionGroup(menu)
        group.setExclusive(True)
        for key in (
            PERSPECTIVE_ACTUAL,
            PERSPECTIVE_PSR_REFERENCE,
            PERSPECTIVE_PSR_MASTER,
        ):
            action = menu.addAction(PERSPECTIVE_LABELS[key])
            action.setCheckable(True)
            action.setChecked(self._engine_perspective == key)
            action.triggered.connect(
                lambda _checked=False, perspective=key:
                self._select_perspective(perspective)
            )
            group.addAction(action)
        menu.addSeparator()
        menu.addAction(self.initialize_scope_action)
        menu.addAction(self.accept_snapshot_action)
        if self._snapshot_acceptance_active():
            menu.addAction(self.cancel_snapshot_action)
        return menu

    def _show_psr_menu(self) -> None:
        menu = self._build_psr_menu()
        menu.exec(
            self.psr_access_button.mapToGlobal(
                QPoint(0, self.psr_access_button.height())
            )
        )

    def _select_perspective(self, perspective: str) -> None:
        index = self.perspective_box.findData(perspective)
        if index >= 0:
            self.perspective_box.setCurrentIndex(index)

    def _on_perspective_changed(self, _index: int) -> None:
        self._engine_perspective = (
            self.perspective_box.currentData() or PERSPECTIVE_ACTUAL
        )
        message = self._apply_current_perspective()
        if message:
            self.status.showMessage(message)
        elif self._engine_perspective != PERSPECTIVE_ACTUAL:
            label = PERSPECTIVE_LABELS.get(
                self._engine_perspective, self._engine_perspective
            )
            self.status.showMessage(
                f"Perspectiva: {label} · "
                + _nav_text("%n ruta", len(self.rows))
            )

    def _apply_current_perspective(self) -> str:
        if self._engine_perspective == PERSPECTIVE_ACTUAL:
            self._render_actual_perspective()
            return ""
        return self._render_psr_perspective()

    def _render_actual_perspective(self) -> None:
        self._set_axis_a_perspective(False)
        self._set_perspective_titles(None, PERSPECTIVE_ACTUAL)
        self._set_psr_context(None, PERSPECTIVE_ACTUAL)
        self.repo_proxy.absence_indicator_enabled = True
        if self._engine_result is not None:
            from gipler.gui.engine_analysis import rows_from_analysis_result

            rows = rows_from_analysis_result(
                self._engine_result, self._destination
            )
            self._render_engine_rows(rows)
        self._sync_perspective_controls()

    def _render_psr_perspective(self) -> str:
        self._set_axis_a_perspective(True)
        self.repo_proxy.absence_indicator_enabled = False
        if self._engine_psr_requires_new_analysis:
            return self._revert_to_actual(
                "El snapshot activo cambió. Actualice el análisis para "
                "consultar las perspectivas con el nuevo estado."
            )
        if self._engine_result is None:
            return self._revert_to_actual(
                "Ejecute un análisis antes de consultar una perspectiva histórica."
            )
        view = self._load_engine_psr_view()
        if view is None:
            return self._revert_to_actual(
                "No se pudo consultar el resultado PSR; se muestra la perspectiva Actual."
            )
        if not perspective_available(view, self._engine_perspective):
            return self._revert_to_actual(
                perspective_unavailable_message(view, self._engine_perspective)
            )
        relation = relation_for(view, self._engine_perspective)
        rows = rows_from_psr_relation(relation, self._destination)
        self._render_engine_rows(rows)
        self._set_perspective_titles(view, self._engine_perspective)
        self._set_psr_context(view, self._engine_perspective)
        self._sync_perspective_controls()
        return ""

    def _load_engine_psr_view(self):
        result = self._engine_result
        if result is None or self.engine_facade is None:
            return None
        if (
            self._engine_psr_view is not None
            and self._engine_psr_loaded_analysis_id == result.analysis_id
        ):
            return self._engine_psr_view
        try:
            view = self.engine_facade.get_psr_comparison(PsrComparisonQuery(
                result.analysis_id, result.reference_id
            ))
        except Exception as exc:
            self._engine_psr_view = None
            self._engine_psr_loaded_analysis_id = ""
            self.status.showMessage(
                f"No se pudo consultar PSR: {type(exc).__name__}: {exc}"
            )
            return None
        self._engine_psr_view = view
        self._engine_psr_loaded_analysis_id = result.analysis_id
        return view

    def _render_engine_rows(self, rows: list) -> None:
        self.rows = list(rows)
        self.tree_model.checked_keys = self.selection_ctrl.keys
        self.tree_model.set_rows(self.rows, self._destination)
        self.proxy.apply()
        self.repo_proxy.apply()
        self.apply_filters()
        self._update_counter()
        self._update_summary()
        self.expand_changes()

    def _set_axis_a_perspective(self, historical: bool) -> None:
        self._set_legend_perspective(historical)
        labels = PSR_AXIS_A_LABELS if historical else AXIS_A_LABELS
        model = self.axis_a_box.model()
        for index in range(self.axis_a_box.count()):
            key = self.axis_a_box.itemData(index)
            text = labels.get(key, str(key))
            self.axis_a_box.setItemText(
                index, _nav_text(text) if not historical else text
            )
            item = model.item(index)
            if item is not None:
                item.setEnabled(not historical or key not in ("git", "formatos"))
        if historical and self._view_mode in ("git", "formatos"):
            target = self.axis_a_box.findData("todos")
            if target >= 0:
                self.axis_a_box.setCurrentIndex(target)

    def _set_legend_perspective(self, historical: bool) -> None:
        for label in getattr(self, "legend_labels", {}).values():
            text = (
                label._historical_text if historical else label._actual_text
            )
            try:
                label.setText(_nav_text(text))
                label.setVisible(bool(text))
            except RuntimeError:
                self.legend_labels.clear()
                return

    def _set_perspective_titles(self, view, perspective: str) -> None:
        left, right = perspective_titles(
            perspective, self._reference_title(self._destination)
        )
        if perspective == PERSPECTIVE_ACTUAL:
            self.dev_panel.set_title(_nav_text("Dev"))
            self.dest_panel.set_title(
                right, tooltip=self._repo_root_for(self._destination)
            )
            return
        snapshot_id = getattr(view, "snapshot_id", "") if view is not None else ""
        self.dev_panel.set_title("Snapshot", tooltip=snapshot_id or "Snapshot aceptado")
        if perspective == PERSPECTIVE_PSR_MASTER:
            self.dest_panel.set_title(_nav_text("Maestro"), tooltip=self.meta.get("dev", ""))
        else:
            self.dest_panel.set_title(
                right, tooltip=self._repo_root_for(self._destination)
            )

    def _set_psr_context(self, view, perspective: str) -> None:
        if perspective == PERSPECTIVE_ACTUAL or view is None:
            self.psr_context_label.clear()
            self.psr_context_label.setToolTip("")
            self.psr_context_label.setVisible(False)
            return
        text = perspective_context_text(view, perspective)
        elided = self.psr_context_label.fontMetrics().elidedText(
            text, Qt.ElideRight, 470
        )
        self.psr_context_label.setText(elided)
        self.psr_context_label.setToolTip(text)
        self.psr_context_label.setVisible(False)

    def _sync_perspective_controls(self) -> None:
        actual = self._perspective_allows_operations()
        result = self._engine_result
        controller = self._engine_operations_controller
        if actual:
            if result is not None and controller is not None:
                controller.set_context(
                    result.workspace_id,
                    result.reference_id,
                    result.analysis_id,
                    result.revision_id,
                )
        else:
            self._invalidate_engine_operations(
                "historical perspective selected"
            )
        engine_mode = controller is not None
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_engine_copy_mode(engine_mode)
            self.inicio_panel.set_selection_tools_available(
                bool(actual and self._destination != NO_REFERENCE)
            )
        if engine_mode:
            plan_reason = self._engine_operation_reason(
                require_selection=False
            )
            sync_reason = self._engine_operation_reason(
                quick_sync=True, require_selection=False
            )
            scope_ready = (
                result is None
                or getattr(result, "scope_state", "LEGACY")
                in ("LEGACY", "COMPLETE")
            )
            plan_ready = bool(
                actual
                and controller is not None
                and not controller.is_executing
                and scope_ready
            )
            if hasattr(self, "btn_plan_operations"):
                self.btn_plan_operations.setEnabled(plan_ready)
                self.btn_plan_operations.setToolTip(
                    "Preparar un plan con el nuevo motor; no ejecuta ninguna copia"
                    if plan_ready else plan_reason
                )
            if hasattr(self, "btn_sync"):
                self.btn_sync.setEnabled(not sync_reason)
                self.btn_sync.setToolTip(
                    "Revisar y autorizar la sincronización del conjunto elegible"
                    if not sync_reason else sync_reason
                )
            for name in ("btn_safe", "btn_execute"):
                button = getattr(self, name, None)
                if button is not None:
                    button.setEnabled(False)
            self._refresh_engine_copy_indicators()
        else:
            if hasattr(self, "btn_plan_operations"):
                self.btn_plan_operations.setEnabled(False)
                self.btn_plan_operations.setToolTip(
                    _copy_text("La planificación del nuevo motor no está disponible en modo legacy")
                )
            if hasattr(self, "btn_sync"):
                self.btn_sync.setEnabled(False)
                self.btn_sync.setToolTip(
                    _copy_text("La sincronización rápida requiere el motor de operaciones")
                )
            if hasattr(self, "btn_safe"):
                self.btn_safe.setEnabled(
                    bool(actual and self.profile_analysis is not None)
                )
        legacy_actions = actual and not engine_mode
        incorporate = actual and engine_mode
        for panel in (getattr(self, "dev_panel", None),
                      getattr(self, "dest_panel", None)):
            if panel is not None:
                panel.set_operations_enabled(actual)
                panel.set_legacy_actions_enabled(legacy_actions)
                panel.set_incorporate_enabled(incorporate)
                panel.set_tree_enabled(actual and self._engine_analysis_supported())
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_legacy_actions_enabled(
                not self._engine_analysis_supported()
            )
            self.inicio_panel.set_incorporate_enabled(incorporate)

    def _perspective_allows_operations(self) -> bool:
        return (
            not self._engine_analysis_supported()
            or self._engine_perspective == PERSPECTIVE_ACTUAL
        )

    def _require_operational_perspective(self, action: str) -> bool:
        if self._perspective_allows_operations():
            return True
        self.status.showMessage(
            f"{action} no está disponible en una perspectiva histórica. "
            "Cambie a «Actual» para operar."
        )
        return False

    def _revert_to_actual(self, reason: str) -> str:
        self.perspective_box.blockSignals(True)
        target = self.perspective_box.findData(PERSPECTIVE_ACTUAL)
        self.perspective_box.setCurrentIndex(target if target >= 0 else 0)
        self.perspective_box.blockSignals(False)
        self._engine_perspective = PERSPECTIVE_ACTUAL
        self._render_actual_perspective()
        return reason

    def _advance_analysis_activity(self) -> None:
        if not self._analysis_activity_active:
            return
        self.analysis_activity.advance_animation()
        for panel in (
            getattr(self, "inicio_panel", None),
            getattr(self, "dev_panel", None),
            getattr(self, "dest_panel", None),
        ):
            if panel is not None:
                panel.advance_analysis_activity()

    def _set_analysis_activity(self, active: bool) -> None:
        active = bool(active)
        if active == self._analysis_activity_active:
            return
        self._analysis_activity_active = active
        if hasattr(self, "analysis_activity"):
            self.analysis_activity.set_active(active)
            self.analysis_activity.setVisible(active)
        for panel in (
            getattr(self, "inicio_panel", None),
            getattr(self, "dev_panel", None),
            getattr(self, "dest_panel", None),
        ):
            if panel is not None:
                panel.set_analysis_busy(active)
        if active:
            self._activity_timer.start()
        else:
            self._activity_timer.stop()

    def _on_engine_status(self, status, _source=None) -> None:
        if _source is not None and _source is not self._engine_controller:
            return
        from gipler.gui.engine_analysis import (
            execution_label, freshness_label, validity_label,
        )

        parts = [f"Análisis: {execution_label(status.state)}"]
        validity = validity_label(getattr(status, "validity", None))
        if validity:
            parts.append(f"validez: {validity}")
        freshness = freshness_label(getattr(status, "freshness", None))
        if freshness:
            parts.append(f"frescura: {freshness}")
        if getattr(status, "message", ""):
            parts.append(status.message)
        if status.state in (
            TaskState.QUEUED,
            TaskState.RUNNING,
            TaskState.CANCELLING,
        ):
            self._set_analysis_activity(True)
        self.status.showMessage(" · ".join(parts))

    def _on_engine_result(self, result, _source=None) -> None:
        if _source is not None and _source is not self._engine_controller:
            return
        if self.profile is None:
            self._set_analysis_activity(False)
            self._post_execution_refresh.analysis_finished()
            return
        if self._post_execution_refresh.waiting_for_previous:
            # The previous analysis was cancelled only to make room for the
            # post-execution refresh. It must not be published.
            self._engine_busy = False
            self._set_analysis_activity(False)
            self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
            self._post_execution_refresh.previous_analysis_finished()
            return
        if (
            getattr(result, "workspace_id", "") != self.profile.id
            or getattr(result, "reference_id", "") != self._destination
        ):
            self._engine_busy = False
            self._set_analysis_activity(False)
            self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
            self._post_execution_refresh.analysis_finished()
            self.status.showMessage(
                _nav_text("El resultado recibido no pertenece al análisis actual.")
            )
            return
        from gipler.gui.engine_analysis import (
            analysis_diagnostic_messages,
            freshness_label,
            validity_label,
        )
        from gipler_engine.contracts.results import Validity

        self._engine_result = result
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        self._engine_psr_requires_new_analysis = False
        self._engine_busy = False
        self._post_execution_refresh.analysis_finished()
        diagnostics = analysis_diagnostic_messages(result)
        diagnostic_text = " · ".join(diagnostics)
        self.status.setToolTip("\n".join(diagnostics))
        perspective_message = self._apply_current_perspective()
        self._set_workspace_busy_caption(
            QCoreApplication.translate("Gipler.Navigation", "Analizando contenido…")
        )
        self._set_analysis_activity(False)
        self._update_accept_snapshot_button()
        self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
        if result.validity is Validity.COMPLETE:
            state_text = "Análisis completado"
        elif result.validity is Validity.PARTIAL:
            state_text = "Análisis parcial"
        else:
            state_text = "Análisis no válido"
        operation_message = self._last_operation_message
        if perspective_message:
            self.status.showMessage(
                perspective_message
                + (f" · {diagnostic_text}" if diagnostic_text else "")
                + (f" · {operation_message}" if operation_message else "")
            )
            self._last_operation_message = ""
            return
        perspective = ""
        if self._engine_perspective != PERSPECTIVE_ACTUAL:
            perspective = (
                f" · perspectiva: "
                f"{PERSPECTIVE_LABELS.get(self._engine_perspective, '')}"
            )
        scope_suffix = ""
        if getattr(result, "scope_state", "LEGACY") == "PENDING":
            scope_suffix = " · ámbito pendiente de inicialización"
        elif getattr(result, "scope_state", "LEGACY") == "REVIEW_REQUIRED":
            scope_suffix = " · ámbito requiere revisión"
        status_text = (
            f"{state_text} · validez: {validity_label(result.validity)} · "
            f"frescura: {freshness_label(result.freshness)} · "
            + _nav_text("%n ruta", len(self.rows))
            + f"{perspective}{scope_suffix}"
            + (f" · {diagnostic_text}" if diagnostic_text else "")
        )
        if operation_message:
            status_text += f" · {operation_message}"
        self.status.showMessage(status_text)
        self._last_operation_message = ""
        self._update_scope_pending_notice()

    def _on_engine_failed(self, message: str, _source=None) -> None:
        if _source is not None and _source is not self._engine_controller:
            return
        if self._post_execution_refresh.previous_analysis_finished():
            return
        self._engine_busy = False
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_analysis_completed(False)
        self._set_workspace_busy_caption(
            QCoreApplication.translate("Gipler.Navigation", "Analizando contenido…")
        )
        self._set_analysis_activity(False)
        self._update_accept_snapshot_button()
        self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
        self._post_execution_refresh.analysis_finished()
        if self._engine_perspective != PERSPECTIVE_ACTUAL:
            self._revert_to_actual(
                "El análisis no está disponible; se muestra la perspectiva Actual."
            )
        self.status.showMessage(f"Análisis fallido: {message}")

    def _on_engine_cancelled(self, _status, _source=None) -> None:
        if _source is not None and _source is not self._engine_controller:
            return
        if self._post_execution_refresh.previous_analysis_finished():
            return
        self._engine_busy = False
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_analysis_completed(False)
        self._set_workspace_busy_caption(
            QCoreApplication.translate("Gipler.Navigation", "Analizando contenido…")
        )
        self._set_analysis_activity(False)
        self._update_accept_snapshot_button()
        self.global_refresh_button.setToolTip(_nav_text("Actualizar análisis"))
        self._post_execution_refresh.analysis_finished()
        if self._engine_perspective != PERSPECTIVE_ACTUAL:
            self._revert_to_actual(
                "El análisis fue cancelado; se muestra la perspectiva Actual."
            )
        self.status.showMessage(_nav_text("Análisis cancelado."))

    def _global_reanalyze(self) -> None:
        if self._reanalyzing or self.is_executing:
            return
        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _profile_text("Espere a que termine la aceptación del snapshot antes de "
                "actualizar el análisis.")
            )
            return
        if self._engine_controller is not None:
            if self._engine_busy:
                self.cancel_engine_analysis()
            else:
                self._start_engine_analysis()
            return
        from PySide6.QtWidgets import QMessageBox

        self._reanalyzing = True
        self.global_refresh_button.setEnabled(False)
        self.status.showMessage(_nav_text("Actualizando análisis…"))
        QApplication.processEvents()
        try:
            message = self.reanalyze()
        except Exception as exc:
            show_error(self, _nav_text("No se pudo actualizar"), exc)
            message = "Actualización fallida."
        finally:
            self._reanalyzing = False
            self.global_refresh_button.setEnabled(True)
        self.status.showMessage(message)

    def _open_reconciliation_dialog(self) -> None:
        from gipler.gui.reconciliation_dialog import (
            ReconciliationDialog,
            recon_text,
        )

        facade = getattr(self, "engine_facade", None)
        if facade is None or self.profile is None:
            self.status.showMessage(recon_text(
                "La reconciliación requiere el motor de operaciones."
            ))
            return
        dialog = ReconciliationDialog(facade, self.profile.id, self)
        dialog.block_cleared.connect(self._on_reconciliation_cleared)
        dialog.exec()

    def _on_reconciliation_required(self, _blocked=None) -> None:
        self._open_reconciliation_dialog()

    def _on_reconciliation_cleared(self) -> None:
        from gipler.gui.reconciliation_dialog import recon_text

        self.status.showMessage(recon_text(
            "Reconciliación resuelta; actualizando el análisis."
        ))
        self._global_reanalyze()

    def _workspace_menu(self) -> QMenu:
        from gipler.gui.reconciliation_dialog import recon_text

        menu = QMenu(self)
        active = menu.addAction(
            f"Espacio de trabajo activo: {self.profile.name}"
        )
        active.setEnabled(False)
        menu.addSeparator()
        change_menu = menu.addMenu(_workspace_text("Cambiar espacio de trabajo"))
        current_id = self.profile.id if self.profile is not None else None
        report: list[tuple[str, str]] = []
        try:
            from gipler.profile import list_profiles

            profiles = list_profiles(report=report)
        except Exception:
            profiles = []
        current_action = change_menu.addAction(
            self.profile.name if self.profile is not None else "Espacio activo"
        )
        current_action.setCheckable(True)
        current_action.setChecked(True)
        current_action.setEnabled(False)
        other_available = False
        for profile in profiles:
            if profile.id == current_id:
                continue
            action = change_menu.addAction(profile.name)
            action.triggered.connect(
                lambda _checked=False, pid=profile.id: self._switch_workspace(pid)
            )
            other_available = True
        for profile_id, error in report:
            if not profile_id or profile_id == current_id:
                continue
            action = change_menu.addAction(
                f"{profile_id} (no disponible)"
            )
            action.setEnabled(False)
            action.setToolTip(error)
        change_menu.setEnabled(other_available or bool(report))
        menu.addAction(
            _workspace_text("Administrar espacios de trabajo"), self._manage_profiles
        )
        menu.addSeparator()
        reconcile_action = menu.addAction(
            recon_text("Resolver reconciliación…")
        )
        reconcile_action.setEnabled(
            getattr(self, "engine_facade", None) is not None
            and self.profile is not None
        )
        reconcile_action.triggered.connect(self._open_reconciliation_dialog)
        menu.addSeparator()
        menu.addAction(
            QCoreApplication.translate("Gipler.Settings", "Configuración"),
            self._open_settings_dialog,
        )
        menu.addAction(
            QCoreApplication.translate("Gipler.Settings", "Acerca de Gipler"),
            self._show_about_from_settings,
        )
        return menu

    def _show_workspace_menu(self) -> None:
        menu = self._workspace_menu()
        menu.exec(
            self.workspace_button.mapToGlobal(
                QPoint(0, self.workspace_button.height())
            )
        )

    def _settings_menu(self) -> QMenu:
        from gipler.gui.about_dialog import AboutDialog
        from gipler.gui.theme import load_preference

        menu = QMenu(self)
        appearance = menu.addMenu(
            QCoreApplication.translate("Gipler.Settings", "Apariencia")
        )
        current = load_preference()
        for theme, label in (
            ("oscuro", QCoreApplication.translate("Gipler.Settings", "Oscuro")),
            ("claro", QCoreApplication.translate("Gipler.Settings", "Claro")),
        ):
            action = appearance.addAction(label)
            action.setCheckable(True)
            action.setChecked(theme == current)
            action.triggered.connect(
                lambda _checked=False, value=theme: self.apply_theme(value)
            )
        from gipler.config import load_ui_language

        language = menu.addMenu(
            QCoreApplication.translate("Gipler.Settings", "Idioma")
        )
        language_current = load_ui_language()
        language_actions = (
            (
                "system",
                QCoreApplication.translate(
                    "Gipler.Settings", "Automático (sistema)"
                ),
            ),
            ("es", QCoreApplication.translate("Gipler.Settings", "Español")),
            ("en", QCoreApplication.translate("Gipler.Settings", "English")),
        )
        for code, label in language_actions:
            action = language.addAction(label)
            action.setCheckable(True)
            action.setChecked(code == language_current)
            action.triggered.connect(
                lambda _checked=False, value=code: self.apply_ui_language(value)
            )
        maintenance = menu.addMenu(
            QCoreApplication.translate("Gipler.Settings", "Mantenimiento")
        )
        recover = maintenance.addAction(
            QCoreApplication.translate(
                "Gipler.Settings", "Recuperar temporales huérfanos"
            ),
            self._recover_orphan_temporaries,
        )
        recover.setEnabled(
            not self._temp_cleanup_active and not self.is_executing
        )
        menu.addSeparator()
        menu.addAction(
            QCoreApplication.translate(
                "Gipler.Settings", "Coordinación duradera"
            ),
            self._show_authority_diagnostics,
        )
        menu.addSeparator()
        menu.addAction(
            QCoreApplication.translate("Gipler.Settings", "Acerca de Gipler"),
            lambda: AboutDialog(self).exec(),
        )
        return menu

    def _show_settings_menu(self) -> None:
        self._open_settings_dialog()

    def _open_settings_dialog(self) -> None:
        existing = getattr(self, "_settings_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except RuntimeError:
                self._settings_dialog = None
        from gipler.gui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(
            self,
            recover_enabled=(
                not self._temp_cleanup_active and not self.is_executing
            ),
        )
        dialog.theme_changed.connect(self.apply_theme)
        dialog.language_changed.connect(self.apply_ui_language)
        dialog.recover_requested.connect(self._recover_orphan_temporaries)
        dialog.authority_requested.connect(self._show_authority_diagnostics)
        self._settings_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._settings_dialog = None

    def _show_about_from_settings(self) -> None:
        from gipler.gui.about_dialog import AboutDialog

        parent = getattr(self, "_settings_dialog", None) or self
        AboutDialog(parent).exec()

    def _show_authority_diagnostics(self) -> None:
        from gipler.gui.authority_dialog import AuthorityDiagnosticsDialog
        from gipler.profile import engine_config_root
        from gipler_engine.authority.config import resolve_authority_config
        from gipler_engine.authority.diagnostics import inspect_authority

        facade = getattr(self, "engine_facade", None)

        def provider():
            if facade is not None and hasattr(facade, "authority_status"):
                return facade.authority_status()
            config = resolve_authority_config(
                config_root=engine_config_root()
            )
            return inspect_authority(config)

        AuthorityDiagnosticsDialog(provider, self).exec()

    def apply_ui_language(self, language: str) -> None:
        from PySide6.QtWidgets import QMessageBox
        from gipler.config import save_ui_language

        try:
            save_ui_language(language)
        except ValueError:
            return
        QMessageBox.information(
            self,
            QCoreApplication.translate("Gipler.Settings", "Idioma"),
            QCoreApplication.translate(
                "Gipler.Settings",
                "El idioma se aplicará al reiniciar Gipler.",
            ),
        )

    def apply_theme(self, theme: str) -> None:
        from gipler.gui import theme as th

        th.apply_theme(theme)
        self.tree_model.semantic_theme = theme
        if self.git_tree_model is not None:
            self.git_tree_model.semantic_theme = theme
        self.tree_model.dataChanged.emit(self.tree_model.index(0, 0), self.tree_model.index(0, 0))
        theme_label = QCoreApplication.translate(
            "Gipler.Settings",
            "Oscuro grafito" if theme == "oscuro" else "Claro",
        )
        self.status.showMessage(
            QCoreApplication.translate(
                "Gipler.Settings", "Tema: %1 (guardado)"
            ).replace("%1", theme_label)
        )

    def _apply_initial_theme(self) -> None:
        from gipler.gui.theme import apply_theme, load_preference
        theme = load_preference()
        apply_theme(theme)
        self.tree_model.semantic_theme = theme

    def _mark_indeterminate(self, entry_or_path) -> None:
        """Registra un elemento del maestro como indeterminado (I_M).

        Reutiliza ``MembershipController.add_indeterminate``; no crea lógica
        de pertenencia nueva ni toca archivos. Un directorio cubre a sus
        descendientes mediante la cobertura de rutas del motor.
        """
        path = getattr(entry_or_path, "path", entry_or_path)
        if not isinstance(path, str) or not path:
            return
        controller = self._membership_controller()
        if controller is None:
            self.status.showMessage(
                _admin_text("Seleccione una Reference activa para marcar mediante "
                "Membership.")
            )
            return
        try:
            controller.add_indeterminate(str(path).rstrip("/"))
        except Exception as exc:
            show_error(self, _nav_text("No se pudo marcar como indeterminado"), exc)
            return
        self._invalidate_after_membership_change()

    def exclude_path(self, rel: str, is_dir: bool) -> None:
        """Apply the active membership exclusion without touching files.

        In engine mode the operation is an E_R rule for the active Reference.
        In legacy mode the existing profile exclusion behavior is preserved.
        """
        if self._engine_analysis_supported():
            controller = self._membership_controller()
            if controller is None:
                self.status.showMessage(
                    _admin_text("Seleccione una Reference activa para excluir mediante "
                    "Membership.")
                )
                return
            path = str(rel).rstrip("/")
            from PySide6.QtWidgets import QMessageBox

            try:
                controller.add_exclusion(path)
            except Exception as exc:
                show_error(self, _nav_text("No se pudo excluir"), exc)
                return
            self._invalidate_after_membership_change()
            return
        self._invalidate_review()
        affected = selection_keys_for_path(
            self.selection_ctrl.keys, rel, is_dir
        )
        self.selection_ctrl.keys.difference_update(affected)
        from gipler.profile import add_exclusion

        try:
            add_exclusion(
                self.profile.id, rel.rstrip("/") + ("/" if is_dir else "")
            )
        except (OSError, ValueError) as exc:
            from PySide6.QtWidgets import QMessageBox

            show_error(self, _nav_text("No se pudo excluir"), exc)
            return
        self.reanalyze()

    def _open_relevant_in_explorer(self, row) -> None:
        """Abre el directorio que contiene la copia física relevante."""
        import os
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        path = getattr(row, "path", "")
        if not path:
            return
        destination = getattr(row, "destination", None) or getattr(
            row, "source_id", ""
        )
        comparison = getattr(row, "axis_a", None) or getattr(
            row, "comparison", ""
        )
        dev_path = os.path.join(self.meta.get("dev", ""), path)
        repo_root = self._repo_root_for(destination)
        repo_path = os.path.join(repo_root, path) if repo_root else ""
        if comparison == "missing_in_dev" and repo_path and os.path.lexists(repo_path):
            source_path = repo_path
        elif os.path.lexists(dev_path):
            source_path = dev_path
        elif repo_path and os.path.lexists(repo_path):
            source_path = repo_path
        else:
            self.status.showMessage(f"No se encontró una copia física de: {path}")
            return

        directory = source_path if os.path.isdir(source_path) else os.path.dirname(source_path)
        if not directory or not os.path.isdir(directory):
            self.status.showMessage(f"No se encontró el directorio: {directory or source_path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(directory))):
            self.status.showMessage(f"No se pudo abrir el directorio: {directory}")

    def _copy_row_to_destination(
        self, row, direction: str = "to_reference"
    ) -> None:
        """Copy one row through the existing selection/review/authorization flow."""
        if not self._require_operational_perspective("Copiar"):
            return
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La copia legacy no está disponible en modo motor. "
                "Use el plan de operaciones del motor.")
            )
            return
        if self.profile_analysis is None:
            return
        reverse = direction == "to_dev"
        if reverse:
            from gipler.copy_policy import describe_blockers, reverse_row_blockers

            key = (
                (row.destination, row.path)
                if row.destination and row.path
                else None
            )
            blockers = reverse_row_blockers(row)
            if key is None or blockers:
                detail = (
                    "; ".join(describe_blockers(blockers))
                    if blockers
                    else "El archivo no tiene una referencia de copia válida."
                )
                self.status.showMessage(
                    f"No se puede copiar «{row.path}»: {detail}"
                )
                return
            from gipler.copy_engine import build_operations

            ops = build_operations(
                [row],
                {key},
                self.meta.get("dev", ""),
                self.profile_analysis.destination_roots,
                self.snapshot,
                direction="to_dev",
            )
            executable = [
                op for op in ops if getattr(op, "status", None) == "copiable"
            ]
            if not executable:
                detail = "; ".join(
                    blocker
                    for op in ops
                    for blocker in getattr(op, "blockers", ())
                ) or "La operación no es ejecutable."
                self.status.showMessage(
                    f"No se puede copiar «{row.path}»: {detail}"
                )
                return
            self.ops_cache = list(ops)
            self.authorize_and_execute(executable)
            return
        key = selection_key_for(row)
        if key is None:
            self.status.showMessage(_copy_text("El archivo no tiene una referencia de copia válida."))
            return
        self._refresh_copy_eligibility()
        if key not in (self._eligible_copy_keys or set()):
            from gipler.copy_policy import describe_blockers

            blockers = getattr(row, "copy_blockers", ())
            detail = "; ".join(describe_blockers(blockers)) if blockers else (
                "El archivo no es elegible para copia."
            )
            self.status.showMessage(f"No se puede copiar «{row.path}»: {detail}")
            return
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.keys = {key}
        self._after_selection_change(before)
        self._execute_from_panel()

    def _delete_target(self, row, side: str):
        side = self._normalize_side(side)
        dev_root = self.meta.get("dev", "")
        repo_root = self._repo_root_for(row.destination)
        root = ""
        if side == MASTER:
            root = dev_root
        elif side == REFERENCE:
            root = repo_root
        else:
            dev_path = (
                os.path.join(dev_root, *row.path.split("/")) if dev_root else ""
            )
            root = dev_root if dev_path and os.path.lexists(dev_path) else repo_root
        if not root:
            return None
        absolute = os.path.abspath(os.path.join(root, *row.path.split("/")))
        try:
            if os.path.commonpath((os.path.abspath(root), absolute)) != os.path.abspath(root):
                return None
        except ValueError:
            return None
        return root, absolute

    def _git_target(self, row, side: str):
        side = self._normalize_side(side)
        root = self.meta.get("dev", "") if side == MASTER else self._repo_root_for(row.destination)
        if not root:
            return None
        return root, row.path

    @staticmethod
    def _file_signature(path: str):
        st = os.lstat(path)
        link = os.readlink(path) if os.path.islink(path) else ""
        return (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino, st.st_nlink, link)

    @staticmethod
    def _git_file_status(root: str, relative: str):
        if not root or not os.path.lexists(os.path.join(root, ".git")):
            return None
        try:
            from gipler.git_integration import git_status_files

            return next(
                (
                    item
                    for item in git_status_files(root)
                    if item.path == relative
                ),
                None,
            )
        except Exception:
            return None

    def _delete_row(self, row, side: str) -> None:
        side = self._normalize_side(side)
        if not self._require_operational_perspective("Eliminar"):
            return
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La eliminación directa no está disponible en modo motor.")
            )
            return
        if self._authority_active():
            self.status.showMessage(
                _copy_text(
                    "La eliminación directa no está disponible con la "
                    "coordinación duradera activa."
                )
            )
            return
        from PySide6.QtWidgets import QMessageBox

        target = self._delete_target(row, side)
        if target is None:
            self.status.showMessage(f"No se encontró la copia física de «{row.path}».")
            return
        root, absolute = target
        if not os.path.lexists(absolute):
            self.status.showMessage(f"El archivo ya no existe: {absolute}")
            return
        if os.path.isdir(absolute) and not os.path.islink(absolute):
            self.status.showMessage(_copy_text("Los directorios no se eliminan desde este menú."))
            return
        try:
            signature = self._file_signature(absolute)
            st = os.lstat(absolute)
        except OSError as exc:
            self.status.showMessage(f"No se pudo leer el archivo: {exc}")
            return
        kind = (
            "enlace simbólico"
            if os.path.islink(absolute)
            else "directorio"
            if os.path.isdir(absolute)
            else "archivo"
        )
        entry = next(
            (
                item
                for item in self.profile_analysis.entries
                if item.path == row.path
            ),
            None,
        )
        assignment = self.profile.assignments.get(row.path, "")
        status = self._git_file_status(root, row.path)
        details = [
            f"Archivo: {row.path}",
            f"Ruta completa: {absolute}",
            f"Directorio afectado: {root}",
            f"Tipo: {kind}",
            f"Tamaño: {st.st_size} bytes",
            f"Enlaces duros: {st.st_nlink}",
            f"Enlace simbólico: {os.readlink(absolute) if os.path.islink(absolute) else 'no'}",
            f"Estado Git: {status.status_label if status is not None else 'no disponible'}",
            f"Pertenencia: {entry.membership.state.value if entry is not None else 'no disponible'}",
            "Referencias: "
            + (
                ", ".join(entry.membership.source_ids)
                if entry is not None and entry.membership.source_ids
                else "ninguna"
            ),
            f"Asignación: {assignment or 'ninguna'}",
            "",
            "Consecuencias:",
            "Se eliminará únicamente esta copia física.",
            "El inventario y la comparación se recalcularán.",
            "No se modifican asignaciones, baselines ni otras copias.",
        ]
        if st.st_nlink > 1:
            details.append(
                "El archivo tiene varios enlaces duros; eliminar este nombre no borra los demás."
            )
        if os.path.islink(absolute):
            details.append(
                "Se elimina el enlace simbólico, no el archivo al que apunta."
            )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_nav_text("Eliminar archivo"))
        box.setText(f"Eliminar «{row.path}»")
        box.setInformativeText(_nav_text("Revise los detalles antes de autorizar."))
        box.setDetailedText("\n".join(details))
        box.setStandardButtons(
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok
        )
        box.button(QMessageBox.StandardButton.Ok).setText(_nav_text("Autorizar eliminación"))
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        if QMessageBox.question(
            self,
            "Confirmar eliminación",
            f"¿Eliminar definitivamente «{row.path}» de {root}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            if self._file_signature(absolute) != signature:
                QMessageBox.warning(
                    self,
                    _nav_text("Archivo modificado"),
                    _nav_text("El archivo cambió después de la revisión; no se eliminó."),
                )
                return
            os.unlink(absolute)
        except OSError as exc:
            show_error(self, _nav_text("No se pudo eliminar"), exc)
            return
        self.status.showMessage(f"Eliminado: {absolute}")
        self.reanalyze()

    def _discard_row(self, row, side: str) -> None:
        side = self._normalize_side(side)
        if not self._require_operational_perspective("Descartar cambios"):
            return
        if self._authority_active():
            facade = getattr(self, "engine_facade", None)
            if facade is None or not hasattr(facade, "discard_git_file"):
                self.status.showMessage(_git_text(
                    "El descarte requiere el motor con coordinación duradera."
                ))
                return
        from PySide6.QtWidgets import QMessageBox

        target = self._git_target(row, side)
        if target is None:
            self.status.showMessage(_git_text("No hay un repositorio Git asociado."))
            return
        root, relative = target
        status = self._git_file_status(root, relative)
        if status is None:
            self.status.showMessage(_git_text("No se pudo determinar el estado Git del archivo."))
            return
        if status.conflict:
            self.status.showMessage(_git_text("Conflicto sin resolver: descarte bloqueado."))
            return
        if status.untracked or status.ignored:
            self.status.showMessage(_git_text("El archivo no es un cambio de HEAD."))
            return
        if not (status.staged or status.unstaged):
            self.status.showMessage(_git_text("El archivo no tiene cambios que descartar."))
            return
        staged = status.staged
        details = [
            f"Archivo: {relative}",
            f"Repositorio: {root}",
            f"Estado Git: {status.status_label}",
            f"Índice preparado: {'sí' if status.staged else 'no'}",
            f"Árbol de trabajo modificado: {'sí' if status.unstaged else 'no'}",
            "",
            "Consecuencias:",
            "Se restaurará el contenido desde HEAD.",
            "Se descartarán los cambios locales de este archivo.",
            "No se usa git reset --hard.",
            "No se modifican commits ni otros archivos.",
        ]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_git_text("Descartar cambios de Git"))
        box.setText(f"Descartar cambios de «{relative}»")
        box.setInformativeText(_git_text("Revise los detalles antes de autorizar."))
        box.setDetailedText("\n".join(details))
        box.setStandardButtons(
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Ok
        )
        box.button(QMessageBox.StandardButton.Ok).setText(_git_text("Autorizar descarte"))
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        if QMessageBox.question(
            self,
            _git_text("Confirmar descarte"),
            f"¿Descartar definitivamente los cambios de «{relative}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        current = self._git_file_status(root, relative)
        if current is None or (
            current.conflict,
            current.untracked,
            current.ignored,
            current.staged,
            current.unstaged,
        ) != (
            status.conflict,
            status.untracked,
            status.ignored,
            status.staged,
            status.unstaged,
        ):
            QMessageBox.warning(
                self,
                _git_text("Estado Git cambiado"),
                _git_text("El estado del archivo cambió después de la revisión; no se descartó nada."),
            )
            return
        try:
            from gipler.git_integration import git_discard_file

            if self._authority_active():
                from gipler_engine.contracts.errors import Blocked

                facade = getattr(self, "engine_facade", None)
                if facade is None or not hasattr(
                    facade, "discard_git_file"
                ):
                    self.status.showMessage(_git_text(
                        "El descarte requiere el motor con coordinación "
                        "duradera."
                    ))
                    return
                absolute = os.path.join(root, *relative.split("/"))

                def _discard_effect():
                    return git_discard_file(root, relative, staged=staged)

                try:
                    facade.discard_git_file(
                        absolute,
                        _discard_effect,
                        description=f"git discard {relative}",
                    )
                except Blocked as exc:
                    self.status.showMessage(_git_text(
                        str(exc) or "Descarte bloqueado por la autoridad durable."
                    ))
                    return
            else:
                git_discard_file(root, relative, staged=staged)
        except GitError as exc:
            show_git_presentation(self, present_git_error(exc))
            return
        except Exception as exc:
            show_error(self, _nav_text("No se pudo descartar"), exc)
            return
        self.status.showMessage(f"Cambios descartados: {relative}")
        self.reanalyze()

    def _show_inicio(self) -> None:
        self.stacked.setCurrentWidget(self.inicio_panel)
        self._sync_page_selectors("inicio")
        self.status.setVisible(True)
        self.status.showMessage(_nav_text("Inicio: resumen global (solo lectura, sin cambios)"))
        self._refresh_active_git_bar()

    def _show_diferencias(self) -> None:
        self._show_inspection("diferencias")

    def _on_search_text_changed(self, text: str) -> None:
        """Una sola búsqueda para la vista activa del toolbar de Diferencias."""
        if self._inspection_view in ("excluidos", "indeterminados"):
            page = self._profile_admin_pages.get(self._inspection_view)
            if page is not None:
                page.apply_search(text)
            return
        self.apply_filters()

    def _remember_splitter_sizes(self, *_args) -> None:
        """Guarda la posición elegida por el usuario."""
        splitter = getattr(self, "splitter", None)
        if splitter is not None:
            self._splitter_sizes = list(splitter.sizes())

    def _remember_splitter_ratio(self, *_args) -> None:
        """Guarda la proporción elegida por el usuario (panel maestro)."""
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        self._splitter_ratio = sizes[0] / total

    def _apply_splitter_ratio(self) -> None:
        """Reparte el ancho disponible conservando la proporción vigente."""
        splitter = getattr(self, "splitter", None)
        if splitter is None or self._splitter_applying:
            return
        sizes = splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        ratio = float(getattr(self, "_splitter_ratio", 0.5))
        first = int(round(total * ratio))
        target = [first, total - first]
        if sizes == target:
            return
        self._splitter_applying = True
        try:
            splitter.setSizes(target)
        finally:
            self._splitter_applying = False

    def eventFilter(self, watched, event):
        if (
            watched is getattr(self, "splitter", None)
            and event.type() == QEvent.Type.Resize
        ):
            # Diferido: deja que el layout asiente antes de repartir.
            QTimer.singleShot(0, self._apply_splitter_ratio)
        return super().eventFilter(watched, event)

    def _schedule_splitter_restore(self) -> None:
        """Restaura la posición tras el reajuste de layout de la vista."""
        QTimer.singleShot(0, self._restore_splitter_sizes)

    def _restore_splitter_sizes(self) -> None:
        splitter = getattr(self, "splitter", None)
        if splitter is None:
            return
        current = list(splitter.sizes())
        preferred = self._splitter_sizes
        if not preferred:
            self._splitter_sizes = current
            return
        if current == preferred:
            return
        if sum(current) != sum(preferred):
            # La ventana cambió de tamaño: la distribución actual manda.
            self._splitter_sizes = current
            return
        splitter.setSizes(preferred)

    def _on_page_selected(self, page: str) -> None:
        """Navegación única de los selectores segmentados Inicio/Diferencias."""
        if page == "inicio":
            if self.stacked.currentWidget() is not self.inicio_panel:
                self._show_inicio()
        elif page == "diferencias":
            if self.stacked.currentWidget() is not self.compare_page:
                self._show_diferencias()

    def _sync_page_selectors(self, current: str) -> None:
        """Refleja la página real en ambos selectores segmentados."""
        for selector in (
            getattr(self.inicio_panel, "page_selector", None),
            getattr(self, "inspection_page_selector", None),
        ):
            if selector is not None:
                selector.set_current_page(current)

    def _show_inspection(self, view_key: str = "diferencias") -> None:
        if not self._leave_operation_mode_for_navigation():
            index = self.axis_a_box.findData(self._view_mode)
            if index >= 0:
                self.axis_a_box.blockSignals(True)
                self.axis_a_box.setCurrentIndex(index)
                self.axis_a_box.blockSignals(False)
            return
        if view_key not in AXIS_A:
            view_key = "diferencias"
        self.stacked.setCurrentWidget(self.compare_page)
        self._sync_page_selectors("diferencias")
        QTimer.singleShot(0, self._apply_splitter_ratio)
        # En Diferencias la única franja inferior es el pie dividido de los
        # paneles; la barra de estado global no se superpone.
        self.status.setVisible(False)
        index = self.axis_a_box.findData(view_key)
        if index < 0:
            index = self.axis_a_box.findData("diferencias")
        self.axis_a_box.blockSignals(True)
        self.axis_a_box.setCurrentIndex(index)
        self.axis_a_box.blockSignals(False)
        self._on_axis_a_index_changed(index)
        self._refresh_active_git_bar()

    def _apply_inspection_mode(self, mode: str) -> None:
        admin_mode = mode in ("excluidos", "indeterminados")
        view_key = mode if admin_mode else "todos"
        changed = view_key != self._inspection_view
        if changed:
            self._reset_inspection_selection()
        self._inspection_view = view_key
        if changed and self.search_edit.text():
            # La misma búsqueda nunca se traslada de una vista a otra.
            self.search_edit.clear()
        self._set_inspection_filter_controls(not admin_mode)
        if admin_mode:
            if getattr(self, "_admin_pages_destination", None) != self._destination:
                self._refresh_profile_admin_pages()
            else:
                self._bind_admin_inspection_pages()
            self.admin_master_panel.set_title(_nav_text("Dev"))
            self.admin_reference_panel.set_title(
                self._reference_title(self._destination),
                tooltip=self._repo_root_for(self._destination),
            )
            self.inspection_content_stack.setCurrentWidget(
                self.admin_inspection_splitter
            )
        else:
            self._clear_admin_inspection_bindings()
            self.inspection_content_stack.setCurrentWidget(
                self.comparison_content
            )
        self._schedule_splitter_restore()

    def _set_inspection_filter_controls(self, visible: bool) -> None:
        # La búsqueda pertenece al toolbar común de Diferencias y se comparte
        # entre Diferencias, Indeterminados y Excluidos.
        controls = getattr(self, "sync_toolbar_controls", None)
        if controls is not None:
            controls.setVisible(True)
        self.context_label.setVisible(False)
        if visible or self._inspection_view in ("excluidos", "indeterminados"):
            self.search_edit.setVisible(self.search_button.isChecked())

    def _reset_inspection_selection(self) -> None:
        for panel in (
            getattr(self, "dev_panel", None),
            getattr(self, "dest_panel", None),
        ):
            if panel is None:
                continue
            selection = panel.tree.selectionModel()
            if selection is not None:
                selection.clearSelection()
        for page in getattr(self, "_profile_admin_pages", {}).values():
            page.list.clearSelection()
        self.clear_selection()

    def _clear_admin_inspection_bindings(self) -> None:
        for panel in (
            getattr(self, "admin_master_panel", None),
            getattr(self, "admin_reference_panel", None),
        ):
            if panel is not None:
                panel.set_alternate_content(None)
                panel.set_empty_message("")

    def _bind_admin_inspection_pages(self) -> None:
        if getattr(self, "_inspection_view", "todos") == "todos":
            return
        if not hasattr(self, "admin_master_panel"):
            return
        if self._inspection_view == "excluidos":
            self.admin_master_panel.set_alternate_content(None)
            self.admin_master_panel.set_empty_message(
                _nav_text(
                    "No aplicable\nEsta vista no utiliza el directorio maestro"
                ),
                "folder",
            )
            self.admin_reference_panel.set_empty_message("")
            self.admin_reference_panel.set_alternate_content(
                self._profile_admin_pages.get("excluidos")
            )
        else:
            self.admin_reference_panel.set_alternate_content(None)
            self.admin_reference_panel.set_empty_message(
                _nav_text(
                    "No aplicable\nEsta vista no utiliza el directorio de "
                    "referencia"
                ),
                "folder",
            )
            self.admin_master_panel.set_empty_message("")
            self.admin_master_panel.set_alternate_content(
                self._profile_admin_pages.get("indeterminados")
            )

    def _inspection_status_message(self, view_key: str) -> str:
        if view_key == "todos":
            return _nav_text(
                "Diferencias: %1 · seleccionados: %2"
            ).replace("%1", self._reference_title(self._destination)).replace(
                "%2", str(len(self.selection_ctrl))
            )
        engine_membership = self._membership_controller() is not None
        if view_key == "excluidos":
            if engine_membership:
                return _nav_text(
                    "Reglas de exclusión (E_R) de la referencia activa"
                )
            return _nav_text("Archivos excluidos del espacio de trabajo")
        if engine_membership:
            return _nav_text(
                "Reglas de indeterminados (I_R) de la referencia activa"
            )
        return _nav_text("Archivos sin pertenencia resuelta")

    def _select_reference(self, reference_id: str) -> None:
        """Único manejador de selección de referencia (ambos selectores)."""
        reference_id = str(reference_id or "")
        if not reference_id or reference_id == self._destination:
            return
        if reference_id not in self._reference_ids():
            self._update_summary()
            return
        self.set_destination(reference_id)

    def _show_profile_admin(self, key: str) -> None:
        if key not in ("excluidos", "indeterminados"):
            return
        self._show_inspection(key)

    def _membership_controller(self):
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or not self._destination or self._destination == NO_REFERENCE:
            return None
        if not (
            hasattr(adapter.facade, "open_workspace")
            and hasattr(adapter.facade, "update_membership_rules")
        ):
            return None
        try:
            if not adapter.has_reference(self._destination):
                return None
        except Exception:
            return None
        from gipler.gui.membership_context import MembershipController
        return MembershipController(adapter, self._destination)

    def _engine_admin_entries(self, *, strict: bool = False):
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or self.engine_facade is None:
            return ()
        try:
            view = adapter.view or adapter.refresh()
            if hasattr(self.engine_facade, "get_reference_admin_entries"):
                return self.engine_facade.get_reference_admin_entries(
                    view.workspace_id, self._destination
                ).entries
            from gipler_engine.contracts.read_models import ReferenceAdminEntryView

            origins_by_path: dict[str, set[str]] = {}
            for domain, path in adapter.membership_rules(self._destination):
                origin = "E_R" if domain == "REFERENCE" else "I_R"
                origins_by_path.setdefault(path, set()).add(origin)
            reference = next(
                (item for item in view.references
                 if item.reference_id == self._destination),
                None,
            )
            scope = getattr(reference, "initial_scope", None) if reference else None
            if scope is not None:
                for path in getattr(scope, "excluded_master_paths", ()):
                    origins_by_path.setdefault(path, set()).add("X_R")
            order = {"E_R": 0, "I_R": 1, "X_R": 2}
            return tuple(
                ReferenceAdminEntryView(
                    relative_path=path,
                    origins=tuple(sorted(
                        origins_by_path[path],
                        key=lambda origin: (order.get(origin, 99), origin),
                    )),
                )
                for path in sorted(origins_by_path)
            )
        except Exception:
            if strict:
                raise
            return ()

    def _engine_admin_counts(self) -> tuple[int | None, int | None] | None:
        """Count unique administrative paths, never rules or descendants.

        Excluidos reflects the Excluidos admin view (E_R only).
        Indeterminados reflects the I_R section of the admin view. X_R paths
        remain visible in their own section but are not summed into I_R.
        """
        if (
            self.engine_facade is None
            or getattr(self, "_workspace_adapter", None) is None
            or not self._destination
            or self._destination == NO_REFERENCE
        ):
            return None
        try:
            entries = self._engine_admin_entries(strict=True)
        except Exception:
            return (None, None)
        excluded = {
            entry.relative_path
            for entry in entries
            if "E_R" in entry.origins
        }
        indeterminate = {
            entry.relative_path
            for entry in entries
            if "I_R" in entry.origins
        }
        return len(excluded), len(indeterminate)

    def _apply_engine_admin_counts(self) -> None:
        if not hasattr(self, "inicio_panel"):
            return
        counts = self._engine_admin_counts()
        if counts is None:
            self.inicio_panel.clear_engine_admin_counts()
        else:
            self.inicio_panel.set_engine_admin_counts(*counts)

    def _engine_rule_entries(self, domain: str):
        """Compatibility adapter for callers that only need one rule origin."""
        from gipler.gui.profile_window import EngineRuleEntry

        origin = "E_R" if domain == "REFERENCE" else "I_R"
        return tuple(
            EngineRuleEntry(
                path=entry.relative_path,
                domain=domain,
                kind=entry.kind,
                origin=origin,
                editable=True,
            )
            for entry in self._engine_admin_entries()
            if origin in entry.origins
        )

    def _add_engine_membership_rule(self, domain: str, relative_path: str) -> None:
        controller = self._membership_controller()
        if controller is None:
            return
        from PySide6.QtWidgets import QMessageBox

        try:
            if domain == "MASTER":
                controller.add_indeterminate(relative_path)
            else:
                controller.add_exclusion(relative_path)
        except Exception as exc:
            show_error(self, _nav_text("No se pudo actualizar la pertenencia"), exc)
            return
        self._invalidate_after_membership_change()

    def _remove_engine_membership_rule(self, domain: str, entry) -> None:
        controller = self._membership_controller()
        if controller is None:
            return
        from PySide6.QtWidgets import QMessageBox

        path = getattr(entry, "path", "")
        try:
            if domain == "MASTER":
                controller.remove_indeterminate(path)
            else:
                controller.remove_exclusion(path)
        except Exception as exc:
            show_error(self, _nav_text("No se pudo actualizar la pertenencia"), exc)
            return
        self._invalidate_after_membership_change()

    def _invalidate_after_membership_change(self) -> None:
        self._invalidate_engine_context("membership rules changed")
        self._engine_workspace_revision = (
            self._workspace_adapter.view.revision_id
            if self._workspace_adapter is not None
            and self._workspace_adapter.view is not None
            else ""
        )
        if self.engine_facade is not None:
            self._setup_engine_analysis()
        self._validate_engine_reference_selection()
        self._clear_engine_comparison()
        self._refresh_profile_admin_pages()
        self._update_summary()
        self._update_scope_pending_notice()
        self._start_engine_analysis_if_idle()
        self.status.showMessage(_admin_text("Pertenencia actualizada para la referencia activa"))

    def _refresh_profile_admin_pages(self) -> None:
        if self.profile is None or self.profile_analysis is None:
            return
        from gipler.gui.profile_window import EngineRuleEntry, ProfileListPage

        admin_state = {
            key: self._capture_admin_page_state(page)
            for key, page in self._profile_admin_pages.items()
        }
        self._clear_admin_inspection_bindings()
        for page in self._profile_admin_pages.values():
            self.stacked.removeWidget(page)
            page.deleteLater()
        self._profile_admin_pages.clear()

        engine_membership = (
            self.engine_facade is not None
            and getattr(self, "_workspace_adapter", None) is not None
        )
        pages = (
            (
                "excluidos",
                self.profile_analysis.inventory.excluded,
                _admin_text("Ningún archivo excluido"),
                "excluded",
                "engine_excluded",
                "REFERENCE",
            ),
            (
                "indeterminados",
                self.profile_analysis.membership_review_entries,
                _admin_text("Ningún archivo indeterminado"),
                "indeterminate",
                "engine_indeterminate",
                "MASTER",
            ),
        )
        admin_entries = self._engine_admin_entries() if engine_membership else ()
        for key, legacy_entries, empty_text, mode, engine_mode, domain in pages:
            if engine_membership and key == "excluidos":
                engine_entries = tuple(
                    EngineRuleEntry(
                        path=entry.relative_path,
                        domain="REFERENCE",
                        kind=entry.kind,
                        origin="E_R",
                        editable=True,
                    )
                    for entry in admin_entries
                    if "E_R" in entry.origins
                )
            elif engine_membership:
                engine_entries = tuple(
                    EngineRuleEntry(
                        path=entry.relative_path,
                        domain=("MASTER" if origin == "I_R" else "SCOPE"),
                        kind=entry.kind,
                        origin=origin,
                        editable=(origin == "I_R"),
                    )
                    for entry in admin_entries
                    for origin in entry.origins
                    if origin in ("I_R", "X_R")
                )
            else:
                engine_entries = ()
            page = ProfileListPage(
                engine_entries if engine_membership else legacy_entries,
                (
                    _admin_text("Ninguna exclusión definida para esta referencia")
                    if key == "excluidos" and engine_membership
                    else (
                        _admin_text("Ningún indeterminado ni ruta fuera de ámbito")
                        if key == "indeterminados" and engine_membership
                        else empty_text
                    )
                ),
                mode=engine_mode if engine_membership else mode,
                eligible_keys=set(),
                parent=self,
                unassigned=(
                    self.profile_analysis.unassigned_new
                    if key == "indeterminados" and not engine_membership
                    else ()
                ),
                targets=self._assignment_targets(),
                included=(
                    self.profile_analysis.inventory.included
                    if key == "excluidos" and not engine_membership
                    else ()
                ),
                all_entries=(
                    self.profile_analysis.entries
                    if key == "indeterminados" and not engine_membership
                    else ()
                ),
            )
            self._restore_admin_page_state(page, admin_state.get(key))
            if engine_membership:
                page.engine_add_requested.connect(
                    lambda path, value=domain:
                    self._add_engine_membership_rule(value, path)
                )
                page.engine_remove_requested.connect(
                    lambda entry, value=domain:
                    self._remove_engine_membership_rule(value, entry)
                )
                page.selected.connect(
                    lambda entry: self.status.showMessage(
                        f"Regla de pertenencia: {getattr(entry, 'path', '')}"
                    )
                )
            else:
                page.selected.connect(self._inspect_profile_entry)
                page.activated.connect(self._activate_profile_entry)
                page.explorer_requested.connect(self._open_profile_item_explorer)
                page.exclude_requested.connect(self._exclude_profile_item)
                page.restore_requested.connect(self._restore_profile_exclusion)
                page.rule_requested.connect(self._create_rule_for_profile_entry)
                page.assign_requested.connect(self._assign_new_file)
                page.copy_selection_changed.connect(self._on_tree_copy_selection_changed)
                if key == "excluidos":
                    page.migration_requested.connect(
                        self._open_exclusion_migration_dialog
                    )
            page.sync_selection(self.selection_ctrl.keys)
            page.setVisible(False)
            self._profile_admin_pages[key] = page
        self._admin_pages_destination = self._destination
        self._bind_admin_inspection_pages()

    @staticmethod
    def _capture_admin_page_state(page) -> tuple[str, dict[str, bool]]:
        tree = getattr(page, "list", None)
        if tree is None:
            return "", {}
        current_path = ""
        current = tree.currentItem()
        if current is not None:
            node = current.data(0, Qt.ItemDataRole.UserRole + 3)
            current_path = getattr(node, "path", "") if node is not None else ""
        expanded: dict[str, bool] = {}

        def visit(item) -> None:
            node = item.data(0, Qt.ItemDataRole.UserRole + 3)
            path = getattr(node, "path", "") if node is not None else ""
            if path:
                expanded[path] = item.isExpanded()
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(tree.topLevelItemCount()):
            visit(tree.topLevelItem(index))
        return current_path, expanded

    @staticmethod
    def _restore_admin_page_state(page, state) -> None:
        if not state:
            return
        current_path, expanded = state
        tree = getattr(page, "list", None)
        if tree is None:
            return

        def visit(item, current_item):
            node = item.data(0, Qt.ItemDataRole.UserRole + 3)
            path = getattr(node, "path", "") if node is not None else ""
            if path in expanded:
                item.setExpanded(expanded[path])
            if path and path == current_path:
                current_item.append(item)
            for index in range(item.childCount()):
                visit(item.child(index), current_item)

        selected = []
        for index in range(tree.topLevelItemCount()):
            visit(tree.topLevelItem(index), selected)
        if selected:
            tree.setCurrentItem(selected[0])

    def _open_exclusion_migration_dialog(self) -> None:
        if self.profile is None:
            return
        from gipler.gui.exclusion_migration_dialog import (
            ExclusionMigrationDialog,
        )

        if self._exclusion_migration_dialog is not None:
            self._exclusion_migration_dialog.raise_()
            self._exclusion_migration_dialog.activateWindow()
            return
        dialog = ExclusionMigrationDialog(self.profile, parent=self)
        dialog.profile_changed.connect(
            self._on_exclusion_profile_changed
        )
        self._exclusion_migration_dialog = dialog
        try:
            dialog.exec()
        finally:
            if self._exclusion_migration_dialog is dialog:
                self._exclusion_migration_dialog = None

    def _invalidate_analysis_after_failure(self, profile) -> None:
        from gipler.profile_analysis import ProfileAnalysis
        from gipler.workspace import WorkspaceInventory

        analysis = ProfileAnalysis(
            profile_id=profile.id,
            work_dir=profile.work_dir,
            inventory=WorkspaceInventory(profile.work_dir, (), ()),
            entries=(),
            source_entries={},
            indeterminate=(),
            snapshot={"dev": {}, "repos": {}},
            destination_roots={},
            sources=tuple(profile.sources),
            rows_by_source={},
            comparison_roots={},
            operation_rows=(),
            unassigned_new=(),
            excluded_entries=(),
        )
        self._apply_workspace_context(profile, analysis)
        for page in self._profile_admin_pages.values():
            page.search.setEnabled(False)
            page.list.setVisible(False)
            page.empty_label.setText(
                _nav_text("Análisis no disponible; reanalice antes de continuar.")
            )
            page.empty_label.setVisible(True)
            page.action_row.setVisible(False)

    def _on_exclusion_profile_changed(self, profile_id: str) -> None:
        if self.profile is None or profile_id != self.profile.id:
            return
        try:
            self.reanalyze()
        except Exception as exc:
            from gipler.profile import load_profile

            profile = self.profile
            try:
                profile = load_profile(profile_id)
            except Exception:
                pass
            self._invalidate_analysis_after_failure(profile)
            self.status.showMessage(
                "El perfil cambió tras la operación de exclusiones, pero el "
                f"reanálisis falló: {exc}. Se invalidaron las vistas "
                "derivadas; reanalice manualmente antes de continuar."
            )
            return
        self.status.showMessage(
            _admin_text("Perfil recargado y resultados actualizados tras la operación de "
            "exclusiones.")
        )

    def _inspect_profile_entry(self, entry) -> None:
        if entry is None:
            self.inicio_panel.file_info.setText("Sin archivo seleccionado")
            return
        physical = getattr(entry, "physical", entry)
        details = [
            f"Ruta: {physical.path}",
            f"Tipo: {physical.kind}",
            "Dev: "
            + (
                "existe"
                if os.path.lexists(
                    os.path.join(self.profile.work_dir, *physical.path.split("/"))
                )
                else "no existe"
            ),
        ]
        if hasattr(entry, "membership"):
            details.append(f"Pertenencia: {entry.membership.state.value}")
            details.append(
                "Referencias: "
                + (", ".join(entry.membership.source_ids) or "ninguna")
            )
        if getattr(physical, "exclusion_rule", ""):
            kind = "heredada" if physical.exclusion_inherited else "directa"
            details.append(
                f"Exclusión {kind}: {physical.exclusion_rule}"
            )
        self.inicio_panel.file_info.setText("\n".join(details))

    def _activate_profile_entry(self, entry) -> None:
        if self.profile_analysis is None or not hasattr(entry, "membership"):
            return
        candidates = [
            source_id
            for source_id in entry.membership.source_ids
            if source_id in self.profile_analysis.comparison_roots
            and any(
                row.path == entry.path
                for row in self.profile_analysis.rows_by_source.get(source_id, ())
            )
        ]
        source_id = (
            candidates[0]
            if len(candidates) == 1
            else entry.membership.destination_source_id
            if not candidates
            else None
        )
        if source_id is None:
            self.status.showMessage(
                _admin_text("Seleccione una referencia para comparar este elemento compartido o ambiguo.")
            )
            return
        row = next(
            (
                candidate
                for candidate in self.profile_analysis.rows_by_source.get(source_id, ())
                if candidate.path == entry.path
            ),
            None,
        )
        root = self._repo_root_for(source_id)
        if row is None or not root:
            self.status.showMessage(_compare_text("No hay una comparación física disponible."))
            return
        from gipler.gui.comparison_window import ComparisonWindow

        window = ComparisonWindow(row, self.profile.work_dir, root, self)
        window.show()
        if not hasattr(self, "_comparison_windows"):
            self._comparison_windows = []
        self._comparison_windows.append(window)

    def _open_profile_item_explorer(self, entry) -> None:
        physical = getattr(entry, "physical", entry)
        path = os.path.join(self.profile.work_dir, *physical.path.split("/"))
        target = (
            os.path.abspath(path)
            if physical.kind == "directory"
            else os.path.dirname(os.path.abspath(path))
        )
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if not os.path.isdir(target):
            self.status.showMessage(f"No existe el directorio: {target}")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(target)):
            self.status.showMessage(f"No se pudo abrir: {target}")

    def _exclude_profile_item(self, entry) -> None:
        physical = getattr(entry, "physical", entry)
        self.exclude_path(physical.path, physical.kind == "directory")

    def _restore_profile_exclusion(self, entry) -> None:
        physical = getattr(entry, "physical", entry)
        rule = getattr(physical, "exclusion_rule", "")
        if not rule:
            return
        if physical.exclusion_inherited or physical.is_directory:
            from PySide6.QtWidgets import QMessageBox

            if QMessageBox.question(
                self,
                "Restaurar exclusión",
                f"Esta regla puede restaurar otros elementos: {rule}\n"
                "¿Retirar la regla del espacio de trabajo?",
            ) != QMessageBox.Yes:
                return
        from gipler.profile import remove_exclusion

        try:
            remove_exclusion(self.profile.id, rule)
        except (OSError, ValueError) as exc:
            from PySide6.QtWidgets import QMessageBox

            show_error(self, _nav_text("No se pudo restaurar"), exc)
            return
        self.reanalyze()

    def _create_rule_for_profile_entry(self, entry) -> None:
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        from gipler.profile import (
            ProfileError,
            Source,
            new_unique_source_id,
            save_profile,
        )

        name, accepted = QInputDialog.getText(
            self, "Reconocer mediante regla", "Nombre de la nueva referencia:"
        )
        if not accepted or not name.strip():
            return
        patterns = [entry.path]
        if getattr(entry, "kind", "") == "directory":
            patterns.append(entry.path.rstrip("/") + "/")
        before_sources = list(self.profile.sources)
        try:
            source = Source(
                id=new_unique_source_id(self.profile.sources),
                name=name.strip(),
                kind="rules",
                order=self.profile.next_source_order(),
                config={"patterns": patterns},
            )
            self.profile.add_source(source)
            save_profile(self.profile)
        except (OSError, ProfileError) as exc:
            self.profile.sources = before_sources
            show_error(self, _nav_text("No se pudo guardar la referencia"), exc)
            return
        self.reanalyze()

    def _assignment_targets(self) -> list[tuple[str, str]]:
        """Directorios de referencia activos del perfil abierto (dinámico)."""
        if self.profile is None:
            return []
        return [
            (source.id, source.name)
            for source in sorted(self.profile.sources, key=lambda item: item.order)
            if source.enabled
            and source.kind == "reference_directory"
            and source.acts_as_recognizer
        ]

    def _assign_new_file(self, entry_or_path, source_id: str) -> None:
        """Registra la pertenencia de un archivo nuevo. Sin copia ni escritura
        en el árbol de trabajo: sólo persiste la decisión en el perfil."""
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import ProfileError, save_profile

        path = getattr(entry_or_path, "path", entry_or_path)
        if not isinstance(path, str) or not path or self.profile is None:
            return
        target = self.profile.source(source_id)
        target_name = target.name if target is not None else source_id
        try:
            self.profile.assign_path(path, source_id)
            save_profile(self.profile)
        except (ProfileError, OSError) as exc:
            show_error(self, _nav_text("No se pudo asignar"), exc)
            return
        self.reanalyze()
        self.status.showMessage(
            f"«{path}» asignado a {target_name} (sin copia; decisión de pertenencia)"
        )

    # Accesores estables para los tests.
    def repo_names(self) -> list[str]:
        return sorted(self._reference_ids())

    def panels(self) -> tuple[ComparisonPanel, ComparisonPanel]:
        return self.dev_panel, self.dest_panel

    def _invalidate_review(self) -> None:
        """Invalida la revisión y su autorización: no queda ningún
        conjunto residual ejecutable sin autorización vigente."""
        self.ops_cache = []
        self._prepared_token = None
        self._authorized_token = None

    def _execute_from_panel(self) -> None:
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La copia legacy no está disponible en modo motor. "
                "Use el plan de operaciones del motor.")
            )
            return
        if not self._require_operational_perspective("Ejecutar copia"):
            return
        if self.is_executing:
            self.status.showMessage(_copy_text("Ya hay una ejecución en curso"))
            return
        if (
            self._prepared_token is not None
            and self._authorized_token is not self._prepared_token
        ):
            self.status.showMessage(
                _copy_text("No hay una revisión autorizada vigente; prepare y autorice las operaciones.")
            )
            return
        selected = set(self.selection_ctrl.keys)
        if not selected:
            self.status.showMessage(_copy_text("No hay archivos seleccionados para copiar."))
            return
        from gipler.copy_engine import build_operations
        from gipler.copy_preflight import analyze_copy
        from gipler.gui.copy_safety_dialog import CopySafetyDialog

        analysis_rows = self._copy_analysis_rows()
        repos = self.profile_analysis.destination_roots
        fresh_ops = build_operations(
            analysis_rows,
            selected,
            self.meta.get("dev", ""),
            repos,
            self.snapshot,
        )
        if not fresh_ops:
            self.status.showMessage(
                _copy_text("No hay operaciones ejecutables para la selección actual.")
            )
            return
        report = analyze_copy(
            analysis_rows,
            selected,
            self.meta.get("dev", ""),
            repos,
            self.snapshot,
            destination_names={
                source.id: source.name for source in self._reference_sources()
            },
            operations=fresh_ops,
        )
        safe_keys = set(report.safe_keys) & selected
        warning_keys = set(report.warning_keys) & selected
        permission_keys = set(report.permission_keys) & selected
        conflict_keys = set(report.conflict_keys) & selected
        blocked_keys = set(report.blocked_keys) & selected
        safe_ops = [
            op
            for op in fresh_ops
            if (op.destination, op.path) in safe_keys
            and getattr(op, "status", None) == "copiable"
        ]
        warning_ops = [
            op
            for op in fresh_ops
            if (op.destination, op.path) in warning_keys
            and getattr(op, "status", None) == "copiable"
        ]
        attention = bool(
            warning_keys
            or permission_keys
            or conflict_keys
            or blocked_keys
        )
        ops_to_execute = list(safe_ops)
        if attention:
            dialog = CopySafetyDialog(self)
            dialog.set_data(
                report.groups,
                selected,
                safe_count=len(safe_ops),
                warning_count=len(warning_ops),
            )
            dialog.exec()
            if dialog.action in (
                CopySafetyDialog.ACTION_CANCEL,
                CopySafetyDialog.ACTION_REVIEW,
            ):
                self.ops_cache = list(fresh_ops)
                self.inicio_panel.sync_operational_state(
                    selected,
                    self._eligible_copy_keys or set(),
                    self.ops_cache,
                )
                self.status.showMessage(
                    "Ejecución detenida para revisión; no se copió nada."
                    if dialog.action == CopySafetyDialog.ACTION_REVIEW
                    else "Copia cancelada; no se copió nada."
                )
                return
            if dialog.action == CopySafetyDialog.ACTION_OMIT:
                ops_to_execute = list(safe_ops)
            elif dialog.action == CopySafetyDialog.ACTION_AUTHORIZE:
                ops_to_execute = list(safe_ops) + list(warning_ops)
        self.ops_cache = list(fresh_ops)
        if not ops_to_execute:
            self.status.showMessage(
                _copy_text("No hay operaciones seguras o autorizadas para ejecutar. "
                "Las operaciones bloqueadas no se ejecutaron.")
            )
            return
        self.authorize_and_execute(ops_to_execute)

    def expand_changes(self) -> None:
        """Expande directorios con archivos con cambios relevantes e
        incidencias, y sus antecesores, en ambos exploradores.
        Respeta los filtros proxy (no expande lo oculto)."""
        if self._view_mode == "formatos":
            return
        relevant = ("new_in_dev", "modified_in_dev", "missing_in_dev", "not_comparable")
        from PySide6.QtCore import QModelIndex
        if self._view_mode == "git":
            source_model = self.git_tree_model
            panels = ((self.dest_panel, self.repo_proxy),)
        else:
            source_model = self.tree_model
            panels = (
                (self.dev_panel, self.proxy),
                (self.dest_panel, self.repo_proxy),
            )
        for panel, proxy in panels:
            ancestors: dict[str, QModelIndex] = {}

            def visit(parent_index: QModelIndex) -> None:
                for row_index in range(proxy.rowCount(parent_index)):
                    proxy_index = proxy.index(row_index, 0, parent_index)
                    source_index = proxy.mapToSource(proxy_index)
                    node = source_model.node_at(source_index)
                    row = node.row
                    if self._view_mode == "git":
                        changed = bool(
                            set(getattr(row, "git_statuses", ()) or ())
                            & {
                                "staged",
                                "modified_unstaged",
                                "untracked",
                                "conflicts",
                            }
                        ) if row is not None else False
                    else:
                        changed = bool(
                            row is not None
                            and (
                                row.axis_a in relevant
                                or row.incidences
                                or not row.owner
                                or (
                                    self.profile_analysis is None
                                    and row.destination not in ("principal", "addons")
                                )
                            )
                        )
                    if changed:
                        ancestor_index = source_index.parent()
                        while ancestor_index.isValid():
                            ancestor = source_model.node_at(ancestor_index)
                            ancestors[ancestor.path] = ancestor_index
                            ancestor_index = ancestor_index.parent()
                    if node.is_dir:
                        visit(proxy_index)

            visit(QModelIndex())
            for source_index in ancestors.values():
                proxy_index = proxy.mapFromSource(source_index)
                if proxy_index.isValid() and proxy.rowCount(proxy_index) > 0:
                    panel.tree.expand(proxy_index)

    def _navigate_to_dir(self, dirname: str) -> None:
        self.search_edit.setText(dirname)

    def _update_summary(self) -> None:
        engine_mode = self._engine_analysis_supported()
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_engine_copy_mode(engine_mode)
        self._refresh_copy_eligibility()
        engine_view = None
        if engine_mode:
            adapter = getattr(self, "_workspace_adapter", None)
            if adapter is not None:
                try:
                    engine_view = adapter.view or adapter.refresh()
                except Exception:
                    engine_view = None
        if engine_view is not None:
            roots = {
                reference.reference_id: reference.analysis_root
                for reference in engine_view.references
            }
            master_root = getattr(
                engine_view, "master_root", self.meta.get("dev", "")
            )
            destinations = [
                (reference.reference_id, reference.name)
                for reference in engine_view.references
                if reference.enabled and reference.status != "RETIRED"
            ]
        elif engine_mode:
            roots = {}
            master_root = self.meta.get("dev", "")
            destinations = []
        else:
            roots = (
                {
                    source.id: (
                        self.profile_analysis.comparison_roots.get(source.id)
                        or self.profile_analysis.destination_roots.get(source.id, "")
                    )
                    for source in self.profile.sources
                }
                if self.profile_analysis is not None
                else {
                    "principal": self.meta.get("principal", ""),
                    "addons": self.meta.get("addons", ""),
                }
            )
            master_root = self.meta.get("dev", "")
            destinations = [
                (source.id, source.name)
                for source in self._reference_sources()
            ]
        self.inicio_panel.set_location_roots(master_root, roots)
        self.inicio_panel.set_destinations(destinations, self._destination)
        self.reference_selector.blockSignals(True)
        self.reference_selector.clear()
        for destination_id, label in destinations:
            self.reference_selector.addItem(str(label), str(destination_id))
        index = self.reference_selector.findData(self._destination)
        if index < 0 and self.reference_selector.count():
            index = 0
        self.reference_selector.setCurrentIndex(index)
        self.reference_selector.blockSignals(False)
        self.reference_selector.setEnabled(
            bool(self.reference_selector.count())
        )
        self.inicio_panel.set_copy_report(self._copy_report if not engine_mode else None)
        self.inicio_panel.set_analysis_completed(
            self._analysis_completed_for_empty_state()
        )
        inventory = (
            getattr(self.profile_analysis, "inventory", None)
            if self.profile_analysis is not None
            else None
        )
        self.inicio_panel.set_master_has_entries(
            bool(getattr(inventory, "included", ())) if inventory is not None
            else bool(self.rows)
        )
        if engine_mode:
            home_rows = self.rows
            if self._engine_result is not None:
                from gipler.gui.engine_analysis import rows_from_analysis_result

                home_rows = rows_from_analysis_result(
                    self._engine_result,
                    self._engine_result.reference_id,
                )
            self.inicio_panel.update_from(
                home_rows,
                self.ops_cache,
                self.selection_ctrl.keys,
                self._engine_eligible_keys,
            )
            self.inicio_panel.set_assignment_targets([])
            self.inicio_panel.set_pending_assignments(())
        elif self.profile_analysis is not None:
            self.inicio_panel.update_from_analysis(
                self.profile_analysis,
                self.ops_cache,
                self.selection_ctrl.keys,
                self._eligible_copy_keys or set(),
            )
            self.inicio_panel.set_assignment_targets(self._assignment_targets())
            self.inicio_panel.set_pending_assignments(
                self.profile_analysis.unassigned_new
            )
        else:
            self.inicio_panel.update_from(
                self.rows,
                self.ops_cache,
                self.selection_ctrl.keys,
                self._eligible_copy_keys or set(),
            )
            self.inicio_panel.set_pending_assignments(())
        self._apply_engine_admin_counts()
        self._refresh_engine_copy_indicators()
        n_exec = (
            self._copy_report.selected_executable(self.selection_ctrl.keys)
            if self._copy_report is not None
            else 0
        )
        if getattr(self, "btn_execute", None) is not None:
            self.btn_execute.setText(_home_text("Ejecutar copia (%1)").replace("%1", str(n_exec)))
            self.btn_execute.setEnabled(
                not engine_mode
                and bool(self.selection_ctrl.keys)
                and not self.is_executing
            )
        if engine_mode:
            for name in ("btn_safe", "btn_execute"):
                button = getattr(self, name, None)
                if button is not None:
                    button.setEnabled(False)
        self._update_accept_snapshot_button(engine_view)
        self._refresh_format_view()

    # -- Fase 4: selección lógica, preparación (sin escrituras) -----------
    def toggle_current_selection(self) -> None:
        idx = self.dev_panel.tree.currentIndex()
        if not idx.isValid():
            return
        node = self._source_node(idx)
        if node is None or node.row is None:
            return
        key = selection_key_for(node.row)
        if key is None or key not in self._active_eligible_keys():
            return
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.toggle(key)
        self._after_selection_change(before)

    def _after_selection_change(self, before: set) -> None:
        """Invalida ops_cache solo si la selección cambió de verdad."""
        after = set(self.selection_ctrl.keys)
        if after == before:
            return
        self._invalidate_review()
        changed = sorted(after ^ before)
        self._emit_check_changed(changed)
        self._update_counter()
        self.inicio_panel.sync_operational_state(
            after, self._active_eligible_keys(), self.ops_cache
        )
        self._sync_perspective_controls()
        self._refresh_engine_copy_indicators()

    def _on_tree_copy_selection_changed(
        self, key: tuple[str, str], checked: bool
    ) -> None:
        if key not in self._active_eligible_keys():
            return
        before = set(self.selection_ctrl.keys)
        if checked:
            before.discard(key)
        else:
            before.add(key)
        self._after_selection_change(before)

    def _on_home_copy_selection_changed(self, row, checked: bool) -> None:
        key = selection_key_for(row)
        eligible = self._active_eligible_keys()
        if key is None or key not in eligible:
            self.inicio_panel.sync_operational_state(
                self.selection_ctrl.keys,
                eligible,
                self.ops_cache,
            )
            return
        before = set(self.selection_ctrl.keys)
        if checked:
            self.selection_ctrl.add(key)
        else:
            self.selection_ctrl.discard(key)
        self._after_selection_change(before)

    def _copy_analysis_rows(self) -> list:
        if self.profile_analysis is None:
            return list(self.rows)
        return list(self.rows) + list(self.profile_analysis.copy_rows())

    def _active_eligible_keys(self) -> set[tuple[str, str]]:
        if self._engine_analysis_supported():
            return set(self._engine_eligible_keys)
        return set(self._eligible_copy_keys or set())

    def _engine_operation_direction(self) -> str:
        return "MASTER_TO_REFERENCE"

    def _refresh_engine_eligibility(self) -> None:
        """Derive markable and contextual-copy keys from the actual analysis."""
        self._engine_eligible_keys = set()
        self._engine_reverse_eligible_keys = set()
        result = self._engine_result
        if (
            result is not None
            and self._engine_perspective == PERSPECTIVE_ACTUAL
            and getattr(result, "validity", None) is Validity.COMPLETE
            and getattr(result, "freshness", None) is Freshness.CURRENT
            and getattr(result, "scope_state", "LEGACY")
            in ("LEGACY", "COMPLETE")
        ):
            if self._engine_destination_ready(result.reference_id):
                for entry in result.entries:
                    if getattr(entry, "availability", "AVAILABLE") != "AVAILABLE":
                        continue
                    if getattr(entry, "comparison", "") not in (
                        "ONLY_MASTER", "CONTENT_DIFFERENT",
                    ):
                        continue
                    if getattr(entry, "left_kind", "") != "FILE":
                        continue
                    key = make_selection_key(
                        result.reference_id, entry.relative_path
                    )
                    if key is not None:
                        self._engine_eligible_keys.add(key)
            if self._engine_reverse_destination_ready(result.reference_id):
                for entry in result.entries:
                    if getattr(entry, "availability", "AVAILABLE") != "AVAILABLE":
                        continue
                    if getattr(entry, "comparison", "") != "ONLY_REFERENCE":
                        continue
                    if getattr(entry, "right_kind", "") != "FILE":
                        continue
                    key = make_selection_key(
                        result.reference_id, entry.relative_path
                    )
                    if key is not None:
                        self._engine_reverse_eligible_keys.add(key)
        if hasattr(self, "tree_model"):
            self.tree_model.eligible_keys = set(self._engine_eligible_keys)
            self.tree_model.checked_keys = self.selection_ctrl.keys
        removed = self.selection_ctrl.keys - self._engine_eligible_keys
        if removed:
            self.selection_ctrl.keys.intersection_update(
                self._engine_eligible_keys
            )
            self._invalidate_review()
            if hasattr(self, "tree_model"):
                self._emit_check_changed(sorted(removed))
        if hasattr(self, "tree_model"):
            self.tree_model.checked_keys = self.selection_ctrl.keys
        if hasattr(self, "dev_panel"):
            self.dev_panel.set_engine_copy_eligibility(
                self._engine_eligible_keys
            )
        if hasattr(self, "dest_panel"):
            self.dest_panel.set_engine_copy_eligibility(
                self._engine_reverse_eligible_keys
            )

    def _engine_destination_ready(self, reference_id: str) -> bool:
        adapter = getattr(self, "_workspace_adapter", None)
        view = getattr(adapter, "view", None) if adapter is not None else None
        reference = next(
            (
                item for item in getattr(view, "references", ())
                if item.reference_id == reference_id
            ),
            None,
        )
        if reference is None:
            return False
        capabilities = {str(item).lower() for item in reference.capabilities}
        destination = str(reference.sync_destination or "")
        return bool(
            reference.enabled
            and str(reference.status).upper() == "ACTIVE"
            and str(reference.availability).upper() == "AVAILABLE"
            and "destination" in capabilities
            and "sync" in capabilities
            and destination
            and os.path.isabs(destination)
            and os.path.isdir(destination)
            and os.access(destination, os.W_OK | os.X_OK)
        )

    def _engine_reverse_destination_ready(self, reference_id: str) -> bool:
        adapter = getattr(self, "_workspace_adapter", None)
        view = getattr(adapter, "view", None) if adapter is not None else None
        reference = next(
            (
                item for item in getattr(view, "references", ())
                if item.reference_id == reference_id
            ),
            None,
        )
        if reference is None:
            return False
        source = str(reference.analysis_root or "")
        destination = str(getattr(view, "master_root", "") or "")
        return bool(
            reference.enabled
            and str(reference.status).upper() == "ACTIVE"
            and str(reference.availability).upper() == "AVAILABLE"
            and source
            and os.path.isdir(source)
            and os.access(source, os.R_OK | os.X_OK)
            and destination
            and os.path.isdir(destination)
            and os.access(destination, os.W_OK | os.X_OK)
        )

    def _refresh_copy_eligibility(self, *, force: bool = False) -> None:
        if self._engine_analysis_supported():
            self._copy_base_ops = []
            self._copy_report = None
            self._copy_snapshot_identity = self.snapshot
            self._refresh_engine_eligibility()
            return
        if (
            self._eligible_copy_keys is not None
            and not force
            and self._copy_snapshot_identity is self.snapshot
        ):
            return
        from gipler.copy_engine import build_operations
        from gipler.copy_preflight import analyze_copy

        analysis_rows = self._copy_analysis_rows()
        candidates: list = []
        seen_keys: set[tuple[str, str]] = set()
        for row in analysis_rows:
            if getattr(row, "axis_b", "") == "ignored":
                continue
            if "excluded" in getattr(row, "incidences", ()):
                continue
            key = selection_key_for(row)
            if key is None or key in seen_keys:
                continue
            seen_keys.add(key)
            candidates.append(row)
        repos = self.profile_analysis.destination_roots
        operations = build_operations(
            candidates,
            seen_keys,
            self.meta.get("dev", ""),
            repos,
            self.snapshot,
        )
        self._copy_base_ops = operations
        self._copy_snapshot_identity = self.snapshot
        destination_names = {
            source.id: source.name for source in self._reference_sources()
        }
        self._copy_report = analyze_copy(
            analysis_rows,
            self.selection_ctrl.keys,
            self.meta.get("dev", ""),
            repos,
            self.snapshot,
            destination_names=destination_names,
            operations=operations,
        )
        self._eligible_copy_keys = {
            (operation.destination, operation.path)
            for operation in operations
            if getattr(operation, "status", None) == "copiable"
        }
        removed = self.selection_ctrl.keys - self._eligible_copy_keys
        if removed:
            self.selection_ctrl.keys.intersection_update(self._eligible_copy_keys)
            self._invalidate_review()
        self.tree_model.eligible_keys = self._eligible_copy_keys
        self.tree_model.checked_keys = self.selection_ctrl.keys
        if hasattr(self, "inicio_panel"):
            self.inicio_panel.set_copy_report(self._copy_report)
            self.inicio_panel.sync_operational_state(
                self.selection_ctrl.keys,
                self._eligible_copy_keys,
                self.ops_cache,
            )

    def _emit_check_changed(self, keys: list[tuple[str, str]]) -> None:
        """Emite dataChanged con Qt.CheckStateRole para las filas
        afectadas (sin beginResetModel); ambas vistas se actualizan
        porque comparten el mismo modelo fuente/proxy."""
        if not keys:
            return
        wanted = set(keys)
        from PySide6.QtCore import QModelIndex
        stack = [QModelIndex()]
        found = []
        while stack:
            pidx = stack.pop()
            for r in range(self.tree_model.rowCount(pidx)):
                idx = self.tree_model.index(r, 0, pidx)
                node = self.tree_model.node_at(idx)
                if (
                    node
                    and node.row is not None
                    and selection_key_for(node.row) in wanted
                ):
                    found.append(idx)
                stack.append(idx)
        for idx in found:
            self.tree_model.dataChanged.emit(idx, idx, [Qt.CheckStateRole])

    def _visible_row_keys(self) -> set[tuple[str, str]]:
        from PySide6.QtCore import QModelIndex

        keys: set[tuple[str, str]] = set()
        proxy = self.proxy
        source = self.tree_model

        def walk(parent) -> None:
            for row in range(proxy.rowCount(parent)):
                index = proxy.index(row, 0, parent)
                source_index = proxy.mapToSource(index)
                node = source.node_at(source_index)
                if node is not None and node.row is not None:
                    key = selection_key_for(node.row)
                    if key is not None:
                        keys.add(key)
                walk(index)

        walk(QModelIndex())
        return keys

    def select_safe_visible(self) -> None:
        if not self._require_operational_perspective("Selección segura"):
            return
        self._refresh_copy_eligibility(force=True)
        self.inicio_panel.set_copy_report(self._copy_report)
        safe_keys = (
            set(self._copy_report.safe_keys)
            if self._copy_report is not None
            else set()
        )
        visible = self._visible_row_keys()
        selected_safe = visible & safe_keys
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.keys.update(selected_safe)
        if not selected_safe:
            self.status.showMessage(
                _copy_text("Selección segura: no hay operaciones visibles sin advertencias.")
            )
            self.inicio_panel.sync_operational_state(
                self.selection_ctrl.keys,
                self._eligible_copy_keys or set(),
                self.ops_cache,
            )
            return
        self._after_selection_change(before)
        self.status.showMessage(
            _copy_text(
                "Selección segura: %n operación segura seleccionada. "
                "Revise el Estado de copia antes de ejecutar.",
                len(selected_safe),
            )
        )

    def synchronize_eligible(self) -> None:
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La sincronización legacy no está disponible en modo motor. "
                "Use el plan de operaciones del motor.")
            )
            return
        if not self._require_operational_perspective("Sincronizar"):
            return
        if self.profile_analysis is None:
            return
        self._refresh_copy_eligibility(force=True)
        self.inicio_panel.set_copy_report(self._copy_report)
        safe_keys = (
            set(self._copy_report.safe_keys)
            if self._copy_report is not None
            else set()
        )
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.keys = set(safe_keys)
        self._after_selection_change(before)
        warning_count = (
            len(self._copy_report.warning_keys)
            if self._copy_report is not None
            else 0
        )
        blocked_count = (
            len(self._copy_report.conflict_keys)
            + len(self._copy_report.blocked_keys)
            if self._copy_report is not None
            else 0
        )
        self.status.showMessage(
            _copy_text(
                "Sincronizar: %n operación segura seleccionada; requieren "
                "autorización: %1; bloqueadas: %2. No se copió nada todavía.",
                len(safe_keys),
            ).replace("%1", str(warning_count)).replace(
                "%2", str(blocked_count)
            )
        )

    def clear_selection(self) -> None:
        before = set(self.selection_ctrl.keys)
        self.selection_ctrl.clear()
        if before:
            self._invalidate_review()
            self._emit_check_changed(sorted(before))
            self._update_counter()
            self.inicio_panel.sync_operational_state(
                self.selection_ctrl.keys,
                self._eligible_copy_keys or set(),
                self.ops_cache,
            )

    def prepare_operations(
        self,
        show_dialog: bool = False,
        *,
        direction: str = "to_reference",
        operation_rows=None,
    ) -> list:
        """Una única llamada a build_operations; guarda ops_cache y
        muestra la vista previa. Sin escrituras."""
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La preparación legacy no está disponible en modo motor. "
                "Use el plan de operaciones del motor.")
            )
            return []
        from gipler.copy_engine import build_operations
        from gipler.gui.operations_dialog import OperationsDialog
        if operation_rows is None:
            operation_rows = self.profile_analysis.copy_rows()
        else:
            operation_rows = list(operation_rows)
        repos = self.profile_analysis.destination_roots
        excluded_keys = {
            key
            for row in operation_rows
            if "excluded" in row.incidences
            if (key := selection_key_for(row) or (row.destination, row.path)) is not None
        }
        token = object()
        self._prepared_token = token
        self._authorized_token = None
        self.ops_cache = build_operations(
            operation_rows,
            set(self.selection_ctrl.keys) - excluded_keys,
            self.meta.get("dev", ""),
            repos,
            self.snapshot,
            direction=direction,
        )
        sync_eligible = set(self._eligible_copy_keys or set())
        if direction == "to_dev":
            sync_eligible.update(self.selection_ctrl.keys)
        self.inicio_panel.sync_operational_state(
            self.selection_ctrl.keys,
            sync_eligible,
            self.ops_cache,
        )
        counts = {"copiable": 0, "bloqueada": 0, "identica": 0}
        for o in self.ops_cache:
            if o.status in counts:
                counts[o.status] += 1
        dlg = OperationsDialog(self)
        dlg.set_operations(self.ops_cache)
        self.status.showMessage(
            f"Preparación: {counts['copiable']} copiables, {counts['bloqueada']} bloqueadas, "
            f"{counts['identica']} idénticas (sin ejecutar, sin escrituras)"
        )
        if not show_dialog:
            return self.ops_cache
        dlg.exec()
        if dlg.accepted_authorization and self.ops_cache:
            ops = list(self.ops_cache)
            self._authorized_token = token
            self.authorize_and_execute(ops)
            self._authorized_token = None
            return ops
        # Cancelada o cerrada: no queda un conjunto ejecutable residual.
        self.ops_cache = []
        self._authorized_token = None
        self.inicio_panel.sync_operational_state(
            self.selection_ctrl.keys,
            sync_eligible,
            self.ops_cache,
        )
        return self.ops_cache

    def _recover_orphan_temporaries(self) -> None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        if self._temp_cleanup_active or self.is_executing:
            self.status.showMessage(
                QCoreApplication.translate(
                    "Gipler.Settings",
                    "Espere a que termine la operación actual antes de recuperar temporales.",
                )
            )
            return
        directory = QFileDialog.getExistingDirectory(
            self,
            QCoreApplication.translate(
                "Gipler.Settings",
                "Seleccionar directorio para recuperar temporales huérfanos",
            ),
        )
        if not directory:
            return
        if not os.path.isdir(directory):
            QMessageBox.warning(
                self,
                QCoreApplication.translate(
                    "Gipler.Settings", "Directorio no disponible"
                ),
                QCoreApplication.translate(
                    "Gipler.Settings",
                    "El directorio seleccionado ya no está disponible.",
                ),
            )
            return
        answer = QMessageBox.question(
            self,
            QCoreApplication.translate(
                "Gipler.Settings", "Recuperar temporales huérfanos"
            ),
            QCoreApplication.translate(
                "Gipler.Settings",
                "Se inspeccionará únicamente este directorio:\n\n%1\n\n"
                "Sólo se eliminarán temporales creados por Gipler cuya propiedad "
                "e identidad puedan verificarse y cuyo lock esté libre. Los "
                "temporales activos, archivos ajenos, marcadores inválidos y "
                "casos ambiguos se conservarán. No se modificarán archivos de "
                "destino ni se recorrerán subdirectorios.\n\n"
                "La protección frente a procesos externos que ignoren los locks "
                "es limitada.",
            ).replace("%1", directory),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_temp_cleanup(directory)

    def _start_temp_cleanup(self, directory: str) -> None:
        from PySide6.QtCore import QThread
        from gipler.gui.workers.temp_cleanup_worker import TempCleanupWorker

        if (
            self._snapshot_acceptance_active()
            or self._temp_cleanup_active
            or self.is_executing
        ):
            self.status.showMessage(
                QCoreApplication.translate(
                    "Gipler.Settings",
                    "Ya hay una operación en curso; no se inició la recuperación.",
                )
            )
            return
        self._temp_cleanup_active = True
        self._temp_cleanup_directory = directory
        self._set_actions_enabled(False)
        self.status.showMessage(
            QCoreApplication.translate(
                "Gipler.Settings",
                "Recuperando temporales huérfanos en el directorio seleccionado…",
            )
        )
        thread = QThread(self)
        worker = TempCleanupWorker(directory)
        self._temp_cleanup_thread = thread
        self._temp_cleanup_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_temp_cleanup_finished)
        worker.failed.connect(self._on_temp_cleanup_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(
            lambda thread=thread: self._on_temp_cleanup_thread_finished(thread)
        )
        thread.start()

    def _on_temp_cleanup_finished(self, report) -> None:
        from gipler.gui.temp_cleanup_dialog import TempCleanupReportDialog

        directory = getattr(self, "_temp_cleanup_directory", "")
        self.status.showMessage(
            QCoreApplication.translate(
                "Gipler.Settings", "Recuperación terminada; revisando el informe."
            )
        )
        dialog = TempCleanupReportDialog(report, directory, self)
        dialog.exec()
        recovered = len(report.recovered)
        self.status.showMessage(
            QCoreApplication.translate(
                "Gipler.Settings",
                "Recuperación terminada: %n temporal recuperado.",
                None,
                recovered,
            )
        )

    def _on_temp_cleanup_failed(self, message: str) -> None:
        from PySide6.QtWidgets import QMessageBox

        self.status.showMessage(
            QCoreApplication.translate(
                "Gipler.Settings", "Recuperación de temporales fallida."
            )
        )
        QMessageBox.critical(
            self,
            QCoreApplication.translate(
                "Gipler.Settings", "No se pudo recuperar temporales"
            ),
            message,
        )

    def _on_temp_cleanup_thread_finished(self, thread=None) -> None:
        if thread is None:
            thread = self.sender()
        if self._temp_cleanup_thread is thread:
            self._temp_cleanup_thread = None
            self._temp_cleanup_worker = None
            self._temp_cleanup_active = False
            self._set_actions_enabled(True)

    def authorize_and_execute(self, ops: list) -> None:
        """Autorización explícita: ejecuta en QThread y presenta el
        resultado real del motor, tras lo cual reanaliza."""
        if self._engine_analysis_supported():
            self.status.showMessage(
                _copy_text("La ejecución legacy no está disponible en modo motor. "
                "Use el plan de operaciones del motor.")
            )
            return
        from PySide6.QtCore import QThread
        from gipler.gui.workers.copy_worker import CopyWorker

        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _profile_text("Espere a que termine la aceptación del snapshot.")
            )
            return
        if self.is_executing:
            self.status.showMessage(_copy_text("Ya hay una ejecución en curso"))
            return
        if self._temp_cleanup_active:
            self.status.showMessage(
                _nav_text("Espere a que termine la recuperación de temporales.")
            )
            return
        if not ops:
            return
        self.is_executing = True
        self._set_actions_enabled(False)
        self.status.showMessage(
            _copy_text(
                "Ejecutando %n operación…",
                sum(1 for o in ops if o.status == "copiable"),
            )
        )
        self._copy_thread = QThread(self)
        self._copy_worker = CopyWorker(list(ops), authorized=True)
        self._copy_worker.moveToThread(self._copy_thread)
        self._copy_thread.started.connect(self._copy_worker.run)
        self._copy_worker.finished.connect(self._on_copy_finished)
        self._copy_worker.failed.connect(self._on_copy_failed)
        self._copy_worker.finished.connect(self._copy_thread.quit)
        self._copy_worker.failed.connect(self._copy_thread.quit)
        self._copy_thread.finished.connect(self._copy_worker.deleteLater)
        self._copy_thread.finished.connect(self._copy_thread.deleteLater)
        self._copy_thread.start()

    def _set_actions_enabled(self, enabled: bool) -> None:
        for b in (
            getattr(self, "btn_safe", None),
            getattr(self, "btn_sync", None),
            getattr(self, "btn_execute", None),
            getattr(self, "btn_plan_operations", None),
            getattr(self, "global_refresh_button", None),
            getattr(self, "workspace_button", None),
        ):
            if b is not None:
                b.setEnabled(enabled and (
                    b is not getattr(self, "btn_plan_operations", None)
                    or self.engine_facade is not None
                ))
        if self._engine_analysis_supported():
            for name in ("btn_safe", "btn_sync", "btn_execute"):
                button = getattr(self, name, None)
                if button is not None:
                    button.setEnabled(False)
        self.inicio_panel.set_execution_locked(not enabled)
        self._update_accept_snapshot_button()

    def _on_copy_finished(self, results: list) -> None:
        self.is_executing = False
        self._set_actions_enabled(True)
        copiadas = sum(1 for r in results if r.get("status") == "copiada")
        unconfirmed = sum(
            1
            for r in results
            if r.get("status") == "copiada"
            and r.get("durability") == "unconfirmed"
        )
        message = f"Ejecución terminada: {copiadas}/{len(results)} copiadas"
        if unconfirmed:
            message += (
                f"; {unconfirmed} con durabilidad no confirmada"
            )
        self.status.showMessage(message)
        try:
            self.reanalyze()
        except Exception:
            self.status.showMessage(
                f"Execución completada ({copiadas}/{len(results)} copiadas); "
                "reanálisis falló, reintente con Reanalizar"
                + (
                    f"; {unconfirmed} con durabilidad no confirmada"
                    if unconfirmed
                    else ""
                )
            )
        self.results = results

    def _on_copy_failed(self, message: str) -> None:
        self.is_executing = False
        self._set_actions_enabled(True)
        self.status.showMessage(f"Error de ejecución: {message}")

    def _shutdown_pending_containers_message(self, report) -> str:
        pending = ", ".join(report.pending_tasks) if report.pending_tasks else (
            report.message or "operaciones pendientes"
        )
        return (
            "El motor no terminó de cerrarse. "
            f"Pendiente: {pending}. "
            "La ventana permanece abierta; vuelva a cerrarla para reintentar."
        )

    def _shutdown_containers(self, timeout_seconds: float = 1.0):
        containers = []
        for candidate in (
            getattr(self, "_engine_container", None),
            *getattr(self, "_pending_shutdown_containers", ()),
        ):
            if candidate is None:
                continue
            if not any(candidate is item for item in containers):
                containers.append(candidate)
        if not containers:
            return ShutdownReport(clean=True)
        deadline = time.monotonic() + max(0.0, float(timeout_seconds))
        pending_tasks: list[str] = []
        messages: list[str] = []
        for container in containers:
            remaining = max(0.0, deadline - time.monotonic())
            report = _shutdown_container_via_facade(container, remaining)
            if report.pending_tasks:
                pending_tasks.extend(report.pending_tasks)
            if report.message:
                messages.append(report.message)
            if report.clean:
                self._pending_shutdown_containers = [
                    item for item in self._pending_shutdown_containers
                    if item is not container
                ]
            else:
                self._retain_pending_shutdown_container(container)
        pending = tuple(dict.fromkeys(pending_tasks))
        return ShutdownReport(
            clean=not pending and not self._pending_shutdown_containers,
            pending_tasks=pending,
            message="; ".join(messages),
        )

    def _retain_pending_shutdown_container(self, container) -> None:
        if container is None:
            return
        if not any(
            item is container
            for item in self._pending_shutdown_containers
        ):
            self._pending_shutdown_containers.append(container)

    def closeEvent(self, event) -> None:
        if self._snapshot_acceptance_active():
            self.status.showMessage(
                _nav_text("Cierre bloqueado: aceptación de snapshot en curso")
            )
            event.ignore()
            return
        if self._temp_cleanup_active:
            self.status.showMessage(
                _nav_text("Cierre bloqueado: recuperación de temporales en curso")
            )
            event.ignore()
            return
        if self.is_executing:
            self.status.showMessage(_nav_text("Cierre bloqueado: copia en curso"))
            event.ignore()
            return
        if self._copy_thread is not None and self._copy_thread.isRunning():
            self._copy_thread.quit()
            if not self._copy_thread.wait(5000):
                self.status.showMessage(_nav_text("Cierre bloqueado: el worker no terminó a tiempo"))
                event.ignore()
                return
        if self._shutdown_in_progress:
            self.status.showMessage(
                _nav_text("Cierre ya en curso; espere a que finalice el intento.")
            )
            event.ignore()
            return
        self._shutdown_in_progress = True
        try:
            for bar in getattr(self, "git_bars", {}).values():
                bar.deactivate()
                bar.controller.shutdown()
            self._teardown_engine_controllers("window closing")
            report = self._shutdown_containers(timeout_seconds=1.0)
        finally:
            self._shutdown_in_progress = False
        if not report.clean:
            self.status.showMessage(
                self._shutdown_pending_containers_message(report)
            )
            event.ignore()
            return
        from gipler.config import save_differences_splitter_ratio

        save_differences_splitter_ratio(
            float(getattr(self, "_splitter_ratio", 0.5))
        )
        self._invalidate_review()
        super().closeEvent(event)

    def reanalyze(self) -> str:
        """Re-ejecuta el análisis (sin reiniciar) e invalida la selección
        y cualquier preparación previa."""
        engine_active = self._engine_analysis_active()
        self._engine_autostart_suspended = engine_active
        self._invalidate_engine_operations("analysis refreshed")
        self._engine_result = None
        self._engine_psr_view = None
        self._engine_psr_loaded_analysis_id = ""
        if engine_active:
            self._clear_engine_comparison()
        from gipler.profile import load_profile
        from gipler.profile_analysis import analyze_profile

        profile = load_profile(self.profile.id)
        analysis = analyze_profile(profile)
        self.profile = profile
        self.profile_analysis = analysis
        legacy_rows = [
            row
            for source_rows in analysis.rows_by_source.values()
            for row in source_rows
        ]
        if not self._engine_analysis_active():
            self.rows = legacy_rows
        self.meta = {
            "dev": self.profile.work_dir,
            **{
                source.id: (
                    analysis.comparison_roots.get(source.id)
                    or analysis.destination_roots.get(source.id, "")
                )
                for source in profile.sources
            },
        }
        self.snapshot = analysis.snapshot
        self.proxy.dev_root = self.meta["dev"]
        self.repo_proxy.dev_root = self.meta["dev"]
        self._refresh_profile_admin_pages()
        self._refresh_reference_context()
        self._invalidate_review()
        self._eligible_copy_keys = None
        self._copy_base_ops = []
        self._copy_report = None
        self._copy_snapshot_identity = None
        self.tree_model.set_rows(self.rows, self._destination)
        self.proxy.apply()
        self.repo_proxy.apply()
        self._update_counter()
        self._update_summary()
        self.expand_changes()
        self._refresh_active_git_bar()
        self._update_git_option()
        if self._view_mode == "git":
            if not self._enter_git_view():
                self._view_mode = "todos"
                self._set_axis_b_options("todos")
                self.axis_a_box.blockSignals(True)
                self.axis_a_box.setCurrentIndex(
                    self.axis_a_box.findData("todos")
                )
                self.axis_a_box.blockSignals(False)
        self.apply_filters()
        if self._active_git_bar is not None:
            self._active_git_bar.refresh_status()
        if engine_active:
            self._engine_autostart_suspended = False
            self._start_engine_analysis_if_idle()
            return "Análisis legacy actualizado; análisis del motor en curso…"
        kept = len(self.selection_ctrl.keys)
        return _nav_text(
            "Análisis actualizado; %n selección conservada si sigue siendo "
            "elegible; se requiere nueva revisión para copiar.",
            kept,
        )

    def _refresh_reference_context(self) -> None:
        if self.profile is None:
            return
        references = self._reference_sources()
        if self._destination not in {source.id for source in references}:
            self._destination = (
                references[0].id if references else NO_REFERENCE
            )
        self._sync_git_bars()
        self.set_destination(self._destination)

    def _copy_operation_active(self) -> bool:
        thread = getattr(self, "_copy_thread", None)
        return bool(
            getattr(self, "is_executing", False)
            or (thread is not None and thread.isRunning())
        )

    def _engine_operation_active(self) -> bool:
        controller = getattr(self, "_engine_operations_controller", None)
        return bool(controller is not None and getattr(controller, "is_executing", False))

    def _workspace_transition_allowed(self) -> bool:
        if getattr(self, "_workspace_switch_active", False):
            self.status.showMessage(
                _workspace_text("Ya se está cambiando el espacio de trabajo.")
            )
            return False
        if self._snapshot_acceptance_active():
            from PySide6.QtWidgets import QMessageBox

            message = (
                "Hay una aceptación de snapshot en curso. Espere a que "
                "termine antes de cambiar o administrar espacios de trabajo."
            )
            self.status.showMessage(message)
            QMessageBox.information(self, _nav_text("Operación en curso"), message)
            return False
        if self._engine_operation_active():
            from PySide6.QtWidgets import QMessageBox

            message = _copy_text(
                "Hay una operación del motor en ejecución. Espere a que "
                "termine o cancele antes de cambiar de espacio de trabajo."
            )
            self.status.showMessage(message)
            QMessageBox.information(self, _nav_text("Operación en curso"), message)
            return False
        if not self._copy_operation_active():
            return True
        from PySide6.QtWidgets import QMessageBox

        message = (
            "Hay una copia en ejecución. Espere a que termine antes de "
            "cambiar o administrar espacios de trabajo."
        )
        self.status.showMessage(message)
        QMessageBox.information(self, _nav_text("Operación en curso"), message)
        return False

    def _current_page_key(self) -> tuple[str, str | None]:
        current = self.stacked.currentWidget()
        if current is getattr(self, "inicio_panel", None):
            return "inicio", None
        if current is getattr(self, "compare_page", None):
            return "diferencias", self._inspection_view
        return "inicio", None

    def _navigate_page_key(self, page_key: tuple[str, str | None]) -> None:
        kind, key = page_key
        if kind == "diferencias":
            self._show_inspection(key or "todos")
        elif kind == "admin" and key in self._profile_admin_pages:
            self._show_profile_admin(key)
        else:
            self._show_inicio()

    def _capture_workspace_snapshot(self) -> dict:
        return {
            "profile": self.profile,
            "analysis": self.profile_analysis,
            "destination": self._destination,
            "selection": set(self.selection_ctrl.keys),
            "view_mode": self._view_mode,
            "comparison_axis_b": self._comparison_axis_b,
            "git_filter": self._git_filter,
            "git_commit_selection": set(self._git_commit_selection),
            "axis_a": self.axis_a_box.currentData(),
            "axis_b": self.axis_b_box.currentData(),
            "search": self.search_edit.text(),
            "search_checked": self.search_button.isChecked(),
            "page": self._current_page_key(),
        }

    def _apply_workspace_context(self, profile, analysis) -> None:
        self._invalidate_engine_context("workspace changed")
        if getattr(self, "_view_mode", "") == "formatos":
            self._exit_format_view()
            self._view_mode = "todos"
        if getattr(self, "_view_mode", "") == "git" or getattr(
            self, "git_tree_model", None
        ) is not None:
            self._exit_git_view()
        self.profile = profile
        self.profile_analysis = analysis
        legacy_rows = [
            row
            for source_rows in analysis.rows_by_source.values()
            for row in source_rows
        ]
        if not self._engine_analysis_active():
            self.rows = legacy_rows
        self.meta = {
            "dev": profile.work_dir,
            **{
                source.id: (
                    analysis.comparison_roots.get(source.id)
                    or analysis.destination_roots.get(source.id, "")
                )
                for source in profile.sources
            },
        }
        self.snapshot = analysis.snapshot
        references = self._reference_sources()
        self._destination = (
            references[0].id if references else NO_REFERENCE
        )
        self._git_filter = None
        self._git_commit_selection = set()
        self._comparison_axis_b = "todos"
        self.selection_ctrl.keys.clear()
        self._invalidate_review()
        self._eligible_copy_keys = None
        self._copy_base_ops = []
        self._copy_report = None
        self._copy_snapshot_identity = None
        self.results = []
        thread = getattr(self, "_copy_thread", None)
        if thread is not None and not self.is_executing:
            try:
                running = thread.isRunning()
            except RuntimeError:
                running = False
            if not running:
                self._copy_thread = None
                self._copy_worker = None
        self.tree_model.checked_keys = self.selection_ctrl.keys
        self.proxy.dev_root = self.meta.get("dev", "")
        self.repo_proxy.dev_root = self.meta.get("dev", "")
        self.search_button.setChecked(False)
        self.search_edit.clear()
        self.axis_a_box.blockSignals(True)
        default_index = self.axis_a_box.findData("diferencias")
        self.axis_a_box.setCurrentIndex(
            default_index if default_index >= 0 else 0
        )
        self._view_mode = (
            self.axis_a_box.itemData(self.axis_a_box.currentIndex()) or "todos"
        )
        self.axis_a_box.blockSignals(False)
        self._set_axis_b_options("todos")
        self.inicio_panel.list.setCurrentItem(None)
        self.inicio_panel.file_info.setText("Sin archivo seleccionado")
        self._refresh_profile_admin_pages()
        self._sync_git_bars()
        self.set_destination(self._destination)
        self.tree_model.set_rows(self.rows, self._destination)
        self.proxy.apply()
        self.repo_proxy.apply()
        self.dev_panel.tree.setRootIndex(QModelIndex())
        self.dest_panel.tree.setRootIndex(QModelIndex())
        self.apply_filters()
        self._update_counter()
        self._update_summary()
        self.expand_changes()
        self._update_git_option()
        self._refresh_active_git_bar()
        self._update_profile_menu_label()

    def _restore_workspace_snapshot(self, snapshot: dict) -> str:
        self._apply_workspace_context(
            snapshot["profile"], snapshot["analysis"]
        )
        try:
            self._destination = snapshot["destination"]
            self._comparison_axis_b = snapshot["comparison_axis_b"]
            self._git_filter = snapshot["git_filter"]
            self._git_commit_selection = set(
                snapshot["git_commit_selection"]
            )
            restore_git = snapshot["view_mode"] == "git"
            self._view_mode = "todos"
            self.axis_a_box.blockSignals(True)
            index = self.axis_a_box.findData(
                snapshot["axis_a"] if restore_git else (
                    snapshot["axis_a"] or "todos"
                )
            )
            if index >= 0:
                self.axis_a_box.setCurrentIndex(index)
            self.axis_a_box.blockSignals(False)
            self.search_edit.setText(snapshot["search"])
            self.search_button.setChecked(snapshot["search_checked"])
            self.set_destination(snapshot["destination"])
            self.selection_ctrl.keys.update(snapshot["selection"])
            self._navigate_page_key(snapshot["page"])
            if restore_git:
                self._view_mode = "git"
                self.axis_a_box.blockSignals(True)
                index = self.axis_a_box.findData("git")
                if index >= 0:
                    self.axis_a_box.setCurrentIndex(index)
                self.axis_a_box.blockSignals(False)
                self._set_axis_b_options("git")
                self.axis_b_box.blockSignals(True)
                index = self.axis_b_box.findData(snapshot["axis_b"])
                if index >= 0:
                    self.axis_b_box.setCurrentIndex(index)
                self.axis_b_box.blockSignals(False)
                if not self._enter_git_view():
                    raise RuntimeError(
                        "No se pudo reconstruir la vista Git del espacio anterior"
                    )
            else:
                restored_mode = (
                    snapshot["axis_a"] or snapshot["view_mode"] or "todos"
                )
                self._view_mode = (
                    restored_mode if restored_mode != "git" else "todos"
                )
                self._set_axis_b_options(self._view_mode)
                self.axis_b_box.blockSignals(True)
                index = self.axis_b_box.findData(snapshot["axis_b"])
                if index >= 0:
                    self.axis_b_box.setCurrentIndex(index)
                self.axis_b_box.blockSignals(False)
            self.apply_filters()
            if self._view_mode == "formatos":
                self._enter_format_view()
            self._update_counter()
            self._update_summary()
            self.expand_changes()
            self._refresh_active_git_bar()
            return ""
        except Exception as exc:
            try:
                if self._view_mode == "git" and self.git_tree_model is None:
                    self._view_mode = "todos"
                    self.axis_a_box.blockSignals(True)
                    index = self.axis_a_box.findData("todos")
                    if index >= 0:
                        self.axis_a_box.setCurrentIndex(index)
                    self.axis_a_box.blockSignals(False)
                    self._set_axis_b_options("todos")
                self._show_inicio()
            except Exception:
                pass
            return f"{type(exc).__name__}: {exc}"

    def _set_workspace_busy_caption(self, text: str) -> None:
        for panel in (
            getattr(self, "inicio_panel", None),
            getattr(self, "dev_panel", None),
            getattr(self, "dest_panel", None),
        ):
            if panel is not None:
                panel.set_busy_caption(text)

    def _begin_workspace_transition(self) -> bool:
        previous_activity = self._analysis_activity_active
        self._workspace_switch_generation += 1
        self._workspace_switch_active = True
        self._set_workspace_busy_caption(
            _workspace_text("Cambiando espacio de trabajo…")
        )
        if not self._analysis_activity_active:
            self._set_analysis_activity(True)
        self.status.showMessage(_workspace_text("Cambiando espacio de trabajo…"))
        if hasattr(self, "workspace_button"):
            self.workspace_button.setEnabled(False)
        return previous_activity

    def _end_workspace_transition(
        self, previous_activity: bool, *, keep_previous: bool = False
    ) -> None:
        self._set_workspace_busy_caption(
            QCoreApplication.translate("Gipler.Navigation", "Analizando contenido…")
        )
        if self._engine_busy or (keep_previous and previous_activity):
            if not self._analysis_activity_active:
                self._set_analysis_activity(True)
        elif self._analysis_activity_active:
            self._set_analysis_activity(False)
        self._workspace_switch_active = False
        if hasattr(self, "workspace_button"):
            self.workspace_button.setEnabled(True)

    def _switch_workspace(self, profile_id: str | None) -> bool:
        if not profile_id:
            return False
        if self.profile is not None and profile_id == self.profile.id:
            return True
        if not self._workspace_transition_allowed():
            return False
        if not self._leave_operation_mode_for_navigation():
            return False
        from PySide6.QtCore import QEventLoop, QThread
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import ProfileError, set_last_profile_id
        from gipler.gui.workers.workspace_transition_worker import (
            WorkspaceTransitionWorker,
        )

        snapshot = self._capture_workspace_snapshot()
        old_container = getattr(self, "_engine_container", None)
        previous_activity = self._begin_workspace_transition()
        generation = self._workspace_switch_generation
        new_container = None
        committed = False
        try:
            result: dict = {}
            thread = QThread(self)
            worker = WorkspaceTransitionWorker(
                generation,
                profile_id,
                lambda profile: _build_engine_container(
                    profile, self._pending_shutdown_containers
                ),
            )
            worker.moveToThread(thread)
            loop = QEventLoop()

            def prepared(gen, profile, analysis, container):
                if gen == self._workspace_switch_generation:
                    result.update(
                        kind="prepared",
                        profile=profile,
                        analysis=analysis,
                        container=container,
                    )
                loop.quit()

            def failed(gen, stage, message):
                if gen == self._workspace_switch_generation:
                    result.update(kind="failed", stage=stage, message=message)
                loop.quit()

            worker.prepared.connect(prepared)
            worker.failed.connect(failed)
            worker.prepared.connect(thread.quit)
            worker.failed.connect(thread.quit)
            thread.finished.connect(loop.quit)
            thread.finished.connect(worker.deleteLater)
            thread.started.connect(worker.run)
            self._workspace_switch_thread = thread
            self._workspace_switch_worker = worker
            thread.start()
            try:
                loop.exec()
            finally:
                thread.quit()
                thread.wait(5000)
                self._workspace_switch_thread = None
                self._workspace_switch_worker = None
                thread.deleteLater()

            if result.get("kind") == "failed":
                stage = str(result.get("stage", ""))
                message = str(result.get("message", "error desconocido"))
                if stage == "engine":
                    QMessageBox.warning(
                        self,
                        _nav_text("Motor nuevo no disponible"),
                        "El espacio de trabajo no se cambió porque no se pudo construir "
                        f"el motor nuevo:\n\n{message}\n\n"
                        "Se mantiene el espacio actual.",
                    )
                else:
                    QMessageBox.critical(
                        self,
                        _workspace_text("No se pudo abrir el espacio de trabajo"),
                        f"El espacio de trabajo no se pudo preparar:\n\n{message}\n\n"
                        "Se mantiene el espacio actual.",
                    )
                return False
            if result.get("kind") != "prepared":
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo abrir el espacio de trabajo"),
                    _workspace_text(
                        "El espacio de trabajo no se pudo preparar:\n\n"
                        "La preparación terminó sin resultado.\n\n"
                        "Se mantiene el espacio actual."
                    ),
                )
                return False
            new_profile = result.get("profile")
            new_analysis = result.get("analysis")
            new_container = result.get("container")

            self._invalidate_engine_context("workspace transition")
            try:
                self._apply_workspace_context(new_profile, new_analysis)
                self._activate_engine_container(new_container)
                committed = True
                self._navigate_page_key(snapshot["page"])
            except Exception as exc:
                restore_error = self._restore_workspace_snapshot(snapshot)
                self._activate_engine_container(old_container)
                if new_container is not None and new_container is not old_container:
                    _shutdown_container_via_facade(
                        new_container, 1.0, self._pending_shutdown_containers
                    )
                    new_container = None
                detail = f"El espacio no se pudo mostrar:\n\n{exc}"
                if restore_error:
                    detail += (
                        "\n\nAdemás, no se pudo restaurar completamente el "
                        f"espacio anterior:\n{restore_error}"
                    )
                    self.status.showMessage(
                        f"Restauración incompleta: {restore_error}"
                    )
                else:
                    detail += "\n\nSe restauró el espacio anterior."
                QMessageBox.critical(
                    self, _nav_text("No se pudo actualizar la ventana"), detail
                )
                return False
            try:
                set_last_profile_id(profile_id)
            except Exception as exc:
                restore_error = self._restore_workspace_snapshot(snapshot)
                self._activate_engine_container(old_container)
                if new_container is not None and new_container is not old_container:
                    _shutdown_container_via_facade(
                        new_container, 1.0, self._pending_shutdown_containers
                    )
                    new_container = None
                detail = f"No se pudo guardar el espacio activo:\n\n{exc}"
                if restore_error:
                    detail += (
                        "\n\nAdemás, no se pudo restaurar completamente el "
                        f"espacio anterior:\n{restore_error}"
                    )
                    self.status.showMessage(
                        f"Restauración incompleta: {restore_error}"
                    )
                else:
                    detail += "\n\nSe restauró el espacio anterior."
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo activar el espacio de trabajo"),
                    detail,
                )
                return False
            if old_container is not None and old_container is not new_container:
                old_report = _shutdown_container_via_facade(
                    old_container, 1.0, self._pending_shutdown_containers
                )
                if not old_report.clean:
                    self.status.showMessage(
                        self._shutdown_pending_containers_message(old_report)
                    )
                    return True
            self.status.showMessage(
                f"Espacio de trabajo activo: {self.profile.name}"
            )
            return True
        finally:
            self._end_workspace_transition(
                previous_activity, keep_previous=not committed
            )

    def _switch_profile(self) -> None:
        from PySide6.QtWidgets import QDialog

        if not self._workspace_transition_allowed():
            return
        dialog = ProfileSwitchDialog(self)
        if dialog.exec() != QDialog.Accepted or not dialog.profile_id:
            return
        self._switch_workspace(dialog.profile_id)

    def _admin_profile(self) -> None:
        if self.profile is None:
            return
        from PySide6.QtWidgets import QMessageBox
        from gipler.gui.workspace_dialogs import WorkspaceSettingsDialog

        try:
            dialog = WorkspaceSettingsDialog(
                self.profile.id,
                self,
                reference_controller=self._reference_controller(),
            )
        except (OSError, ValueError) as exc:
            show_error(self, _nav_text("No se pudo abrir la configuración"), exc)
            return
        dialog.changed.connect(self._on_workspace_changed)
        dialog.exec()

    def _manage_profiles(self) -> None:
        from gipler.gui.workspace_dialogs import WorkspaceManagerDialog

        if not self._workspace_transition_allowed():
            return
        current_id = self.profile.id if self.profile is not None else None
        dialog = WorkspaceManagerDialog(
            current_id,
            self,
            workspace_adapter=getattr(self, "_workspace_adapter", None),
        )
        activation: dict[str, str | None] = {"profile_id": None}

        def request_activation(profile_id: str) -> None:
            activation["profile_id"] = profile_id
            dialog.accept()

        dialog.activate_requested.connect(request_activation)
        dialog.workspace_changed.connect(self._on_workspace_changed)
        dialog.workspace_renamed.connect(self._on_workspace_renamed)
        dialog.exec()
        profile_id = activation["profile_id"]
        if profile_id and profile_id != current_id:
            self._switch_workspace(profile_id)

    def _update_engine_workspace(self, *, name: str | None = None,
                                 master_root: str | None = None):
        """Route active Workspace metadata updates through the public facade."""
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None:
            return None
        from PySide6.QtWidgets import QMessageBox
        if master_root is not None:
            master_root = os.path.abspath(os.path.expanduser(master_root))
            if not os.path.isdir(master_root):
                QMessageBox.critical(
                    self,
                    _workspace_text("Directorio maestro no disponible"),
                    f"El directorio no existe o no es accesible:\n\n{master_root}",
                )
                return None
        from gipler_engine.contracts.errors import (
            ConfigurationCorrupted,
            Conflict,
            NotFound,
            StaleRevision,
            ValidationError,
        )

        try:
            view = adapter.update_workspace(
                name=name,
                master_root=master_root,
            )
        except StaleRevision as exc:
            QMessageBox.warning(
                self,
                _workspace_text("Configuración desactualizada"),
                "La configuración del espacio cambió en otra operación. "
                "Vuelva a abrir el espacio antes de intentarlo de nuevo.\n\n"
                f"{exc}",
            )
            return None
        except Conflict as exc:
            QMessageBox.warning(
                self,
                _workspace_text("Conflicto de configuración"),
                f"La configuración no se pudo actualizar:\n\n{exc}",
            )
            return None
        except (NotFound, ConfigurationCorrupted, ValidationError, OSError) as exc:
            QMessageBox.critical(
                self,
                _workspace_text("No se pudo actualizar el espacio"),
                f"La configuración del motor no cambió:\n\n{exc}",
            )
            return None
        except Exception as exc:
            QMessageBox.critical(
                self,
                _workspace_text("No se pudo actualizar el espacio"),
                f"Error inesperado al actualizar la configuración:\n\n{exc}",
            )
            return None

        self._invalidate_engine_context("workspace configuration changed")
        self._engine_workspace_revision = view.revision_id
        if self.engine_facade is not None:
            self._setup_engine_analysis()
        self._clear_engine_comparison()
        self._start_engine_analysis_if_idle()
        return view

    def _project_engine_workspace_to_legacy(self, view) -> bool:
        """Explicit engine → legacy projection for still-shared UI fields."""
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import ProfileError, save_profile

        if self.profile is None:
            return False
        changed = False
        if self.profile.name != view.name:
            self.profile.name = view.name
            changed = True
        if self.profile.work_dir != view.master_root:
            self.profile.work_dir = view.master_root
            changed = True
        if changed:
            try:
                save_profile(self.profile)
            except (ProfileError, OSError) as exc:
                QMessageBox.warning(
                    self,
                    _nav_text("Proyección legacy incompleta"),
                    "El motor se actualizó, pero el perfil legacy no pudo "
                    f"guardarse:\n\n{exc}",
                )
                return False
        self.setWindowTitle(f"Gipler — {self.profile.name}")
        self._update_profile_menu_label()
        return True

    def _reference_controller(self):
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None or self.profile is None:
            return None
        from gipler.gui.reference_context import ReferenceLifecycleController
        return ReferenceLifecycleController(adapter, self.profile)

    def _validate_engine_reference_selection(self) -> bool:
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is None:
            return False
        try:
            view = adapter.view or adapter.refresh()
        except Exception:
            return False
        self._engine_workspace_revision = view.revision_id
        engine_ids = [
            item.reference_id
            for item in view.references
            if item.enabled and item.status != "RETIRED"
        ]
        legacy_ids = self._reference_ids()
        selectable = [item for item in engine_ids if item in legacy_ids]
        if self._destination not in engine_ids:
            target = selectable[0] if selectable else NO_REFERENCE
        elif self._destination not in legacy_ids:
            target = selectable[0] if selectable else NO_REFERENCE
        else:
            target = self._destination
        if target != self._destination:
            self._destination = target
            self.set_destination(target)
        return True

    def _invalidate_after_reference_change(self) -> None:
        adapter = getattr(self, "_workspace_adapter", None)
        self._invalidate_engine_context("reference configuration changed")
        if self.engine_facade is not None:
            self._setup_engine_analysis()
        if adapter is not None:
            try:
                self._validate_engine_reference_selection()
            except Exception:
                pass
        self._clear_engine_comparison()
        self._refresh_reference_context()
        self._start_engine_analysis_if_idle()

    def _on_workspace_renamed(self, profile_id: str) -> None:
        if self.profile is None or profile_id != self.profile.id:
            return
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import load_profile, save_profile

        try:
            renamed = load_profile(self.profile.id)
        except (OSError, ValueError) as exc:
            self.status.showMessage(
                f"No se pudo actualizar el nombre del espacio: {exc}"
            )
            return
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is not None:
            try:
                previous = adapter.view or adapter.refresh()
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo actualizar el espacio"),
                    f"No se pudo leer la configuración del motor:\n\n{exc}",
                )
                return
            view = self._update_engine_workspace(name=renamed.name)
            if view is None:
                try:
                    renamed.name = previous.name
                    save_profile(renamed)
                    self.profile = renamed
                    self.setWindowTitle(f"Gipler — {self.profile.name}")
                    self._update_profile_menu_label()
                except (OSError, ValueError):
                    pass
                return
            renamed.name = view.name
            self.profile = renamed
        else:
            self.profile = renamed
        self.setWindowTitle(f"Gipler — {self.profile.name}")
        self._update_profile_menu_label()
        self.status.showMessage(_nav_text("Espacio de trabajo: %1").replace("%1", self.profile.name))

    def _on_workspace_changed(self, profile_id: str) -> None:
        if self.profile is None or profile_id != self.profile.id:
            return
        from PySide6.QtWidgets import QMessageBox
        from gipler.profile import load_profile

        adapter = getattr(self, "_workspace_adapter", None)
        try:
            changed_profile = load_profile(profile_id)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(
                self,
                _workspace_text("No se pudo actualizar el espacio de trabajo"),
                f"La configuración legacy no se pudo releer:\n\n{exc}",
            )
            return
        previous_profile = self.profile
        master_changed = not _same_workspace_path(
            previous_profile.work_dir, changed_profile.work_dir
        )
        if adapter is not None and master_changed:
            try:
                current = adapter.view or adapter.refresh()
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo actualizar el espacio de trabajo"),
                    f"No se pudo leer la configuración del motor:\n\n{exc}",
                )
                return
            updated = self._update_engine_workspace(
                master_root=changed_profile.work_dir
            )
            if updated is None:
                self.profile = changed_profile
                self._project_engine_workspace_to_legacy(current)
                return
            changed_profile.work_dir = updated.master_root
        self.profile = changed_profile
        if (
            adapter is not None
            and adapter.view is not None
            and adapter.view.revision_id != self._engine_workspace_revision
        ):
            self._invalidate_after_reference_change()
        try:
            self.reanalyze()
        except Exception as exc:
            QMessageBox.critical(
                self,
                _workspace_text("No se pudo actualizar el espacio de trabajo"),
                f"La configuración se guardó, pero el análisis falló:\n\n{exc}",
            )

    def _open_profile_window(self, profile_id: str | None) -> bool:
        return self._switch_workspace(profile_id)

    def _rename_active_profile(self) -> None:
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        from gipler.profile import ProfileError, rename_profile

        name, accepted = QInputDialog.getText(
            self,
            "Renombrar espacio de trabajo",
            "Nombre:",
            text=self.profile.name,
        )
        if not accepted:
            return
        adapter = getattr(self, "_workspace_adapter", None)
        old_name = self.profile.name
        view = None
        if adapter is not None:
            view = self._update_engine_workspace(name=name)
            if view is None:
                return
        try:
            self.profile = rename_profile(self.profile.id, name)
        except (ProfileError, OSError) as exc:
            if view is not None:
                try:
                    adapter.update_workspace(name=old_name)
                except Exception:
                    pass
            show_error(self, _nav_text("No se pudo renombrar"), exc)
            return
        self.setWindowTitle(f"Gipler — {self.profile.name}")
        self._update_profile_menu_label()

    def _update_profile_menu_label(self) -> None:
        if hasattr(self, "workspace_button"):
            self.workspace_button.setToolTip(
                f"Espacio de trabajo: {self.profile.name}"
            )

    def _change_profile_work_dir(self) -> None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from gipler.profile import ProfileError, save_profile

        directory = QFileDialog.getExistingDirectory(
            self, "Seleccionar directorio maestro", self.profile.work_dir
        )
        if not directory:
            return
        target = os.path.abspath(directory)
        if not os.path.isdir(target):
            QMessageBox.critical(
                self,
                _workspace_text("Directorio maestro no disponible"),
                f"El directorio no existe o no es accesible:\n\n{target}",
            )
            return
        adapter = getattr(self, "_workspace_adapter", None)
        if adapter is not None:
            view = self._update_engine_workspace(master_root=target)
            if view is None:
                return
            if not self._project_engine_workspace_to_legacy(view):
                return
        else:
            self.profile.work_dir = target
            try:
                save_profile(self.profile)
            except (ProfileError, OSError) as exc:
                show_error(self, "No se pudo guardar", exc)
                return
        self.reanalyze()

    def _configure_source(self, parent, source=None) -> str | None:
        """Configura una referencia reutilizando el diálogo compartido."""
        from gipler.gui.workspace_dialogs import configure_source

        adapter = getattr(self, "_workspace_adapter", None)
        before_revision = (
            adapter.view.revision_id
            if adapter is not None and adapter.view is not None
            else None
        )
        controller = self._reference_controller()
        result = configure_source(
            self.profile,
            source,
            parent,
            reference_controller=controller,
        )
        after_revision = (
            adapter.view.revision_id
            if adapter is not None and adapter.view is not None
            else None
        )
        if adapter is not None and after_revision != before_revision:
            self._invalidate_after_reference_change()
        return result

    def _manage_sources(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QDialog, QDialogButtonBox, QHBoxLayout, QListWidget,
            QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
        )
        from gipler.profile import ProfileError, save_profile, load_profile

        reference_controller = self._reference_controller()
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Referencias — {self.profile.name}")
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        layout.addWidget(listing)

        def refill(selected_id=None):
            listing.clear()
            for source in sorted(self.profile.sources, key=lambda item: item.order):
                label = source.name if source.enabled else f"{source.name} (desactivada)"
                label += self._reference_scope_suffix(source.id)
                if source.kind == "reference_directory":
                    label += (
                        f" — línea de base: {source.baseline.established_at}"
                        if source.baseline is not None
                        else " — sin línea de base"
                    )
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, source.id)
                listing.addItem(item)
                if source.id == selected_id:
                    listing.setCurrentItem(item)

        def configure(source=None):
            source_id = self._configure_source(dialog, source)
            if source_id is not None:
                refill(source_id)

        buttons = QHBoxLayout()
        add = QPushButton(_profile_text("Agregar…"))
        edit = QPushButton(_profile_text("Editar…"))
        toggle = QPushButton(_profile_text("Desactivar"))
        set_baseline = QPushButton(_profile_text("Establecer línea de base…"))
        remove_baseline = QPushButton(_profile_text("Retirar línea de base…"))
        remove = QPushButton(_profile_text("Eliminar"))
        up = QPushButton(_profile_text("Subir"))
        down = QPushButton(_profile_text("Bajar"))
        for button in (
            add, edit, toggle, set_baseline, remove_baseline, remove, up, down
        ):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        add.clicked.connect(lambda: configure())
        edit.clicked.connect(
            lambda: configure(self.profile.source(listing.currentItem().data(Qt.UserRole)))
            if listing.currentItem() else None
        )

        def toggle_selected():
            item = listing.currentItem()
            source = self.profile.source(item.data(Qt.UserRole)) if item else None
            if source is None:
                return
            if reference_controller is not None:
                try:
                    reference_controller.update_enabled(
                        source.id, not source.enabled
                    )
                except Exception as exc:
                    show_error(dialog, _nav_text("No se pudo actualizar la referencia"), exc)
                    return
                self._invalidate_after_reference_change()
            else:
                source.enabled = not source.enabled
            refill(source.id)

        def update_toggle_label():
            item = listing.currentItem()
            source = self.profile.source(item.data(Qt.UserRole)) if item else None
            toggle.setEnabled(source is not None)
            set_baseline.setEnabled(
                source is not None and source.kind == "reference_directory"
            )
            remove_baseline.setEnabled(
                source is not None and source.baseline is not None
            )
            set_baseline.setText(
                "Restablecer línea de base…"
                if source is not None and source.baseline is not None
                else "Establecer línea de base…"
            )
            toggle.setText(
                "Desactivar" if source is None or source.enabled else "Activar"
            )

        def set_selected_baseline():
            item = listing.currentItem()
            source = self.profile.source(item.data(Qt.UserRole)) if item else None
            if source is None or source.kind != "reference_directory":
                return
            from gipler.gui.profile_window import confirm_source_baseline

            if source.baseline is not None:
                answer = QMessageBox.question(
                    dialog,
                    _profile_text("Restablecer línea de base"),
                    _profile_text("Se reemplazará la línea de base anterior por el estado actual. "
                    "La clasificación de archivos y las operaciones propuestas "
                    "pueden cambiar; no se modificará ningún archivo físico. "
                    "¿Continuar?"),
                )
                if answer != QMessageBox.Yes:
                    return
            if not confirm_source_baseline(self.profile, source, dialog):
                return
            refill(source.id)

        def remove_selected_baseline():
            item = listing.currentItem()
            source = self.profile.source(item.data(Qt.UserRole)) if item else None
            if source is None or source.baseline is None:
                return
            answer = QMessageBox.question(
                dialog,
                _profile_text("Retirar línea de base"),
                _profile_text("Al retirar la línea de base, Gipler dejará de distinguir el "
                "contenido preexistente del contenido posterior en esta referencia. "
                "Los estados y las operaciones propuestas pueden cambiar; no se "
                "modificará ningún archivo físico. ¿Continuar?"),
            )
            if answer != QMessageBox.Yes:
                return
            source.baseline = None
            refill(source.id)

        def remove_selected():
            item = listing.currentItem()
            source = self.profile.source(item.data(Qt.UserRole)) if item else None
            if source is None:
                return
            if QMessageBox.question(
                dialog, _profile_text("Eliminar referencia"),
                f"¿Retirar «{source.name}» del espacio de trabajo? No se modificarán sus archivos.",
            ) == QMessageBox.Yes:
                if reference_controller is not None:
                    try:
                        reference_controller.remove_source(source.id)
                    except Exception as exc:
                        show_error(dialog, _nav_text("No se pudo eliminar la referencia"), exc)
                        return
                    self._invalidate_after_reference_change()
                else:
                    self.profile.remove_source(source.id)
                refill()

        def move(delta):
            item = listing.currentItem()
            if item is None:
                return
            source_id = item.data(Qt.UserRole)
            source = self.profile.source(source_id)
            self.profile.reorder_source(
                source_id, max(0, min(source.order + delta, len(self.profile.sources) - 1))
            )
            refill(source_id)

        remove.clicked.connect(remove_selected)
        toggle.clicked.connect(toggle_selected)
        set_baseline.clicked.connect(set_selected_baseline)
        remove_baseline.clicked.connect(remove_selected_baseline)
        listing.currentItemChanged.connect(
            lambda _current, _previous: update_toggle_label()
        )
        up.clicked.connect(lambda: move(-1))
        down.clicked.connect(lambda: move(1))
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        layout.addWidget(box)
        refill()
        update_toggle_label()
        if not dialog.exec():
            self.profile = load_profile(self.profile.id)
            return
        try:
            save_profile(self.profile)
        except (ProfileError, OSError) as exc:
            self.profile = load_profile(self.profile.id)
            show_error(self, "No se pudo guardar", exc)
            return
        self.reanalyze()


def _app_icon() -> str:
    """Ruta del icono oficial empaquetado (nunca falla si falta el recurso)."""
    from gipler.resources import master_icon

    try:
        path = master_icon()
    except Exception:
        return ""
    return path if os.path.isfile(path) else ""


def create_application() -> QApplication:
    from PySide6.QtGui import QGuiApplication

    # Debe fijarse antes de crear QApplication: si se hace después, Qt ya
    # puede haber registrado otra identidad en el portal de escritorio.
    QGuiApplication.setDesktopFileName("gipler")
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("Gipler")
    from gipler.i18n import install_i18n

    install_i18n(app)
    icon = application_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    return app


def _startup_profile():
    from gipler.profile import ProfileError, last_profile_id, list_profiles

    profiles = list_profiles()
    if not profiles:
        return None
    try:
        last_id = last_profile_id()
    except ProfileError:
        last_id = None
    return next((profile for profile in profiles if profile.id == last_id), profiles[0])


def _profile_report_details(report: list[tuple[str, str]], limit: int = 4) -> str:
    lines = []
    for profile_id, error in report:
        label = profile_id or "raíz de perfiles"
        lines.append(f"{label}: {error}")
    if len(lines) > limit:
        omitted = len(lines) - limit
        lines = lines[:limit] + [f"… y {omitted} más"]
    return "\n".join(lines)


def _persist_last_profile(profile_id: str) -> None:
    from PySide6.QtWidgets import QMessageBox
    from gipler.profile import set_last_profile_id

    try:
        set_last_profile_id(profile_id)
    except Exception as exc:
        show_warning(None, _nav_text("No se pudo guardar el espacio activo"), exc)


def _choose_workspace_from_manager():
    from PySide6.QtWidgets import QDialog, QMessageBox
    from gipler.gui.workspace_dialogs import WorkspaceManagerDialog
    from gipler.profile import load_profile

    dialog = WorkspaceManagerDialog(None)
    selected: dict[str, str | None] = {"profile_id": None}

    def choose(profile_id: str) -> None:
        selected["profile_id"] = profile_id
        dialog.accept()

    dialog.activate_requested.connect(choose)
    if dialog.exec() != QDialog.Accepted:
        return None
    profile_id = selected["profile_id"]
    if not profile_id:
        return None
    try:
        profile = load_profile(profile_id)
    except Exception as exc:
        show_error(None, _workspace_text("No se pudo activar el espacio de trabajo"), exc)
        return None
    _persist_last_profile(profile_id)
    return profile


def _load_profile_after_selection(profile_id: str):
    from PySide6.QtWidgets import QMessageBox
    from gipler.profile import load_profile

    try:
        return load_profile(profile_id)
    except Exception as exc:
        QMessageBox.critical(
            None,
            _workspace_text("No se pudo abrir el espacio de trabajo"),
            "El espacio de trabajo dejó de estar disponible después de "
            f"seleccionarlo:\n\n{exc}\n\n"
            "Se abrirá el gestor para elegir otro espacio sano.",
        )
        return _choose_workspace_from_manager()


def _startup_workspace():
    from PySide6.QtWidgets import QMessageBox
    from gipler.profile import (
        ProfileError,
        cleanup_orphan_workspaces,
        last_profile_id,
        list_profiles,
    )

    cleanup_error = None
    try:
        cleanup_orphan_workspaces()
    except Exception as exc:
        cleanup_error = str(exc)
    index_warnings: list[str] = []
    try:
        last_id = last_profile_id(report=index_warnings)
    except ProfileError as exc:
        index_warnings.append(str(exc))
        last_id = None
    if index_warnings:
        QMessageBox.warning(
            None,
            _workspace_text("Índice de espacios de trabajo"),
            "\n\n".join(index_warnings),
        )
    if cleanup_error:
        QMessageBox.warning(
            None,
            _nav_text("Limpieza de residuos"),
            "No se pudieron limpiar todos los residuos ocultos:\n\n"
            + cleanup_error,
        )

    report: list[tuple[str, str]] = []
    profiles = list_profiles(report=report)
    by_id = {profile.id: profile for profile in profiles}
    details = _profile_report_details(report)

    if not profiles and not report:
        return None

    if last_id and last_id in by_id:
        if report:
            QMessageBox.warning(
                None,
                _workspace_text("Espacios de trabajo no disponibles"),
                "Se abrirá el último espacio activo, pero algunos espacios "
                "de trabajo no se pudieron cargar:\n\n" + details,
            )
        return by_id[last_id]

    if last_id:
        if profiles:
            chosen = profiles[0]
            last_error = next(
                (error for profile_id, error in report if profile_id == last_id),
                "no existe o no está disponible",
            )
            message = (
                "El último espacio de trabajo no se pudo cargar:\n\n"
                f"{last_id}: {last_error}"
            )
            other_report = [
                item for item in report if item[0] != last_id
            ]
            if other_report:
                message += (
                    "\n\nOtros espacios afectados:\n\n"
                    + _profile_report_details(other_report)
                )
            message += (
                f"\n\nSe abrirá «{chosen.name}» para no impedir el acceso "
                "a los espacios sanos."
            )
            QMessageBox.warning(
                None,
                _workspace_text("Espacio de trabajo no disponible"),
                message,
            )
            _persist_last_profile(chosen.id)
            return chosen

        QMessageBox.warning(
            None,
            _workspace_text("Espacios de trabajo no disponibles"),
            "El último espacio de trabajo no se pudo cargar y no hay otros "
            "espacios válidos.\n\n"
            + (details or f"{last_id}: no existe o no está disponible"),
        )
        return _choose_workspace_from_manager()

    if profiles:
        chosen = profiles[0]
        if report:
            QMessageBox.warning(
                None,
                _workspace_text("Espacios de trabajo no disponibles"),
                "Se abrirá un espacio de trabajo válido, pero algunos "
                "espacios no se pudieron cargar:\n\n" + details,
            )
        _persist_last_profile(chosen.id)
        return chosen

    if report:
        QMessageBox.warning(
            None,
            _workspace_text("Espacios de trabajo no disponibles"),
            "No se pudo cargar ningún espacio de trabajo. Puede reparar o "
            "eliminar las configuraciones afectadas desde el administrador."
            "\n\n" + details,
        )
        return _choose_workspace_from_manager()
    return None


def _same_workspace_path(first: str, second: str) -> bool:
    if not first or not second:
        return first == second
    return os.path.normcase(os.path.abspath(os.path.expanduser(first))) == (
        os.path.normcase(os.path.abspath(os.path.expanduser(second)))
    )


def _shutdown_container_via_facade(
    container, timeout_seconds: float = 1.0, pending_shutdowns=None
):
    if container is None:
        return ShutdownReport(clean=True)
    facade = getattr(container, "facade", None)
    if facade is None or not hasattr(facade, "shutdown"):
        report = ShutdownReport(
            clean=False,
            message="EngineFacade.shutdown no está disponible",
        )
    else:
        try:
            report = facade.shutdown(timeout_seconds=timeout_seconds)
        except Exception as exc:
            report = ShutdownReport(
                clean=False,
                message=f"{type(exc).__name__}: {exc}",
            )
    if (
        not report.clean
        and pending_shutdowns is not None
        and not any(item is container for item in pending_shutdowns)
    ):
        pending_shutdowns.append(container)
    return report


def _build_engine_container(profile, pending_shutdowns=None):
    """Create the engine session and ensure its Workspace exists via facade."""
    from gipler.profile import engine_config_root
    from gipler_engine.composition.container import build_engine
    from gipler_engine.contracts.commands import CreateWorkspace, ReferenceDraft
    from gipler_engine.contracts.dto import InitialScopeDTO
    from gipler_engine.contracts.errors import NotFound
    from gipler.gui.workspace_context import WorkspaceContextAdapter

    sources = [
        source
        for source in sorted(profile.sources, key=lambda item: item.order)
        if source.root
    ]
    config_root = engine_config_root()
    container = build_engine(
        config_root,
        os.path.join(config_root, "evidence.sqlite"),
        profile.id,
    )
    if not sources:
        _shutdown_container_via_facade(container, 1.0, pending_shutdowns)
        return None
    adapter = WorkspaceContextAdapter(container.facade, profile.id)
    try:
        adapter.open(profile.id)
    except NotFound:
        pending_scope = InitialScopeDTO(state="PENDING")
        drafts = [
            _engine_reference_draft(source, initial_scope=pending_scope)
            for source in sources
        ]
        try:
            adapter.create_workspace(
                CreateWorkspace(
                    profile.name,
                    profile.work_dir,
                    drafts[0],
                    workspace_id=profile.id,
                ),
                tuple(drafts[1:]),
            )
        except Exception:
            _shutdown_container_via_facade(container, 1.0, pending_shutdowns)
            raise
    except Exception:
        _shutdown_container_via_facade(container, 1.0, pending_shutdowns)
        raise
    try:
        from gipler.gui.reference_context import (
            synchronize_reference_capabilities,
        )
        synchronize_reference_capabilities(adapter, profile)
    except Exception:
        _shutdown_container_via_facade(container, 1.0, pending_shutdowns)
        raise
    return container


def _engine_reference_draft(source, initial_scope=None):
    from gipler_engine.contracts.commands import ReferenceDraft
    from gipler.gui.reference_context import reference_capabilities

    sync_destination = source.sync_destination or ""
    if sync_destination and not os.path.isabs(sync_destination):
        sync_destination = ""
    return ReferenceDraft(
        name=source.name,
        analysis_root=source.root,
        sync_destination=sync_destination,
        capabilities=reference_capabilities(source),
        enabled=source.enabled,
        reference_id=source.id,
        initial_scope=initial_scope,
    )

def _show_authority_startup_failure(detail: str) -> None:
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.critical(
        None,
        QCoreApplication.translate(
            "Gipler.Authority", "Coordinación duradera no disponible"
        ),
        QCoreApplication.translate(
            "Gipler.Authority",
            "Gipler no abrirá operaciones porque la coordinación duradera "
            "está activa y no puede validarse. No se ha modificado ningún "
            "archivo ni base de datos.\n\nDetalle técnico:\n%1",
        ).replace("%1", detail),
    )


def main() -> int:
    app = create_application()
    profile = _startup_workspace()
    if profile is None:
        from PySide6.QtWidgets import QDialog
        from gipler.gui.profile_window import ProfileLauncherDialog

        while profile is None:
            dialog = ProfileLauncherDialog()
            if dialog.exec() != QDialog.Accepted or not dialog.profile_id:
                return 0
            profile = _load_profile_after_selection(dialog.profile_id)
    engine_container = None
    engine_startup_error = ""
    from gipler.profile import engine_config_root
    from gipler_engine.authority.config import (
        AuthorityConfigError,
        resolve_authority_config,
    )

    try:
        authority_config = resolve_authority_config(
            config_root=engine_config_root()
        )
    except AuthorityConfigError as exc:
        _show_authority_startup_failure(str(exc))
        return 1
    try:
        engine_container = _build_engine_container(profile)
    except Exception as exc:
        if authority_config.enabled:
            _show_authority_startup_failure(
                f"{type(exc).__name__}: {exc}"
            )
            return 1
        engine_startup_error = f"{type(exc).__name__}: {exc}"
        logging.getLogger(__name__).exception(
            "No se pudo inicializar el motor; se inicia en modo legacy"
        )
    window = GiplerWindow(
        profile=profile,
        engine_container=engine_container,
        engine_startup_error=engine_startup_error,
        defer_analysis=engine_container is not None,
    )
    window.show()
    if engine_container is not None:
        window._set_workspace_busy_caption(
            _workspace_text("Preparando espacio de trabajo…")
        )
        window.status.showMessage(
            _workspace_text("Preparando espacio de trabajo…")
        )
    app._gipler_window = window
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
