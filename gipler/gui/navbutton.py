"""Botón de navegación editorial para la barra superior principal.

Solo controla la presentación: texto transparente e indicador inferior.
No altera navegación, señales ni comportamiento.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import QPushButton, QSizePolicy, QWidget

from gipler.gui import icons


def _nav_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Navigation", source)


class EditorialNavButton(QPushButton):
    HEIGHT = 34
    MIN_HEIGHT = 32
    # Padding horizontal total reservado en paintEvent (20 px por lado).
    TEXT_PADDING = 44

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setFlat(True)
        self.setStyleSheet("background: transparent; border: none;")
        self.setSizePolicy(
            self.sizePolicy().horizontalPolicy(),
            self.sizePolicy().verticalPolicy(),
        )

    def _text_width(self) -> int:
        """Ancho máximo entre el estado normal y el activo."""
        font = QFont(self.font())
        normal = QFontMetrics(font).horizontalAdvance(self.text())
        active = QFont(font)
        active.setBold(True)
        active.setPointSize(self.font().pointSize() + 0.5)
        return max(normal, QFontMetrics(active).horizontalAdvance(self.text()))

    def sizeHint(self) -> QSize:
        return QSize(self._text_width() + self.TEXT_PADDING, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._text_width() + self.TEXT_PADDING, self.MIN_HEIGHT)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        checked = self.isChecked()
        enabled = self.isEnabled()
        hovered = self.underMouse() and not checked
        font = QFont(self.font())
        font.setBold(checked)
        if checked:
            font.setPointSize(self.font().pointSize() + 0.5)
        painter.setFont(font)
        if not enabled:
            color = self.palette().color(
                QPalette.ColorGroup.Disabled,
                QPalette.ColorRole.Text,
            )
        elif checked or hovered:
            color = self.palette().color(QPalette.ColorRole.Text)
        else:
            color = self.palette().color(QPalette.ColorRole.PlaceholderText)
        painter.setPen(color)
        rect = self.rect().adjusted(20, 0, -20, 0)
        fm = QFontMetrics(font)
        text = fm.elidedText(
            self.text(), Qt.TextElideMode.ElideRight, rect.width()
        )
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)
        if checked:
            accent = self.palette().color(QPalette.ColorRole.Accent)
            painter.setPen(QPen(accent, 2))
            painter.drawLine(
                int(self.rect().left() + 20),
                int(self.rect().bottom() - 1),
                int(self.rect().right() - 20),
                int(self.rect().bottom() - 1),
            )
        painter.end()


class ComparisonContextLabel(QWidget):
    """Compact Master ↔ Reference identity for contextual surfaces.

    The widget is presentation-only.  It never reads comparison data and
    contracts by eliding both names when the available width is small.
    """

    ARROW = "↔"
    GAP = 11
    H_PADDING = 8
    HEIGHT = 28
    MAX_WIDTH = 440
    ICON_SIZE = 18
    ICON_GAP = 6
    LEFT_PADDING = 16
    RIGHT_PADDING = 10
    BACKGROUND_HEIGHT = 26

    def __init__(
        self,
        parent=None,
        *,
        alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignHCenter,
        horizontal_padding: int | None = None,
        trailing_padding: int | None = None,
    ):
        super().__init__(parent)
        self._alignment = alignment
        self._horizontal_padding = (
            self.H_PADDING if horizontal_padding is None else int(horizontal_padding)
        )
        self._trailing_padding = (
            self._horizontal_padding
            if trailing_padding is None
            else int(trailing_padding)
        )
        self.master_name = ""
        self.reference_name = ""
        self.master_path = ""
        self.reference_path = ""
        self._last_master_text = ""
        self._last_reference_text = ""
        self._folder_icon = icons.icon("folder").pixmap(
            QSize(self.ICON_SIZE, self.ICON_SIZE)
        )
        self.setObjectName("comparisonContextLabel")
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.setMinimumWidth(0)
        self.setMaximumWidth(self.MAX_WIDTH)
        self.setFixedHeight(self.HEIGHT)
        self.setAccessibleName(_nav_text("Contexto de comparación"))

    def set_context(
        self,
        master_name: str,
        reference_name: str,
        master_path: str = "",
        reference_path: str = "",
    ) -> None:
        self.master_name = str(master_name or "").strip() or "Maestro"
        self.reference_name = (
            str(reference_name or "").strip() or "Sin referencia"
        )
        self.master_path = str(master_path or "")
        self.reference_path = str(reference_path or "")
        lines = [self.context_text()]
        if self.master_path:
            lines.append(f"Maestro: {self.master_path}")
        if self.reference_path:
            lines.append(f"Referencia: {self.reference_path}")
        tooltip = "\n".join(lines)
        self.setToolTip(tooltip)
        self.setAccessibleName(f"Comparación: {self.context_text()}")
        self.updateGeometry()
        self.update()

    def context_text(self) -> str:
        return f"{self.master_name} {self.ARROW} {self.reference_name}"

    def _name_font(self) -> QFont:
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        font.setPointSizeF(font.pointSizeF() + 0.5)
        return font

    def _arrow_font(self) -> QFont:
        font = self._name_font()
        point = font.pointSizeF()
        if point > 0:
            font.setPointSizeF(point + 1.5)
        else:
            font.setPixelSize(max(1, font.pixelSize()) + 2)
        return font

    def _arrow_color(self) -> QColor:
        palette = self.palette()
        muted = palette.color(QPalette.ColorRole.PlaceholderText)
        accent = palette.color(QPalette.ColorRole.Link)
        return QColor(
            round(muted.red() * 0.72 + accent.red() * 0.28),
            round(muted.green() * 0.72 + accent.green() * 0.28),
            round(muted.blue() * 0.72 + accent.blue() * 0.28),
        )

    def _fixed_content_width(self) -> int:
        arrow_w = QFontMetrics(self._arrow_font()).horizontalAdvance(self.ARROW)
        return (
            self.LEFT_PADDING
            + self.RIGHT_PADDING
            + self.ICON_SIZE * 2
            + self.ICON_GAP * 2
            + arrow_w
            + self.GAP * 2
        )

    def sizeHint(self) -> QSize:  # type: ignore[override]
        name_fm = QFontMetrics(self._name_font())
        width = (
            self._horizontal_padding
            + self._trailing_padding
            + self._fixed_content_width()
            + name_fm.horizontalAdvance(self.master_name)
            + name_fm.horizontalAdvance(self.reference_name)
        )
        return QSize(min(width, self.MAX_WIDTH), self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(0, self.HEIGHT)

    def elided_names(self, width: int) -> tuple[str, str]:
        name_fm = QFontMetrics(self._name_font())
        available = max(
            0,
            int(width)
            - self._horizontal_padding
            - self._trailing_padding
            - self._fixed_content_width(),
        )
        master_w = name_fm.horizontalAdvance(self.master_name)
        reference_w = name_fm.horizontalAdvance(self.reference_name)
        if master_w + reference_w <= available:
            return self.master_name, self.reference_name
        if available <= 0:
            return "", ""
        half = available // 2
        if master_w <= half:
            master_alloc = master_w
            reference_alloc = available - master_alloc
        elif reference_w <= half:
            reference_alloc = reference_w
            master_alloc = available - reference_alloc
        else:
            master_alloc = half
            reference_alloc = available - master_alloc
        master_text = (
            name_fm.elidedText(
                self.master_name, Qt.TextElideMode.ElideRight, master_alloc
            )
            if master_alloc > 0 else ""
        )
        reference_text = (
            name_fm.elidedText(
                self.reference_name, Qt.TextElideMode.ElideRight, reference_alloc
            )
            if reference_alloc > 0 else ""
        )
        return master_text, reference_text

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        name_font = self._name_font()
        arrow_font = self._arrow_font()
        name_fm = QFontMetrics(name_font)
        arrow_fm = QFontMetrics(arrow_font)
        master_text, reference_text = self.elided_names(self.width())
        self._last_master_text = master_text
        self._last_reference_text = reference_text
        master_w = name_fm.horizontalAdvance(master_text) if master_text else 0
        arrow_w = arrow_fm.horizontalAdvance(self.ARROW)
        reference_w = (
            name_fm.horizontalAdvance(reference_text) if reference_text else 0
        )
        fixed = self._fixed_content_width()
        total = fixed + master_w + reference_w
        centered = bool(self._alignment & Qt.AlignmentFlag.AlignHCenter)
        x = (
            max(0, (self.width() - total) // 2)
            if centered
            else self._horizontal_padding
        )
        height = self.height()
        background = self.palette().color(QPalette.ColorRole.Light)
        background_top = (height - self.BACKGROUND_HEIGHT) / 2
        painter.fillRect(
            QRectF(x, background_top, total, self.BACKGROUND_HEIGHT),
            background,
        )
        text_color = self.palette().color(QPalette.ColorRole.Text)
        icon_y = (height - self.ICON_SIZE) / 2
        x += self.LEFT_PADDING
        painter.drawPixmap(int(x), int(icon_y), self._folder_icon)
        x += self.ICON_SIZE + self.ICON_GAP
        painter.setPen(text_color)
        painter.setFont(name_font)
        painter.drawText(
            QRectF(x, 0, master_w, height),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            master_text,
        )
        x += master_w + self.GAP
        painter.setFont(arrow_font)
        painter.drawText(
            QRectF(x, 0, arrow_w, height),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.ARROW,
        )
        x += arrow_w + self.GAP
        painter.drawPixmap(int(x), int(icon_y), self._folder_icon)
        x += self.ICON_SIZE + self.ICON_GAP
        painter.setFont(name_font)
        painter.drawText(
            QRectF(x, 0, reference_w, height),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            reference_text,
        )
        painter.end()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._folder_icon = icons.icon("folder").pixmap(
                QSize(self.ICON_SIZE, self.ICON_SIZE)
            )
            self.update()
