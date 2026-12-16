"""Status bar that retains native geometry and balances message insets."""
from __future__ import annotations

from PySide6.QtGui import QPainter, QPalette
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QStatusBar,
)


class PaddedStatusBar(QStatusBar):
    """Status bar whose message is centered and horizontally inset."""

    LEFT_PADDING = 12

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._message_target = None

    def set_message_target(self, target) -> None:
        """Pie que recibe los mensajes cuando la barra no está visible."""
        self._message_target = target

    def showMessage(self, message: str, timeout: int = 0) -> None:
        super().showMessage(message, timeout)
        target = self._message_target
        if target is not None and not self.isVisible():
            # En Diferencias la única franja es el pie de los paneles.
            target.set_message(str(message or ""))

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        message = self.currentMessage()
        if message:
            rect = self.contentsRect().adjusted(
                self.LEFT_PADDING, 0, -self.LEFT_PADDING, 0
            )
            metrics = self.fontMetrics()
            ink = metrics.tightBoundingRect(message)
            baseline = (
                rect.top()
                + (rect.height() - ink.height()) // 2
                - ink.top()
            )
            painter.setPen(
                self.palette().color(QPalette.ColorRole.Text)
            )
            painter.drawText(rect.left(), baseline, message)
        painter.end()


class PanelFooter(QFrame):
    """Independent footer strip under one comparison panel.

    Each panel owns its footer inside the same splitter pane, so the splitter
    division is exactly the boundary between both footers: no separate
    geometry is computed or synchronized.
    """

    HEIGHT = 22

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("panelFooter")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFixedHeight(self.HEIGHT)
        # Sin fondo, borde, sombra ni relieve propios: el texto se pinta
        # directamente sobre el mismo fondo que la lista de su panel.
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.label = QLabel("")
        self.label.setObjectName("panelFooterLabel")
        self.label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(self.label, 1)

    def set_message(self, text: str) -> None:
        self.label.setText(str(text or ""))

    def message(self) -> str:
        return self.label.text()
