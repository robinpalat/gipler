"""Small Qt-native activity indicators shared by analysis surfaces."""
from __future__ import annotations

import math

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


def _nav_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Navigation", source)


class ActivityDots(QWidget):
    """Three sequential dots for the status bar."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(30, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._phase = 0
        self._active = False

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self._phase = 0
        self.update()

    def advance_animation(self) -> None:
        if not self._active:
            return
        self._phase = (self._phase + 1) % 4
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        base = self.palette().color(self.foregroundRole())
        for index in range(3):
            if not self._active:
                color = QColor(base)
                color.setAlpha(60)
            else:
                distance = (self._phase - index) % 4
                color = QColor(base)
                color.setAlpha({0: 255, 1: 165}.get(distance, 65))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(4 + index * 8, 6, 4, 4)
        painter.end()


class BusySpinner(QWidget):
    """Circular spinner painted with a single shared animation tick."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self._phase = 0
        self._active = False

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self._phase = 0
        self.update()

    def advance_animation(self) -> None:
        if not self._active:
            return
        self._phase = (self._phase + 1) % 12
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        base = self.palette().color(self.foregroundRole())
        rect = self.rect().adjusted(5, 5, -5, -5)
        for index in range(12):
            color = QColor(base)
            distance = (index - self._phase) % 12
            color.setAlpha(230 if distance == 0 else max(35, 160 - distance * 11))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            angle = math.radians(index * 30.0)
            center_x = rect.center().x() + math.sin(angle) * 9.0
            center_y = rect.center().y() - math.cos(angle) * 9.0
            painter.drawEllipse(int(center_x) - 1, int(center_y) - 1, 3, 3)
        painter.end()


class AnalysisBusyWidget(QWidget):
    """Centered spinner and italic caption used while a list is waiting."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        layout.addStretch(1)
        self.spinner = BusySpinner(self)
        layout.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self.label = QLabel(_nav_text("Analizando contenido…"), self)
        font = self.label.font()
        font.setItalic(True)
        self.label.setFont(font)
        self.label.setObjectName("emptyState")
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)
        self._active = False

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.spinner.set_active(self._active)
        self.setVisible(self._active)

    def set_caption(self, text: str) -> None:
        self.label.setText(str(text))

    def advance_animation(self) -> None:
        if self._active:
            self.spinner.advance_animation()
