"""Diálogo de previsualización de migración de exclusiones."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace

from PySide6.QtCore import (
    QAbstractTableModel,
    QCoreApplication,
    QEvent,
    QModelIndex,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.error_presentation import error_detail, error_message
from gipler.exclusion_preview import (
    ExclusionPreviewRequest,
    ExclusionPreviewResult,
    PreviewValidity,
    revalidate_exclusion_preview,
)
from gipler.gui.identity import apply_window_icon
from gipler.gui.workers.exclusion_preview_worker import ExclusionPreviewWorker
from gipler.ignore import PatternsError, validate_pattern
from gipler.profile import (
    ExclusionMigrationRecord,
    ExclusionMigrationSnapshot,
    Profile,
    ProfileConfigurationHashes,
    ProfileError,
    capture_profile_configuration_hashes,
    list_exclusion_migration_snapshots,
    load_exclusion_migration_record,
    load_exclusion_migration_snapshot,
    load_profile,
    migrate_profile_exclusions,
    rollback_profile_exclusions,
)


STATE_IDLE = "sin_analizar"
STATE_ANALYZING = "analizando"
STATE_READY = "disponible"
STATE_EMPTY = "inventario_vacio"
STATE_INVALID = "patrones_invalidos"
STATE_STALE = "obsoleta"
STATE_ERROR = "error"
STATE_CANCELLED = "cancelada"
STATE_REVALIDATING = "revalidando"
STATE_CONFIRMING = "confirmacion_pendiente"
STATE_MIGRATING = "migrando"
STATE_VERIFYING = "verificando"
STATE_MIGRATED = "migracion_completada"
STATE_MIGRATION_FAILED = "migracion_fallida"
STATE_RECOVERY_AVAILABLE = "recuperacion_disponible"
STATE_ROLLING_BACK = "rollback_en_curso"
STATE_ROLLED_BACK = "rollback_completado"
STATE_ROLLBACK_FAILED = "error_rollback"
STATE_UNCERTAIN = "estado_incierto"

RECOVERY_RECOVERABLE = "recuperable"
RECOVERY_PROFILE_CHANGED = "perfil_modificado"
RECOVERY_INVALID_SNAPSHOT = "snapshot_invalido"
RECOVERY_MISSING_METADATA = "metadatos_ausentes"
RECOVERY_INCOMPATIBLE_METADATA = "metadatos_incompatibles"
RECOVERY_UNVERIFIABLE = "estado_no_verificable"
RECOVERY_SUPERSEDED = "migracion_anterior_superada"


def _admin_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Admin", source, None, n)


@dataclass(frozen=True)
class RecoveryOption:
    snapshot: ExclusionMigrationSnapshot | None
    record: ExclusionMigrationRecord | None
    status: str
    detail: str = ""
    snapshot_id: str = ""

    @property
    def recoverable(self) -> bool:
        return self.status == RECOVERY_RECOVERABLE


class _TableModel(QAbstractTableModel):
    def __init__(self, headers: tuple[str, ...], rows=(), parent=None):
        super().__init__(parent)
        self.headers = tuple(headers)
        self.rows: list[tuple[str, ...]] = list(rows)

    def set_rows(self, rows) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.headers)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        if index.column() >= len(row):
            return None
        value = row[index.column()]
        if role in (
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.ToolTipRole,
        ):
            return str(value)
        if role == Qt.ItemDataRole.UserRole:
            return row
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if (
            role == Qt.ItemDataRole.DisplayRole
            and orientation == Qt.Orientation.Horizontal
            and 0 <= section < len(self.headers)
        ):
            return self.headers[section]
        return None


class ExclusionMigrationDialog(QDialog):
    profile_changed = Signal(str)

    def __init__(self, profile: Profile, parent=None, *, root: str | None = None):
        super().__init__(parent)
        self.profile = profile
        self.root = root
        self.result: ExclusionPreviewResult | None = None
        self._original_patterns = (
            tuple(profile.exclusions)
            if isinstance(profile.exclusions, list)
            else ()
        )
        self._proposed_patterns = list(self._original_patterns)
        self._baseline_hashes = None
        try:
            self._baseline_hashes = capture_profile_configuration_hashes(
                profile.id, root, recover=False
            )
        except ProfileError:
            self._baseline_hashes = None
        self._result_patterns: tuple[str, ...] = ()
        self._invalid_pattern_indices: list[int] = []
        self._pending_reanalysis = False
        self._operation_in_progress = False
        self._available_snapshot: ExclusionMigrationSnapshot | None = None
        self._post_migration_hashes: ProfileConfigurationHashes | None = None
        self._pre_migration_state = None
        self._migrated_state = None
        self._recovery_options: list[RecoveryOption] = []
        self._selected_migration_id: str | None = None
        self._recovery_blocked = False
        self._recovery_blocked_message = ""
        self.state = STATE_IDLE
        self.error_code = ""
        self.error_message = ""
        self._thread = None
        self._worker = None
        self._generation = 0
        self._worker_generation = 0
        self._thread_generation = 0
        self._active_request_id: str | None = None
        self._has_analyzed = False
        self._closing = False
        self._terminal = False
        self._cancel_pending = False
        self.setWindowTitle(_admin_text("Previsualización de migración de exclusiones"))
        apply_window_icon(self)
        self.setMinimumSize(900, 660)
        self._build_ui()
        self._apply_profile_info()
        self._refresh_recovery_options()
        self._clear_result_visuals()
        self._set_state(STATE_IDLE)

    @property
    def original_patterns(self) -> tuple[str, ...]:
        return tuple(self._original_patterns)

    @property
    def proposed_patterns(self) -> tuple[str, ...]:
        return tuple(self._proposed_patterns)

    # -- construcción ---------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        title = QLabel(_admin_text("Migración de exclusiones"))
        title.setObjectName("workspaceStepTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            _admin_text("Previsualización de solo lectura. La migración se habilitará "
            "en una etapa posterior.")
        )
        subtitle.setObjectName("workspaceStepSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        info = QFrame()
        info.setObjectName("inicioContext")
        info.setFrameShape(QFrame.Shape.NoFrame)
        info_layout = QGridLayout(info)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setHorizontalSpacing(14)
        info_layout.setVerticalSpacing(6)
        self.profile_name_label = self._info_value(info_layout, 0, "Perfil")
        self.profile_schema_label = self._info_value(info_layout, 0, "Schema", 2)
        self.current_semantics_label = self._info_value(
            info_layout, 1, "Semántica"
        )
        self.patterns_count_label = self._info_value(
            info_layout, 1, "Patrones", 2
        )
        self.workspace_label = self._info_value(
            info_layout, 2, "Workspace", 0, 3
        )
        self.workspace_label.setWordWrap(True)
        info_layout.setColumnStretch(1, 1)
        info_layout.setColumnStretch(3, 1)
        layout.addWidget(info)

        summary = QFrame()
        summary.setObjectName("inicioContext")
        summary.setFrameShape(QFrame.Shape.NoFrame)
        summary_layout = QGridLayout(summary)
        summary_layout.setContentsMargins(12, 10, 12, 10)
        summary_layout.setHorizontalSpacing(18)
        summary_layout.setVerticalSpacing(4)
        self.new_exclusions_label = QLabel(_admin_text("Nuevas exclusiones: 0"))
        self.new_inclusions_label = QLabel(_admin_text("Nuevas inclusiones: 0"))
        self.invalid_patterns_label = QLabel(_admin_text("Patrones inválidos: 0"))
        self.ambiguous_patterns_label = QLabel(_admin_text("Patrones ambiguos: 0"))
        for column, label in enumerate(
            (
                self.new_exclusions_label,
                self.new_inclusions_label,
                self.invalid_patterns_label,
                self.ambiguous_patterns_label,
            )
        ):
            label.setObjectName("workspaceSummary")
            summary_layout.addWidget(label, 0, column)
            summary_layout.setColumnStretch(column, 1)
        layout.addWidget(summary)

        status_row = QHBoxLayout()
        status_row.setSpacing(10)
        self.status_label = QLabel(_admin_text("Sin analizar."))
        self.status_label.setObjectName("workspaceSummary")
        self.status_label.setWordWrap(True)
        status_row.addWidget(self.status_label, 1)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.progress_bar.setMinimumWidth(260)
        status_row.addWidget(self.progress_bar)
        layout.addLayout(status_row)

        self.warnings_label = QLabel()
        self.warnings_label.setObjectName("contextLabel")
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setVisible(False)
        layout.addWidget(self.warnings_label)

        recovery_row = QHBoxLayout()
        recovery_row.setSpacing(8)
        recovery_label = QLabel(_admin_text("Recuperación:"))
        recovery_label.setObjectName("contextLabel")
        self.recovery_combo = QComboBox()
        self.recovery_combo.setMinimumWidth(360)
        self.recovery_combo.currentIndexChanged.connect(
            self._on_recovery_selection_changed
        )
        self.recovery_status_label = QLabel()
        self.recovery_status_label.setObjectName("workspaceSummary")
        self.recovery_status_label.setWordWrap(True)
        recovery_row.addWidget(recovery_label)
        recovery_row.addWidget(self.recovery_combo, 1)
        layout.addLayout(recovery_row)
        layout.addWidget(self.recovery_status_label)

        self.tabs = QTabWidget()
        self.new_exclusions_table, self.new_exclusions_model = self._table(
            ("Ruta",), "Nuevas exclusiones"
        )
        self.new_inclusions_table, self.new_inclusions_model = self._table(
            ("Ruta",), "Nuevas inclusiones"
        )
        self.invalid_patterns_table, self.invalid_patterns_model = self._table(
            ("Patrón", "Motivo"), "Patrones inválidos"
        )
        self.ambiguous_patterns_table, self.ambiguous_patterns_model = self._table(
            ("Patrón",), "Patrones ambiguos"
        )
        invalid_tab = QWidget()
        invalid_layout = QVBoxLayout(invalid_tab)
        invalid_layout.setContentsMargins(0, 8, 0, 0)
        invalid_layout.setSpacing(8)
        self.invalid_edit_status_label = QLabel(
            _admin_text("La previsualización aún no se ha ejecutado.")
        )
        self.invalid_edit_status_label.setObjectName("workspaceSummary")
        self.invalid_edit_status_label.setWordWrap(True)
        invalid_layout.addWidget(self.invalid_edit_status_label)
        invalid_layout.addWidget(self.invalid_patterns_table, 1)
        edit_row = QHBoxLayout()
        edit_row.setSpacing(8)
        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText(
            _admin_text("Seleccione un patrón inválido para editarlo")
        )
        self.pattern_edit.setEnabled(False)
        self.apply_pattern_button = QPushButton(_admin_text("Guardar patrón"))
        self.apply_pattern_button.setEnabled(False)
        self.delete_pattern_button = QPushButton(_admin_text("Eliminar patrón…"))
        self.delete_pattern_button.setEnabled(False)
        edit_row.addWidget(self.pattern_edit, 1)
        edit_row.addWidget(self.apply_pattern_button)
        edit_row.addWidget(self.delete_pattern_button)
        invalid_layout.addLayout(edit_row)
        self.pattern_edit_error = QLabel()
        self.pattern_edit_error.setObjectName("workspaceError")
        self.pattern_edit_error.setWordWrap(True)
        self.pattern_edit_error.setVisible(False)
        invalid_layout.addWidget(self.pattern_edit_error)
        self.pattern_edit.returnPressed.connect(self._apply_pattern_edit)
        self.pattern_edit.textChanged.connect(self._pattern_text_changed)
        self.apply_pattern_button.clicked.connect(self._apply_pattern_edit)
        self.delete_pattern_button.clicked.connect(
            self._delete_selected_invalid_pattern
        )
        self.invalid_patterns_table.selectionModel().selectionChanged.connect(
            lambda _selected, _deselected: self._invalid_selection_changed()
        )
        self.tabs.addTab(self.new_exclusions_table, _admin_text("Nuevas exclusiones (0)"))
        self.tabs.addTab(self.new_inclusions_table, _admin_text("Nuevas inclusiones (0)"))
        self.tabs.addTab(invalid_tab, _admin_text("Patrones inválidos (0)"))
        self.tabs.addTab(self.ambiguous_patterns_table, _admin_text("Patrones ambiguos (0)"))
        layout.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.analyze_button = QPushButton(_admin_text("Analizar"))
        self.reanalyze_button = self.analyze_button
        self.analyze_button.setDefault(True)
        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.setEnabled(False)
        self.migrate_button = QPushButton(_admin_text("Migrar"))
        self.migrate_button.setEnabled(False)
        self.migrate_button.setToolTip(
            _admin_text("Aplicar la configuración propuesta y cambiar a semántica por componentes.")
        )
        self.rollback_button = QPushButton(_admin_text("Revertir migración…"))
        self.rollback_button.setEnabled(False)
        self.rollback_button.setToolTip(
            _admin_text("Restaurar el snapshot anterior validado de esta migración.")
        )
        self.close_button = QPushButton("Cerrar")
        self.analyze_button.clicked.connect(self.start_analysis)
        self.cancel_button.clicked.connect(self.cancel_analysis)
        self.migrate_button.clicked.connect(self.confirm_migration)
        self.rollback_button.clicked.connect(self.rollback_migration)
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.analyze_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)
        buttons.addWidget(self.rollback_button)
        buttons.addWidget(self.migrate_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self._refresh_colors()

    def _info_value(
        self,
        layout: QGridLayout,
        row: int,
        title: str,
        column: int = 0,
        column_span: int = 1,
    ) -> QLabel:
        label = QLabel(title)
        label.setObjectName("contextLabel")
        value = QLabel()
        value.setObjectName("workspaceSummary")
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label, row, column)
        layout.addWidget(value, row, column + 1, 1, column_span)
        return value

    def _table(self, headers: tuple[str, ...], name: str):
        table = QTableView()
        table.setAccessibleName(name)
        table.setModel(_TableModel(headers, parent=table))
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setVisible(True)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda position, current=table: self._table_menu(current, position)
        )
        return table, table.model()

    # -- estilo y estado -------------------------------------------------
    def _refresh_colors(self) -> None:
        from gipler.gui.theme import load_preference, semantic

        if not hasattr(self, "new_exclusions_label"):
            return
        theme = load_preference()
        self.new_exclusions_label.setStyleSheet(
            f"color: {semantic(theme, 'new_in_dev')};"
        )
        self.new_inclusions_label.setStyleSheet(
            f"color: {semantic(theme, 'modified_in_dev')};"
        )
        self.invalid_patterns_label.setStyleSheet("color: #C0504D;")
        self.ambiguous_patterns_label.setStyleSheet(
            f"color: {semantic(theme, 'ambiguous')};"
        )
        self._refresh_status_style()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._refresh_colors()

    def _refresh_status_style(self) -> None:
        if not hasattr(self, "status_label"):
            return
        from gipler.gui.theme import load_preference, semantic

        error_states = (
            STATE_ERROR,
            STATE_INVALID,
            STATE_MIGRATION_FAILED,
            STATE_ROLLBACK_FAILED,
            STATE_UNCERTAIN,
        )
        success_states = (STATE_MIGRATED, STATE_ROLLED_BACK)
        if self.state in error_states:
            self.status_label.setStyleSheet("color: #C0504D;")
        elif self.state in success_states:
            self.status_label.setStyleSheet(
                f"color: {semantic(load_preference(), 'new_in_dev')};"
            )
        else:
            self.status_label.setStyleSheet("")

    def _apply_profile_info(self) -> None:
        self.profile_name_label.setText(self.profile.name)
        self.profile_schema_label.setText(str(self.profile.profile_schema))
        current = self._semantics_text(self.profile.exclusion_semantics)
        target = self._semantics_text(2)
        self.current_semantics_label.setText(f"{current} → {target}")
        count = len(self._proposed_patterns)
        self.patterns_count_label.setText(str(count))
        self.patterns_count_label.setToolTip(
            _admin_text("Patrones de la configuración propuesta en memoria.")
        )
        self.workspace_label.setText(self.profile.work_dir)

    @staticmethod
    def _semantics_text(value: int) -> str:
        return (
            "1 (heredada)"
            if value == 1
            else "2 (por componentes)" if value == 2 else str(value)
        )

    def _set_summary(self, result: ExclusionPreviewResult | None = None) -> None:
        self.new_exclusions_label.setText(
            _admin_text("Nuevas exclusiones: %1").replace(
                "%1", str(result.newly_excluded_count if result else 0)
            )
        )
        self.new_inclusions_label.setText(
            _admin_text("Nuevas inclusiones: %1").replace(
                "%1", str(result.newly_included_count if result else 0)
            )
        )
        self.invalid_patterns_label.setText(
            _admin_text("Patrones inválidos: %1").replace(
                "%1", str(len(result.invalid_patterns) if result else 0)
            )
        )
        self.ambiguous_patterns_label.setText(
            _admin_text("Patrones ambiguos: %1").replace(
                "%1", str(len(result.ambiguous_patterns) if result else 0)
            )
        )

    def _clear_result_visuals(self) -> None:
        self.result = None
        self._result_patterns = ()
        self._invalid_pattern_indices = []
        self._set_summary(None)
        self.new_exclusions_model.set_rows(())
        self.new_inclusions_model.set_rows(())
        self.invalid_patterns_model.set_rows(())
        self.ambiguous_patterns_model.set_rows(())
        if hasattr(self, "invalid_patterns_table"):
            self.invalid_patterns_table.clearSelection()
            self.invalid_patterns_table.setCurrentIndex(QModelIndex())
        if hasattr(self, "pattern_edit"):
            self.pattern_edit.clear()
            self.pattern_edit.setEnabled(False)
            self.apply_pattern_button.setEnabled(False)
            self.delete_pattern_button.setEnabled(False)
            self.pattern_edit_error.clear()
            self.pattern_edit_error.setVisible(False)
        for index, title in enumerate(
            (
                "Nuevas exclusiones (%1)",
                "Nuevas inclusiones (%1)",
                "Patrones inválidos (%1)",
                "Patrones ambiguos (%1)",
            )
        ):
            self.tabs.setTabText(index, _admin_text(title).replace("%1", "0"))
        self.warnings_label.clear()
        self.warnings_label.setVisible(False)
        if hasattr(self, "invalid_edit_status_label"):
            self._update_invalid_controls()

    def _populate_result(self, result: ExclusionPreviewResult) -> None:
        self.result = result
        self._result_patterns = tuple(result.patterns)
        self._invalid_pattern_indices = self._invalid_indices_for_result(result)
        self._set_summary(result)
        exclusions = tuple((path,) for path in result.newly_excluded)
        inclusions = tuple((path,) for path in result.newly_included)
        invalid = tuple(
            (pattern, reason) for pattern, reason in result.invalid_patterns
        )
        ambiguous = tuple((pattern,) for pattern in result.ambiguous_patterns)
        self.new_exclusions_model.set_rows(exclusions)
        self.new_inclusions_model.set_rows(inclusions)
        self.invalid_patterns_model.set_rows(invalid)
        self.ambiguous_patterns_model.set_rows(ambiguous)
        self.invalid_patterns_table.clearSelection()
        self.invalid_patterns_table.setCurrentIndex(QModelIndex())
        self.tabs.setTabText(
            0, _admin_text("Nuevas exclusiones (%1)").replace(
                "%1", str(len(exclusions))
            )
        )
        self.tabs.setTabText(
            1, _admin_text("Nuevas inclusiones (%1)").replace(
                "%1", str(len(inclusions))
            )
        )
        self.tabs.setTabText(
            2, _admin_text("Patrones inválidos (%1)").replace(
                "%1", str(len(invalid))
            )
        )
        self.tabs.setTabText(
            3, _admin_text("Patrones ambiguos (%1)").replace(
                "%1", str(len(ambiguous))
            )
        )
        warnings = list(result.warnings)
        self.warnings_label.setText("\n".join(warnings))
        self.warnings_label.setVisible(bool(warnings))
        self.pattern_edit.clear()
        self.pattern_edit.setEnabled(False)
        self.apply_pattern_button.setEnabled(False)
        self.delete_pattern_button.setEnabled(False)
        self.pattern_edit_error.clear()
        self.pattern_edit_error.setVisible(False)
        self._update_invalid_controls()

    @staticmethod
    def _invalid_indices_for_result(
        result: ExclusionPreviewResult,
    ) -> list[int]:
        indices: list[int] = []
        cursor = 0
        patterns = tuple(result.patterns)
        for pattern, _reason in result.invalid_patterns:
            found = None
            for index in range(cursor, len(patterns)):
                if patterns[index] == pattern:
                    found = index
                    break
            if found is None:
                continue
            indices.append(found)
            cursor = found + 1
        return indices

    def _editing_allowed(self) -> bool:
        return bool(
            self.state in (STATE_READY, STATE_EMPTY, STATE_INVALID)
            and self.result is not None
            and self.invalid_patterns_model.rowCount() > 0
        )

    def _update_invalid_controls(self) -> None:
        if not hasattr(self, "invalid_edit_status_label"):
            return
        invalid_count = self.invalid_patterns_model.rowCount()
        if self.state == STATE_ANALYZING:
            text = "Recalculando con la configuración propuesta en memoria…"
        elif self.state in (STATE_MIGRATED, STATE_RECOVERY_AVAILABLE):
            text = (
                "Migración completada; no hay patrones inválidos pendientes."
            )
        elif self.state == STATE_ROLLED_BACK:
            text = (
                "Rollback completado; la configuración anterior fue restaurada."
            )
        elif self.state == STATE_MIGRATION_FAILED:
            text = (
                "La migración falló; revise el estado antes de continuar."
            )
        elif self.state == STATE_UNCERTAIN:
            text = (
                "Estado incierto; se requiere intervención antes de continuar."
            )
        elif self.state == STATE_STALE:
            text = "La previsualización está obsoleta; vuelva a analizar."
        elif self.state == STATE_ERROR:
            text = "La previsualización falló; no hay patrones editables."
        elif self.state == STATE_CANCELLED:
            text = "Previsualización cancelada; no hay patrones editables."
        elif self.result is None:
            text = "La previsualización aún no se ha ejecutado."
        elif invalid_count:
            text = (
                "Seleccione un patrón inválido para editarlo o eliminarlo. "
                "Los cambios se aplican sólo a la configuración propuesta."
            )
        else:
            text = "La configuración propuesta no contiene patrones inválidos."
        self.invalid_edit_status_label.setText(text)
        enabled = self._editing_allowed()
        if not enabled:
            self.pattern_edit.setEnabled(False)
            self.apply_pattern_button.setEnabled(False)
            self.delete_pattern_button.setEnabled(False)
        else:
            current = self._selected_invalid_row()
            self.pattern_edit.setEnabled(current >= 0)
            self.apply_pattern_button.setEnabled(current >= 0)
            self.delete_pattern_button.setEnabled(current >= 0)

    def _selected_invalid_row(self) -> int:
        index = self.invalid_patterns_table.currentIndex()
        return index.row() if index.isValid() else -1

    def _invalid_selection_changed(self) -> None:
        row = self._selected_invalid_row()
        if (
            not self._editing_allowed()
            or row < 0
            or row >= self.invalid_patterns_model.rowCount()
        ):
            self.pattern_edit.clear()
            self.pattern_edit.setEnabled(False)
            self.apply_pattern_button.setEnabled(False)
            self.delete_pattern_button.setEnabled(False)
            return
        pattern = self.invalid_patterns_model.data(
            self.invalid_patterns_model.index(row, 0)
        )
        self.pattern_edit.setText(str(pattern or ""))
        self.pattern_edit.setEnabled(True)
        self.apply_pattern_button.setEnabled(True)
        self.delete_pattern_button.setEnabled(True)
        self.pattern_edit_error.clear()
        self.pattern_edit_error.setVisible(False)

    def _pattern_text_changed(self, _text: str) -> None:
        row = self._selected_invalid_row()
        self.apply_pattern_button.setEnabled(
            row >= 0
            and self._editing_allowed()
            and bool(self.pattern_edit.text())
        )
        if self.pattern_edit_error.isVisible():
            self.pattern_edit_error.clear()
            self.pattern_edit_error.setVisible(False)

    def _selected_proposed_index(self) -> int | None:
        row = self._selected_invalid_row()
        if row < 0 or row >= len(self._invalid_pattern_indices):
            return None
        index = self._invalid_pattern_indices[row]
        if 0 <= index < len(self._proposed_patterns):
            return index
        return None

    def _apply_pattern_edit(self) -> None:
        if not self._editing_allowed():
            return
        index = self._selected_proposed_index()
        if index is None:
            return
        text = self.pattern_edit.text()
        try:
            validate_pattern(
                text,
                semantics=self.profile.exclusion_semantics,
            )
        except PatternsError as exc:
            self.pattern_edit_error.setText(error_message(exc))
            self.pattern_edit_error.setToolTip(error_detail(exc))
            self.pattern_edit_error.setVisible(True)
            return
        if text == self._proposed_patterns[index]:
            return
        self._proposed_patterns[index] = text
        self._apply_profile_info()
        self.pattern_edit_error.clear()
        self.pattern_edit_error.setVisible(False)
        self.start_analysis()

    def _delete_selected_invalid_pattern(self) -> None:
        if not self._editing_allowed():
            return
        index = self._selected_proposed_index()
        if index is None:
            return
        pattern = self._proposed_patterns[index]
        answer = QMessageBox.question(
            self,
            _admin_text("Eliminar patrón propuesto"),
            "¿Eliminar este patrón de la configuración propuesta?\n\n"
            f"{pattern}\n\n"
            "El perfil persistido no se modificará.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        del self._proposed_patterns[index]
        self._apply_profile_info()
        self.start_analysis()

    @property
    def recovery_options(self) -> tuple[RecoveryOption, ...]:
        return tuple(self._recovery_options)

    @staticmethod
    def _recovery_status_text(status: str) -> str:
        return {
            RECOVERY_RECOVERABLE: "Recuperable",
            RECOVERY_PROFILE_CHANGED: "Perfil modificado posteriormente",
            RECOVERY_INVALID_SNAPSHOT: "Snapshot inválido",
            RECOVERY_MISSING_METADATA: "Metadatos ausentes",
            RECOVERY_INCOMPATIBLE_METADATA: "Metadatos incompatibles",
            RECOVERY_UNVERIFIABLE: "Estado no verificable",
            RECOVERY_SUPERSEDED: "Migración anterior superada",
        }.get(status, status)

    @staticmethod
    def _recovery_sort_key(option: RecoveryOption) -> str:
        if option.record is not None:
            return option.record.created
        if option.snapshot is not None:
            return option.snapshot.created
        return ""

    def _recovery_option_label(self, option: RecoveryOption) -> str:
        status = self._recovery_status_text(option.status)
        snapshot_id = option.snapshot_id or (
            option.snapshot.snapshot_id
            if option.snapshot is not None
            else ""
        )
        if option.record is not None:
            return (
                f"{status} · {option.record.created} · "
                f"mig {option.record.migration_id[:8]} · "
                f"snap {snapshot_id[:8]}"
            )
        if option.snapshot is None:
            return f"{status} · {snapshot_id[:12]}" if snapshot_id else status
        return f"{status} · {option.snapshot.created} · {snapshot_id[:12]}"

    def _discover_recovery_options(self) -> list[RecoveryOption]:
        report: list[tuple[str, str]] = []
        try:
            snapshots = list_exclusion_migration_snapshots(
                self.profile.id, self.root, report=report
            )
        except ProfileError as exc:
            return [
                RecoveryOption(
                    None, None, RECOVERY_UNVERIFIABLE, str(exc)
                )
            ]
        try:
            current_hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
            hash_error = ""
        except ProfileError as exc:
            current_hashes = None
            hash_error = str(exc)
        options: list[RecoveryOption] = []
        for snapshot in snapshots:
            try:
                record = load_exclusion_migration_record(
                    self.profile.id, snapshot.snapshot_id, self.root
                )
            except ProfileError as exc:
                options.append(
                    RecoveryOption(
                        snapshot,
                        None,
                        RECOVERY_INCOMPATIBLE_METADATA,
                        str(exc),
                    )
                )
                continue
            if record is None:
                options.append(
                    RecoveryOption(
                        snapshot,
                        None,
                        RECOVERY_MISSING_METADATA,
                        "El snapshot no tiene metadatos posteriores a la migración.",
                    )
                )
            elif current_hashes is None:
                options.append(
                    RecoveryOption(
                        snapshot,
                        record,
                        RECOVERY_UNVERIFIABLE,
                        hash_error,
                    )
                )
            elif current_hashes != record.post_hashes:
                options.append(
                    RecoveryOption(
                        snapshot,
                        record,
                        RECOVERY_PROFILE_CHANGED,
                        "Los hashes actuales no coinciden con el estado posterior a la migración.",
                    )
                )
            else:
                options.append(
                    RecoveryOption(
                        snapshot,
                        record,
                        RECOVERY_RECOVERABLE,
                    )
                )
        for snapshot_id, error in report:
            options.append(
                RecoveryOption(
                    None,
                    None,
                    RECOVERY_INVALID_SNAPSHOT,
                    f"{snapshot_id}: {error}",
                    snapshot_id=snapshot_id,
                )
            )
        options.sort(key=self._recovery_sort_key, reverse=True)
        recoverable = [
            option for option in options if option.recoverable
        ]
        recoverable.sort(key=self._recovery_sort_key, reverse=True)
        if len(recoverable) > 1:
            current_migration = recoverable[0].record.migration_id
            options = [
                option
                if (
                    not option.recoverable
                    or option.record.migration_id == current_migration
                )
                else replace(option, status=RECOVERY_SUPERSEDED)
                for option in options
            ]
        return options

    def _refresh_recovery_options(self, select_snapshot_id: str | None = None) -> None:
        previous_migration = self._selected_migration_id
        options = self._discover_recovery_options()
        self._recovery_options = options
        selected = 0
        if select_snapshot_id:
            for index, option in enumerate(options):
                if (
                    option.snapshot is not None
                    and option.snapshot.snapshot_id == select_snapshot_id
                ):
                    selected = index
                    break
            else:
                selected = 0
        elif previous_migration:
            for index, option in enumerate(options):
                if (
                    option.record is not None
                    and option.record.migration_id == previous_migration
                ):
                    selected = index
                    break
        else:
            for index, option in enumerate(options):
                if option.recoverable:
                    selected = index
                    break
        self.recovery_combo.blockSignals(True)
        self.recovery_combo.clear()
        if not options:
            self.recovery_combo.addItem(_admin_text("Sin snapshots disponibles"))
        else:
            for index, option in enumerate(options):
                self.recovery_combo.addItem(
                    self._recovery_option_label(option), index
                )
                option_snapshot_id = option.snapshot_id or (
                    option.snapshot.snapshot_id
                    if option.snapshot is not None
                    else ""
                )
                tooltip = (
                    f"Snapshot: {option_snapshot_id}\n"
                    if option_snapshot_id
                    else ""
                )
                if option.record is not None:
                    tooltip += (
                        f"Migración: {option.record.migration_id}\n"
                        f"Creado: {option.record.created}\n"
                    )
                tooltip += option.detail
                self.recovery_combo.setItemData(
                    index, tooltip, Qt.ItemDataRole.ToolTipRole
                )
            self.recovery_combo.setCurrentIndex(
                max(0, min(selected, len(options) - 1))
            )
        self.recovery_combo.blockSignals(False)
        self._on_recovery_selection_changed(
            self.recovery_combo.currentIndex()
        )

    def _on_recovery_selection_changed(self, index: int) -> None:
        if self._recovery_blocked:
            self._available_snapshot = None
            self._post_migration_hashes = None
            self._pre_migration_state = None
            self._migrated_state = None
            self._selected_migration_id = None
            self.recovery_status_label.setText(
                self._recovery_blocked_message
                or "Rollback no disponible: no existe un registro de "
                "recuperación verificable."
            )
            self._refresh_buttons()
            return
        if (
            index < 0
            or index >= len(self._recovery_options)
        ):
            self._available_snapshot = None
            self._post_migration_hashes = None
            self._pre_migration_state = None
            self._migrated_state = None
            self._selected_migration_id = None
            if hasattr(self, "recovery_status_label"):
                self.recovery_status_label.setText(
                    _admin_text("No hay recuperación verificable disponible.")
                )
            self._refresh_buttons()
            return
        option = self._recovery_options[index]
        if option.recoverable and option.record is not None:
            record = option.record
            self._available_snapshot = option.snapshot
            self._post_migration_hashes = record.post_hashes
            self._pre_migration_state = record.pre_state
            self._migrated_state = record.post_state
            self._selected_migration_id = record.migration_id
            self.recovery_status_label.setText(
                f"Recuperable: migración {record.migration_id[:12]} · "
                f"snapshot {record.snapshot_id[:12]} · {record.created}"
            )
        else:
            self._available_snapshot = None
            self._post_migration_hashes = None
            self._pre_migration_state = None
            self._migrated_state = None
            self._selected_migration_id = (
                option.record.migration_id
                if option.record is not None
                else None
            )
            text = self._recovery_status_text(option.status)
            if option.detail:
                text += f": {option.detail}"
            self.recovery_status_label.setText(text)
        self._refresh_buttons()

    def _latest_snapshot(self):
        try:
            snapshots = list_exclusion_migration_snapshots(
                self.profile.id, self.root
            )
        except ProfileError:
            return None
        return snapshots[-1] if snapshots else None

    @staticmethod
    def _matches_state(profile: Profile, state) -> bool:
        if state is None:
            return False
        schema, semantics, patterns = state
        return (
            profile.profile_schema == schema
            and profile.exclusion_semantics == semantics
            and tuple(profile.exclusions) == tuple(patterns)
        )

    @staticmethod
    def _state_text(state) -> str:
        if state is None:
            return "configuración del snapshot"
        schema, semantics, patterns = state
        return (
            f"schema {schema}, semántica {semantics}, "
            + _admin_text("%n patrón", len(patterns))
        )

    def _can_offer_migration(self) -> bool:
        result = self.result
        if self._operation_in_progress:
            return False
        if self._thread is not None and self._thread.isRunning():
            return False
        if self.state not in (STATE_READY, STATE_EMPTY):
            return False
        if result is None or not result.confirmable:
            return False
        if result.current_semantics != 1 or result.target_semantics != 2:
            return False
        if self.profile.exclusion_semantics != 1:
            return False
        if result.profile_id != self.profile.id:
            return False
        if tuple(self._proposed_patterns) != tuple(result.patterns):
            return False
        if (
            self._baseline_hashes is not None
            and result.configuration_hashes != self._baseline_hashes
        ):
            return False
        return True

    def _can_offer_rollback(self) -> bool:
        if self._recovery_blocked:
            return False
        if self._operation_in_progress:
            return False
        if self._thread is not None and self._thread.isRunning():
            return False
        if self.state in (STATE_UNCERTAIN, STATE_ROLLING_BACK):
            return False
        snapshot = self._available_snapshot
        return bool(
            self.profile.exclusion_semantics == 2
            and snapshot is not None
            and snapshot.profile_id == self.profile.id
            and self._post_migration_hashes is not None
        )

    def _migration_confirmation_text(self, result: ExclusionPreviewResult) -> str:
        warnings = "\n".join(result.warnings) if result.warnings else "(ninguna)"
        return (
            "¿Confirma la migración de exclusiones?\n\n"
            f"Perfil: {self.profile.name}\n"
            f"Semántica: {result.current_semantics} → {result.target_semantics}\n"
            f"Patrones propuestos: {len(result.patterns)}\n"
            f"Nuevas exclusiones: {result.newly_excluded_count}\n"
            f"Nuevas inclusiones: {result.newly_included_count}\n"
            f"Rutas analizadas: {result.inventory_path_count}\n"
            f"Advertencias: {warnings}\n\n"
            "Consecuencias:\n"
            "- se guardarán los patrones propuestos;\n"
            "- el perfil pasará a schema 2 y semántica por componentes;\n"
            "- se creará un snapshot para recuperar la configuración anterior;\n"
            "- no se modificarán archivos del workspace.\n\n"
            "La operación se ejecutará de forma transaccional."
        )

    def confirm_migration(self) -> None:
        if self._operation_in_progress:
            return
        if not self._can_offer_migration():
            if (
                self.result is not None
                and self.state in (STATE_READY, STATE_EMPTY)
                and tuple(self._proposed_patterns)
                != tuple(self.result.patterns)
            ):
                self.error_code = "stale_preview"
                self._set_state(STATE_STALE)
                self.status_label.setText(
                    _admin_text("No se migró: la configuración propuesta difiere de la "
                    "última previsualización.")
                )
            return
        result = self.result
        previous_state = self.state
        self._operation_in_progress = True
        try:
            self._set_state(STATE_REVALIDATING)
            QApplication.processEvents()
            try:
                revalidation = revalidate_exclusion_preview(
                    result,
                    profile=self.profile,
                    active_profile_id=self.profile.id,
                    root=self.root,
                    check_inventory=True,
                )
            except Exception as exc:
                self.error_code = "revalidation_error"
                self.error_message = str(exc)
                self._set_state(STATE_ERROR)
                return
            if not revalidation.valid:
                self.error_code = (
                    revalidation.error_code.value
                    if revalidation.error_code is not None
                    else "stale_preview"
                )
                self.error_message = revalidation.error_message
                state = (
                    STATE_ERROR
                    if revalidation.error_code is not None
                    else STATE_STALE
                )
                self._set_state(state)
                detail = (
                    ", ".join(revalidation.stale_reasons)
                    if revalidation.stale_reasons
                    else "la previsualización ya no es confirmable"
                )
                self.status_label.setText(
                    f"No se migró: {detail}."
                )
                return
            expected_hashes = (
                revalidation.configuration_hashes
                or result.configuration_hashes
            )
            if (
                tuple(self._proposed_patterns) != tuple(result.patterns)
                or result.current_semantics != 1
                or result.target_semantics != 2
                or self.profile.exclusion_semantics != 1
                or result.profile_id != self.profile.id
                or expected_hashes != result.configuration_hashes
                or (
                    self._baseline_hashes is not None
                    and expected_hashes != self._baseline_hashes
                )
            ):
                self.error_code = "stale_preview"
                self._set_state(STATE_STALE)
                self.status_label.setText(
                    _admin_text("No se migró: la configuración propuesta o el perfil "
                    "cambió desde la previsualización.")
                )
                return
            self._set_state(STATE_CONFIRMING)
            QApplication.processEvents()
            answer = QMessageBox.question(
                self,
                _admin_text("Confirmar migración de exclusiones"),
                self._migration_confirmation_text(result),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._operation_in_progress = False
                self._set_state(previous_state)
                self.status_label.setText(
                    _admin_text("Confirmación cancelada; no se modificó el perfil.")
                )
                return
            self._pre_migration_state = (
                result.profile_schema,
                result.current_semantics,
                tuple(result.original_patterns),
            )
            self._migrated_state = (2, 2, tuple(result.patterns))
            self._set_state(STATE_MIGRATING)
            QApplication.processEvents()
            try:
                migration = migrate_profile_exclusions(
                    self.profile.id,
                    expected_hashes=expected_hashes,
                    root=self.root,
                    target_patterns=list(result.patterns),
                )
            except Exception as exc:
                self._handle_migration_failure(exc, result)
                return
            self._set_state(STATE_VERIFYING)
            QApplication.processEvents()
            self._verify_migration_success(migration, result)
        finally:
            self._operation_in_progress = False
            self._refresh_buttons()

    def _verify_migration_success(self, migration, result) -> None:
        try:
            reloaded = load_profile(self.profile.id, self.root)
            hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
        except Exception as exc:
            self.error_code = "migration_uncertain"
            self.error_message = (
                "La migración fue solicitada pero no se pudo verificar el "
                f"estado persistido: {exc}"
            )
            self._set_state(STATE_UNCERTAIN)
            return
        target_state = (2, 2, tuple(result.patterns))
        if not self._matches_state(reloaded, target_state):
            self.error_code = "migration_uncertain"
            self.error_message = (
                "La migración terminó pero la configuración recargada no "
                "coincide con la operación confirmada."
            )
            self._set_state(STATE_UNCERTAIN)
            return
        snapshot = migration.snapshot or self._latest_snapshot()
        self._finish_migrated(reloaded, hashes, snapshot, result)

    def _handle_migration_failure(self, exc: Exception, result) -> None:
        self.error_message = str(exc)
        try:
            reloaded = load_profile(self.profile.id, self.root)
            hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
        except Exception as reload_exc:
            self.error_code = "migration_uncertain"
            self.error_message = (
                f"{exc}. Tampoco se pudo verificar el estado posterior: "
                f"{reload_exc}"
            )
            self._set_state(STATE_UNCERTAIN)
            return
        target_state = (2, 2, tuple(result.patterns))
        original_state = (
            result.profile_schema,
            result.current_semantics,
            tuple(result.original_patterns),
        )
        if self._matches_state(reloaded, target_state):
            snapshot = self._latest_snapshot()
            self._finish_migrated(reloaded, hashes, snapshot, result)
            if self._recovery_blocked:
                self.status_label.setText(
                    "Migración completada y verificada, pero no hay rollback "
                    "disponible porque no se pudo persistir el registro de "
                    f"recuperación. La API reportó: {exc}"
                )
            else:
                self.status_label.setText(
                    "La verificación confirma que la migración se completó, "
                    f"aunque la API reportó: {exc}"
                )
            return
        if hashes != result.configuration_hashes:
            self.error_code = "profile_changed"
            self._set_state(STATE_STALE)
            self.status_label.setText(
                "No se migró: el perfil cambió externamente durante la "
                f"operación. {exc}"
            )
            return
        if self._matches_state(reloaded, original_state):
            self.error_code = "migration_failed"
            self._set_state(STATE_MIGRATION_FAILED)
            self.status_label.setText(
                "Migración fallida; se verificó que el perfil conserva la "
                f"configuración anterior. {exc}"
            )
            return
        self.error_code = "migration_uncertain"
        self.error_message = (
            "No se pudo determinar si la migración se aplicó. "
            f"Error: {exc}"
        )
        self._set_state(STATE_UNCERTAIN)

    def _finish_migrated(self, reloaded, hashes, snapshot, result) -> None:
        self.profile = reloaded
        self._original_patterns = tuple(reloaded.exclusions)
        self._proposed_patterns = list(self._original_patterns)
        self._baseline_hashes = hashes
        self._has_analyzed = False
        record = None
        if snapshot is not None:
            try:
                record = load_exclusion_migration_record(
                    self.profile.id, snapshot.snapshot_id, self.root
                )
            except ProfileError:
                record = None
        if record is not None:
            self._recovery_blocked = False
            self._recovery_blocked_message = ""
            self._selected_migration_id = record.migration_id
            self._available_snapshot = snapshot
            self._post_migration_hashes = record.post_hashes
            self._pre_migration_state = record.pre_state
            self._migrated_state = record.post_state
        else:
            self._recovery_blocked = True
            self._recovery_blocked_message = (
                "Migración completada; rollback no disponible porque no se "
                "pudo persistir el registro de recuperación."
            )
            self._selected_migration_id = None
            self._available_snapshot = None
            self._post_migration_hashes = None
            self._pre_migration_state = None
            self._migrated_state = None
        self._clear_result_visuals()
        self._apply_profile_info()
        self._set_state(STATE_MIGRATED)
        if record is not None and snapshot is not None:
            self._refresh_recovery_options(select_snapshot_id=snapshot.snapshot_id)
        else:
            self._refresh_recovery_options()
            if self.recovery_combo.count():
                self.recovery_combo.setCurrentIndex(0)
            self._available_snapshot = None
            self._post_migration_hashes = None
            self._pre_migration_state = None
            self._migrated_state = None
            self._selected_migration_id = None
            self.recovery_status_label.setText(
                self._recovery_blocked_message
            )
            self._refresh_buttons()
        self.profile_changed.emit(self.profile.id)

    def _rollback_confirmation_text(self) -> str:
        snapshot = self._available_snapshot
        snapshot_id = snapshot.snapshot_id if snapshot is not None else ""
        created = snapshot.created if snapshot is not None else ""
        migration_id = self._selected_migration_id or "no persistida"
        return (
            "¿Confirma revertir la migración de exclusiones?\n\n"
            f"Perfil: {self.profile.name}\n"
            f"Migración: {migration_id}\n"
            f"Snapshot: {snapshot_id}\n"
            f"Creado: {created}\n"
            f"Configuración a restaurar: "
            f"{self._state_text(self._pre_migration_state)}\n\n"
            "Consecuencias:\n"
            "- se restaurarán profile.toml y exclusions.toml del snapshot;\n"
            "- el perfil se recargará desde disco;\n"
            "- no se modificarán archivos del workspace;\n"
            "- el snapshot se conservará."
        )

    def rollback_migration(self) -> None:
        if self._operation_in_progress:
            return
        snapshot = self._available_snapshot
        if (
            snapshot is not None
            and snapshot.profile_id != self.profile.id
        ):
            self.error_code = "snapshot_profile_mismatch"
            self.error_message = (
                "El snapshot pertenece a otro perfil y no se utilizará."
            )
            self._available_snapshot = None
            self._set_state(STATE_ROLLBACK_FAILED)
            return
        if not self._can_offer_rollback():
            return
        previous_state = self.state
        self._operation_in_progress = True
        try:
            self._set_state(STATE_REVALIDATING)
            QApplication.processEvents()
            try:
                validated = load_exclusion_migration_snapshot(
                    self.profile.id, snapshot.snapshot_id, self.root
                )
            except Exception as exc:
                self.error_code = "snapshot_invalid"
                self.error_message = f"El snapshot no es válido: {exc}"
                self._available_snapshot = None
                self._set_state(STATE_ROLLBACK_FAILED)
                return
            if validated.profile_id != self.profile.id:
                self.error_code = "snapshot_profile_mismatch"
                self.error_message = (
                    "El snapshot pertenece a otro perfil y no se utilizará."
                )
                self._available_snapshot = None
                self._set_state(STATE_ROLLBACK_FAILED)
                return
            expected_post = self._post_migration_hashes
            if self._selected_migration_id:
                try:
                    record = load_exclusion_migration_record(
                        self.profile.id, validated.snapshot_id, self.root
                    )
                except ProfileError as exc:
                    self.error_code = "migration_metadata_error"
                    self.error_message = (
                        f"No se pudieron releer los metadatos de migración: {exc}"
                    )
                    self._set_state(STATE_ROLLBACK_FAILED)
                    return
                if (
                    record is None
                    or record.migration_id != self._selected_migration_id
                    or record.snapshot_id != validated.snapshot_id
                ):
                    self.error_code = "migration_metadata_mismatch"
                    self.error_message = (
                        "La migración seleccionada ya no coincide con sus "
                        "metadatos persistidos; el rollback fue bloqueado."
                    )
                    self._set_state(STATE_ROLLBACK_FAILED)
                    return
                expected_post = record.post_hashes
                self._post_migration_hashes = record.post_hashes
                self._pre_migration_state = record.pre_state
                self._migrated_state = record.post_state
            try:
                current_hashes = capture_profile_configuration_hashes(
                    self.profile.id, self.root, recover=False
                )
            except Exception as exc:
                self.error_code = "rollback_configuration_error"
                self.error_message = str(exc)
                self._set_state(STATE_ROLLBACK_FAILED)
                return
            if expected_post is None or current_hashes != expected_post:
                self.error_code = "profile_changed_after_migration"
                self.error_message = (
                    "El perfil recibió cambios después de la migración; "
                    "el rollback no se ejecutó."
                )
                self._post_migration_hashes = None
                self._set_state(STATE_ROLLBACK_FAILED)
                return
            self._available_snapshot = validated
            self._set_state(STATE_CONFIRMING)
            QApplication.processEvents()
            answer = QMessageBox.question(
                self,
                _admin_text("Confirmar rollback de exclusiones"),
                self._rollback_confirmation_text(),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._operation_in_progress = False
                self._set_state(previous_state)
                self.status_label.setText(
                    _admin_text("Rollback cancelado; no se modificó el perfil.")
                )
                return
            self._set_state(STATE_ROLLING_BACK)
            QApplication.processEvents()
            try:
                restored = rollback_profile_exclusions(
                    validated,
                    expected_hashes=expected_post,
                    root=self.root,
                )
            except Exception as exc:
                self._handle_rollback_failure(exc)
                return
            self._set_state(STATE_VERIFYING)
            QApplication.processEvents()
            self._verify_rollback_success(restored)
        finally:
            self._operation_in_progress = False
            self._refresh_buttons()

    def _verify_rollback_success(self, restored) -> None:
        try:
            reloaded = load_profile(self.profile.id, self.root)
            hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
        except Exception as exc:
            self.error_code = "rollback_uncertain"
            self.error_message = (
                "El rollback fue solicitado pero no se pudo verificar el "
                f"estado persistido: {exc}"
            )
            self._set_state(STATE_UNCERTAIN)
            return
        if self._pre_migration_state is not None and not self._matches_state(
            reloaded, self._pre_migration_state
        ):
            self.error_code = "rollback_uncertain"
            self.error_message = (
                "El rollback terminó pero la configuración recargada no "
                "coincide con el estado que se pretendía restaurar."
            )
            self._set_state(STATE_UNCERTAIN)
            return
        self._finish_rolled_back(reloaded, hashes)

    def _handle_rollback_failure(self, exc: Exception) -> None:
        self.error_message = str(exc)
        try:
            reloaded = load_profile(self.profile.id, self.root)
            hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
        except Exception as reload_exc:
            self.error_code = "rollback_uncertain"
            self.error_message = (
                f"{exc}. Tampoco se pudo verificar el estado posterior: "
                f"{reload_exc}"
            )
            self._set_state(STATE_UNCERTAIN)
            return
        if self._pre_migration_state is not None and self._matches_state(
            reloaded, self._pre_migration_state
        ):
            self._finish_rolled_back(reloaded, hashes)
            self.status_label.setText(
                "La verificación confirma que el rollback se completó, "
                f"aunque la API reportó: {exc}"
            )
            return
        if (
            self._migrated_state is not None
            and self._matches_state(reloaded, self._migrated_state)
            and hashes == self._post_migration_hashes
        ):
            self.error_code = "rollback_failed"
            self._set_state(STATE_ROLLBACK_FAILED)
            self.status_label.setText(
                "Rollback fallido; se verificó que el perfil continúa en el "
                f"estado migrado. {exc}"
            )
            return
        self.error_code = "rollback_uncertain"
        self.error_message = (
            "No se pudo determinar si el rollback se aplicó. "
            f"Error: {exc}"
        )
        self._set_state(STATE_UNCERTAIN)

    def _finish_rolled_back(self, reloaded, hashes) -> None:
        self.profile = reloaded
        self._original_patterns = tuple(reloaded.exclusions)
        self._proposed_patterns = list(self._original_patterns)
        self._baseline_hashes = hashes
        self._post_migration_hashes = None
        self._available_snapshot = None
        self._pre_migration_state = None
        self._migrated_state = None
        self._selected_migration_id = None
        self._recovery_blocked = False
        self._recovery_blocked_message = ""
        self._has_analyzed = False
        self._clear_result_visuals()
        self._apply_profile_info()
        self._set_state(STATE_ROLLED_BACK)
        self._refresh_recovery_options()
        self.profile_changed.emit(self.profile.id)

    def _state_from_result(self, result: ExclusionPreviewResult) -> str:
        if result.validity == PreviewValidity.STALE:
            return STATE_STALE
        if result.validity == PreviewValidity.EMPTY:
            return STATE_INVALID if result.invalid_patterns else STATE_EMPTY
        if result.validity == PreviewValidity.VALID:
            return STATE_INVALID if result.invalid_patterns else STATE_READY
        if result.validity == PreviewValidity.CANCELLED:
            return STATE_CANCELLED
        return STATE_ERROR

    def _set_state(self, state: str) -> None:
        self.state = state
        self._refresh_status_style()
        self._refresh_status_text()
        self._refresh_buttons()
        self._update_invalid_controls()

    def _refresh_status_text(self) -> None:
        if self.state == STATE_IDLE:
            text = "Sin analizar."
        elif self.state == STATE_ANALYZING:
            text = (
                "Cancelando previsualización…"
                if self._cancel_pending
                else "Analizando previsualización…"
            )
        elif self.state == STATE_READY:
            total = self.result.total_changes if self.result else 0
            text = (
                "Previsualización disponible sin cambios."
                if total == 0
                else _admin_text(
                    "Previsualización disponible: %n cambio.", total
                )
            )
        elif self.state == STATE_EMPTY:
            text = "Inventario vacío: no hay rutas para evaluar."
        elif self.state == STATE_INVALID:
            text = "Patrones inválidos: revise los motivos antes de continuar."
        elif self.state == STATE_STALE:
            text = "Previsualización obsoleta: vuelva a analizar."
        elif self.state == STATE_CANCELLED:
            text = "Previsualización cancelada."
        elif self.state == STATE_REVALIDATING:
            text = "Revalidando la configuración y el inventario…"
        elif self.state == STATE_CONFIRMING:
            text = "Confirmación pendiente."
        elif self.state == STATE_MIGRATING:
            text = "Migrando configuración de exclusiones…"
        elif self.state == STATE_VERIFYING:
            text = "Verificando persistencia y recargando el perfil…"
        elif self.state in (STATE_MIGRATED, STATE_RECOVERY_AVAILABLE):
            if self._recovery_blocked:
                text = self._recovery_blocked_message
            elif self._available_snapshot is not None:
                text = (
                    "Migración completada. Recuperación disponible mediante "
                    "el snapshot anterior."
                )
            else:
                text = (
                    "Migración completada. No hay un snapshot válido "
                    "disponible para rollback."
                )
        elif self.state == STATE_MIGRATION_FAILED:
            text = (
                "Migración fallida; se verificó el estado del perfil. "
                + (self.error_message or "")
            ).strip()
        elif self.state == STATE_ROLLING_BACK:
            text = "Revirtiendo la migración desde el snapshot…"
        elif self.state == STATE_ROLLED_BACK:
            text = "Rollback completado; el perfil fue restaurado y recargado."
        elif self.state == STATE_ROLLBACK_FAILED:
            text = (
                "Error de rollback; se verificó el estado del perfil. "
                + (self.error_message or "")
            ).strip()
        elif self.state == STATE_UNCERTAIN:
            text = (
                "Estado incierto; se requiere revisión. No se repetirá la "
                "operación automáticamente. "
                + (self.error_message or "")
            ).strip()
        else:
            text = self._error_text()
        self.status_label.setText(text)

    def _error_text(self) -> str:
        messages = {
            "workspace_missing": "El workspace no existe o no está disponible.",
            "configuration_error": "No se pudo leer la configuración del perfil.",
            "profile_invalid": "El perfil no es válido.",
            "analysis_error": "El análisis falló.",
            "already_running": "Ya hay una previsualización en curso.",
            "invalid_request": "La solicitud de previsualización no es válida.",
            "unexpected_error": "Error inesperado en la previsualización.",
        }
        message = messages.get(
            self.error_code, "No se pudo completar la previsualización."
        )
        if self.error_message:
            message += f" {self.error_message}"
        return f"Error: {message}"

    def _refresh_buttons(self) -> None:
        thread_running = bool(
            self._thread is not None and self._thread.isRunning()
        )
        operation_states = (
            STATE_REVALIDATING,
            STATE_CONFIRMING,
            STATE_MIGRATING,
            STATE_VERIFYING,
            STATE_ROLLING_BACK,
        )
        busy = (
            thread_running
            or self._operation_in_progress
            or self.state in operation_states
            or (self.state == STATE_ANALYZING and not self._terminal)
        )
        uncertain = self.state == STATE_UNCERTAIN
        self.analyze_button.setEnabled(
            not busy and not uncertain and not self._closing
        )
        self.cancel_button.setEnabled(
            self.state == STATE_ANALYZING
            and not self._terminal
            and not self._cancel_pending
        )
        self.close_button.setEnabled(True)
        self.migrate_button.setEnabled(
            not busy and self._can_offer_migration()
        )
        self.rollback_button.setEnabled(
            not busy and self._can_offer_rollback()
        )
        self.analyze_button.setText(
            "Volver a analizar" if self._has_analyzed else "Analizar"
        )
        visible_progress = (
            self.state == STATE_ANALYZING or self.state in operation_states
        )
        self.progress_bar.setVisible(visible_progress)
        if self.state == STATE_ANALYZING:
            self.progress_bar.setRange(0, 100)
        elif self.state in operation_states:
            self.progress_bar.setRange(0, 0)

    # -- acciones --------------------------------------------------------
    def _ensure_baseline_hashes(self):
        if self._baseline_hashes is not None:
            return self._baseline_hashes
        try:
            self._baseline_hashes = capture_profile_configuration_hashes(
                self.profile.id, self.root, recover=False
            )
        except ProfileError as exc:
            self._show_local_error("configuration_error", str(exc))
            return None
        return self._baseline_hashes

    def start_analysis(self) -> None:
        if self._operation_in_progress:
            return
        if self._thread is not None and self._thread.isRunning():
            self._pending_reanalysis = True
            self._generation += 1
            self._active_request_id = None
            self._terminal = False
            self._cancel_pending = False
            if self._worker is not None:
                self._worker.cancel()
            self._clear_result_visuals()
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("0%")
            self._set_state(STATE_ANALYZING)
            return
        self._pending_reanalysis = False
        profile = self.profile
        hashes = self._ensure_baseline_hashes()
        if hashes is None:
            return
        request = ExclusionPreviewRequest(
            profile=profile,
            expected_hashes=hashes,
            root=self.root,
            proposed_patterns=tuple(self._proposed_patterns),
        )
        self._begin_request(request)

    def analyze(self) -> None:
        self.start_analysis()

    def _begin_request(self, request: ExclusionPreviewRequest) -> None:
        from PySide6.QtCore import QThread

        self._generation += 1
        generation = self._generation
        self._active_request_id = request.request_id
        self._has_analyzed = True
        self._terminal = False
        self._cancel_pending = False
        self._pending_reanalysis = False
        self.error_code = ""
        self.error_message = ""
        self._clear_result_visuals()
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0%")
        self._set_state(STATE_ANALYZING)

        thread = QThread(self)
        worker = ExclusionPreviewWorker(request)
        self._thread = thread
        self._worker = worker
        self._worker_generation = generation
        self._thread_generation = generation
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_finished)
        worker.cancelled.connect(self._on_cancelled)
        worker.failed.connect(self._on_failed)
        worker.progress.connect(self._on_progress)
        worker.finished.connect(thread.quit)
        worker.cancelled.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        thread.start()

    def cancel_analysis(self) -> None:
        self._pending_reanalysis = False
        if self._worker is None or self._terminal:
            return
        self._cancel_pending = True
        self._worker.cancel()
        self._refresh_status_text()
        self._refresh_buttons()

    @Slot(int, str)
    def _on_progress(self, value: int, text: str) -> None:
        if (
            self.sender() is not self._worker
            or self._worker_generation != self._generation
            or self._closing
        ):
            return
        self.progress_bar.setValue(value)
        self.progress_bar.setFormat(f"{value}% · {text}")

    @Slot(object)
    def _on_finished(self, result) -> None:
        if self.sender() is not self._worker:
            return
        if not self._is_current(self._worker_generation, result):
            return
        self._terminal = True
        self.progress_bar.setValue(100)
        self._populate_result(result)
        self._set_state(self._state_from_result(result))
        self._refresh_buttons()

    @Slot(object)
    def _on_cancelled(self, result) -> None:
        if self.sender() is not self._worker:
            return
        if not self._is_current(self._worker_generation, result):
            return
        self._terminal = True
        self._clear_result_visuals()
        self.result = result
        self._set_state(STATE_CANCELLED)
        self._refresh_buttons()

    @Slot(str, str)
    def _on_failed(self, code: str, message: str) -> None:
        if self.sender() is not self._worker:
            return
        if self._worker_generation != self._generation:
            return
        self._terminal = True
        self.error_code = code
        self.error_message = message
        self._clear_result_visuals()
        self._set_state(STATE_ERROR)
        self._refresh_buttons()

    def _is_current(self, generation: int, result) -> bool:
        if generation != self._generation:
            return False
        request_id = getattr(result, "request_id", None)
        return (
            self._active_request_id is None
            or request_id == self._active_request_id
        )

    @Slot()
    def _on_thread_finished(self) -> None:
        thread = self.sender()
        if self._thread is thread:
            generation = self._thread_generation
            self._thread = None
            self._worker = None
        else:
            generation = self._thread_generation
        if generation != self._generation:
            if self._closing:
                self._closing = False
                super().done(QDialog.DialogCode.Rejected)
                return
            if self._pending_reanalysis:
                self._pending_reanalysis = False
                self.start_analysis()
                return
            if self.state == STATE_ANALYZING and not self._terminal:
                self._terminal = True
                self._cancel_pending = False
                self._set_state(STATE_CANCELLED)
                return
            self._refresh_buttons()
            return
        if self._closing:
            self._closing = False
            super().done(QDialog.DialogCode.Rejected)
            return
        if self.state == STATE_ANALYZING and not self._terminal:
            self._terminal = True
            self.error_code = "unexpected_error"
            self.error_message = "El worker terminó sin entregar un resultado."
            self._set_state(STATE_ERROR)
            return
        self._refresh_buttons()

    def _show_local_error(self, code: str, message: str) -> None:
        self._terminal = True
        self.error_code = code
        self.error_message = message
        self._clear_result_visuals()
        self._set_state(STATE_ERROR)

    # -- ciclo de vida y perfil -----------------------------------------
    def set_profile(self, profile: Profile, *, root: str | None = None) -> None:
        if self._operation_in_progress:
            return
        if self._thread is not None and self._thread.isRunning():
            if self._worker is not None:
                self._cancel_pending = True
                self._worker.cancel()
            self._generation += 1
            self._active_request_id = None
        self._pending_reanalysis = False
        self.profile = profile
        if root is not None:
            self.root = root
        self._original_patterns = (
            tuple(profile.exclusions)
            if isinstance(profile.exclusions, list)
            else ()
        )
        self._proposed_patterns = list(self._original_patterns)
        self._baseline_hashes = None
        try:
            self._baseline_hashes = capture_profile_configuration_hashes(
                profile.id, self.root, recover=False
            )
        except ProfileError:
            self._baseline_hashes = None
        self._available_snapshot = None
        self._post_migration_hashes = None
        self._pre_migration_state = None
        self._migrated_state = None
        self._selected_migration_id = None
        self._recovery_blocked = False
        self._recovery_blocked_message = ""
        self._recovery_options = []
        self._has_analyzed = False
        self._terminal = True
        self._cancel_pending = False
        self.error_code = ""
        self.error_message = ""
        self._clear_result_visuals()
        self._apply_profile_info()
        self._set_state(STATE_IDLE)
        self._refresh_recovery_options()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._operation_in_progress:
            self.status_label.setText(
                _admin_text("Cierre bloqueado: hay una operación de migración o rollback "
                "en curso.")
            )
            event.ignore()
            return
        self._pending_reanalysis = False
        if self._thread is not None and self._thread.isRunning():
            self._closing = True
            self._cancel_pending = True
            if self._worker is not None:
                self._worker.cancel()
            self._refresh_status_text()
            self._refresh_buttons()
            event.ignore()
            return
        super().closeEvent(event)

    # -- utilidades de tabla --------------------------------------------
    def _table_menu(self, table: QTableView, position) -> None:
        model = table.model()
        if model is None or model.rowCount() == 0:
            return
        index = table.indexAt(position)
        selected_rows = sorted({item.row() for item in table.selectionModel().selectedRows()})
        if index.isValid() and index.row() not in selected_rows:
            selected_rows = [index.row()]
        menu = QMenu(self)
        copy_selected = menu.addAction(_admin_text("Copiar selección"))
        copy_all = menu.addAction(_admin_text("Copiar todo"))
        chosen = menu.exec(table.viewport().mapToGlobal(position))
        if chosen is copy_selected:
            self._copy_rows(model, selected_rows)
        elif chosen is copy_all:
            self._copy_rows(model, range(model.rowCount()))

    @staticmethod
    def _copy_rows(model, rows) -> None:
        lines = []
        for row in rows:
            values = [
                str(model.data(model.index(row, column)) or "")
                for column in range(model.columnCount())
            ]
            lines.append("\t".join(values))
        if lines:
            QApplication.clipboard().setText("\n".join(lines))
