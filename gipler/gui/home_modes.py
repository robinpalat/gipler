"""Presentation roles and delegate for contextual modes in Home.

The delegate adds contextual columns to Home tree rows while preserving
checkable behavior in the plan view.
"""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

from gipler.gui.temporal_indicator import CheckableItemDelegate


SYNC_MODE_ROLE = Qt.UserRole + 31
CONTEXT_ACTION_ROLE = Qt.UserRole + 32
CONTEXT_STATE_ROLE = Qt.UserRole + 33
CONTEXT_REASON_ROLE = Qt.UserRole + 34
CONTEXT_ID_ROLE = Qt.UserRole + 35

_ACTION_WIDTH = 108
_STATE_WIDTH = 184
_GAP = 10


class ContextualItemDelegate(CheckableItemDelegate):
    """Checkable Home delegate plus optional right-side contextual columns."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.context_mode = ""

    def set_context_mode(self, mode: str) -> None:
        self.context_mode = str(mode or "")
        if self._viewport is not None:
            self._viewport.update()

    def column_rects(self, rect):
        """Posición horizontal de las columnas de operación y estado.

        En sincronización no existe ya la columna de autorización: la
        operación se ancla al extremo derecho de la fila y el estado restante
        se dibuja a su izquierda. En planificación se conserva la
        distribución histórica (operación y después estado).
        """
        if self.context_mode == "SYNC":
            action_x = rect.right() + 1 - _ACTION_WIDTH
            state_x = action_x - _GAP - _STATE_WIDTH
        else:
            state_x = rect.right() - _STATE_WIDTH
            action_x = state_x - _ACTION_WIDTH - _GAP
        return action_x, state_x

    def paint(self, painter, option, index) -> None:  # type: ignore[override]
        if not self.context_mode:
            super().paint(painter, option, index)
            return

        metadata_font = QFont(option.font)
        display_option = QStyleOptionViewItem(option)
        self.initStyleOption(display_option, index)
        action_x, state_x = self.column_rects(option.rect)
        left_width = max(80, action_x - option.rect.left() - _GAP)
        metrics = QFontMetrics(display_option.font)
        display_option.text = metrics.elidedText(
            str(display_option.text or ""),
            Qt.TextElideMode.ElideRight,
            left_width,
        )
        super().paint(painter, display_option, index)

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        palette = display_option.palette
        if selected:
            color = palette.color(QPalette.ColorRole.HighlightedText)
        else:
            color = palette.color(QPalette.ColorRole.Text)
        painter.save()
        painter.setPen(color)
        action = str(index.data(CONTEXT_ACTION_ROLE) or "")
        state = str(index.data(CONTEXT_STATE_ROLE) or "")
        if action:
            font = QFont(metadata_font)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(
                QRect(action_x, option.rect.top(), _ACTION_WIDTH, option.rect.height()),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                action,
            )
        if state:
            font = QFont(metadata_font)
            painter.setFont(font)
            state_color = color
            if not selected:
                state_color = palette.color(QPalette.ColorRole.PlaceholderText)
            painter.setPen(state_color)
            painter.drawText(
                QRect(state_x, option.rect.top(), _STATE_WIDTH, option.rect.height()),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                state,
            )
        painter.restore()
