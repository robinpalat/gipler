"""Experiencias de administración de espacios de trabajo de Gipler."""

from __future__ import annotations

import html
import os
import shutil
import tempfile
from datetime import datetime

from PySide6.QtCore import QCoreApplication, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.error_presentation import show_error, show_warning
from gipler.gui import icons
from gipler.gui.identity import apply_window_icon
from gipler.profile import (
    Profile,
    ProfileError,
    Source,
    WorkspaceMetadata,
    delete_profile,
    list_profiles,
    list_workspace_metadata,
    load_profile,
    make_profile,
    new_profile_id,
    read_workspace_metadata,
    rename_profile,
    save_profile,
    _validate_work_dir,
)


def _workspace_text(source: str, n: int = -1) -> str:
    return QCoreApplication.translate("Gipler.Workspace", source, None, n)


def _reference_count(value) -> int:
    if isinstance(value, WorkspaceMetadata):
        return value.reference_count
    return len(value.sources)


def _reference_count_text(value) -> str:
    return _workspace_text("%n directorio de referencia", _reference_count(value))


def _baseline_text(source: Source) -> str:
    if source.baseline is None:
        return "Sin línea de base"
    stamp = source.baseline.established_at
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return f"Línea de base: {stamp}"
    return f"Línea de base: {parsed.strftime('%d-%m-%Y')}"


def _kind_text(source: Source) -> str:
    return {
        "reference_directory": "Directorio",
        "git_repository": "Repositorio Git",
        "rules": "Reglas",
        "manifest": "Manifiesto",
        "debian_package": "Paquete Debian",
    }.get(source.kind, source.kind or "Referencia")


def _reference_location(source: Source) -> str:
    if source.root:
        return source.root
    patterns = source.config.get("patterns", ())
    if isinstance(patterns, str):
        patterns = (patterns,)
    if patterns:
        return "Patrones: " + ", ".join(str(item) for item in patterns)
    return "Sin ruta física"


def _source_summary(profile: Profile | None, source: Source) -> str:
    parts = [_kind_text(source)]
    if not source.enabled:
        parts.append("Desactivada")
    if source.kind == "rules":
        patterns = source.config.get("patterns", ())
        if isinstance(patterns, str):
            patterns = (patterns,)
        if patterns:
            parts.append("Patrones: " + ", ".join(str(item) for item in patterns))
        if source.config.get("exclusive"):
            parts.append("Pertenencia exclusiva")
    if source.sync_enabled:
        parts.append("Sincronización habilitada")
    if source.destination_source_id:
        target = (
            profile.source(source.destination_source_id)
            if profile is not None
            else None
        )
        parts.append(
            "Vinculada a "
            + (target.name if target is not None else source.destination_source_id)
        )
    return " · ".join(parts)


def _icon_label(name: str, size: int = 18) -> QLabel:
    label = QLabel()
    label.setPixmap(icons.icon(name).pixmap(size, size))
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignCenter)
    return label


