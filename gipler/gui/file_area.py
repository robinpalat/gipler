"""Composición visual compartida del área de archivos.

Home y Diferencias usan estas mismas piezas y parámetros para la franja de
identificación de directorios, la cabecera de la lista y la base visual de
las filas. Los modelos, columnas, acciones y mecanismos de selección siguen
siendo propios de cada página.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

# -- parámetros visuales únicos -----------------------------------------
LIST_FONT_POINT_SIZE = 9.0
FILE_NAME_FONT_POINT_SIZE = 11.0
HEADER_FONT_POINT_SIZE = 9.0
ROW_VERTICAL_PADDING = 5
ROW_LEFT_PADDING = 4
ROW_RIGHT_PADDING = 8
ROW_SPACING = 0
HEADER_HEIGHT = 30
HEADER_VERTICAL_PADDING = 0
IDENTITY_ACTION_SPACING = 8
AREA_SPACING = 10
AREA_MARGINS = (12, 9, 12, 9)
PAGE_CONTENT_MARGINS = (5, 8, 21, 9)
TREE_INDENTATION = 12
TREE_AUXILIARY_INDENTATION = 20
IDENTITY_HEIGHT = 28
IDENTITY_BACKGROUND_HEIGHT = 28
IDENTITY_INNER_PADDING = 0

FILE_NAME_ROLE = Qt.ItemDataRole.UserRole + 40
FILE_MARKERS_ROLE = Qt.ItemDataRole.UserRole + 41


class FileNameItemDelegate(QStyledItemDelegate):
    """Render only file and directory names at the shared pixel size."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        name = index.data(FILE_NAME_ROLE)
        if name is None or index.column() != 0:
            return
        option.text = str(name)
        font = QFont(option.font)
        font.setPointSizeF(FILE_NAME_FONT_POINT_SIZE)
        option.font = font
        option.fontMetrics = QFontMetrics(font)

    def paint(self, painter, option, index) -> None:
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        widget = style_option.widget or option.widget
        style = widget.style() if widget is not None else QApplication.style()
        name = index.data(FILE_NAME_ROLE)
        if name is None or index.column() != 0:
            style.drawControl(
                QStyle.ControlElement.CE_ItemViewItem,
                style_option,
                painter,
                widget,
            )
            return

        marker = (
            str(index.data(FILE_MARKERS_ROLE) or "")
            if index.column() == 0
            else ""
        )
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, style_option, widget
        )
        if not text_rect.isValid() or text_rect.width() <= 0:
            text_rect = option.rect
        marker_text = f" {marker}" if marker else ""
        marker_font = QFont(option.font)
        marker_width = QFontMetrics(marker_font).horizontalAdvance(
            marker_text
        )
        if marker_text and marker_width < text_rect.width():
            name_metrics = QFontMetrics(style_option.font)
            available_name_width = max(
                0, text_rect.width() - marker_width
            )
            style_option.text = name_metrics.elidedText(
                style_option.text,
                style_option.textElideMode,
                available_name_width,
            )
        else:
            marker_text = ""
            marker_width = 0
        name_text = style_option.text
        name_metrics = QFontMetrics(style_option.font)
        available_name_width = max(
            0, text_rect.width() - marker_width
        )
        name_text = name_metrics.elidedText(
            name_text,
            style_option.textElideMode,
            available_name_width,
        )
        style_option.text = ""
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            style_option,
            painter,
            widget,
        )
        color_role = (
            QPalette.ColorRole.HighlightedText
            if style_option.state & QStyle.StateFlag.State_Selected
            else QPalette.ColorRole.Text
        )
        painter.save()
        painter.setPen(style_option.palette.color(color_role))
        painter.setFont(style_option.font)
        name_rect = text_rect.adjusted(0, 0, -marker_width, 0)
        painter.drawText(
            name_rect,
            int(style_option.displayAlignment),
            name_text,
        )
        if marker_text:
            name_width = name_metrics.horizontalAdvance(name_text)
            marker_rect = text_rect.adjusted(name_width, 0, 0, 0)
            painter.setFont(marker_font)
            painter.drawText(
                marker_rect,
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                ),
                marker_text,
            )
        painter.restore()


