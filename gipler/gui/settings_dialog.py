"""Compact modal dialog for Gipler preferences."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.identity import apply_window_icon


def _settings_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Settings", source)


class SettingsDialog(QDialog):
    theme_changed = Signal(str)
    language_changed = Signal(str)
    recover_requested = Signal()
    authority_requested = Signal()

    def __init__(
        self,
        parent=None,
        *,
        theme: str | None = None,
        language: str | None = None,
        recover_enabled: bool = True,
    ):
        super().__init__(parent)
        from gipler.config import load_ui_language
        from gipler.gui.theme import load_preference

        self.setWindowTitle(_settings_text("Configuración"))
        self.setModal(True)
        self.setWindowModality(Qt.ApplicationModal)
        self.setMinimumWidth(420)
        self.setMaximumWidth(520)
        apply_window_icon(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        title = QLabel(_settings_text("Configuración"))
        title.setObjectName("settingsDialogTitle")
        layout.addWidget(title)

        appearance = self._section(
            layout,
            _settings_text("Apariencia"),
        )
        self.theme_box = QComboBox(appearance)
        for key, label in (
            ("oscuro", _settings_text("Oscuro")),
            ("claro", _settings_text("Claro")),
        ):
            self.theme_box.addItem(label, key)
        current_theme = theme or load_preference()
        index = self.theme_box.findData(current_theme)
        if index >= 0:
            self.theme_box.setCurrentIndex(index)
        self.theme_box.currentIndexChanged.connect(self._emit_theme)
        appearance.layout().addWidget(self.theme_box)

        language_section = self._section(
            layout,
            _settings_text("Idioma"),
        )
        self.language_box = QComboBox(language_section)
        for code, label in (
            ("system", _settings_text("Automático (sistema)")),
            ("es", _settings_text("Español")),
            ("en", _settings_text("English")),
        ):
            self.language_box.addItem(label, code)
        current_language = language or load_ui_language()
        index = self.language_box.findData(current_language)
        if index >= 0:
            self.language_box.setCurrentIndex(index)
        self.language_box.currentIndexChanged.connect(self._emit_language)
        language_section.layout().addWidget(self.language_box)

        maintenance = self._section(
            layout, _settings_text("Mantenimiento")
        )
        self.recover_button = QPushButton(
            _settings_text("Recuperar temporales huérfanos"),
            maintenance,
        )
        self.recover_button.setEnabled(recover_enabled)
        self.recover_button.clicked.connect(self.recover_requested.emit)
        maintenance.layout().addWidget(self.recover_button)

        advanced = self._section(
            layout, _settings_text("Coordinación duradera")
        )
        self.authority_button = QPushButton(
            _settings_text("Coordinación duradera"), advanced
        )
        self.authority_button.clicked.connect(
            self.authority_requested.emit
        )
        advanced.layout().addWidget(self.authority_button)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.addStretch(1)
        self.close_button = QPushButton(_settings_text("Cerrar"), self)
        self.close_button.clicked.connect(self.accept)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)

        self.adjustSize()

    @staticmethod
    def _section(parent_layout: QVBoxLayout, title: str) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        label = QLabel(title)
        label.setObjectName("settingsSectionTitle")
        layout.addWidget(label)
        separator = QFrame()
        separator.setObjectName("settingsSectionSeparator")
        separator.setFrameShape(QFrame.Shape.NoFrame)
        separator.setFixedHeight(1)
        layout.addWidget(separator)
        parent_layout.addWidget(container)
        return container

    def _emit_theme(self, _index: int) -> None:
        self.theme_changed.emit(str(self.theme_box.currentData()))

    def _emit_language(self, _index: int) -> None:
        self.language_changed.emit(str(self.language_box.currentData()))

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is None:
            return
        frame = self.frameGeometry()
        frame.moveCenter(parent.window().frameGeometry().center())
        self.move(frame.topLeft())