def _separator(parent: QWidget | None = None) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("workspaceDivider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    line.setFixedHeight(1)
    return line


def configure_source(
    profile: Profile,
    source: Source | None,
    parent,
    *,
    confirm_baseline: bool = True,
    reference_controller=None,
) -> str | None:
    from gipler.gui.profile_window import SourceDialog, confirm_source_baseline

    dialog = SourceDialog(
        source, parent, profile.sources,
        require_scope_postpone=source is None,
    )
    if not dialog.exec():
        return None
    updated = dialog.configured_source()
    if updated is None:
        QMessageBox.warning(
            parent,
            _workspace_text("Configuración incompleta"),
            _workspace_text("Indique un nombre y un directorio para comparar."),
        )
        return None
    if (
        source is not None
        and source.kind == "reference_directory"
        and updated.kind != "reference_directory"
    ):
        QMessageBox.warning(
            parent,
            _workspace_text("Tipo de referencia no compatible"),
            _workspace_text("Cambiar una referencia gestionada por el motor a otro tipo "
            "requiere una migración específica."),
        )
        return None
    active_controller = (
        reference_controller
        if updated.kind == "reference_directory"
        else None
    )
    if source is None:
        updated.order = profile.next_source_order()
        if confirm_baseline and not confirm_source_baseline(
            profile, updated, parent
        ):
            return None
        if active_controller is not None:
            try:
                active_controller.add_source(updated)
            except Exception as exc:
                show_warning(parent, _workspace_text("No se pudo agregar la referencia"), exc)
                return None
        else:
            try:
                profile.add_source(updated)
            except ProfileError as exc:
                show_warning(parent, _workspace_text("No se pudo agregar la referencia"), exc)
                return None
    else:
        root_changed = (
            source.kind != updated.kind
            or os.path.normcase(os.path.abspath(os.path.expanduser(source.root)))
            != os.path.normcase(os.path.abspath(os.path.expanduser(updated.root)))
            or os.path.normcase(
                os.path.abspath(os.path.expanduser(source.sync_destination or source.root))
            )
            != os.path.normcase(
                os.path.abspath(os.path.expanduser(updated.sync_destination or updated.root))
            )
        )
        establish_new_baseline = (
            confirm_baseline and updated.kind == "reference_directory" and root_changed
        )
        if establish_new_baseline and not confirm_source_baseline(
            profile, updated, parent
        ):
            return None
        if active_controller is not None:
            try:
                updated = active_controller.update_source(source, updated)
            except Exception as exc:
                show_warning(parent, _workspace_text("No se pudo actualizar la referencia"), exc)
                return None
        else:
            source.name = updated.name
            source.kind = updated.kind
            source.root = updated.root
            source.enabled = updated.enabled
            source.acts_as_recognizer = updated.acts_as_recognizer
            source.acts_as_destination = updated.acts_as_destination
            source.sync_destination = updated.sync_destination
            source.sync_enabled = updated.sync_enabled
            source.destination_source_id = updated.destination_source_id
            source.config = updated.config
            if establish_new_baseline:
                source.baseline = updated.baseline
    return updated.id


class WorkspaceManagerDialog(QDialog):
    activate_requested = Signal(str)
    workspace_changed = Signal(str)
    workspace_renamed = Signal(str)

    def __init__(self, active_profile_id: str | None, parent=None,
                 workspace_adapter=None):
        super().__init__(parent)
        self.active_profile_id = active_profile_id
        self.workspace_adapter = workspace_adapter
        self.setWindowTitle(_workspace_text("Espacios de trabajo"))
        apply_window_icon(self)
        self.setMinimumSize(760, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        intro = QLabel(
            _workspace_text("Administra los espacios de trabajo, su directorio maestro y sus referencias.")
        )
        intro.setObjectName("workspaceStepSubtitle")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("workspaceScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards = QWidget()
        self.cards_layout = QVBoxLayout(self.cards)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(10)
        self.scroll.setWidget(self.cards)
        layout.addWidget(self.scroll, 1)

        buttons = QHBoxLayout()
        self.add_button = QPushButton(_workspace_text("+ Agregar espacio de trabajo"))
        self.add_button.setObjectName("workspaceAddButton")
        self.add_button.clicked.connect(self._add_workspace)
        buttons.addWidget(self.add_button)
        buttons.addStretch(1)
        close_button = QPushButton("Cerrar")
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self._profile_cache: dict[str, Profile] = {}
        self._metadata_cache: dict[str, WorkspaceMetadata] = {}
        self._metadata_errors: dict[str, str] = {}
        self._refresh_cards()

    def _clear_cards(self) -> None:
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _refresh_cards(self) -> None:
        metadata_report: list[tuple[str, str]] = []
        try:
            metadata = list_workspace_metadata(report=metadata_report)
        except (ProfileError, OSError) as exc:
            metadata = []
            metadata_report.append(("", str(exc)))
        profile_report: list[tuple[str, str]] = []
        try:
            profiles = list_profiles(report=profile_report)
        except (ProfileError, OSError) as exc:
            profiles = []
            profile_report.append(("", str(exc)))
        valid = {profile.id: profile for profile in profiles}
        metadata_by_id = {item.id: item for item in metadata}
        errors = dict(metadata_report)
        for profile_id in list(errors):
            if profile_id in valid:
                errors.pop(profile_id, None)
        profile_errors = {item[0]: item[1] for item in profile_report}
        for profile_id, error in profile_errors.items():
            if profile_id in valid:
                continue
            metadata_item = metadata_by_id.get(profile_id)
            if metadata_item is None:
                errors[profile_id] = error
            else:
                metadata_by_id[profile_id] = WorkspaceMetadata(
                    id=metadata_item.id,
                    name=metadata_item.name,
                    work_dir=metadata_item.work_dir,
                    reference_count=metadata_item.reference_count,
                    available=False,
                    error=error,
                )
                errors.pop(profile_id, None)
        for profile_id, metadata_item in list(metadata_by_id.items()):
            if profile_id not in valid:
                if metadata_item.available:
                    error = errors.pop(
                        profile_id,
                        metadata_item.error
                        or "El perfil no superó la validación estricta.",
                    )
                    metadata_by_id[profile_id] = WorkspaceMetadata(
                        id=metadata_item.id,
                        name=metadata_item.name,
                        work_dir=metadata_item.work_dir,
                        reference_count=metadata_item.reference_count,
                        available=False,
                        error=error,
                    )
            elif not metadata_item.available:
                profile = valid[profile_id]
                metadata_by_id[profile_id] = WorkspaceMetadata(
                    id=profile.id,
                    name=profile.name,
                    work_dir=profile.work_dir,
                    reference_count=len(profile.sources),
                    available=True,
                    error="",
                )
        for profile_id, profile in valid.items():
            if profile_id not in metadata_by_id:
                metadata_by_id[profile_id] = WorkspaceMetadata(
                    id=profile.id,
                    name=profile.name,
                    work_dir=profile.work_dir,
                    reference_count=len(profile.sources),
                    available=True,
                    error="",
                )
        self._metadata_cache = metadata_by_id
        self._metadata_errors = errors
        self._profile_cache.clear()
        self._render_cached_cards()

    def _render_cached_cards(self) -> None:
        self._clear_cards()
        for metadata in sorted(
            self._metadata_cache.values(),
            key=lambda item: (item.name.strip().casefold(), item.id),
        ):
            if metadata.available:
                self.cards_layout.addWidget(
                    self._workspace_card(metadata)
                )
            else:
                self.cards_layout.addWidget(
                    self._invalid_workspace_card(
                        metadata.id, metadata.error, metadata
                    )
                )
        for profile_id, error in self._metadata_errors.items():
            if profile_id in self._metadata_cache:
                continue
            self.cards_layout.addWidget(
                self._invalid_workspace_card(profile_id, error, None)
            )
        if not self._metadata_cache and not self._metadata_errors:
            empty = QLabel(_workspace_text("No hay espacios de trabajo configurados."))
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignCenter)
            self.cards_layout.addWidget(empty)
        self.cards_layout.addStretch(1)

    def _workspace_card(self, profile: WorkspaceMetadata) -> QWidget:
        active = profile.id == self.active_profile_id
        card = QFrame()
        card.setObjectName("workspaceCardActive" if active else "workspaceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 11)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.setSpacing(8)
        name = QLabel(profile.name)
        name.setObjectName("workspaceName")
        name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        header.addWidget(name)
        header.addStretch(1)
        badge = QLabel("● ACTIVO" if active else "INACTIVO")
        badge.setObjectName(
            "workspaceActiveBadge" if active else "workspaceInactiveBadge"
        )
        header.addWidget(badge)
        layout.addLayout(header)

        master_title = QLabel("Directorio maestro")
        master_title.setObjectName("workspaceMeta")
        master_path = QLabel(profile.work_dir)
        master_path.setObjectName("workspacePath")
        master_path.setWordWrap(True)
        master_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        master_path.setToolTip(profile.work_dir)
        layout.addWidget(master_title)
        layout.addWidget(master_path)

        references = QLabel(_reference_count_text(profile))
        references.setObjectName("workspaceMeta")
        layout.addWidget(references)
        layout.addWidget(_separator(card))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        activate_button = QPushButton(_workspace_text("Activar"))
        activate_button.setEnabled(not active)
        if active:
            activate_button.setToolTip(_workspace_text("Este espacio de trabajo ya está activo"))
        activate_button.clicked.connect(
            lambda _checked=False, pid=profile.id: self.activate_requested.emit(pid)
        )
        rename_button = QPushButton(_workspace_text("Renombrar"))
        rename_button.clicked.connect(
            lambda _checked=False, item=profile: self._rename(item)
        )
        manage_button = QPushButton(_workspace_text("Administrar"))
        manage_button.clicked.connect(
            lambda _checked=False, pid=profile.id: self._manage(pid)
        )
        delete_button = QPushButton(_workspace_text("Eliminar"))
        delete_button.setEnabled(not active)
        if active:
            delete_button.setToolTip(
                _workspace_text("Active otro espacio de trabajo antes de eliminar el actual")
            )
        delete_button.clicked.connect(
            lambda _checked=False, item=profile: self._delete(item)
        )
        for button in (
            activate_button,
            rename_button,
            manage_button,
            delete_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        return card

    def _invalid_workspace_card(
        self,
        profile_id: str,
        error: str,
        profile: WorkspaceMetadata | None,
    ) -> QWidget:
        active = profile_id == self.active_profile_id
        card = QFrame()
        card.setObjectName("workspaceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 11)
        layout.setSpacing(7)

        header = QHBoxLayout()
        name = QLabel(
            profile.name
            if profile is not None
            else (profile_id or "Raíz de perfiles")
        )
        name.setObjectName("workspaceName")
        header.addWidget(name)
        header.addStretch(1)
        badge = QLabel(_workspace_text("NO DISPONIBLE"))
        badge.setObjectName("workspaceInactiveBadge")
        header.addWidget(badge)
        layout.addLayout(header)

        master_title = QLabel("Directorio maestro")
        master_title.setObjectName("workspaceMeta")
        layout.addWidget(master_title)
        path = QLabel(profile.work_dir if profile is not None else "No se pudo leer la configuración")
        path.setObjectName("workspacePath")
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if profile is not None:
            path.setToolTip(profile.work_dir)
        layout.addWidget(path)
        reason = QLabel(error)
        reason.setObjectName("workspaceError")
        reason.setWordWrap(True)
        layout.addWidget(reason)
        if profile is not None:
            references = QLabel(_reference_count_text(profile))
            references.setObjectName("workspaceMeta")
            layout.addWidget(references)
        layout.addWidget(_separator(card))

        actions = QHBoxLayout()
        repair = QPushButton(_workspace_text("Cambiar directorio"))
        repair.setEnabled(profile is not None)
        if profile is not None:
            repair.clicked.connect(
                lambda _checked=False, item=profile: self._repair_workspace(item)
            )
        delete = QPushButton(_workspace_text("Eliminar"))
        delete.setEnabled(not active and bool(profile_id))
        if active:
            delete.setToolTip(
                _workspace_text("Active otro espacio de trabajo antes de eliminar el actual")
            )
        elif not profile_id:
            delete.setToolTip(
                _workspace_text("No corresponde a un espacio de trabajo concreto")
            )
        delete.clicked.connect(
            lambda _checked=False, pid=profile_id, label=(
                profile.name if profile is not None else profile_id
            ): self._delete_profile_id(pid, label)
        )
        actions.addWidget(repair)
        actions.addWidget(delete)
        actions.addStretch(1)
        layout.addLayout(actions)
        return card

    def _repair_workspace(self, metadata: WorkspaceMetadata) -> None:
        try:
            profile = load_profile(metadata.id, validate_work_dir=False)
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo abrir la configuración"), exc)
            return
        start = (
            metadata.work_dir
            if metadata.work_dir and os.path.isdir(metadata.work_dir)
            else os.path.expanduser("~")
        )
        directory = QFileDialog.getExistingDirectory(
            self, "Seleccionar directorio maestro", start
        )
        if not directory:
            return
        profile.work_dir = os.path.abspath(directory)
        try:
            save_profile(profile)
            updated = read_workspace_metadata(profile.id)
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo reparar el espacio de trabajo"), exc)
            return
        self._metadata_cache[profile.id] = updated
        self._profile_cache[profile.id] = profile
        self._metadata_errors.pop(profile.id, None)
        self.workspace_changed.emit(profile.id)
        self._render_cached_cards()

    def _rename(self, profile: WorkspaceMetadata) -> None:
        name, accepted = QInputDialog.getText(
            self,
            "Renombrar espacio de trabajo",
            "Nombre:",
            text=profile.name,
        )
        if not accepted:
            return
        try:
            updated = rename_profile(profile.id, name)
            metadata = read_workspace_metadata(updated.id)
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo renombrar"), exc)
            return
        self._metadata_cache[updated.id] = metadata
        self._profile_cache.pop(updated.id, None)
        self.workspace_renamed.emit(updated.id)
        self._render_cached_cards()

    def _delete(self, profile: WorkspaceMetadata) -> None:
        self._delete_profile_id(profile.id, profile.name)

    def _delete_profile_id(self, profile_id: str, name: str) -> None:
        if profile_id == self.active_profile_id:
            return
        answer = QMessageBox.question(
            self,
            _workspace_text("Eliminar espacio de trabajo"),
            f"¿Eliminar el espacio de trabajo «{name}»?\n\n"
            "Se eliminará únicamente su configuración (directorio maestro, "
            "referencias, asignaciones, exclusiones y líneas de base). "
            "Los archivos y directorios físicos permanecerán intactos.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.workspace_adapter is not None:
            from gipler_engine.contracts.errors import (
                ConfigurationCorrupted,
                Conflict,
                NotFound,
                StaleRevision,
            )

            try:
                self.workspace_adapter.delete_workspace(profile_id)
            except Conflict as exc:
                show_error(self, _workspace_text("No se puede eliminar el espacio activo"), exc)
                return
            except NotFound:
                pass
            except (StaleRevision, ConfigurationCorrupted) as exc:
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo eliminar la configuración del motor"),
                    f"El espacio legacy no se eliminó:\n\n{exc}",
                )
                return
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    _workspace_text("No se pudo eliminar la configuración del motor"),
                    f"El espacio legacy no se eliminó:\n\n{exc}",
                )
                return
        try:
            delete_profile(profile_id)
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo eliminar el espacio de trabajo"), exc)
            return
        self._metadata_cache.pop(profile_id, None)
        self._metadata_errors.pop(profile_id, None)
        self._profile_cache.pop(profile_id, None)
        self._render_cached_cards()

    def _manage(self, profile_id: str) -> None:
        profile = self._profile_cache.get(profile_id)
        if profile is None:
            try:
                profile = load_profile(profile_id, validate_work_dir=False)
            except (ProfileError, OSError) as exc:
                show_error(self, _workspace_text("No se pudo abrir la configuración"), exc)
                return
        reference_controller = None
        if self.workspace_adapter is not None:
            try:
                from gipler.gui.reference_context import ReferenceLifecycleController
                from gipler.gui.workspace_context import WorkspaceContextAdapter

                adapter = self.workspace_adapter
                if adapter.workspace_id != profile_id:
                    adapter = WorkspaceContextAdapter(
                        adapter.facade, profile_id
                    )
                    adapter.open(profile_id)
                reference_controller = ReferenceLifecycleController(
                    adapter, profile
                )
            except Exception as exc:
                show_error(self, _workspace_text("No se pudo abrir la configuración del motor"), exc)
                return
        try:
            dialog = WorkspaceSettingsDialog(
                profile=profile,
                parent=self,
                reference_controller=reference_controller,
            )
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo abrir la configuración"), exc)
            return
        dialog.changed.connect(
            lambda profile_id: self.workspace_changed.emit(profile_id)
        )
        dialog.exec()
        self._profile_cache[profile_id] = dialog.profile
        try:
            self._metadata_cache[profile_id] = read_workspace_metadata(
                profile_id
            )
            self._metadata_errors.pop(profile_id, None)
        except (ProfileError, OSError):
            self._refresh_cards()
            return
        self._render_cached_cards()

    def _add_workspace(self) -> None:
        wizard = WorkspaceWizard(self)
        if wizard.exec() != QDialog.DialogCode.Accepted:
            return
        self._refresh_cards()
        if wizard.activate_profile_id:
            self.activate_requested.emit(wizard.activate_profile_id)


class WorkspaceSettingsDialog(QDialog):
    changed = Signal(str)

    def __init__(
        self,
        profile_id: str | None = None,
        parent=None,
        *,
        profile: Profile | None = None,
        reference_controller=None,
    ):
        super().__init__(parent)
        self.reference_controller = reference_controller
        if profile is not None:
            self.profile = profile
            self.profile_id = profile.id
        else:
            if not profile_id:
                raise ProfileError("falta el identificador del espacio de trabajo")
            self.profile_id = profile_id
            self.profile = load_profile(profile_id, validate_work_dir=False)
        self.setWindowTitle(f"Espacio de trabajo — {self.profile.name}")
        apply_window_icon(self)
        self.setMinimumSize(720, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("workspaceScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(10)

        self.name_label = QLabel(self.profile.name)
        self.name_label.setObjectName("workspaceStepTitle")
        self.name_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        content_layout.addWidget(self.name_label)

        master_title = QLabel("Directorio maestro")
        master_title.setObjectName("workspaceMeta")
        content_layout.addWidget(master_title)
        master_row = QHBoxLayout()
        master_row.setSpacing(8)
        master_row.addWidget(_icon_label("folder"))
        self.master_path = QLabel(self.profile.work_dir)
        self.master_path.setObjectName("workspacePath")
        self.master_path.setWordWrap(True)
        self.master_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.master_path.setToolTip(self.profile.work_dir)
        master_row.addWidget(self.master_path, 1)
        content_layout.addLayout(master_row)
        content_layout.addWidget(_separator(content))

        refs_header = QHBoxLayout()
        refs_title = QLabel(_workspace_text("Directorios de referencia"))
        refs_title.setObjectName("workspaceSectionTitle")
        refs_header.addWidget(refs_title)
        refs_header.addStretch(1)
        add_reference = QPushButton(_workspace_text("+ Agregar directorio de referencia"))
        add_reference.clicked.connect(self._add_reference)
        refs_header.addWidget(add_reference)
        content_layout.addLayout(refs_header)

        self.refs_container = QWidget()
        self.refs_layout = QVBoxLayout(self.refs_container)
        self.refs_layout.setContentsMargins(0, 0, 0, 0)
        self.refs_layout.setSpacing(8)
        content_layout.addWidget(self.refs_container)
        content_layout.addStretch(1)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton("Cerrar")
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self._refresh_references()

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _refresh_references(self) -> None:
        self.name_label.setText(self.profile.name)
        self.master_path.setText(self.profile.work_dir)
        self.master_path.setToolTip(self.profile.work_dir)
        self.setWindowTitle(f"Espacio de trabajo — {self.profile.name}")
        self._clear_layout(self.refs_layout)
        if not self.profile.sources:
            empty = QLabel(
                _workspace_text("Sin directorios de referencia. Agregue uno para comparar.")
            )
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignCenter)
            self.refs_layout.addWidget(empty)
            return
        sources = sorted(self.profile.sources, key=lambda item: item.order)
        for index, source in enumerate(sources):
            self.refs_layout.addWidget(self._reference_item(source))
            if index < len(sources) - 1:
                self.refs_layout.addWidget(_separator(self.refs_container))

    def _reference_item(self, source: Source) -> QWidget:
        item = QWidget()
        layout = QVBoxLayout(item)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(5)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(_icon_label("folder"))
        name = QLabel(source.name)
        name.setObjectName("workspaceName")
        header.addWidget(name)
        if not source.enabled:
            state = QLabel(_workspace_text("DESACTIVADA"))
            state.setObjectName("workspaceInactiveBadge")
            header.addWidget(state)
        header.addStretch(1)
        layout.addLayout(header)

        path = QLabel(_reference_location(source))
        path.setObjectName("workspacePath")
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        path.setToolTip(_reference_location(source))
        layout.addWidget(path)

        baseline = QLabel(_baseline_text(source))
        baseline.setObjectName("workspaceMeta")
        layout.addWidget(baseline)

        summary = QLabel(_source_summary(self.profile, source))
        summary.setObjectName("workspaceMeta")
        summary.setWordWrap(True)
        layout.addWidget(summary)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        configure = QPushButton(_workspace_text("Configurar"))
        configure.clicked.connect(
            lambda _checked=False, item=source: self._configure(item)
        )
        options = QToolButton()
        options.setText(_workspace_text("Opciones"))
        options.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = _reference_options_menu(self, source)
        if menu is not None:
            options.setMenu(menu)
        else:
            options.setEnabled(False)
        remove = QPushButton("Quitar")
        remove.clicked.connect(
            lambda _checked=False, item=source: self._remove_reference(item)
        )
        actions.addWidget(configure)
        actions.addWidget(options)
        actions.addWidget(remove)
        actions.addStretch(1)
        layout.addLayout(actions)
        return item

    def _save(self) -> bool:
        try:
            save_profile(self.profile)
        except (ProfileError, OSError) as exc:
            show_error(self, "No se pudo guardar", exc)
            try:
                self.profile = load_profile(
                    self.profile_id, validate_work_dir=False
                )
            except (ProfileError, OSError):
                pass
            self._refresh_references()
            return False
        self.changed.emit(self.profile_id)
        self._refresh_references()
        return True

    def _configure(self, source: Source) -> None:
        source_id = configure_source(
            self.profile, source, self,
            reference_controller=self.reference_controller,
        )
        if source_id is None:
            return
        self._save()

    def _add_reference(self) -> None:
        source_id = configure_source(
            self.profile, None, self,
            reference_controller=self.reference_controller,
        )
        if source_id is None:
            return
        self._save()

    def _remove_reference(self, source: Source) -> None:
        answer = QMessageBox.question(
            self,
            _workspace_text("Quitar directorio de referencia"),
            f"¿Quitar «{source.name}» de este espacio de trabajo?\n\n"
            "Solo se elimina su configuración del espacio de trabajo. "
            "El contenido físico del directorio de referencia no se borrará.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.reference_controller is not None:
            try:
                self.reference_controller.remove_source(source.id)
            except Exception as exc:
                show_error(self, _workspace_text("No se pudo eliminar la referencia"), exc)
                return
        else:
            self.profile.remove_source(source.id)
        self._save()

    def _establish_baseline(self, source: Source) -> None:
        from gipler.gui.profile_window import confirm_source_baseline

        if source.kind != "reference_directory":
            return
        if source.baseline is not None:
            answer = QMessageBox.question(
                self,
                _workspace_text("Restablecer línea de base"),
                _workspace_text("Se reemplazará la línea de base anterior por el estado actual. "
                "La clasificación de archivos y las operaciones propuestas "
                "pueden cambiar; no se modificará ningún archivo físico. "
                "¿Continuar?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        if not confirm_source_baseline(self.profile, source, self):
            return
        self._save()

    def _remove_baseline(self, source: Source) -> None:
        if source.baseline is None:
            return
        answer = QMessageBox.question(
            self,
            _workspace_text("Retirar línea de base"),
            _workspace_text("Al retirar la línea de base, Gipler dejará de distinguir el "
            "contenido preexistente del contenido posterior en esta referencia. "
            "Los estados y las operaciones propuestas pueden cambiar; no se "
            "modificará ningún archivo físico. ¿Continuar?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        source.baseline = None
        self._save()

    def _toggle_source(self, source: Source) -> None:
        if self.reference_controller is not None:
            try:
                self.reference_controller.update_enabled(
                    source.id, not source.enabled
                )
            except Exception as exc:
                show_error(self, _workspace_text("No se pudo actualizar la referencia"), exc)
                return
        else:
            source.enabled = not source.enabled
        self._save()

    def _move_source(self, source: Source, delta: int) -> None:
        self.profile.reorder_source(
            source.id,
            max(0, min(source.order + delta, len(self.profile.sources) - 1)),
        )
        self._save()


def _reference_options_menu(parent: WorkspaceSettingsDialog, source: Source):
    from PySide6.QtWidgets import QMenu

    menu = QMenu(parent)
    if source.kind == "reference_directory":
        baseline = menu.addAction(
            "Restablecer línea de base…"
            if source.baseline is not None
            else "Establecer línea de base…"
        )
        baseline.triggered.connect(
            lambda _checked=False: parent._establish_baseline(source)
        )
        if source.baseline is not None:
            remove_baseline = menu.addAction(_workspace_text("Retirar línea de base…"))
            remove_baseline.triggered.connect(
                lambda _checked=False: parent._remove_baseline(source)
            )
        menu.addSeparator()
    toggle = menu.addAction(
        "Desactivar referencia" if source.enabled else "Activar referencia"
    )
    toggle.triggered.connect(lambda _checked=False: parent._toggle_source(source))
    menu.addSeparator()
    up = menu.addAction(_workspace_text("Subir"))
    up.setEnabled(source.order > 0)
    up.triggered.connect(lambda _checked=False: parent._move_source(source, -1))
    down = menu.addAction(_workspace_text("Bajar"))
    down.setEnabled(source.order < len(parent.profile.sources) - 1)
    down.triggered.connect(lambda _checked=False: parent._move_source(source, 1))
    return menu


class WorkspaceWizard(QDialog):
    STEP_TITLES = (
        ("Nuevo espacio de trabajo", "Define cómo identificarás este espacio de trabajo."),
        ("Seleccionar directorio maestro", "Selecciona el directorio que contendrá tu árbol de trabajo."),
        ("Agregar directorios de referencia", "Selecciona los directorios contra los que compararás tu directorio maestro."),
        ("Resumen", "Revisa la configuración antes de crear el espacio de trabajo."),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.created_profile_id: str | None = None
        self.activate_profile_id: str | None = None
        self._profile_id = new_profile_id()
        self._sources: list[Source] = []
        self._staged_snapshots: dict[str, object] = {}
        self._staging_container = None
        self._staging_dir = ""
        self.finished.connect(lambda _result: self._cleanup_staging())
        self.setWindowTitle(_workspace_text("Nuevo espacio de trabajo"))
        apply_window_icon(self)
        self.setMinimumSize(720, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(10)

        self.progress = QProgressBar()
        self.progress.setObjectName("workspaceProgress")
        self.progress.setRange(1, 4)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        layout.addWidget(self.progress)
        self.step_counter = QLabel("")
        self.step_counter.setObjectName("workspaceMeta")
        layout.addWidget(self.step_counter)
        self.step_title = QLabel("")
        self.step_title.setObjectName("workspaceStepTitle")
        layout.addWidget(self.step_title)
        self.step_subtitle = QLabel("")
        self.step_subtitle.setObjectName("workspaceStepSubtitle")
        self.step_subtitle.setWordWrap(True)
        layout.addWidget(self.step_subtitle)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._identity_page())
        self.stack.addWidget(self._master_page())
        self.stack.addWidget(self._references_page())
        self.stack.addWidget(self._summary_page())
        layout.addWidget(self.stack, 1)

        buttons = QHBoxLayout()
        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)
        self.back_button = QPushButton(_workspace_text("Anterior"))
        self.back_button.clicked.connect(self._back)
        buttons.addWidget(self.back_button)
        self.next_button = QPushButton(_workspace_text("Siguiente"))
        self.next_button.clicked.connect(self._next)
        buttons.addWidget(self.next_button)
        self.create_button = QPushButton(_workspace_text("Crear espacio de trabajo"))
        self.create_button.clicked.connect(self._create)
        buttons.addWidget(self.create_button)
        layout.addLayout(buttons)

        self.name_edit.textChanged.connect(self._update_validation)
        self.master_edit.textChanged.connect(self._update_validation)
        self.master_edit.textChanged.connect(self._update_master_info)
        self._show_step(0)

    def _identity_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        label = QLabel(_workspace_text("Nombre del espacio de trabajo"))
        label.setObjectName("workspaceMeta")
        layout.addWidget(label)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(_workspace_text("Nombre visible del espacio de trabajo"))
        layout.addWidget(self.name_edit)
        self.name_error = QLabel("")
        self.name_error.setObjectName("workspaceError")
        self.name_error.setWordWrap(True)
        layout.addWidget(self.name_error)
        layout.addStretch(1)
        return page

    def _master_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        label = QLabel("Directorio maestro")
        label.setObjectName("workspaceMeta")
        layout.addWidget(label)
        row = QHBoxLayout()
        self.master_edit = QLineEdit()
        self.master_edit.setPlaceholderText(_workspace_text("Ruta absoluta del árbol de trabajo Dev"))
        row.addWidget(self.master_edit, 1)
        browse = QPushButton(_workspace_text("Seleccionar…"))
        browse.clicked.connect(self._browse_master)
        row.addWidget(browse)
        layout.addLayout(row)
        self.master_error = QLabel("")
        self.master_error.setObjectName("workspaceError")
        self.master_error.setWordWrap(True)
        layout.addWidget(self.master_error)
        self.master_info = QLabel("")
        self.master_info.setObjectName("workspaceMeta")
        self.master_info.setWordWrap(True)
        layout.addWidget(self.master_info)
        layout.addStretch(1)
        return page

    def _references_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        self.refs_scroll = QScrollArea()
        self.refs_scroll.setObjectName("workspaceScroll")
        self.refs_scroll.setWidgetResizable(True)
        self.refs_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.refs_container = QWidget()
        self.refs_layout = QVBoxLayout(self.refs_container)
        self.refs_layout.setContentsMargins(0, 0, 0, 0)
        self.refs_layout.setSpacing(8)
        self.refs_scroll.setWidget(self.refs_container)
        layout.addWidget(self.refs_scroll, 1)
        add = QPushButton(_workspace_text("+ Agregar directorio de referencia"))
        add.clicked.connect(self._add_reference)
        layout.addWidget(add, 0, Qt.AlignLeft)
        return page

    def _summary_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        self.summary_label = QLabel("")
        self.summary_label.setObjectName("workspaceSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        return page

    def _show_step(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.progress.setValue(index + 1)
        title, subtitle = self.STEP_TITLES[index]
        self.step_counter.setText(f"Paso {index + 1} de 4")
        self.step_title.setText(title)
        self.step_subtitle.setText(subtitle)
        self.back_button.setVisible(index > 0)
        self.next_button.setVisible(index < 3)
        self.create_button.setVisible(index == 3)
        if index == 1:
            self._update_master_info()
        elif index == 2:
            self._refresh_references()
        elif index == 3:
            self._refresh_summary()
        self._update_validation()

    def _update_validation(self) -> None:
        if not hasattr(self, "next_button"):
            return
        index = self.stack.currentIndex()
        if index == 0:
            error = self._name_error()
            self.name_error.setText(
                error if self.name_edit.text().strip() else ""
            )
            self.next_button.setEnabled(not error)
        elif index == 1:
            error = self._master_error()
            self.master_error.setText(error)
            self.next_button.setEnabled(not error)
        else:
            self.next_button.setEnabled(True)
        self.create_button.setEnabled(index == 3 and not self._name_error() and not self._master_error())

    def _name_error(self) -> str:
        name = self.name_edit.text().strip()
        if not name:
            return "Indique un nombre para el espacio de trabajo."
        for profile in list_profiles():
            if profile.name.strip().casefold() == name.casefold():
                return "Ya existe un espacio de trabajo con ese nombre."
        return ""

    def _master_error(self) -> str:
        try:
            _validate_work_dir(self.master_edit.text())
        except ProfileError as exc:
            return str(exc)
        return ""

    def _browse_master(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Seleccionar directorio maestro", self.master_edit.text()
        )
        if not directory:
            return
        self.master_edit.setText(os.path.abspath(directory))
        if not self.name_edit.text().strip():
            self.name_edit.setText(os.path.basename(os.path.normpath(directory)))

    def _next(self) -> None:
        index = self.stack.currentIndex()
        if index == 0 and self._name_error():
            return
        if index == 1 and self._master_error():
            return
        if index < 3:
            self._show_step(index + 1)

    def _back(self) -> None:
        index = self.stack.currentIndex()
        if index > 0:
            self._show_step(index - 1)

    def _update_master_info(self) -> None:
        path = self.master_edit.text().strip()
        if not path:
            self.master_info.setText("")
            return
        try:
            normalized = _validate_work_dir(path)
        except ProfileError:
            self.master_info.setText("")
            return
        try:
            count = sum(1 for _ in os.scandir(normalized))
        except OSError:
            count = 0
        parts = [
            f"Ruta: {normalized}",
            _workspace_text(
                "Contenido actual: %n elemento; no se modificará.",
                count,
            ),
            "Lectura y acceso disponibles." if os.access(normalized, os.R_OK | os.X_OK) else "Sin acceso de lectura/ejecución.",
        ]
        if not os.access(normalized, os.W_OK):
            parts.append("Sin permiso de escritura; algunas operaciones podrían no estar disponibles.")
        self.master_info.setText("\n".join(parts))

    def _clear_references(self) -> None:
        while self.refs_layout.count():
            item = self.refs_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _refresh_references(self) -> None:
        self._clear_references()
        if not self._sources:
            empty = QLabel(
                _workspace_text("Sin referencias. Puede crear el espacio de trabajo y agregarlas después.")
            )
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignCenter)
            self.refs_layout.addWidget(empty)
            return
        for source in self._sources:
            self.refs_layout.addWidget(self._wizard_reference_card(source))
        self.refs_layout.addStretch(1)

    def _wizard_reference_card(self, source: Source) -> QWidget:
        card = QFrame()
        card.setObjectName("workspaceCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 11, 14, 10)
        layout.setSpacing(6)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(_icon_label("folder"))
        name = QLabel(source.name)
        name.setObjectName("workspaceName")
        header.addWidget(name)
        header.addStretch(1)
        layout.addLayout(header)
        path = QLabel(_reference_location(source))
        path.setObjectName("workspacePath")
        path.setWordWrap(True)
        path.setToolTip(_reference_location(source))
        layout.addWidget(path)
        summary = QLabel(_source_summary(self._draft_profile(), source))
        summary.setObjectName("workspaceMeta")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        layout.addWidget(_separator(card))
        actions = QHBoxLayout()
        actions.setSpacing(6)
        edit = QPushButton(_workspace_text("Editar configuración"))
        edit.clicked.connect(
            lambda _checked=False, item=source: self._edit_reference(item)
        )
        remove = QPushButton("Quitar")
        remove.clicked.connect(
            lambda _checked=False, item=source: self._remove_reference(item)
        )
        actions.addWidget(edit)
        actions.addWidget(remove)
        actions.addStretch(1)
        layout.addLayout(actions)
        return card

    def _draft_profile(self) -> Profile:
        return Profile(
            id="draft",
            name=self.name_edit.text().strip(),
            work_dir=self.master_edit.text().strip(),
            sources=list(self._sources),
        )

    def _add_reference(self) -> None:
        from gipler.gui.profile_window import SourceDialog

        try:
            snapshot_capture = self._capture_snapshot
        except Exception as exc:
            QMessageBox.warning(
                self,
                _workspace_text("Captura no disponible"),
                "No se pudo preparar la captura del snapshot. Puede posponer "
                f"la inicialización.\n\n{type(exc).__name__}: {exc}",
            )
            snapshot_capture = None
        dialog = SourceDialog(
            None, self, self._sources, require_scope_postpone=True,
            snapshot_capture=snapshot_capture,
            workspace_id=self._profile_id,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        source = dialog.configured_source()
        if source is None:
            QMessageBox.warning(
                self,
                _workspace_text("Configuración incompleta"),
                _workspace_text("Indique un nombre y un directorio para comparar."),
            )
            return
        if not self._valid_reference_source(source):
            return
        source.order = len(self._sources)
        draft = self._draft_profile()
        try:
            draft.add_source(source)
        except ProfileError as exc:
            show_warning(self, _workspace_text("No se pudo agregar la referencia"), exc)
            return
        self._sources = draft.sources
        staged_snapshot = getattr(dialog, "staged_snapshot", None)
        if staged_snapshot is not None:
            self._staged_snapshots[source.id] = staged_snapshot
        else:
            self._staged_snapshots.pop(source.id, None)
        self._refresh_references()

    def _edit_reference(self, source: Source) -> None:
        from gipler.gui.profile_window import SourceDialog

        try:
            snapshot_capture = self._capture_snapshot
        except Exception:
            snapshot_capture = None
        dialog = SourceDialog(
            source, self, self._sources,
            snapshot_capture=snapshot_capture,
            workspace_id=self._profile_id,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dialog.configured_source()
        if updated is None:
            QMessageBox.warning(
                self,
                _workspace_text("Configuración incompleta"),
                _workspace_text("Indique un nombre y un directorio para comparar."),
            )
            return
        if not self._valid_reference_source(updated, ignore_id=source.id):
            return
        updated.id = source.id
        updated.order = source.order
        index = self._sources.index(source)
        self._sources[index] = updated
        staged_snapshot = getattr(dialog, "staged_snapshot", None)
        if staged_snapshot is not None:
            self._staged_snapshots[source.id] = staged_snapshot
        else:
            self._staged_snapshots.pop(source.id, None)
        self._refresh_references()

    def _valid_reference_source(self, source: Source, ignore_id: str = "") -> bool:
        if source.kind == "reference_directory":
            if not source.root or not os.path.isdir(source.root):
                QMessageBox.warning(
                    self,
                    _workspace_text("Directorio de referencia no disponible"),
                    _workspace_text("Seleccione un directorio existente y accesible."),
                )
                return False
            try:
                os.scandir(source.root).close()
            except OSError:
                QMessageBox.warning(
                    self,
                    _workspace_text("Directorio de referencia no accesible"),
                    _workspace_text("No se puede leer el directorio seleccionado."),
                )
                return False
            normalized = os.path.normcase(os.path.abspath(source.root))
            for existing in self._sources:
                if existing.id == ignore_id:
                    continue
                if existing.root and os.path.normcase(
                    os.path.abspath(os.path.expanduser(existing.root))
                ) == normalized:
                    QMessageBox.warning(
                        self,
                        _workspace_text("Referencia duplicada"),
                        _workspace_text("Ese directorio ya está configurado en este espacio de trabajo."),
                    )
                    return False
        return True

    def _remove_reference(self, source: Source) -> None:
        answer = QMessageBox.question(
            self,
            _workspace_text("Quitar directorio de referencia"),
            f"¿Quitar «{source.name}» de la configuración?\n\n"
            "El contenido físico del directorio no se borrará.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._sources.remove(source)
        self._staged_snapshots.pop(source.id, None)
        for order, item in enumerate(self._sources):
            item.order = order
        self._refresh_references()

    def _refresh_summary(self) -> None:
        name = html.escape(self.name_edit.text().strip())
        master = html.escape(self.master_edit.text().strip())
        lines = [
            "<b>Nombre:</b> " + (name or "(sin definir)"),
            "<b>Directorio maestro:</b> " + (master or "(sin definir)"),
            f"<b>Referencias:</b> {len(self._sources)}",
        ]
        if self._sources:
            lines.append("<b>Configuración de referencias</b>")
            for source in self._sources:
                lines.append(
                    "• <b>" + html.escape(source.name) + "</b><br>"
                    + html.escape(_reference_location(source)) + "<br>"
                    + html.escape(_source_summary(self._draft_profile(), source))
                    + "<br>" + html.escape(_baseline_text(source))
                )
        else:
            lines.append("Sin referencias configuradas.")
        self.summary_label.setText("<br><br>".join(lines))

    def _ensure_staging_capture(self):
        if self._staging_container is None:
            from gipler_engine.composition.container import build_engine

            self._staging_dir = tempfile.mkdtemp(
                prefix="gipler-reference-staging-"
            )
            self._staging_container = build_engine(
                self._staging_dir,
                os.path.join(self._staging_dir, "evidence.sqlite"),
                psr_path=os.path.join(self._staging_dir, "psr.sqlite"),
            )
        return self._staging_container.inventory_capture

    def _capture_snapshot(self, root: str, reference_id: str, cancellation):
        from gipler_engine.application.psr.staging import stage_reference_snapshot
        from gipler_engine.contracts.dto import CaptureRequest

        capture_service = self._ensure_staging_capture()
        capture = capture_service.capture(CaptureRequest(
            root_id=reference_id,
            root_path=root,
            revision_id=self._profile_id,
            normalization="nfc",
            cancellation=cancellation,
        ))
        return stage_reference_snapshot(
            workspace_id=self._profile_id,
            reference_id=reference_id,
            normalization="nfc",
            capture=capture,
        )

    def _cleanup_staging(self) -> None:
        container = self._staging_container
        self._staging_container = None
        if container is not None:
            try:
                container.facade.shutdown(timeout_seconds=1.0)
            except Exception:
                pass
        directory = self._staging_dir
        self._staging_dir = ""
        if directory:
            shutil.rmtree(directory, ignore_errors=True)

    def _finalize_staged_snapshots(self, profile: Profile) -> None:
        if not self._staged_snapshots:
            return
        from gipler.gui.main_window import _build_engine_container
        from gipler.gui.scope_initialization import ReferenceScopeInitializer
        from gipler.gui.workspace_context import WorkspaceContextAdapter

        container = None
        try:
            container = _build_engine_container(profile)
            if container is None:
                return
            adapter = WorkspaceContextAdapter(container.facade, profile.id)
            adapter.open(profile.id)
            for source in sorted(profile.sources, key=lambda item: item.order):
                snapshot = self._staged_snapshots.get(source.id)
                if snapshot is None:
                    continue
                try:
                    view = adapter.view or adapter.refresh()
                    container.facade.accept_staged_reference_snapshot(
                        snapshot, view.revision_id
                    )
                    initializer = ReferenceScopeInitializer(
                        self, adapter, container.facade
                    )
                    initializer.run(
                        profile.id,
                        source.id,
                        source.name,
                        accept_snapshot=False,
                    )
                except Exception as exc:
                    QMessageBox.warning(
                        self,
                        _workspace_text("Inicialización pendiente"),
                        f"La Reference «{source.name}» quedó guardada como "
                        "pendiente de inicialización.\n\n"
                        f"{type(exc).__name__}: {exc}",
                    )
        except Exception as exc:
            QMessageBox.warning(
                self,
                _workspace_text("Inicialización pendiente"),
                "El espacio de trabajo se guardó, pero no se pudo completar "
                f"la inicialización inicial:\n\n"
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            if container is not None:
                try:
                    container.facade.shutdown(timeout_seconds=1.0)
                except Exception:
                    pass

    def _create(self) -> None:
        name_error = self._name_error()
        master_error = self._master_error()
        if name_error or master_error:
            QMessageBox.warning(
                self,
                _workspace_text("Datos incompletos"),
                name_error or master_error,
            )
            return
        try:
            profile = make_profile(
                self.name_edit.text().strip(),
                _validate_work_dir(self.master_edit.text()),
                profile_id=self._profile_id,
            )
            for order, source in enumerate(self._sources):
                source.order = order
                profile.add_source(source)
            save_profile(profile)
        except (ProfileError, OSError) as exc:
            show_error(self, _workspace_text("No se pudo crear el espacio de trabajo"), exc)
            return
        self.created_profile_id = profile.id
        self._finalize_staged_snapshots(profile)
        answer = QMessageBox.question(
            self,
            _workspace_text("Espacio de trabajo creado"),
            f"El espacio de trabajo «{profile.name}» se creó correctamente.\n\n"
            "¿Desea activarlo ahora?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.activate_profile_id = profile.id
        self.accept()
