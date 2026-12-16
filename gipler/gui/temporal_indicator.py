"""Qt delegate for the small PSR temporal-evidence indicator."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QStyle,
    QStyleOptionViewItem,
)

from gipler.gui.file_area import FILE_MARKERS_ROLE, FileNameItemDelegate
from gipler.gui.models.comparison_tree import (
    ABSENCE_INDICATOR_ROLE,
    TEMPORAL_INDICATOR_ROLE,
)


class CheckableItemDelegate(FileNameItemDelegate):
    """Draw a contextual native checkmark frame for checkable rows."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.hovered_path = ""
        self._view = None
        self._viewport = None
        self._model = None
        self._model_connections = []

    def bind_view(self, view) -> None:
        """Install non-consuming hover tracking for one item view."""
        if view is self._view:
            return
        self._detach_view()
        self._view = view
        self._viewport = view.viewport()
        self._viewport.setMouseTracking(True)
        self._viewport.installEventFilter(self)
        self.bind_model(view.model())

    def bind_model(self, model) -> None:
        self._disconnect_model()
        self._model = model
        if model is None:
            return
        for signal in (
            model.modelReset,
            model.layoutChanged,
            model.rowsInserted,
            model.rowsRemoved,
        ):
            signal.connect(self._clear_hover)
            self._model_connections.append(signal)

    def _detach_view(self) -> None:
        self._disconnect_model()
        if self._viewport is not None:
            self._viewport.removeEventFilter(self)
        self._view = None
        self._viewport = None
        self.hovered_path = ""

    def _disconnect_model(self) -> None:
        for signal in self._model_connections:
            try:
                signal.disconnect(self._clear_hover)
            except (RuntimeError, TypeError):
                pass
        self._model_connections.clear()
        self._model = None

    def eventFilter(self, obj, event) -> bool:  # type: ignore[override]
        if obj is self._viewport and self._view is not None:
            if event.type() == QEvent.Type.MouseMove:
                index = self._view.indexAt(event.position().toPoint())
                self._set_hovered_path(
                    self._path_for_index(index) if index.isValid() else ""
                )
            elif event.type() == QEvent.Type.Leave:
                self._set_hovered_path("")
        return False

    def _clear_hover(self, *_args) -> None:
        self._set_hovered_path("")

    def _set_hovered_path(self, path: str) -> None:
        path = str(path or "")
        if path == self.hovered_path:
            return
        self.hovered_path = path
        if self._viewport is not None:
            try:
                self._viewport.update()
            except RuntimeError:
                self._viewport = None
                self._view = None

    @staticmethod
    def _path_for_index(index) -> str:
        if not index.isValid():
            return ""
        direct = index.data(Qt.ItemDataRole.UserRole + 1)
        if isinstance(direct, str):
            return direct
        row = index.data(Qt.ItemDataRole.UserRole)
        return str(getattr(row, "path", "") or "")

    def _is_visible(self, option, index) -> bool:
        if not (index.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        state_value = getattr(state, "value", state)
        checked_values = {
            getattr(Qt.CheckState.Checked, "value", Qt.CheckState.Checked),
            getattr(
                Qt.CheckState.PartiallyChecked,
                "value",
                Qt.CheckState.PartiallyChecked,
            ),
        }
        if state_value in checked_values:
            return True
        path = self._path_for_index(index)
        if self.hovered_path and path == self.hovered_path:
            return True
        if option.state & QStyle.StateFlag.State_MouseOver:
            return True
        if option.state & QStyle.StateFlag.State_HasFocus:
            return True
        view = self._view or (option.widget if option is not None else None)
        if view is not None and view.hasFocus():
            current = view.currentIndex()
            if current.isValid() and current == index:
                return True
        return False

    def paint(self, painter, option, index) -> None:  # type: ignore[override]
        super().paint(painter, option, index)
        if not self._is_visible(option, index):
            return
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        widget = style_option.widget or option.widget
        style = widget.style() if widget is not None else QApplication.style()
        rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator,
            style_option,
            widget,
        )
        if not rect.isValid() or rect.isEmpty():
            return
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        state_value = getattr(state, "value", state)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QApplication.palette().color(QPalette.ColorRole.Base)
        if option.state & QStyle.StateFlag.State_Selected:
            fill = QApplication.palette().color(
                QPalette.ColorRole.Highlight
            )
        painter.fillRect(rect.adjusted(1, 1, -1, -1), fill)
        pen = QPen(
            QApplication.palette().color(QPalette.ColorRole.PlaceholderText)
        )
        pen.setWidth(1)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 2, 2
        )
        checked_value = getattr(
            Qt.CheckState.Checked, "value", Qt.CheckState.Checked
        )
        if state_value == checked_value:
            check = QPen(
                QApplication.palette().color(QPalette.ColorRole.Text)
            )
            check.setWidth(2)
            check.setCapStyle(Qt.PenCapStyle.RoundCap)
            check.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check)
            painter.drawLine(
                QPointF(rect.left() + 3.5, rect.center().y()),
                QPointF(rect.left() + 6, rect.bottom() - 4),
            )
            painter.drawLine(
                QPointF(rect.left() + 6, rect.bottom() - 4),
                QPointF(rect.right() - 3, rect.top() + 4),
            )
        painter.restore()


