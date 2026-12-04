"""Visor de diferencias en dos paneles con selección de texto.

Dev a la izquierda, repositorio a la derecha, con QSplitter horizontal
persistido en QSettings. Desplazamiento vertical sincronizado; horizontal
independiente. Resalta diferencias por línea, conserva numeración y permite
seleccionar/copiar el texto de cada panel sin perder el resaltado.
"""
from __future__ import annotations

import difflib

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QPainter,
    QPalette,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


DIFF_THEME_COLORS = {
    "oscuro": {
        "added_bg": "#243B2E",
        "added_fg": "#A7E3B3",
        "removed_bg": "#42262A",
        "removed_fg": "#F0B0B4",
    },
    "claro": {
        "added_bg": "#E3F4E7",
        "added_fg": "#14532D",
        "removed_bg": "#FBE4E5",
        "removed_fg": "#7F1D1D",
    },
}


def align_lines(
    dev_lines: list[str],
    repo_lines: list[str],
    added_bg: QColor,
    added_fg: QColor,
    removed_bg: QColor,
    removed_fg: QColor,
) -> dict[str, list]:
    """Alinea dos listas de líneas por opcodes.

    Devuelve las filas y estilos de ambos paneles, los marcadores de
    gutter y la correspondencia de cada fila con su línea lógica
    (``None`` para las filas de relleno usadas para alinear).
    """
    left_rows: list[str] = []
    right_rows: list[str] = []
    left_styles: list[tuple[QColor | None, QColor | None]] = []
    right_styles: list[tuple[QColor | None, QColor | None]] = []
    left_markers: list[str] = []
    right_markers: list[str] = []
    left_map: list[int | None] = []
    right_map: list[int | None] = []
    matcher = difflib.SequenceMatcher(a=repo_lines, b=dev_lines)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                left_rows.append(dev_lines[j1 + k])
                right_rows.append(repo_lines[i1 + k])
                left_styles.append((None, None))
                right_styles.append((None, None))
                left_markers.append("")
                right_markers.append("")
                left_map.append(j1 + k)
                right_map.append(i1 + k)
        elif tag == "delete":
            for k in range(i2 - i1):
                left_rows.append("")
                right_rows.append(repo_lines[i1 + k])
                left_styles.append((None, None))
                right_styles.append((removed_bg, removed_fg))
                left_markers.append("")
                right_markers.append("−")
                left_map.append(None)
                right_map.append(i1 + k)
        elif tag == "insert":
            for k in range(j2 - j1):
                left_rows.append(dev_lines[j1 + k])
                right_rows.append("")
                left_styles.append((added_bg, added_fg))
                right_styles.append((None, None))
                left_markers.append("+")
                right_markers.append("")
                left_map.append(j1 + k)
                right_map.append(None)
        elif tag == "replace":
            max_n = max(i2 - i1, j2 - j1)
            for k in range(max_n):
                has_left = j1 + k < j2
                has_right = i1 + k < i2
                left_rows.append(dev_lines[j1 + k] if has_left else "")
                right_rows.append(repo_lines[i1 + k] if has_right else "")
                left_styles.append(
                    (added_bg, added_fg) if has_left else (None, None)
                )
                right_styles.append(
                    (removed_bg, removed_fg) if has_right else (None, None)
                )
                left_markers.append("+" if has_left else "")
                right_markers.append("−" if has_right else "")
                left_map.append(j1 + k if has_left else None)
                right_map.append(i1 + k if has_right else None)
    return {
        "left_rows": left_rows,
        "right_rows": right_rows,
        "left_styles": left_styles,
        "right_styles": right_styles,
        "left_markers": left_markers,
        "right_markers": right_markers,
        "left_map": left_map,
        "right_map": right_map,
    }


class _LineView:
    """Compatibilidad mínima con la API anterior basada en QListWidget."""

    def __init__(self, text: str):
        self._text = text

    def text(self) -> str:
        return self._text


