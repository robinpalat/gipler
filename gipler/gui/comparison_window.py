"""Ventana independiente de comparación (doble clic).

Reutiliza diff_view.DiffViewer (dos columnas, colores, scroll
sincronizado). Casos: texto, binario (metadatos), idéntico (mensaje),
nuevo/ausente (contraparte ausente), errores de lectura.
"""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QTimer, Qt
from PySide6.QtGui import (
    QAction,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPalette,
    QShortcut,
    QTextOption,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gipler.comparator import make_diff
from gipler.gui.comparison_io import (
    atomic_write_text,
    changed_since,
    file_signature,
)
from gipler.gui.editable_diff_view import (
    SIDE_LEFT,
    SIDE_RIGHT,
    EditableDiffViewer,
)
from gipler.gui.identity import apply_window_icon
from gipler.report import Row, RowMeta, display_axis_b

AXIS_A_LABELS = {
    "new_in_dev": "Nuevo en Dev",
    "modified_in_dev": "Modificado en Dev",
    "identical": "Idéntico",
    "missing_in_dev": "Ausente en Dev",
    "not_comparable": "No comparable",
    "n/a": "No aplica",
}
AXIS_B_LABELS = {
    "tracked_clean": "Tracked sin cambios",
    "tracked_modified": "Modificado en Git",
    "untracked": "Sin seguimiento",
    "ignored": "Ignorado",
    "n/a": "No aplica",
    "UNTRACKED": "Sin seguimiento",
    "STAGED_AND_UNSTAGED": "Preparado y con cambios pendientes",
}
NO_VALUE = "No disponible"


DEFAULT_DIFF_GEOMETRY = QRect(0, 0, 1240, 800)
MIN_DIFF_WIDTH = 480
MIN_DIFF_HEIGHT = 320
SAFE_MARGIN = 24


def _compare_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Compare", source)


def _overlap_area(rect: QRect, area: QRect) -> int:
    intersection = rect.intersected(area)
    if intersection.isEmpty():
        return 0
    return intersection.width() * intersection.height()


def _screen_for_rect(rect: QRect):
    screens = QGuiApplication.screens()
    if not screens:
        return None
    return max(screens, key=lambda screen: _overlap_area(rect, screen.availableGeometry()))


def _safe_geometry(screen) -> QRect:
    area = screen.availableGeometry()
    width = min(
        DEFAULT_DIFF_GEOMETRY.width(),
        max(MIN_DIFF_WIDTH, area.width() - 2 * SAFE_MARGIN),
    )
    height = min(
        DEFAULT_DIFF_GEOMETRY.height(),
        max(MIN_DIFF_HEIGHT, area.height() - 2 * SAFE_MARGIN),
    )
    width = min(width, area.width())
    height = min(height, area.height())
    return QRect(
        area.x() + (area.width() - width) // 2,
        area.y() + (area.height() - height) // 2,
        width,
        height,
    )


def _clamp_geometry(rect: QRect, area: QRect) -> QRect:
    width = min(rect.width(), area.width())
    height = min(rect.height(), area.height())
    x = min(max(rect.x(), area.left()), area.right() - width + 1)
    y = min(max(rect.y(), area.top()), area.bottom() - height + 1)
    return QRect(x, y, width, height)


def _geometry_is_usable(rect: QRect, area: QRect) -> bool:
    if rect.width() < MIN_DIFF_WIDTH or rect.height() < MIN_DIFF_HEIGHT:
        return False
    visible = rect.intersected(area)
    if visible.width() < 160 or visible.height() < 120:
        return False
    title_bar = QRect(rect.x(), rect.y(), rect.width(), min(40, rect.height()))
    return not title_bar.intersected(area).isEmpty()


def _selectable_label(
    text: str,
    font: QFont,
    *,
    secondary: bool = False,
    wrap: bool = False,
) -> QLabel:
    label = QLabel(str(text or ""))
    label.setFont(font)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(wrap)
    label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
    label.setTextInteractionFlags(
        Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
    )
    label.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    if secondary:
        label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return label


class _WrappedSelectableText(QTextEdit):
    """Texto de una o varias líneas que no ensancha la ventana."""

    def __init__(self, text: str, font: QFont, *, secondary: bool = False):
        super().__init__()
        self._secondary = secondary
        self._style_guard = False
        self.setReadOnly(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(0)
        self.setFont(font)
        self.document().setDocumentMargin(0)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.setPlainText(str(text or ""))
        self._apply_color()
        self._update_height()

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:
        self.setPlainText(str(text or ""))
        self._update_height()

    def _apply_color(self) -> None:
        if self._style_guard:
            return
        self._style_guard = True
        try:
            role = (
                QPalette.ColorRole.PlaceholderText
                if self._secondary
                else QPalette.ColorRole.Text
            )
            color = self.palette().color(role).name()
            self.setStyleSheet(
                "QTextEdit { background: transparent; border: none; "
                f"padding: 0; color: {color}; }}"
            )
        finally:
            self._style_guard = False

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._apply_color()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._update_height()

    def _update_height(self) -> None:
        width = max(1, self.viewport().width() or self.width())
        self.document().setTextWidth(width)
        height = int(self.document().size().height()) + 2
        self.setFixedHeight(max(height, self.fontMetrics().height() + 2))


def _axis_label(value: str, labels: dict[str, str]) -> str:
    return labels.get(value, value or NO_VALUE)


def _git_axis_b_label(value: str) -> str:
    return AXIS_B_LABELS.get(value, display_axis_b(value) or NO_VALUE)


def _meta_from_path(path: str) -> RowMeta:
    if not path or not os.path.lexists(path):
        return RowMeta(exists=False)
    try:
        st = os.lstat(path)
    except OSError:
        return RowMeta(exists=False)
    if os.path.islink(path):
        kind = "symlink"
        target = os.readlink(path)
    elif os.path.isdir(path):
        kind = "dir"
        target = ""
    else:
        kind = "file"
        target = ""
    return RowMeta(
        exists=True,
        kind=kind,
        size=st.st_size,
        mtime=st.st_mtime,
        mode=st.st_mode & 0o777,
        link_target=target,
    )


def _kind_label(meta: RowMeta) -> str:
    return {
        "file": "Archivo",
        "symlink": "Enlace simbólico",
        "dir": "Directorio",
    }.get(meta.kind, "No disponible")


def _format_size(size: int) -> str:
    if size < 0:
        return NO_VALUE
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TiB":
            exact = f"{size:,}".replace(",", ".")
            return f"{value:.1f} {unit} · {exact} B"
    return f"{size} B"


def _format_mtime(mtime: float) -> str:
    if not mtime:
        return NO_VALUE
    try:
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return NO_VALUE


def _format_permissions(mode: int) -> str:
    return f"{mode:03o}"


def _format_attributes(meta: RowMeta) -> str:
    attrs = [
        "Ejecutable" if meta.mode & 0o111 else "No ejecutable",
        "Escritura" if meta.mode & 0o200 else "Solo lectura",
    ]
    return " · ".join(attrs)


def _format_link(meta: RowMeta) -> str:
    return meta.link_target if meta.kind == "symlink" else "No aplica"


class ComparisonWindow(QMainWindow):
    def __init__(self, row: Row, dev_root: str, repo_root: str, parent=None):
        super().__init__(parent)
        apply_window_icon(self)
        self.row = row
        self.dev_root = dev_root
        self.repo_root = repo_root
        from gipler.config import get_settings

        s = get_settings()
        geometry = s.value("diff_window/geometry")
        state = s.value("diff_window/state")
        restored = bool(geometry) and self.restoreGeometry(geometry)
        if state:
            self.restoreState(state)
        if restored:
            self._ensure_visible_geometry()
        else:
            self._apply_safe_geometry()
        self.setWindowTitle(f"{row.path}[*]")
        self.setWindowModified(False)
        self._paths = {SIDE_LEFT: "", SIDE_RIGHT: ""}
        self._baselines: dict[str, tuple | None] = {
            SIDE_LEFT: None,
            SIDE_RIGHT: None,
        }
        self._text_available = False
        self._raw_texts: tuple[str, str] | None = None
        self._merge_window = None
        base_size = self.font().pointSizeF()
        if base_size <= 0:
            base_size = 10.0
        self._body_font = QFont(self.font())
        self._body_font.setPointSizeF(max(8.0, base_size - 0.8))
        self._small_font = QFont(self._body_font)
        self._small_font.setPointSizeF(max(7.5, base_size - 1.3))
        self._state_header_font = QFont(self._small_font)
        self._state_header_font.setBold(True)
        self._file_font = QFont(self.font())
        self._file_font.setPointSizeF(max(9.5, base_size + 0.9))
        self._file_font.setBold(True)

        self._meta_a = row.meta_a or _meta_from_path(
            os.path.join(dev_root, row.path) if dev_root else ""
        )
        self._meta_b = row.meta_b or _meta_from_path(
            os.path.join(repo_root, row.path) if repo_root else ""
        )
        self.diff = EditableDiffViewer()
        self.diff.set_pane_titles("Estado A · Dev", "Estado B · Repositorio")
        self.diff.modified_changed.connect(self._update_modified_indicator)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_compare_text("Buscar en diferencias…"))
        self.search.setFixedWidth(280)
        self.search.setVisible(False)
        self.search.textChanged.connect(self._find)
        self.search_close = QToolButton()
        self.search_close.setText("×")
        self.search_close.setToolTip(_compare_text("Cerrar búsqueda"))
        self.search_close.setAccessibleName(_compare_text("Cerrar búsqueda"))
        self.search_close.setAutoRaise(True)
        self.search_close.setFixedSize(24, 24)
        self.search_close.setVisible(False)
        self.search_close.clicked.connect(self._close_search)
        compact_button_style = (
            "QToolButton { border: none; background: transparent; padding: 2px; }"
        )
        self.search_close.setStyleSheet(compact_button_style)
        self.search_button = QToolButton()
        search_icon = QIcon.fromTheme("edit-find")
        if search_icon.isNull():
            self.search_button.setText("⌕")
        else:
            self.search_button.setIcon(search_icon)
        self.search_button.setToolTip(_compare_text("Buscar en diferencias (Ctrl+F)"))
        self.search_button.setAccessibleName(_compare_text("Buscar en diferencias"))
        self.search_button.setAutoRaise(True)
        self.search_button.setFixedSize(28, 28)
        self.search_button.setStyleSheet(compact_button_style)
        self.search_button.clicked.connect(self._toggle_search)
        self.search_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self.search_shortcut.activated.connect(self._open_search)

        self._build_edit_controls()
        self.metadata_toggle = QToolButton()
        self.metadata_toggle.setCheckable(True)
        self.metadata_toggle.setChecked(False)
        self.metadata_toggle.setText("▸")
        self.metadata_toggle.setAccessibleName(_compare_text("Mostrar detalles de metadatos"))
        self.metadata_toggle.setToolTip(
            _compare_text("Mostrar u ocultar la tabla comparativa de metadatos")
        )
        self.metadata_toggle.setFont(self._file_font)
        self.metadata_toggle.setFixedSize(28, 28)
        self.metadata_toggle.setAutoRaise(True)
        self.metadata_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.metadata_toggle.setStyleSheet(
            "QToolButton, QToolButton:hover, QToolButton:checked { "
            "border: none; background: transparent; padding: 0; }"
        )
        self.metadata_toggle.toggled.connect(self._toggle_metadata)

        self.vertical_splitter = QSplitter(Qt.Vertical)
        info_box = QWidget()
        self.info_box = info_box
        vert = QVBoxLayout(info_box)
        vert.setContentsMargins(8, 6, 8, 6)
        vert.setSpacing(3)
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)
        file_box = QVBoxLayout()
        file_box.setContentsMargins(0, 0, 0, 0)
        file_box.setSpacing(1)
        file_name = os.path.basename(row.path.rstrip("/")) or row.path
        self.file_name_label = _WrappedSelectableText(
            file_name, self._file_font
        )
        self.file_path_label = _WrappedSelectableText(
            row.path, self._small_font, secondary=True
        )
        file_box.addWidget(self.file_name_label)
        file_box.addWidget(self.file_path_label)
        header_row.addLayout(file_box, 1)
        header_row.addWidget(self.save_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(
            self.transfer_left_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        header_row.addWidget(
            self.transfer_right_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        header_row.addWidget(self.merge_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(self.search)
        header_row.addWidget(self.search_close)
        header_row.addWidget(
            self.search_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        header_row.addWidget(
            self.metadata_toggle, 0, Qt.AlignmentFlag.AlignVCenter
        )
        vert.addLayout(header_row)

        self.metadata_panel = QWidget(self.info_box)
        metadata_layout = QVBoxLayout(self.metadata_panel)
        metadata_layout.setContentsMargins(0, 0, 0, 0)
        metadata_layout.setSpacing(2)
        self.metadata_grid = QGridLayout()
        self.metadata_grid.setContentsMargins(0, 0, 0, 0)
        self.metadata_grid.setHorizontalSpacing(10)
        self.metadata_grid.setVerticalSpacing(0)
        self._build_metadata_grid(self.metadata_grid)
        metadata_layout.addLayout(self.metadata_grid)
        self.metadata_panel.setVisible(False)
        vert.addWidget(self.metadata_panel)
        vert.addStretch(1)

        self.vertical_splitter.addWidget(info_box)
        self.vertical_splitter.addWidget(self.diff)
        self.vertical_splitter.setChildrenCollapsible(False)
        self.vertical_splitter.setStretchFactor(0, 0)
        self.vertical_splitter.setStretchFactor(1, 1)
        vs_state = s.value("diff_window/vertical_splitter_state")
        if vs_state:
            self.vertical_splitter.restoreState(vs_state)
        default_top = min(
            300, max(44, info_box.sizeHint().height())
        )
        total = sum(self.vertical_splitter.sizes()) or 800
        top = min(default_top, max(44, total - 240))
        self.vertical_splitter.setSizes([top, max(240, total - top)])
        self.vertical_splitter.splitterMoved.connect(self._on_vsplit_moved)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(3)
        layout.addWidget(self.vertical_splitter)
        self.setCentralWidget(central)
        self._fill()

    def _build_edit_controls(self) -> None:
        compact = (
            "QToolButton { border: none; background: transparent; padding: 2px; }"
        )
        self.save_button = QToolButton()
        save_icon = QIcon.fromTheme("document-save")
        if save_icon.isNull():
            self.save_button.setText("⤓")
        else:
            self.save_button.setIcon(save_icon)
        self.save_button.setToolTip(_compare_text("Guardar archivos…"))
        self.save_button.setAccessibleName(_compare_text("Guardar archivos"))
        self.save_button.setAutoRaise(True)
        self.save_button.setFixedSize(28, 28)
        self.save_button.setStyleSheet(compact)
        self.save_menu = QMenu(self)
        self.save_left_action = QAction(_compare_text("Guardar izquierdo"), self)
        self.save_left_action.setShortcut(QKeySequence("Ctrl+Alt+1"))
        self.save_left_action.triggered.connect(lambda: self._save_side(SIDE_LEFT))
        self.save_right_action = QAction(_compare_text("Guardar derecho"), self)
        self.save_right_action.setShortcut(QKeySequence("Ctrl+Alt+2"))
        self.save_right_action.triggered.connect(lambda: self._save_side(SIDE_RIGHT))
        self.save_both_action = QAction(_compare_text("Guardar ambos"), self)
        self.save_both_action.setShortcut(QKeySequence("Ctrl+Alt+S"))
        self.save_both_action.triggered.connect(self._save_both)
        self.save_left_as_action = QAction(_compare_text("Guardar izquierdo como…"), self)
        self.save_left_as_action.triggered.connect(
            lambda: self._save_side(SIDE_LEFT, save_as=True)
        )
        self.save_right_as_action = QAction(_compare_text("Guardar derecho como…"), self)
        self.save_right_as_action.triggered.connect(
            lambda: self._save_side(SIDE_RIGHT, save_as=True)
        )
        self.edit_action = QAction(_compare_text("Mostrar contenido editable"), self)
        self.edit_action.setEnabled(False)
        self.edit_action.triggered.connect(self._enable_editing)
        self.save_menu.addAction(self.edit_action)
        self.save_menu.addSeparator()
        self.save_menu.addAction(self.save_left_action)
        self.save_menu.addAction(self.save_right_action)
        self.save_menu.addAction(self.save_both_action)
        self.save_menu.addSeparator()
        self.save_menu.addAction(self.save_left_as_action)
        self.save_menu.addAction(self.save_right_as_action)
        for action in (
            self.save_left_action,
            self.save_right_action,
            self.save_both_action,
            self.save_left_as_action,
            self.save_right_as_action,
        ):
            self.addAction(action)
        self.save_button.setMenu(self.save_menu)
        self.save_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )

        self.transfer_left_button = QToolButton()
        self.transfer_left_button.setText("←")
        self.transfer_left_button.setToolTip(
            _compare_text("Traer la línea o bloque seleccionado del panel derecho")
        )
        self.transfer_left_button.setAccessibleName(_compare_text("Traer al panel izquierdo"))
        self.transfer_left_button.setAutoRaise(True)
        self.transfer_left_button.setFixedSize(28, 28)
        self.transfer_left_button.setStyleSheet(compact)
        self.transfer_left_button.clicked.connect(
            lambda: self._transfer(SIDE_RIGHT, SIDE_LEFT)
        )

        self.transfer_right_button = QToolButton()
        self.transfer_right_button.setText("→")
        self.transfer_right_button.setToolTip(
            _compare_text("Enviar la línea o bloque seleccionado al panel derecho")
        )
        self.transfer_right_button.setAccessibleName(_compare_text("Enviar al panel derecho"))
        self.transfer_right_button.setAutoRaise(True)
        self.transfer_right_button.setFixedSize(28, 28)
        self.transfer_right_button.setStyleSheet(compact)
        self.transfer_right_button.clicked.connect(
            lambda: self._transfer(SIDE_LEFT, SIDE_RIGHT)
        )

        self.merge_button = QToolButton()
        merge_icon = QIcon.fromTheme("document-merge")
        if merge_icon.isNull():
            self.merge_button.setText("⧉")
        else:
            self.merge_button.setIcon(merge_icon)
        self.merge_button.setToolTip(_compare_text("Combinar ambos archivos…"))
        self.merge_button.setAccessibleName(_compare_text("Combinar archivos"))
        self.merge_button.setAutoRaise(True)
        self.merge_button.setFixedSize(28, 28)
        self.merge_button.setStyleSheet(compact)
        self.merge_button.clicked.connect(self._open_merge)

    def _transfer(self, source: str, destination: str) -> None:
        if not self._text_available:
            return
        if self.diff.transfer(source, destination, replace=True):
            self._update_modified_indicator()

    def _enable_editing(self) -> None:
        if self._text_available or self._raw_texts is None:
            return
        left_text, right_text = self._raw_texts
        self.diff.load_texts(
            left_text,
            right_text,
            left="Estado A · Dev",
            right="Estado B · Repositorio",
            show_identical_message=False,
        )
        self._text_available = True
        self.edit_action.setEnabled(False)
        self._update_modified_indicator()

    def _update_modified_indicator(self) -> None:
        dirty = False
        try:
            dirty = self.diff.is_dirty()
        except Exception:
            dirty = False
        self.setWindowModified(bool(dirty))
        if not dirty:
            self.setWindowTitle(f"{self.row.path}[*]")

    def _original_paths(self) -> set[str]:
        return {
            os.path.realpath(path)
            for path in self._paths.values()
            if path
        }

    def _prompt_external_change(self, path: str) -> bool:
        answer = QMessageBox.question(
            self,
            _compare_text("Archivo modificado externamente"),
            f"El archivo cambió en disco desde que se abrió:\n{path}\n\n"
            "¿Desea sobrescribirlo con el contenido del editor?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _save_side(self, side: str, *, save_as: bool = False) -> bool:
        if not self._text_available:
            return False
        path = self._paths.get(side, "")
        if save_as or not path:
            suggested = path or os.path.join(
                self.dev_root if side == SIDE_LEFT else self.repo_root,
                os.path.basename(self.row.path),
            )
            selected, _filter = QFileDialog.getSaveFileName(
                self, "Guardar como", suggested
            )
            if not selected:
                return False
            path = selected
        else:
            if changed_since(path, self._baselines.get(side)):
                if not self._prompt_external_change(path):
                    return False
        text = self.diff.side_text(side)
        try:
            signature = atomic_write_text(path, text)
        except OSError as exc:
            QMessageBox.critical(
                self, _compare_text("No se pudo guardar"), f"{path}\n\n{exc}"
            )
            return False
        self._paths[side] = path
        self._baselines[side] = signature
        self.diff.mark_saved(side)
        self._update_modified_indicator()
        return True

    def _save_both(self) -> bool:
        if not self._text_available:
            return False
        saved = True
        for side in (SIDE_LEFT, SIDE_RIGHT):
            if not self._save_side(side):
                saved = False
                break
        return saved

    def _open_merge(self) -> None:
        if not self._text_available:
            QMessageBox.information(
                self,
                "Combinar archivos",
                _compare_text("La combinación requiere dos archivos de texto disponibles."),
            )
            return
        from gipler.gui.merge_window import MergeWindow

        left_text, right_text = self.diff.texts()
        base_dir = os.path.dirname(self._paths.get(SIDE_RIGHT, "")) or self.repo_root
        base_name = os.path.basename(self.row.path.rstrip("/")) or "resultado"
        suggested = os.path.join(base_dir, f"{base_name}.merge")
        self._merge_window = MergeWindow(
            left_text,
            right_text,
            left_label="Estado A · Dev",
            right_label="Estado B · Repositorio",
            left_path=self._paths.get(SIDE_LEFT, ""),
            right_path=self._paths.get(SIDE_RIGHT, ""),
            suggested_path=suggested,
            parent=self,
        )
        self._merge_window.show()
        self._merge_window.raise_()
        self._merge_window.activateWindow()

    def _metadata_rows(self) -> list[tuple[str, str, str]]:
        a = self._meta_a
        b = self._meta_b
        rows: list[tuple[str, str, str]] = [
            (
                "Estado",
                _axis_label(self.row.axis_a, AXIS_A_LABELS),
                _git_axis_b_label(self.row.axis_b),
            )
        ]
        if not a.exists or not b.exists:
            rows.append(
                (
                    "Existencia",
                    "Sí" if a.exists else "No",
                    "Sí" if b.exists else "No",
                )
            )
            return rows

        if a.kind != b.kind:
            rows.append(("Tipo", _kind_label(a), _kind_label(b)))
        if a.size != b.size:
            rows.append(
                ("Tamaño", _format_size(a.size), _format_size(b.size))
            )
        if a.mtime != b.mtime:
            rows.append(
                (
                    "Fecha y hora",
                    _format_mtime(a.mtime),
                    _format_mtime(b.mtime),
                )
            )
        if a.mode != b.mode:
            rows.append(
                (
                    "Permisos",
                    _format_permissions(a.mode),
                    _format_permissions(b.mode),
                )
            )
        attrs_a = _format_attributes(a)
        attrs_b = _format_attributes(b)
        if attrs_a != attrs_b:
            rows.append(("Atributos", attrs_a, attrs_b))
        if (
            a.kind == "symlink"
            and b.kind == "symlink"
            and a.link_target != b.link_target
        ):
            rows.append(
                (
                    "Enlace",
                    _format_link(a),
                    _format_link(b),
                )
            )
        return [
            row
            for row in rows
            if all(
                value and value not in (NO_VALUE, "No aplica")
                for value in row[1:]
            )
        ]

    def _build_metadata_grid(self, grid: QGridLayout) -> None:
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 0)
        grid.setColumnStretch(2, 1)

        grid.addWidget(
            _selectable_label("Metadatos", self._state_header_font),
            0,
            0,
        )
        a_header = _selectable_label(
            "Estado A · Dev", self._state_header_font
        )
        a_header.setToolTip(f"Código: {self.row.axis_a}")
        b_header = _selectable_label(
            "Estado B · Repositorio", self._state_header_font
        )
        b_header.setToolTip(f"Código: {self.row.axis_b}")
        grid.addWidget(a_header, 0, 1)
        grid.addWidget(b_header, 0, 2)

        rows = self._metadata_rows()
        a_metrics = QFontMetrics(self._body_font)
        a_width = QFontMetrics(self._state_header_font).horizontalAdvance(
            "Estado A · Dev"
        )
        for _label, a_value, _b_value in rows:
            a_width = max(a_width, a_metrics.horizontalAdvance(a_value))
        grid.setColumnMinimumWidth(1, min(200, a_width + 4))
        for index, (label, a_value, b_value) in enumerate(rows, start=1):
            grid.addWidget(
                _selectable_label(
                    label, self._small_font, secondary=True
                ),
                index,
                0,
            )
            grid.addWidget(
                _selectable_label(a_value, self._body_font, wrap=True),
                index,
                1,
            )
            grid.addWidget(
                _selectable_label(b_value, self._body_font, wrap=True),
                index,
                2,
            )

    def _toggle_metadata(self, expanded: bool) -> None:
        self.metadata_panel.setVisible(bool(expanded))
        chevron = "▾" if expanded else "▸"
        self.metadata_toggle.setText(chevron)
        self.metadata_toggle.setAccessibleName(
            "Ocultar detalles de metadatos"
            if expanded
            else "Mostrar detalles de metadatos"
        )
        QTimer.singleShot(0, self._fit_header_height)

    def _fit_header_height(self) -> None:
        layout = self.info_box.layout()
        if layout is not None:
            layout.activate()
        hint = max(44, self.info_box.sizeHint().height())
        sizes = self.vertical_splitter.sizes()
        total = sum(sizes) or 800
        minimum_diff = 120 if self.metadata_panel.isVisible() else 240
        top = min(hint, max(44, total - minimum_diff))
        self.vertical_splitter.setSizes([top, total - top])

    def _apply_safe_geometry(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.setGeometry(DEFAULT_DIFF_GEOMETRY)
            return
        self.setGeometry(_safe_geometry(screen))

    def _ensure_visible_geometry(self) -> None:
        frame = self.frameGeometry()
        screen = _screen_for_rect(frame)
        if screen is None:
            self._apply_safe_geometry()
            return
        area = screen.availableGeometry()
        if not _geometry_is_usable(frame, area):
            self.setGeometry(_safe_geometry(screen))
            return
        clamped = _clamp_geometry(frame, area)
        if clamped != frame:
            self.setGeometry(clamped)

    def _open_search(self) -> None:
        self.search.setVisible(True)
        self.search_close.setVisible(True)
        self.search.setFocus()
        self.search.selectAll()

    def _close_search(self) -> None:
        self.search.clear()
        self.search.setVisible(False)
        self.search_close.setVisible(False)

    def _toggle_search(self) -> None:
        if self.search.isVisible():
            self._close_search()
        else:
            self._open_search()

    def _on_vsplit_moved(self, _, index) -> None:
        from gipler.config import get_settings

        s = get_settings()
        s.setValue("diff_window/vertical_splitter_state", self.vertical_splitter.saveState())
        # Guardar también la geometría general (ventana activa).
        s.setValue("diff_window/geometry", self.saveGeometry())
        s.setValue("diff_window/state", self.saveState())

    def closeEvent(self, event) -> None:
        if not self._confirm_close_with_changes():
            event.ignore()
            return
        from gipler.config import get_settings

        s = get_settings()
        s.setValue("diff_window/geometry", self.saveGeometry())
        s.setValue("diff_window/state", self.saveState())
        s.setValue("diff_window/vertical_splitter_state", self.vertical_splitter.saveState())
        s.setValue("diff_window/splitter_state", self.diff.splitter.saveState())
        s.sync()
        super().closeEvent(event)

    def _confirm_close_with_changes(self) -> bool:
        try:
            dirty_sides = self.diff.dirty_sides()
        except Exception:
            dirty_sides = ()
        if not dirty_sides:
            return True
        answer = QMessageBox.question(
            self,
            _compare_text("Cambios sin guardar"),
            _compare_text("Hay modificaciones sin guardar en uno o ambos paneles.\n"
            "¿Desea guardarlas antes de cerrar?"),
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Discard:
            return True
        for side in dirty_sides:
            if not self._save_side(side):
                return False
        return True

    def _fill(self) -> None:
        r = self.row
        dev_path = os.path.join(self.dev_root, r.path)
        repo_path = os.path.join(self.repo_root, r.path) if self.repo_root else ""
        in_dev = os.path.lexists(dev_path)
        in_repo = bool(repo_path and os.path.lexists(repo_path))
        self._paths = {
            SIDE_LEFT: dev_path if in_dev else "",
            SIDE_RIGHT: repo_path if in_repo else "",
        }
        self._baselines = {
            SIDE_LEFT: file_signature(dev_path) if in_dev else None,
            SIDE_RIGHT: file_signature(repo_path) if in_repo else None,
        }
        self._text_available = False
        self._raw_texts = None
        if hasattr(self, "edit_action"):
            self.edit_action.setEnabled(False)
        if in_dev and in_repo:
            # Binario en sentido operativo: contiene NUL o no es UTF-8.
            is_binary = False
            for p in (dev_path, repo_path):
                with open(p, "rb") as f:
                    data = f.read()
                if b"\x00" in data:
                    is_binary = True
                    break
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    is_binary = True
                    break
            if is_binary:
                from gipler.gui.inspector import Inspector

                meta_lines = []
                for label, path in (("Dev", dev_path), ("Repo", repo_path)):
                    meta = Inspector._meta(path)
                    meta_lines.append(
                        f"{label}: " + Inspector._fmt(meta).replace("\n", ", ")
                    )
                self.diff.set_message(
                    "(binario — sin diff textual) " + meta_lines[0],
                    "(binario — sin diff textual) " + meta_lines[1],
                )
                return
            if r.axis_a == "identical":
                try:
                    with open(dev_path, encoding="utf-8") as f:
                        devt = f.read()
                    with open(repo_path, encoding="utf-8") as f:
                        repot = f.read()
                except (OSError, UnicodeDecodeError):
                    devt = repot = None
                if devt is not None:
                    self._raw_texts = (devt, repot)
                    self.edit_action.setEnabled(True)
                message = "(idéntico en ambos lados — sin diferencias)"
                self.diff.set_message(message, message)
                return
            with open(dev_path, encoding="utf-8") as f:
                devt = f.read()
            with open(repo_path, encoding="utf-8") as f:
                repot = f.read()
            self._baselines = {
                SIDE_LEFT: file_signature(dev_path),
                SIDE_RIGHT: file_signature(repo_path),
            }
            self.diff.load_texts(
                devt,
                repot,
                left="Estado A · Dev",
                right="Estado B · Repositorio",
            )
            self._text_available = True
            self.edit_action.setEnabled(False)
        else:
            if in_dev:
                msg = "(nuevo en Dev — sin contraparte en el repositorio)"
            elif in_repo:
                msg = "(ausente en Dev — solo existe en el repositorio)"
            else:
                msg = "(no disponible en ningún lado)"
            left_text = ""
            right_text = ""
            try:
                if in_dev:
                    with open(dev_path, encoding="utf-8") as f:
                        left_text = f.read()
                elif in_repo:
                    with open(repo_path, encoding="utf-8") as f:
                        right_text = f.read()
            except (OSError, UnicodeDecodeError):
                left_text = right_text = None
            if left_text is not None:
                self._raw_texts = (left_text, right_text)
                self.edit_action.setEnabled(True)
            self.diff.set_message(msg, msg)
        self._update_modified_indicator()

    def _find(self) -> None:
        text = self.search.text()
        if text:
            self.diff.find_first(text)