class TemporalIndicatorDelegate(CheckableItemDelegate):
    """Paint the native check indicator and, when present, the temporal dot."""

    DIAMETER = 7
    GAP = 5
    ABSENCE_DASH_WIDTH = 18
    ABSENCE_DASH_THICKNESS = 2

    @classmethod
    def absence_dash_rect(cls, text_rect) -> QRectF:
        center_y = text_rect.center().y()
        return QRectF(
            text_rect.left(),
            center_y - cls.ABSENCE_DASH_THICKNESS / 2,
            cls.ABSENCE_DASH_WIDTH,
            cls.ABSENCE_DASH_THICKNESS,
        )

    def paint(self, painter, option, index) -> None:  # type: ignore[override]
        super().paint(painter, option, index)
        absence = index.data(ABSENCE_INDICATOR_ROLE)
        base = index.data(TEMPORAL_INDICATOR_ROLE)
        if absence is None and base is None:
            return
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        widget = style_option.widget or option.widget
        style = widget.style() if widget is not None else QApplication.style()
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, style_option, widget
        )
        if not text_rect.isValid() or text_rect.width() <= 0:
            text_rect = option.rect
        if absence is not None:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(absence))
            painter.drawRoundedRect(
                self.absence_dash_rect(text_rect),
                self.ABSENCE_DASH_THICKNESS / 2,
                self.ABSENCE_DASH_THICKNESS / 2,
            )
            painter.restore()
        if base is None:
            return
        text = style_option.text
        if not text:
            return
        marker = str(index.data(FILE_MARKERS_ROLE) or "")
        marker_width = (
            QFontMetrics(QFont(option.font)).horizontalAdvance(f" {marker}")
            if marker
            else 0
        )
        available_text_width = max(0, text_rect.width() - marker_width)
        visible_text = style_option.fontMetrics.elidedText(
            text, style_option.textElideMode, available_text_width
        )
        text_width = style_option.fontMetrics.horizontalAdvance(visible_text)
        x = text_rect.left() + min(
            text_width + marker_width, text_rect.width()
        ) + self.GAP
        x = min(x, option.rect.right() - self.DIAMETER - 1)
        center_y = text_rect.center().y()
        color = self.indicator_color(
            QColor(base),
            selected=bool(option.state & QStyle.StateFlag.State_Selected),
            highlight=style_option.palette.color(
                style_option.palette.ColorRole.Highlight
            ),
        )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(
            QRectF(
                QPointF(x, center_y - self.DIAMETER / 2),
                QPointF(x + self.DIAMETER, center_y + self.DIAMETER / 2),
            )
        )
        painter.restore()

    @staticmethod
    def indicator_color(base: QColor, *, selected: bool, highlight: QColor) -> QColor:
        color = QColor(base)
        if not selected:
            return color
        if highlight.lightness() < 128:
            return color.lighter(145)
        return color.darker(115)