def configure_file_view(view) -> None:
    """Aplica tipografía y ritmo vertical comunes a una lista o árbol.

    No toca modelo, columnas ni selección: sólo presentación.
    """
    font = QFont(view.font())
    font.setPointSizeF(LIST_FONT_POINT_SIZE)
    view.setFont(font)
    view.setProperty("fileAreaContent", True)
    _refresh_style(view)
    if callable(getattr(view, "setIndentation", None)):
        view.setIndentation(TREE_INDENTATION)
    if callable(getattr(view, "setSpacing", None)):
        view.setSpacing(ROW_SPACING)
    if isinstance(view, QTreeView):
        delegate = view.itemDelegateForColumn(0) or view.itemDelegate()
        if not isinstance(delegate, FileNameItemDelegate):
            view.setItemDelegateForColumn(
                0, FileNameItemDelegate(view)
            )


def configure_file_header(header) -> None:
    """Tipografía común de las cabeceras nativas (QHeaderView)."""
    font = QFont(header.font())
    font.setPointSizeF(HEADER_FONT_POINT_SIZE)
    header.setFont(font)
    header.setFixedHeight(HEADER_HEIGHT)
    header.setProperty("fileAreaNativeHeader", True)
    _refresh_style(header)
    header.setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )


def _refresh_style(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


def row_padding(selector: str) -> str:
    """Regla QSS de padding común para los elementos de una vista."""
    return (
        f"{selector} {{ padding: {ROW_VERTICAL_PADDING}px "
        f"{ROW_RIGHT_PADDING}px {ROW_VERTICAL_PADDING}px "
        f"{ROW_LEFT_PADDING}px; }}"
    )


def file_area_styles(colors: dict[str, str]) -> str:
    """Theme-aware styles for the shared file-area widgets."""
    return f"""
QLabel#fileAreaHeaderLabel {{ color: {colors['texto']}; }}
QFrame#fileAreaHeaderDivider {{
    background: {colors['borde']}; border: none;
}}
QListWidget[fileAreaContent="true"]::item,
QTreeView[fileAreaContent="true"]::item {{
    padding: {ROW_VERTICAL_PADDING}px {ROW_RIGHT_PADDING}px
        {ROW_VERTICAL_PADDING}px {ROW_LEFT_PADDING}px;
    background: transparent;
}}
QHeaderView[fileAreaNativeHeader="true"]::section {{
    background: transparent; color: {colors['texto']};
    padding: {HEADER_VERTICAL_PADDING}px {ROW_RIGHT_PADDING}px
        {HEADER_VERTICAL_PADDING}px {ROW_LEFT_PADDING}px;
    border: none; border-bottom: 1px solid {colors['borde']};
}}
"""


class FileAreaHeader(QWidget):
    """Cabecera de lista compartida: columnas de texto y línea divisoria.

    Cada página decide sus etiquetas y qué columnas se alinean a la derecha;
    la geometría (altura, padding, separación y divisor) es común.
    """

    def __init__(
        self,
        labels: tuple[str, ...],
        parent=None,
        *,
        right_aligned: tuple[int, ...] = (),
    ) -> None:
        super().__init__(parent)
        self.setFixedHeight(HEADER_HEIGHT - 1)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            ROW_LEFT_PADDING, HEADER_VERTICAL_PADDING,
            ROW_RIGHT_PADDING, HEADER_VERTICAL_PADDING,
        )
        layout.setSpacing(IDENTITY_ACTION_SPACING)
        self.labels: dict[str, QLabel] = {}
        for index, text in enumerate(labels):
            label = QLabel(text)
            label.setObjectName("fileAreaHeaderLabel")
            font = QFont(label.font())
            font.setPointSizeF(HEADER_FONT_POINT_SIZE)
            label.setFont(font)
            if index in right_aligned:
                label.setAlignment(
                    Qt.AlignmentFlag.AlignRight
                    | Qt.AlignmentFlag.AlignVCenter
                )
            else:
                label.setAlignment(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                )
            layout.addWidget(label, 1 if index == 0 else 0)
            self.labels[text] = label
        self.divider = QFrame()
        self.divider.setObjectName("fileAreaHeaderDivider")
        self.divider.setFrameShape(QFrame.Shape.NoFrame)
        self.divider.setFixedHeight(1)