class _LineNumberArea(QWidget):
    def __init__(self, pane: "_DiffPane"):
        super().__init__(pane)
        self.pane = pane

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(self.pane.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        self.pane.paint_line_numbers(event)


class _DiffPane(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFrameShape(QFrame.Shape.NoFrame)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        size = font.pointSizeF()
        if size > 0:
            font.setPointSizeF(max(7.5, size - 1.0))
        self.setFont(font)
        self.font_size_ok = True
        self._line_numbers_enabled = True
        self._row_markers: list[str] = []
        self._row_marker_colors: list[QColor | None] = []
        self._line_number_area = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self._update_line_number_area_width()

    # Compatibilidad con el visor anterior --------------------------------
    def count(self) -> int:
        return self.blockCount()

    def item(self, index: int) -> _LineView | None:
        block = self.document().findBlockByNumber(index)
        if not block.isValid():
            return None
        return _LineView(block.text())

    # Numeración -----------------------------------------------------------
    def _gutter_metrics(self) -> tuple[int, int, int, int, int]:
        metrics = self.fontMetrics()
        digits = len(str(max(1, self.blockCount())))
        marker_width = max(
            metrics.horizontalAdvance("+"), metrics.horizontalAdvance("−")
        )
        number_width = metrics.horizontalAdvance("9") * digits
        marker_x = 4
        number_x = marker_x + marker_width + 4
        total = number_x + number_width + 6
        return marker_x, marker_width, number_x, number_width, total

    def line_number_area_width(self) -> int:
        if not self._line_numbers_enabled:
            return 0
        return self._gutter_metrics()[4]

    def markers(self) -> tuple[str, ...]:
        return tuple(self._row_markers)

    def _update_line_number_area_width(self, *_args) -> None:
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if not self._line_numbers_enabled:
            return
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(
                0, rect.y(), self._line_number_area.width(), rect.height()
            )
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        contents = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(
                contents.left(),
                contents.top(),
                self.line_number_area_width(),
                contents.height(),
            )
        )

    def paint_line_numbers(self, event) -> None:
        painter = QPainter(self._line_number_area)
        painter.fillRect(
            event.rect(),
            self.palette().color(QPalette.ColorRole.AlternateBase),
        )
        marker_x, marker_width, number_x, number_width, _total = (
            self._gutter_metrics()
        )
        line_height = self.fontMetrics().height()
        placeholder = self.palette().color(
            QPalette.ColorRole.PlaceholderText
        )
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        top = round(
            self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        )
        bottom = top + round(self.blockBoundingRect(block).height())
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                marker = (
                    self._row_markers[number]
                    if number < len(self._row_markers)
                    else ""
                )
                if marker:
                    marker_color = (
                        self._row_marker_colors[number]
                        if number < len(self._row_marker_colors)
                        and self._row_marker_colors[number] is not None
                        else placeholder
                    )
                    painter.setPen(marker_color)
                    painter.drawText(
                        marker_x,
                        int(top),
                        marker_width,
                        line_height,
                        int(
                            Qt.AlignmentFlag.AlignLeft
                            | Qt.AlignmentFlag.AlignVCenter
                        ),
                        marker,
                    )
                painter.setPen(placeholder)
                painter.drawText(
                    number_x,
                    int(top),
                    number_width,
                    line_height,
                    int(
                        Qt.AlignmentFlag.AlignRight
                        | Qt.AlignmentFlag.AlignVCenter
                    ),
                    str(number + 1),
                )
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            number += 1
        painter.end()

    # Contenido ------------------------------------------------------------
    def set_rows(
        self,
        rows: list[str],
        styles: list[tuple[QColor | None, QColor | None]],
        markers: list[str],
    ) -> None:
        self._line_numbers_enabled = True
        self._line_number_area.setVisible(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._row_markers = list(markers[: len(rows)])
        self._row_markers.extend([""] * (len(rows) - len(self._row_markers)))
        self._row_marker_colors = []
        for index, (background, foreground) in enumerate(styles):
            marker = (
                self._row_markers[index]
                if index < len(self._row_markers)
                else ""
            )
            self._row_marker_colors.append(foreground if marker else None)
        self.setPlainText("\n".join(rows))
        selections: list[QTextEdit.ExtraSelection] = []
        for index, (background, foreground) in enumerate(styles):
            if background is None and foreground is None:
                continue
            block = self.document().findBlockByNumber(index)
            if not block.isValid():
                continue
            cursor = QTextCursor(block)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            cursor.movePosition(
                QTextCursor.MoveOperation.EndOfBlock,
                QTextCursor.MoveMode.KeepAnchor,
            )
            selection = QTextEdit.ExtraSelection()
            fmt = QTextCharFormat()
            if background is not None:
                fmt.setBackground(background)
            if foreground is not None:
                fmt.setForeground(foreground)
            fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.format = fmt
            selection.cursor = cursor
            selections.append(selection)
        self.setExtraSelections(selections)
        self._update_line_number_area_width()

    def set_message(self, text: str) -> None:
        self._line_numbers_enabled = False
        self._row_markers = []
        self._row_marker_colors = []
        self._line_number_area.setVisible(False)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setPlainText(str(text or ""))
        self.setExtraSelections([])
        self.setViewportMargins(0, 0, 0, 0)


class DiffViewer(QWidget):
    PANE_CLASS = _DiffPane

    def __init__(self, parent=None):
        super().__init__(parent)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.left = self.PANE_CLASS()
        self.right = self.PANE_CLASS()
        self._last_texts: tuple[str, str, str, str] | None = None
        self.left_title = QLabel("Dev")
        self.right_title = QLabel("Repositorio")
        for pane, title_label in (
            (self.left, self.left_title),
            (self.right, self.right_title),
        ):
            frame = QFrame()
            frame.setFrameShape(QFrame.Shape.StyledPanel)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(4, 3, 4, 3)
            layout.setSpacing(2)
            layout.addWidget(title_label)
            layout.addWidget(pane)
            self.splitter.addWidget(frame)
        self.splitter.setChildrenCollapsible(True)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        from gipler.config import get_settings

        settings = get_settings()
        saved = settings.value("diff_window/splitter_state")
        if saved:
            self.splitter.restoreState(saved)
        self.splitter.splitterMoved.connect(self._on_split_moved)
        layout = QVBoxLayout(self)
        layout.addWidget(self.splitter)
        self.left.verticalScrollBar().valueChanged.connect(
            self.right.verticalScrollBar().setValue
        )
        self.right.verticalScrollBar().valueChanged.connect(
            self.left.verticalScrollBar().setValue
        )

    def set_pane_titles(self, left: str, right: str) -> None:
        self.left_title.setText(str(left))
        self.right_title.setText(str(right))

    def _on_split_moved(self, _, index) -> None:
        from gipler.config import get_settings

        settings = get_settings()
        settings.setValue(
            "diff_window/splitter_state", self.splitter.saveState()
        )

    def _diff_colors(self) -> dict[str, str]:
        from gipler.gui.theme import load_preference

        theme = load_preference()
        return DIFF_THEME_COLORS.get(theme, DIFF_THEME_COLORS["oscuro"])

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        last_texts = getattr(self, "_last_texts", None)
        if event.type() == QEvent.Type.PaletteChange and last_texts is not None:
            scroll = (
                self.left.verticalScrollBar().value(),
                self.right.verticalScrollBar().value(),
                self.left.horizontalScrollBar().value(),
                self.right.horizontalScrollBar().value(),
            )
            self.set_texts(*last_texts)
            self.left.verticalScrollBar().setValue(scroll[0])
            self.right.verticalScrollBar().setValue(scroll[1])
            self.left.horizontalScrollBar().setValue(scroll[2])
            self.right.horizontalScrollBar().setValue(scroll[3])

    # API ---------------------------------------------------------------
    def set_texts(
        self,
        dev_text: str,
        repo_text: str,
        left="Dev",
        right="Repositorio",
    ) -> None:
        """Alinea dos textos por opcodes y pinta las diferencias."""
        self._last_texts = (dev_text, repo_text, left, right)
        colors = self._diff_colors()
        added_bg = QColor(colors["added_bg"])
        added_fg = QColor(colors["added_fg"])
        removed_bg = QColor(colors["removed_bg"])
        removed_fg = QColor(colors["removed_fg"])
        dev_lines = dev_text.splitlines()
        repo_lines = repo_text.splitlines()
        if dev_lines == repo_lines:
            self.set_message(
                "(idéntico en ambos lados — sin diferencias)",
                "(idéntico en ambos lados — sin diferencias)",
            )
            return

        aligned = align_lines(
            dev_lines,
            repo_lines,
            added_bg,
            added_fg,
            removed_bg,
            removed_fg,
        )
        self.left.set_rows(
            aligned["left_rows"],
            aligned["left_styles"],
            aligned["left_markers"],
        )
        self.right.set_rows(
            aligned["right_rows"],
            aligned["right_styles"],
            aligned["right_markers"],
        )
        self.left.verticalScrollBar().setValue(0)
        self.right.verticalScrollBar().setValue(0)
        self.left.horizontalScrollBar().setValue(0)
        self.right.horizontalScrollBar().setValue(0)

    def set_message(self, left_text: str, right_text: str | None = None) -> None:
        self._last_texts = None
        right_text = left_text if right_text is None else right_text
        self.left.set_message(left_text)
        self.right.set_message(right_text)
        self.left.verticalScrollBar().setValue(0)
        self.right.verticalScrollBar().setValue(0)

    def find_first(self, text: str) -> bool:
        for pane in (self.left, self.right):
            found = pane.document().find(text, QTextCursor(pane.document()))
            if not found.isNull():
                pane.setTextCursor(found)
                pane.setFocus()
                pane.ensureCursorVisible()
                return True
        return False

    def row_count(self) -> int:
        return self.left.count()

    def column_count(self) -> int:
        return 2
