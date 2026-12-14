"""Diálogos y páginas compartidas del sistema de perfiles."""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication, QEvent, Qt, Signal, QThread
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QMenu,
    QProgressBar,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from gipler.profile import (
    Profile,
    ProfileError,
    ReferenceRoot,
    Source,
    capture_source_baseline,
    delete_profile,
    list_profiles,
    new_unique_source_id,
    set_last_profile_id,
)
from gipler.profile_analysis import ProfileEntry, analyze_profile
from gipler.selection import selection_key_for_entry
from gipler.recognition import MembershipState
from gipler.gui.error_presentation import show_error, show_warning
from gipler.gui import icons
from gipler.gui.identity import apply_window_icon
from gipler.gui.workers.snapshot_capture_worker import SnapshotCaptureWorker
from gipler.gui.profile_hierarchy import (
    HierarchyNode,
    build_admin_rule_tree,
    build_excluded_tree,
    build_indeterminate_sections,
)


class EstablishBaselineDialog(QDialog):
    """Explicit, reviewable confirmation of one source's initial state."""

    def __init__(self, profile: Profile, source: Source, parent=None):
        super().__init__(parent)
        self.profile = profile
        self.source = source
        other_roots: dict[str, ReferenceRoot] = {}
        for existing in profile.sources:
            if existing.id == source.id:
                continue
            for path, role in (
                (existing.root, "reference"),
                (existing.sync_destination, "destination"),
            ):
                if not path or not os.path.isdir(os.path.expanduser(path)):
                    continue
                absolute = os.path.abspath(os.path.expanduser(path))
                key = os.path.normcase(absolute)
                other_roots.setdefault(
                    key, ReferenceRoot(absolute, existing.id, role)
                )
        self.other_references = tuple(other_roots.values())
        self.other_reference_dirs = tuple(
            item.root for item in self.other_references
        )
        self.baseline = capture_source_baseline(
            profile.work_dir,
            source.root,
            source.sync_destination or source.root,
            self.other_references,
        )
        self.setWindowTitle(_profile_text("Establecer línea de base"))
        apply_window_icon(self)
        self.setMinimumSize(620, 520)

        layout = QVBoxLayout(self)
        explanation = QLabel(
            _profile_text("Este es un paso fundamental. Gipler registrará el estado actual de este "
            "directorio como punto de partida de la sincronización.\n\n"
            "Los archivos que ya existen en este momento no serán considerados "
            "incorporaciones nuevas por el hecho de no encontrarse en otras referencias.\n\n"
            "También se registrarán las rutas presentes en las demás referencias "
            "disponibles para no clasificarlas como nuevas en esta.\n\n"
            "A partir de esta confirmación, los archivos que aparezcan posteriormente "
            "podrán identificarse como nuevos en las comparaciones correspondientes.")
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        details = QFormLayout()
        details.addRow("Directorio maestro", QLabel(profile.work_dir))
        details.addRow("Directorio de sincronización", QLabel(source.root))
        if source.sync_destination and os.path.normcase(
            os.path.abspath(os.path.expanduser(source.sync_destination))
        ) != os.path.normcase(os.path.abspath(os.path.expanduser(source.root))):
            details.addRow("Destino configurado", QLabel(source.sync_destination))
        self.inventory_summary = QLabel()
        self.other_reference_summary = QLabel()
        self.uncertain_summary = QLabel()
        details.addRow("Elementos que se registrarán", self.inventory_summary)
        details.addRow("Otras referencias consideradas", self.other_reference_summary)
        details.addRow("Elementos desconocidos o ambiguos", self.uncertain_summary)
        layout.addLayout(details)

        self.review_list = QListWidget()
        self.review_list.setToolTip(
            _profile_text("Elementos del análisis que siguen sin pertenencia resuelta; establecer "
            "la línea de base no los asigna automáticamente.")
        )
        layout.addWidget(self.review_list, 1)

        self.confirmation = QCheckBox(
            _profile_text("Confirmo que he revisado los elementos y deseo establecer este punto de partida.")
        )
        confirmation_text = QLabel(
            _profile_text("Confirmo que el estado actual de este directorio es el punto de partida "
            "que deseo establecer para esta referencia y que he revisado los elementos "
            "ambiguos o pendientes de identificación.")
        )
        confirmation_text.setWordWrap(True)
        layout.addWidget(confirmation_text)
        layout.addWidget(self.confirmation)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.establish_button = QPushButton(_profile_text("Establecer línea de base"))
        self.establish_button.setDefault(True)
        self.establish_button.setEnabled(False)
        cancel = QPushButton("Cancelar")
        buttons.addWidget(self.establish_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.confirmation.toggled.connect(self.establish_button.setEnabled)
        self.establish_button.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self._refresh_review(self.baseline)

    @staticmethod
    def _count_entries(entries) -> tuple[int, int]:
        directories = sum(entry.kind == "dir" for entry in entries)
        return len(entries) - directories, directories

    @staticmethod
    def _quantity(count: int, singular: str, plural: str) -> str:
        del plural
        return _profile_text(f"%n {singular}", count)

    def _refresh_review(self, baseline) -> None:
        candidate = copy.deepcopy(self.profile)
        candidate_source = copy.deepcopy(self.source)
        existing = candidate.source(self.source.id)
        if existing is None:
            candidate.add_source(candidate_source)
        else:
            candidate_source.order = existing.order
            candidate.sources[candidate.sources.index(existing)] = candidate_source
        candidate_source.baseline = baseline
        analysis = analyze_profile(candidate)
        files, directories = self._count_entries(baseline.reference_entries)
        destination_files, destination_directories = self._count_entries(
            baseline.destination_entries
        )
        work_files, work_directories = self._count_entries(baseline.work_entries)
        self.inventory_summary.setText(
            f"Sincronización: {self._quantity(files, 'archivo', 'archivos')} y "
            f"{self._quantity(directories, 'directorio', 'directorios')}; "
            f"destino: {self._quantity(destination_files, 'archivo', 'archivos')} y "
            f"{self._quantity(destination_directories, 'directorio', 'directorios')}; "
            f"trabajo: {self._quantity(work_files, 'archivo', 'archivos')} y "
            f"{self._quantity(work_directories, 'directorio', 'directorios')}."
        )
        self.other_reference_summary.setText(
            _profile_text(
                "%n ruta preexistente",
                len(baseline.other_reference_paths),
            )
        )
        entries = analysis.indeterminate
        self.uncertain_summary.setText(
            _profile_text(
                "Indeterminado: %n (desconocidos: %1, ambiguos: %2)",
                len(entries),
            ).replace(
                "%1",
                str(
                    sum(
                        item.membership.state == MembershipState.UNKNOWN
                        for item in entries
                    )
                ),
            ).replace(
                "%2",
                str(
                    sum(
                        item.membership.state == MembershipState.AMBIGUOUS
                        for item in entries
                    )
                ),
            )
        )
        self.review_list.clear()
        for item in entries:
            state = (
                "Ambiguo"
                if item.membership.state == MembershipState.AMBIGUOUS
                else "Desconocido"
            )
            reasons = f" — {', '.join(item.membership.reasons)}" if item.membership.reasons else ""
            self.review_list.addItem(f"{state}: {item.path}{reasons}")
        if not entries:
            self.review_list.addItem(_profile_text("No se detectaron elementos desconocidos ni ambiguos."))

    def accept(self) -> None:
        try:
            current = capture_source_baseline(
                self.profile.work_dir,
                self.source.root,
                self.source.sync_destination or self.source.root,
                self.other_references,
            )
        except (OSError, ProfileError) as exc:
            show_error(self, _profile_text("No se pudo capturar la línea de base"), exc)
            return
        if (
            current.work_entries != self.baseline.work_entries
            or current.reference_entries != self.baseline.reference_entries
            or current.destination_entries != self.baseline.destination_entries
            or current.other_reference_paths != self.baseline.other_reference_paths
            or current.other_references != self.baseline.other_references
            or current.work_root != self.baseline.work_root
            or current.reference_root != self.baseline.reference_root
            or current.destination_root != self.baseline.destination_root
        ):
            self.baseline = current
            self.confirmation.setChecked(False)
            try:
                self._refresh_review(current)
            except (OSError, ProfileError) as exc:
                show_error(self, _profile_text("No se pudo actualizar la revisión"), exc)
                return
            QMessageBox.warning(
                self,
                _profile_text("Cambió el contenido"),
                _profile_text("El directorio maestro o el de sincronización cambió durante la "
                "revisión. Se actualizó el resumen; vuelva a revisar y confirmar."),
            )
            return
        self.baseline = current
        super().accept()


def confirm_source_baseline(profile: Profile, source: Source, parent=None) -> bool:
    if source.kind != "reference_directory":
        return True
    try:
        dialog = EstablishBaselineDialog(profile, source, parent)
    except (OSError, ProfileError) as exc:
        show_error(parent, _profile_text("No se pudo revisar la línea de base"), exc)
        return False
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return False
    source.baseline = dialog.baseline
    return True


@dataclass(frozen=True, slots=True)
class EngineRuleEntry:
    """Presentation entry for a persisted engine membership or scope path."""

    path: str
    domain: str
    kind: str = "unknown"
    origin: str = ""
    editable: bool = True

    @property
    def physical(self):
        return self


def _admin_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Admin", source)


def _profile_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Profile", source, None, n)


class ProfileListPage(QWidget):
    selected = Signal(object)
    activated = Signal(object)
    restore_requested = Signal(object)
    rule_requested = Signal(object)
    copy_selection_changed = Signal(object, bool)
    exclude_requested = Signal(object)
    explorer_requested = Signal(object)
    migration_requested = Signal()
    # (entrada, id de referencia) — pertenencia explícita, sin copia.
    assign_requested = Signal(object, str)
    engine_remove_requested = Signal(object)
    engine_add_requested = Signal(str)

    def __init__(
        self,
        entries: tuple | list,
        empty_text: str,
        mode: str = "inventory",
        disabled: bool = False,
        eligible_keys: set[tuple[str, str]] | None = None,
        parent=None,
        unassigned: tuple | list = (),
        targets: tuple | list = (),
        included: tuple | list = (),
        all_entries: tuple | list = (),
    ):
        super().__init__(parent)
        self.mode = mode
        self._syncing_checks = False
        self._targets = [(str(source_id), str(name)) for source_id, name in targets]
        self._unassigned = tuple(unassigned or ())
        self._eligible_keys = eligible_keys
        if mode == "excluded":
            hierarchy = build_excluded_tree(entries, included)
        elif mode == "indeterminate":
            hierarchy = build_indeterminate_sections(
                entries, self._unassigned, all_entries
            )
        elif mode == "engine_excluded":
            hierarchy = build_admin_rule_tree(entries, sections=False)
        elif mode == "engine_indeterminate":
            hierarchy = build_admin_rule_tree(entries, sections=True)
        else:
            hierarchy = self._flat_nodes(entries)
        self._hierarchy = hierarchy
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        self.setObjectName("panelSurface")
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(_admin_text("Buscar por ruta…"))
        self.search.setObjectName("searchField")
        self.list = QTreeWidget(self)
        self.list.setObjectName("semanticTree")
        self.list.setColumnCount(1)
        self.list.setHeaderHidden(True)
        self.list.setRootIsDecorated(True)
        self.list.setIndentation(16)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._open_context_menu)
        self.empty_label = QLabel(empty_text, self)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setObjectName("emptyState")
        has_items = bool(hierarchy)
        self.empty_label.setVisible(not has_items)
        self.list.setVisible(has_items)
        layout.addWidget(self.search)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.list, 1)
        self.action_row = QWidget(self)
        actions = QHBoxLayout(self.action_row)
        actions.setContentsMargins(0, 0, 0, 0)
        self.restore_button = QPushButton(_admin_text("Restaurar exclusión"), self.action_row)
        self.restore_button.setEnabled(False)
        self.restore_button.clicked.connect(self._restore)
        self.rule_button = QPushButton(_admin_text("Crear regla para seleccionado"), self.action_row)
        self.rule_button.setEnabled(False)
        self.rule_button.clicked.connect(self._create_rule)
        self.preview_migration_button = QPushButton(
            _admin_text("Previsualizar migración…"), self.action_row
        )
        self.preview_migration_button.setToolTip(
            _admin_text(
                "Previsualizar el efecto de migrar las exclusiones a semántica "
                "por componentes. No modifica el perfil."
            )
        )
        self.preview_migration_button.clicked.connect(
            lambda _checked=False: self.migration_requested.emit()
        )
        self.restore_button.setVisible(mode == "excluded")
        self.rule_button.setVisible(mode == "indeterminate")
        self.preview_migration_button.setVisible(mode == "excluded")
        self.engine_remove_button = QPushButton(
            _admin_text(
                "Quitar indeterminación"
                if mode == "engine_indeterminate"
                else "Quitar exclusión"
            ),
            self.action_row,
        )
        self.engine_remove_button.setEnabled(False)
        self.engine_remove_button.clicked.connect(self._remove_engine_rule)
        self.engine_add_button = QPushButton(
            _admin_text(
                "Agregar indeterminado…"
                if mode == "engine_indeterminate"
                else "Agregar exclusión…"
            ),
            self.action_row,
        )
        self.engine_add_button.clicked.connect(self._add_engine_rule)
        engine_mode = mode in ("engine_indeterminate", "engine_excluded")
        self.engine_remove_button.setVisible(engine_mode)
        self.engine_add_button.setVisible(engine_mode)
        actions.addWidget(self.restore_button)
        actions.addWidget(self.preview_migration_button)
        actions.addWidget(self.rule_button)
        actions.addWidget(self.engine_add_button)
        actions.addWidget(self.engine_remove_button)
        self.action_row.setVisible(
            mode in (
                "excluded", "indeterminate",
                "engine_indeterminate", "engine_excluded",
            )
        )
        layout.addWidget(self.action_row)
        self._populate_tree(hierarchy)
        self.search.textChanged.connect(self._filter)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(self._activate)
        self.list.itemChanged.connect(self._copy_check_changed)
        if disabled:
            self.search.setEnabled(False)
            self.list.setEnabled(False)
            self.empty_label.setText(empty_text)
            self.empty_label.setVisible(True)
            self.action_row.setVisible(False)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "list"):
            self._refresh_item_visuals()

    def _refresh_item_visuals(self) -> None:
        from gipler.gui.theme import load_preference, semantic

        color = QColor(semantic(load_preference(), "new_in_dev"))

        def visit(item: QTreeWidgetItem) -> None:
            node = item.data(0, Qt.UserRole + 3)
            if node is not None and node.icon:
                item.setIcon(0, icons.icon(node.icon))
            if node is not None and node.is_unassigned:
                item.setForeground(0, color)
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self.list.topLevelItemCount()):
            visit(self.list.topLevelItem(index))

    def _flat_nodes(self, entries) -> list[HierarchyNode]:
        nodes: list[HierarchyNode] = []
        for entry in entries:
            kind = getattr(entry, "kind", getattr(getattr(entry, "physical", entry), "kind", "file"))
            nodes.append(
                HierarchyNode(
                    path=getattr(entry, "path", ""),
                    label=self._label(entry),
                    icon="folder" if kind == "directory" else "file",
                    entry=entry,
                    tooltip=self._tooltip(entry),
                    is_dir=kind == "directory",
                )
            )
        return nodes

    @staticmethod
    def _tooltip(entry) -> str:
        tooltip = getattr(entry, "path", "")
        blockers = getattr(entry, "copy_blockers", ())
        if blockers:
            from gipler.copy_policy import describe_blockers

            tooltip += "\nCopia: " + "; ".join(describe_blockers(blockers))
        return tooltip

    @staticmethod
    def _label(entry) -> str:
        physical = getattr(entry, "physical", entry)
        path = getattr(physical, "path", "")
        kind = getattr(physical, "kind", "")
        if isinstance(entry, EngineRuleEntry):
            label = path + ("/" if kind == "directory" else "")
            if kind == "directory":
                label += "  " + _admin_text("(regla de directorio: aplica a descendientes)")
            if getattr(entry, "origin", ""):
                label += f"  [{entry.origin}]"
            return label
        if isinstance(entry, ProfileEntry):
            state_labels = {
                MembershipState.RECOGNIZED: _admin_text("Reconocido"),
                MembershipState.SHARED: _admin_text("Compartido (pertenencia múltiple válida)"),
                MembershipState.AMBIGUOUS: _admin_text("Ambiguo o contradictorio"),
                MembershipState.UNKNOWN: _admin_text("Sin reconocimiento"),
            }
            return f"{path}  [{state_labels[entry.membership.state]}]"
        if kind == "directory":
            return f"{path}/"
        if kind == "symlink":
            return f"{path}  →"
        rule = getattr(physical, "exclusion_rule", "")
        if rule:
            nature = _admin_text("heredada") if physical.exclusion_inherited else _admin_text("directa")
            return _admin_text("%1  (exclusión %2: %3)").replace(
                "%1", path
            ).replace("%2", nature).replace("%3", rule)
        return path

    def _populate_tree(self, nodes: list[HierarchyNode]) -> None:
        self.list.clear()
        for node in nodes:
            self.list.addTopLevelItem(self._make_item(node))
        for index in range(self.list.topLevelItemCount()):
            self._apply_expansion(self.list.topLevelItem(index))

    def _apply_expansion(self, item: QTreeWidgetItem) -> None:
        node = item.data(0, Qt.UserRole + 3)
        if node is not None:
            item.setExpanded(node.default_expanded)
        for index in range(item.childCount()):
            self._apply_expansion(item.child(index))

    def _make_item(self, node: HierarchyNode) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.label])
        item.setData(0, Qt.UserRole, node.entry)
        item.setData(0, Qt.UserRole + 2, node.is_unassigned)
        item.setData(0, Qt.UserRole + 3, node)
        item.setToolTip(0, node.tooltip)
        if node.icon:
            item.setIcon(0, icons.icon(node.icon))
        key = self._copy_key(node.entry, self._eligible_keys)
        if key is not None:
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Unchecked)
            item.setData(0, Qt.UserRole + 1, key)
        else:
            item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
        if node.is_section:
            item.setFlags(Qt.NoItemFlags)
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
        elif node.entry is None:
            item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
        if node.is_unassigned:
            from gipler.gui.theme import load_preference, semantic

            item.setForeground(0, QColor(semantic(load_preference(), "new_in_dev")))
        for child in node.children:
            item.addChild(self._make_item(child))
        return item

    def _copy_key(self, entry, eligible_keys: set[tuple[str, str]] | None = None):
        if entry is None or isinstance(entry, EngineRuleEntry):
            return None
        key = selection_key_for_entry(entry)
        if key is None:
            return None
        if eligible_keys is not None and key not in eligible_keys:
            return None
        return key

    def _copy_check_changed(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        if self._syncing_checks:
            return
        key = item.data(0, Qt.UserRole + 1)
        if key is not None:
            self.copy_selection_changed.emit(key, item.checkState(0) == Qt.Checked)

    def sync_selection(self, selected: set[tuple[str, str]]) -> None:
        self._syncing_checks = True

        def visit(item: QTreeWidgetItem) -> None:
            key = item.data(0, Qt.UserRole + 1)
            if key is not None:
                item.setCheckState(
                    0, Qt.Checked if key in selected else Qt.Unchecked
                )
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self.list.topLevelItemCount()):
            visit(self.list.topLevelItem(index))
        self._syncing_checks = False

    def _filter(self, text: str) -> None:
        needle = text.casefold()
        visible = 0
        for index in range(self.list.topLevelItemCount()):
            if self._filter_item(self.list.topLevelItem(index), needle):
                visible += 1
        if self.list.topLevelItemCount():
            self.empty_label.setText(_admin_text("Sin resultados"))
            self.empty_label.setVisible(visible == 0)
        if self.list.topLevelItemCount() and visible:
            self.list.setVisible(True)

    def _filter_item(self, item: QTreeWidgetItem, needle: str) -> bool:
        node = item.data(0, Qt.UserRole + 3)
        own_match = bool(needle) and (
            needle in getattr(node, "path", "").casefold()
            or needle in getattr(node, "label", "").casefold()
        )
        child_visible = False
        for index in range(item.childCount()):
            if self._filter_item(item.child(index), needle):
                child_visible = True
        shown = not needle or own_match or child_visible
        item.setHidden(not shown)
        if needle and shown and child_visible:
            item.setExpanded(True)
        return shown

    def current_node(self) -> HierarchyNode | None:
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole + 3) if item else None

    def current_entry(self):
        node = self.current_node()
        return node.entry if node is not None else None

    def _selection_changed(self) -> None:
        node = self.current_node()
        entry = node.entry if node is not None else None
        self.selected.emit(entry)
        if self.mode == "excluded":
            self.restore_button.setEnabled(
                bool(node is not None and node.restorable)
            )
        elif self.mode == "indeterminate":
            self.rule_button.setEnabled(self._can_create_rule(entry))
        elif self.mode in ("engine_indeterminate", "engine_excluded"):
            self.engine_remove_button.setEnabled(
                isinstance(entry, EngineRuleEntry)
                and getattr(entry, "editable", True)
            )

    def _activate(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        entry = item.data(0, Qt.UserRole)
        if entry is not None:
            self.activated.emit(entry)

    def _restore(self) -> None:
        node = self.current_node()
        if node is not None and node.restorable:
            self.restore_requested.emit(node.entry)

    def _create_rule(self) -> None:
        entry = self.current_entry()
        if self._can_create_rule(entry):
            self.rule_requested.emit(entry)

    def _remove_engine_rule(self) -> None:
        entry = self.current_entry()
        if isinstance(entry, EngineRuleEntry):
            self.engine_remove_requested.emit(entry)

    def _add_engine_rule(self) -> None:
        path, accepted = QInputDialog.getText(
            self,
            _admin_text("Agregar regla de pertenencia"),
            _admin_text("Ruta relativa:"),
        )
        if accepted and path.strip():
            self.engine_add_requested.emit(path.strip())

    @staticmethod
    def _can_create_rule(entry) -> bool:
        if not isinstance(entry, ProfileEntry):
            return False
        return entry.membership.state in (
            MembershipState.UNKNOWN,
            MembershipState.AMBIGUOUS,
        )

    def _open_context_menu(self, position) -> None:
        item = self.list.itemAt(position)
        if item is None:
            return
        menu = self.context_menu_for(item)
        if menu is None:
            return
        self.list.setCurrentItem(item)
        menu.exec(self.list.viewport().mapToGlobal(position))

    def context_menu_for(self, item: QTreeWidgetItem | None) -> QMenu | None:
        entry = item.data(0, Qt.UserRole) if item is not None else None
        if entry is None:
            return None
        menu = QMenu(self)
        menu.addAction(_admin_text("Seleccionar")).triggered.connect(
            lambda: self.selected.emit(entry)
        )
        menu.addAction(_admin_text("Abrir en explorador")).triggered.connect(
            lambda: self.explorer_requested.emit(entry)
        )
        if self.mode == "indeterminate" and self._can_assign(item, entry):
            if self._targets:
                submenu = menu.addMenu(_admin_text("Asignar a"))
                for source_id, name in self._targets:
                    action = submenu.addAction(name)
                    action.triggered.connect(
                        lambda _checked=False, s=source_id, e=entry: self.assign_requested.emit(e, s)
                    )
        if isinstance(entry, EngineRuleEntry) and getattr(entry, "editable", True):
            menu.addAction(
                _admin_text(
                    "Quitar indeterminación"
                    if self.mode == "engine_indeterminate"
                    else "Quitar exclusión"
                )
            ).triggered.connect(
                lambda _checked=False, item=entry:
                self.engine_remove_requested.emit(item)
            )
        elif self.mode != "excluded":
            menu.addAction(_admin_text("Excluir")).triggered.connect(
                lambda: self.exclude_requested.emit(entry)
            )
        if self.mode == "indeterminate" and self._can_create_rule(entry):
            menu.addAction(_admin_text("Crear regla para seleccionado")).triggered.connect(
                lambda: self.rule_requested.emit(entry)
            )
        return menu

    @staticmethod
    def _is_unassigned(item: QTreeWidgetItem | None, entry) -> bool:
        if item is not None and item.data(0, Qt.UserRole + 2):
            return True
        return bool(getattr(entry, "is_unassigned_new", False))

    @classmethod
    def _can_assign(cls, item: QTreeWidgetItem | None, entry) -> bool:
        """Permite asignar archivos nuevos sin referencia y pertenencias
        compartidas. La asignación explícita resuelve la membresía múltiple
        sin cambiar el comportamiento de UNKNOWN ni AMBIGUOUS."""
        if cls._is_unassigned(item, entry):
            return True
        membership = getattr(entry, "membership", None)
        return (
            membership is not None
            and membership.state == MembershipState.SHARED
        )


class ProfileLauncherDialog(QDialog):
    """Choose, create, or manage profiles from the main window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_profile_text("Abrir espacio de trabajo de Gipler"))
        apply_window_icon(self)
        self.setMinimumWidth(440)
        self.profile_id: str | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(_profile_text("Seleccione un espacio de trabajo o cree uno nuevo."))
        )
        self.profiles = QComboBox()
        layout.addWidget(self.profiles)
        self.invalid_label = QLabel()
        self.invalid_label.setObjectName("workspaceError")
        self.invalid_label.setWordWrap(True)
        self.invalid_label.setVisible(False)
        layout.addWidget(self.invalid_label)
        row = QHBoxLayout()
        self.create_button = QPushButton(_profile_text("Crear espacio de trabajo…"))
        self.open_button = QPushButton(_profile_text("Abrir"))
        self.delete_button = QPushButton("Eliminar…")
        row.addWidget(self.create_button)
        row.addWidget(self.open_button)
        row.addWidget(self.delete_button)
        layout.addLayout(row)
        self.create_button.clicked.connect(self._create)
        self.open_button.clicked.connect(self._open)
        self.delete_button.clicked.connect(self._delete)
        self.profiles.currentIndexChanged.connect(self._update_buttons)
        self._refresh_profiles()

    def _refresh_profiles(self, selected: str | None = None) -> None:
        report: list[tuple[str, str]] = []
        self.profiles.clear()
        for profile in list_profiles(report=report):
            self.profiles.addItem(profile.name, profile.id)
        self._show_invalid_profiles(report)
        index = self.profiles.findData(selected)
        if index < 0:
            last_id = None
            try:
                from gipler.profile import last_profile_id

                last_id = last_profile_id()
            except ProfileError:
                last_id = None
            index = self.profiles.findData(last_id)
        self.profiles.setCurrentIndex(index if index >= 0 else 0)
        self._update_buttons()

    def _show_invalid_profiles(self, report: list[tuple[str, str]]) -> None:
        if not report:
            self.invalid_label.clear()
            self.invalid_label.setToolTip("")
            self.invalid_label.setVisible(False)
            return
        profile_id, error = report[0]
        label = profile_id or "raíz de perfiles"
        first_line = error.splitlines()[0] if error else "error desconocido"
        self.invalid_label.setText(
            _profile_text(
                "No se pudo cargar %n espacio de trabajo.",
                len(report),
            )
            + f"\n{label}: {first_line}"
        )
        self.invalid_label.setToolTip(
            "\n".join(
                f"{profile_id or 'raíz de perfiles'}: {error}"
                for profile_id, error in report
            )
        )
        self.invalid_label.setVisible(True)

    def _update_buttons(self, *_args) -> None:
        has_profile = bool(self.profiles.currentData())
        self.open_button.setEnabled(has_profile)
        self.delete_button.setEnabled(has_profile)

    def _create(self) -> None:
        from gipler.gui.workspace_dialogs import WorkspaceWizard

        wizard = WorkspaceWizard(self)
        if wizard.exec() != QDialog.DialogCode.Accepted:
            return
        if wizard.activate_profile_id:
            try:
                set_last_profile_id(wizard.activate_profile_id)
            except ProfileError:
                pass
            self.profile_id = wizard.activate_profile_id
            self.accept()
            return
        if wizard.created_profile_id:
            self._refresh_profiles(wizard.created_profile_id)

    def _open(self) -> None:
        self.profile_id = self.profiles.currentData()
        if self.profile_id:
            set_last_profile_id(self.profile_id)
            self.accept()

    def _delete(self) -> None:
        profile_id = self.profiles.currentData()
        if not profile_id:
            return
        answer = QMessageBox.question(
            self,
            _profile_text("Eliminar espacio de trabajo"),
            _profile_text("¿Eliminar el espacio de trabajo y su configuración? No se borrarán los archivos "
            "del directorio maestro ni de las referencias."),
        )
        if answer != QMessageBox.Yes:
            return
        try:
            delete_profile(profile_id)
        except (ProfileError, OSError) as exc:
            show_error(self, _profile_text("No se pudo eliminar el espacio de trabajo"), exc)
            return
        self._refresh_profiles()


class SourceDialog(QDialog):
    def __init__(
        self,
        source: Source | None = None,
        parent=None,
        sources: list[Source] | None = None,
        *,
        require_scope_postpone: bool = False,
        snapshot_capture=None,
        workspace_id: str = "",
    ):
        super().__init__(parent)
        self.setWindowTitle(
            "Configurar directorio de referencia"
            if source is not None
            else "Agregar directorio de referencia"
        )
        apply_window_icon(self)
        self.source = source
        self.sources = list(sources or ())
        self.require_scope_postpone = bool(require_scope_postpone)
        self.snapshot_capture = snapshot_capture
        self.workspace_id = workspace_id
        self.staged_snapshot = None
        self.snapshot_captured = False
        self.postponed = False
        self._capture_active = False
        self._capture_thread = None
        self._capture_worker = None
        self._staged_source_id = source.id if source is not None else ""
        self._initial_alternative = bool(
            source
            and source.sync_destination
            and os.path.normcase(
                os.path.abspath(os.path.expanduser(source.sync_destination))
            )
            != os.path.normcase(os.path.abspath(os.path.expanduser(source.root)))
        )
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(9)

        layout.addWidget(self._section_title("Directorio de referencia"))
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(7)
        self.name = QLineEdit(source.name if source else "")
        self.name.setToolTip(_profile_text("Nombre visible de esta referencia."))
        self.root = QLineEdit(source.root if source else "")
        self.root.setToolTip(
            _profile_text("Directorio físico que Gipler compara con el directorio maestro.")
        )
        browse = QPushButton(_profile_text("Examinar…"))
        browse.clicked.connect(self._browse)
        root_row = QHBoxLayout()
        root_row.setContentsMargins(0, 0, 0, 0)
        root_row.addWidget(self.root)
        root_row.addWidget(browse)
        form.addRow("Nombre", self.name)
        form.addRow("Directorio de referencia", root_row)
        layout.addLayout(form)

        layout.addWidget(self._divider())
        layout.addWidget(self._section_title("Reconocimiento de archivos"))
        self.recognizer = QCheckBox(
            _profile_text("Reconocer archivos de este directorio")
        )
        self.recognizer.setChecked(source.acts_as_recognizer if source else True)
        self.recognizer.setToolTip(
            _profile_text("Permite que Gipler identifique archivos del directorio maestro "
            "asociados a esta referencia.")
        )
        layout.addWidget(self.recognizer)
        layout.addWidget(
            self._help_label(
                "Permite que Gipler identifique archivos del directorio maestro "
                "asociados a esta referencia."
            )
        )

        self.recognition_form = QFormLayout()
        self.recognition_form.setContentsMargins(0, 0, 0, 0)
        self.recognition_form.setSpacing(7)
        self.kind = QComboBox()
        self.kind.addItem(_profile_text("Directorio"), "reference_directory")
        self.kind.addItem(_profile_text("Reglas"), "rules")
        if source is not None and self.kind.findData(source.kind) < 0:
            self.kind.addItem(f"Tipo actual ({source.kind})", source.kind)
        selected = self.kind.findData(
            source.kind if source else "reference_directory"
        )
        self.kind.setCurrentIndex(max(0, selected))
        self.kind.setToolTip(
            _profile_text("Directorio: reconoce rutas presentes en la contraparte física. "
            "Reglas: reconoce rutas mediante patrones.")
        )
        self.patterns = QLineEdit(
            ", ".join(source.config.get("patterns", [])) if source else ""
        )
        self.patterns.setToolTip(
            _profile_text("Patrones de rutas para el método Reglas; separar por comas.")
        )
        self.exclusive = QCheckBox(
            _profile_text("Evitar que un archivo pertenezca a varias referencias")
        )
        self.exclusive.setChecked(
            bool(source and source.config.get("exclusive", False))
        )
        self.exclusive.setToolTip(
            _profile_text("Cuando varias referencias reclamen el mismo archivo, Gipler lo "
            "tratará como ambiguo en lugar de asignarlo a varias.")
        )
        self.exclusive_container = QWidget()
        exclusive_layout = QVBoxLayout(self.exclusive_container)
        exclusive_layout.setContentsMargins(0, 0, 0, 0)
        exclusive_layout.setSpacing(3)
        exclusive_layout.addWidget(self.exclusive)
        exclusive_layout.addWidget(
            self._help_label(
                "Si varias referencias reclaman un mismo archivo, se tratará "
                "como ambiguo."
            )
        )
        self.recognition_form.addRow(
            "Método de reconocimiento", self.kind
        )
        self.recognition_form.addRow(
            "Patrones de reconocimiento", self.patterns
        )
        self.recognition_form.addRow(self.exclusive_container)
        layout.addLayout(self.recognition_form)

        layout.addWidget(self._divider())
        layout.addWidget(self._section_title("Copias y sincronización"))
        self.destination = QCheckBox(
            _profile_text("Permitir recibir copias en este directorio")
        )
        self.destination.setChecked(
            source.acts_as_destination if source is not None else True
        )
        self.destination.setToolTip(
            _profile_text("Permite recibir archivos desde el directorio maestro y desde "
            "otras referencias que utilicen este destino.")
        )
        layout.addWidget(self.destination)
        layout.addWidget(
            self._help_label(
                "Permite recibir archivos desde el directorio maestro y desde "
                "otras referencias que utilicen este destino. Si se desactiva, "
                "la referencia seguirá participando en la comparación pero no "
                "podrá recibir copias."
            )
        )
        self.sync_enabled = QCheckBox(
            _profile_text("Habilitar este directorio como destino de sincronización")
        )
        self.sync_enabled.setChecked(
            source.sync_enabled if source is not None else True
        )
        self.sync_enabled.setToolTip(
            _profile_text("Controla su elegibilidad como destino de las operaciones de copia.")
        )
        layout.addWidget(self.sync_enabled)
        layout.addWidget(
            self._help_label(
                "Controla su elegibilidad como destino de las operaciones de "
                "copia."
            )
        )
        self.alternative_destination = QCheckBox(
            _profile_text("Utilizar un directorio diferente para recibir las copias")
        )
        self.alternative_destination.setChecked(self._initial_alternative)
        self.alternative_destination.setToolTip(
            _profile_text("De forma predeterminada se utiliza el directorio de comparación. "
            "Active esto solo para separar el destino físico.")
        )
        self.sync_path = QLineEdit(source.sync_destination if source else "")
        self.sync_path.setToolTip(
            _profile_text("Directorio físico donde se recibirán las copias.")
        )
        self.sync_path_browse = QPushButton(_profile_text("Examinar…"))
        self.sync_path_browse.clicked.connect(self._browse_sync_destination)
        self.sync_path_row = QWidget()
        sync_path_layout = QHBoxLayout(self.sync_path_row)
        sync_path_layout.setContentsMargins(0, 0, 0, 0)
        sync_path_layout.addWidget(self.sync_path)
        sync_path_layout.addWidget(self.sync_path_browse)
        self.sync_path_form = QFormLayout()
        self.sync_path_form.setContentsMargins(0, 0, 0, 0)
        self.sync_path_form.setSpacing(7)
        self.sync_path_form.addRow(
            "Directorio físico donde se recibirán las copias",
            self.sync_path_row,
        )

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText(_profile_text("Opciones avanzadas"))
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setChecked(False)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.advanced_toggle.setArrowType(Qt.RightArrow)
        self.advanced = QWidget()
        self.advanced.setVisible(False)
        advanced_layout = QVBoxLayout(self.advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setSpacing(6)
        advanced_form = QFormLayout()
        advanced_form.setContentsMargins(0, 0, 0, 0)
        advanced_form.setSpacing(7)
        self.destination_source = QComboBox()
        self.destination_source.setToolTip(
            _profile_text("Envía las copias de las pertenencias reconocidas por esta "
            "referencia a otro destino. La selección sigue siendo explícita.")
        )
        self.destination_source.addItem(_profile_text("Sin destino vinculado"), "")
        for candidate in sorted(sources or (), key=lambda item: item.order):
            if candidate.id == (source.id if source else ""):
                continue
            if candidate.is_destination and candidate.sync_destination:
                self.destination_source.addItem(candidate.name, candidate.id)
        if source and source.destination_source_id:
            target_index = self.destination_source.findData(
                source.destination_source_id
            )
            if target_index < 0:
                target = next(
                    (
                        item for item in (sources or ())
                        if item.id == source.destination_source_id
                    ),
                    None,
                )
                if target is not None:
                    self.destination_source.addItem(
                        f"{target.name} (configuración actual)", target.id
                    )
                    target_index = self.destination_source.count() - 1
            if target_index >= 0:
                self.destination_source.setCurrentIndex(target_index)
        advanced_form.addRow(
            "Enviar las copias de esta referencia a otro destino",
            self.destination_source,
        )
        advanced_layout.addLayout(advanced_form)
        advanced_layout.addWidget(
            self._help_label(
                "La selección de operaciones sigue siendo explícita y revisable."
            )
        )
        advanced_layout.addWidget(self.alternative_destination)
        advanced_layout.addLayout(self.sync_path_form)
        layout.addWidget(self.advanced_toggle)
        layout.addWidget(self.advanced)

        self.scope_section = QWidget()
        scope_layout = QVBoxLayout(self.scope_section)
        scope_layout.setContentsMargins(0, 0, 0, 0)
        scope_layout.setSpacing(6)
        if self.require_scope_postpone:
            scope_layout.addWidget(self._divider())
            scope_layout.addWidget(self._section_title("Inicialización del ámbito"))
            scope_layout.addWidget(
                self._help_label(
                    "El snapshot inicial establece el estado físico de "
                    "referencia para determinar el ámbito inicial. No es una "
                    "copia de seguridad ni copia archivos. Antes de capturarlo, "
                    "asegúrese de que el directorio contiene todo lo que desea "
                    "considerar."
                )
            )
            self.snapshot_progress = QProgressBar()
            self.snapshot_progress.setRange(0, 0)
            self.snapshot_progress.setVisible(False)
            self.snapshot_progress.setFixedHeight(8)
            self.snapshot_progress.setTextVisible(False)
            scope_layout.addWidget(self.snapshot_progress)
            self.snapshot_status = QLabel(
                _profile_text("Aún no se ha capturado el snapshot inicial.")
            )
            self.snapshot_status.setWordWrap(True)
            self.snapshot_status.setMinimumHeight(34)
            self.snapshot_status.setObjectName("workspaceMeta")
            scope_layout.addWidget(self.snapshot_status)
            self.snapshot_button = QPushButton(_profile_text("Tomar snapshot inicial"))
            self.snapshot_button.setObjectName("workspaceAddButton")
            self.snapshot_button.setEnabled(self.snapshot_capture is not None)
            self.snapshot_button.clicked.connect(self._start_snapshot_capture)
            scope_layout.addWidget(self.snapshot_button)
            self.postpone_button = QPushButton(
                _profile_text("Posponer excepcionalmente")
            )
            self.postpone_button.setFlat(True)
            self.postpone_button.setStyleSheet(
                "QPushButton { text-align: left; border: none; "
                "background: transparent; padding: 4px 2px; }"
            )
            self.postpone_button.setToolTip(
                _profile_text("Guardar la Reference como pendiente. No se capturará ningún "
                "snapshot y podrá inicializarla más tarde.")
            )
            self.postpone_button.clicked.connect(self._postpone_scope)
            scope_layout.addWidget(self.postpone_button)
            layout.addWidget(self.scope_section)
            self.scope_postpone = None
        else:
            self.scope_postpone = None
            self.scope_section.setVisible(False)

        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        self.kind.currentIndexChanged.connect(self._update_fields)
        self.kind.currentIndexChanged.connect(self._invalidate_staged_snapshot)
        self.root.textChanged.connect(self._update_fields)
        self.root.textChanged.connect(self._invalidate_staged_snapshot)
        self.destination.toggled.connect(self._update_fields)
        self.sync_enabled.toggled.connect(self._update_fields)
        self.alternative_destination.toggled.connect(self._update_fields)
        self._update_fields()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText(_profile_text("Guardar Reference"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_scope_gate()

    @staticmethod
    def _section_title(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("workspaceSectionTitle")
        return label

    @staticmethod
    def _help_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("workspaceMeta")
        label.setWordWrap(True)
        label.setContentsMargins(22, 0, 0, 0)
        return label

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame()
        line.setObjectName("workspaceDivider")
        line.setFrameShape(QFrame.Shape.NoFrame)
        line.setFixedHeight(1)
        return line

    def _browse(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Seleccionar directorio", self.root.text())
        if selected:
            self.root.setText(selected)
            if not self.name.text().strip() and self.source is None:
                self.name.setText(os.path.basename(os.path.normpath(selected)))

    def _browse_sync_destination(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self, "Seleccionar directorio de destino", self.sync_path.text()
        )
        if selected:
            self.sync_path.setText(selected)

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced.setVisible(expanded)
        self.advanced_toggle.setArrowType(
            Qt.DownArrow if expanded else Qt.RightArrow
        )

    def _update_fields(self, *_args) -> None:
        is_rules = self.kind.currentData() == "rules"
        self.patterns.setEnabled(is_rules)
        self.exclusive.setEnabled(is_rules)
        self.recognition_form.setRowVisible(self.patterns, is_rules)
        self.recognition_form.setRowVisible(self.exclusive_container, is_rules)
        sync_capable = (
            self.kind.currentData() == "reference_directory"
            and bool(self.root.text().strip())
            and self.destination.isChecked()
        )
        self.sync_enabled.setEnabled(sync_capable)
        self.alternative_destination.setEnabled(
            sync_capable and self.sync_enabled.isChecked()
        )
        self.sync_path_form.setRowVisible(
            self.sync_path_row,
            self.alternative_destination.isChecked(),
        )

    def _ensure_source_id(self) -> str:
        if self._staged_source_id:
            return self._staged_source_id
        self._staged_source_id = new_unique_source_id(self.sources)
        return self._staged_source_id

    def _update_scope_gate(self, *_args) -> None:
        if not hasattr(self, "save_button"):
            return
        if not self.require_scope_postpone:
            self.save_button.setEnabled(not self._capture_active)
            return
        self.save_button.setEnabled(
            not self._capture_active
            and (self.snapshot_captured or self.postponed)
        )

    def _invalidate_staged_snapshot(self, *_args) -> None:
        if (
            not self.snapshot_captured
            or self._capture_active
            or not hasattr(self, "snapshot_status")
        ):
            return
        self.snapshot_captured = False
        self.staged_snapshot = None
        self.snapshot_status.setText(
            _profile_text("La ruta de Reference cambió. Vuelva a capturar el snapshot inicial.")
        )
        self.snapshot_button.setText(_profile_text("Tomar snapshot inicial"))
        self._update_scope_gate()

    def _postpone_scope(self) -> None:
        if self._capture_active:
            return
        self.postponed = True
        self.snapshot_captured = False
        self.staged_snapshot = None
        self.snapshot_status.setText(
            _profile_text("Reference pendiente de inicialización. Podrá capturar y "
            "revisar su ámbito más adelante mediante una acción explícita.")
        )
        self.snapshot_button.setText(_profile_text("Tomar snapshot inicial"))
        self._update_scope_gate()

    def _start_snapshot_capture(self) -> None:
        if self._capture_active or self.snapshot_capture is None:
            return
        if self._capture_thread is not None:
            self._capture_thread.wait(1000)
        configured = self.configured_source()
        if configured is None or not configured.root:
            QMessageBox.warning(
                self,
                _profile_text("Datos incompletos"),
                _profile_text("Indique una ruta de Reference válida antes de capturar."),
            )
            return
        self._capture_active = True
        self.root.setEnabled(False)
        self.kind.setEnabled(False)
        self.postponed = False
        self.snapshot_captured = False
        self.staged_snapshot = None
        self.snapshot_progress.setVisible(True)
        self.snapshot_status.setText(_profile_text("Capturando snapshot inicial…"))
        self.snapshot_button.setText(_profile_text("Capturando snapshot…"))
        self.snapshot_button.setEnabled(False)
        self.postpone_button.setEnabled(False)
        self._update_scope_gate()
        thread = QThread(self)
        worker = SnapshotCaptureWorker(
            lambda cancellation: self.snapshot_capture(
                configured.root,
                self._staged_source_id,
                cancellation,
            )
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        thread.finished.connect(self._on_capture_thread_finished)
        worker.finished.connect(self._on_snapshot_capture_finished)
        worker.failed.connect(self._on_snapshot_capture_failed)
        worker.capture_cancelled.connect(self._on_snapshot_capture_cancelled)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.capture_cancelled.connect(thread.quit)
        self._capture_thread = thread
        self._capture_worker = worker
        thread.start()

    def _on_snapshot_capture_finished(self, snapshot) -> None:
        self.snapshot_captured = True
        self.staged_snapshot = snapshot
        self.snapshot_progress.setVisible(False)
        self.snapshot_status.setText(
            _profile_text("Snapshot capturado y validado. Al guardar, la Reference se "
            "persistirá con su ámbito inicial.")
        )
        self.snapshot_button.setText(_profile_text("Tomar de nuevo"))
        self.snapshot_button.setEnabled(True)
        self.postpone_button.setEnabled(True)
        self.root.setEnabled(True)
        self.kind.setEnabled(True)
        self._update_scope_gate()

    def _on_snapshot_capture_failed(self, message: str) -> None:
        self.snapshot_progress.setVisible(False)
        self.snapshot_status.setText(
            f"No se pudo capturar el snapshot: {message}. Puede reintentarlo."
        )
        self.snapshot_button.setText(_profile_text("Reintentar snapshot"))
        self.snapshot_button.setEnabled(True)
        self.postpone_button.setEnabled(True)
        self.root.setEnabled(True)
        self.kind.setEnabled(True)
        self._update_scope_gate()

    def _on_snapshot_capture_cancelled(self) -> None:
        self.snapshot_progress.setVisible(False)
        self.snapshot_status.setText(
            _profile_text("Captura cancelada; la Reference no se guardó como inicializada.")
        )
        self.snapshot_button.setText(_profile_text("Tomar snapshot inicial"))
        self.snapshot_button.setEnabled(self.snapshot_capture is not None)
        self.postpone_button.setEnabled(True)
        self.root.setEnabled(True)
        self.kind.setEnabled(True)
        self._update_scope_gate()

    def _on_capture_thread_finished(self) -> None:
        self._capture_active = False
        self._update_scope_gate()

    def _clear_capture_thread(self) -> None:
        self._capture_thread = None
        self._capture_worker = None

    def _cancel_capture(self) -> None:
        if self._capture_worker is not None:
            self._capture_worker.cancel()
        self._capture_active = False

    def _stop_capture_thread(self) -> None:
        thread = self._capture_thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(2000)

    def accept(self) -> None:
        if self._capture_active:
            return
        super().accept()

    def reject(self) -> None:
        self._cancel_capture()
        self._stop_capture_thread()
        super().reject()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cancel_capture()
        self._stop_capture_thread()
        super().closeEvent(event)

    def configured_source(self) -> Source | None:
        name = self.name.text().strip()
        if not name:
            return None
        existing = self.source
        root_text = self.root.text().strip()
        if self.kind.currentData() == "reference_directory" and not root_text:
            return None
        if self.alternative_destination.isChecked() and not self.sync_path.text().strip():
            return None
        root = os.path.abspath(os.path.expanduser(root_text)) if root_text else ""
        if self.alternative_destination.isChecked():
            sync_destination = os.path.abspath(
                os.path.expanduser(self.sync_path.text().strip())
            )
        elif existing is None:
            sync_destination = root if self.sync_enabled.isChecked() else ""
        elif self._initial_alternative:
            sync_destination = root
        elif existing.sync_destination and (
            os.path.normcase(
                os.path.abspath(os.path.expanduser(existing.sync_destination))
            )
            == os.path.normcase(os.path.abspath(os.path.expanduser(existing.root)))
        ):
            sync_destination = root
        elif self.sync_enabled.isChecked() and not existing.sync_destination:
            sync_destination = root
        else:
            sync_destination = existing.sync_destination
        patterns = [value.strip() for value in self.patterns.text().split(",") if value.strip()]
        config = dict(existing.config) if existing else {}
        if self.kind.currentData() == "rules":
            config["patterns"] = patterns
            config["exclusive"] = self.exclusive.isChecked()
        if existing is not None:
            source_id = existing.id
        else:
            try:
                source_id = self._ensure_source_id()
            except ProfileError as exc:
                show_warning(self, _profile_text("No se pudo generar el identificador"), exc)
                return None
        return Source(
            id=source_id,
            name=name,
            kind=self.kind.currentData(),
            root=root,
            enabled=existing.enabled if existing else True,
            order=existing.order if existing else 0,
            acts_as_recognizer=self.recognizer.isChecked(),
            acts_as_destination=self.destination.isChecked(),
            sync_destination=sync_destination,
            sync_enabled=self.sync_enabled.isChecked(),
            destination_source_id=self.destination_source.currentData() or "",
            config=config,
        )