class FileArea(QWidget):
    """Plantilla independiente para una franja de directorio y su vista.

    Los widgets recibidos conservan sus propios modelos, selección y
    comportamiento. Los árboles mantienen su QHeaderView nativo.
    """

    def __init__(
        self,
        identity_widget: QWidget,
        content_widget: QWidget,
        parent=None,
        *,
        headers: tuple[str, ...] = (),
        right_aligned: tuple[int, ...] = (),
        file_view: QWidget | None = None,
        native_header: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._file_view = (
            content_widget if file_view is None else file_view
        )
        self._content_widget = content_widget
        self._native_header = native_header
        self._context_action: QWidget | None = None
        self.context_action_host: QWidget | None = None
        self.context_action_layout: QHBoxLayout | None = None

        configure_file_view(self._file_view)
        if self._native_header is not None:
            configure_file_header(self._native_header)

        self.identity_row = QWidget(self)
        identity_layout = QHBoxLayout(self.identity_row)
        identity_layout.setContentsMargins(0, 0, 0, 0)
        identity_layout.setSpacing(0)
        identity_layout.addWidget(
            identity_widget, 0, Qt.AlignmentFlag.AlignVCenter
        )
        identity_layout.addStretch(1)
        self._identity_layout = identity_layout

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(AREA_SPACING)
        layout.addWidget(self.identity_row, 0)

        self.header: FileAreaHeader | None = None
        self.header_divider: QFrame | None = None
        self.content_host: QWidget
        self._content_layout: QVBoxLayout | None = None
        if headers:
            self.header = FileAreaHeader(
                headers, right_aligned=right_aligned, parent=self
            )
            self.header_divider = self.header.divider
            self.content_host = QWidget(self)
            self._content_layout = QVBoxLayout(self.content_host)
            self._content_layout.setContentsMargins(0, 0, 0, 0)
            self._content_layout.setSpacing(0)
            self._content_layout.addWidget(self.header)
            self._content_layout.addWidget(self.header_divider)
            self._content_layout.addWidget(content_widget, 1)
        else:
            self.content_host = content_widget
        layout.addWidget(self.content_host, 1)

    def set_context_action(self, widget: QWidget | None) -> None:
        if widget is self._context_action:
            return
        if self._context_action is not None:
            if self.context_action_layout is not None:
                self.context_action_layout.removeWidget(self._context_action)
            self._context_action.setVisible(False)
        self._context_action = widget
        if widget is None:
            self._identity_layout.setSpacing(0)
            if self.context_action_host is not None:
                self.context_action_host.setVisible(False)
            return
        self._identity_layout.setSpacing(IDENTITY_ACTION_SPACING)
        if self.context_action_host is None:
            host = QWidget(self.identity_row)
            host.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            action_layout = QHBoxLayout(host)
            action_layout.setContentsMargins(0, 0, 0, 0)
            action_layout.setSpacing(0)
            self._identity_layout.insertWidget(
                self._identity_layout.count() - 1,
                host,
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            self.context_action_host = host
            self.context_action_layout = action_layout
        self.context_action_host.setVisible(True)
        self.context_action_layout.addWidget(
            widget, 0, Qt.AlignmentFlag.AlignVCenter
        )

    def set_content_widget(self, widget: QWidget) -> None:
        if widget is self._content_widget:
            return
        if self._content_layout is not None:
            self._content_layout.removeWidget(self._content_widget)
            self._content_layout.addWidget(widget, 1)
        else:
            layout = self.layout()
            layout.removeWidget(self._content_widget)
            layout.insertWidget(1, widget, 1)
        self._content_widget.setVisible(False)
        self._content_widget = widget
        self._content_widget.setVisible(True)

    def set_hierarchy_mode(self, auxiliary: bool) -> None:
        set_indentation = getattr(self._file_view, "setIndentation", None)
        if callable(set_indentation):
            set_indentation(
                TREE_AUXILIARY_INDENTATION
                if auxiliary
                else TREE_INDENTATION
            )
