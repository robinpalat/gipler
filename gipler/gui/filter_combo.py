"""Vista selector with an embedded filter menu button.

One implementation is shared by Inicio and Diferencias: the combo keeps its
own dropdown and the button on its right edge opens the filter menu. The
button is a child widget, so it consumes its own clicks before the combo
sees them and the two zones stay independent.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QComboBox, QToolButton


def _nav_text(source: str) -> str:
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.translate("Gipler.Navigation", source)


class FilterComboBox(QComboBox):
    """Combo box whose right edge hosts the filter menu button."""

    # The Vista dropdown keeps working by clicking the combo body; its arrow
    # is hidden so no chevron is drawn under the embedded funnel.
    DOWN_ARROW_HIDDEN = (
        "QComboBox::down-arrow { image: none; width: 0px; height: 0px; }"
    )

    _BUTTON_SIZE = 20
    _RIGHT_INSET = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(self.DOWN_ARROW_HIDDEN)
        self.filter_button = QToolButton(self)
        self.filter_button.setObjectName("embeddedFilterButton")
        self.filter_button.setAutoRaise(True)
        self.filter_button.setIconSize(QSize(14, 14))
        self.filter_button.setFixedSize(self._BUTTON_SIZE, self._BUTTON_SIZE)
        self.filter_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        # Sin borde ni fondo propio: sólo el icono, integrado en el combo.
        # El hover/pulsado sutil reutiliza los valores de los controles
        # iconográficos existentes de Gipler. El indicador de menú del
        # QToolButton se elimina para no dibujar ningún chevron sobre el embudo.
        self.filter_button.setStyleSheet(
            "QToolButton#embeddedFilterButton {"
            " background: transparent; border: none; padding: 0px;"
            " margin: 0px; border-radius: 4px; }"
            "QToolButton#embeddedFilterButton::menu-indicator {"
            " image: none; width: 0px; height: 0px; }"
            "QToolButton#embeddedFilterButton:hover {"
            " background: rgba(127, 127, 127, 0.12); }"
            "QToolButton#embeddedFilterButton:pressed,"
            "QToolButton#embeddedFilterButton:checked {"
            " background: rgba(127, 127, 127, 0.18); }"
        )
        self.filter_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self.filter_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.filter_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tooltip = _nav_text("Filtro")
        self.filter_button.setToolTip(tooltip)
        self.filter_button.setAccessibleName(tooltip)
        self._refresh_filter_icon()

    # -- appearance ------------------------------------------------------
    def _refresh_filter_icon(self) -> None:
        from gipler.gui import icons
        from gipler.gui.styles import palette

        self.filter_button.setIcon(
            icons.icon("filter", palette().get("texto2"))
        )

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._refresh_filter_icon()

    # -- geometry --------------------------------------------------------
    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._place_filter_button()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._place_filter_button()

    def _place_filter_button(self) -> None:
        button = self.filter_button
        x = max(0, self.width() - self._RIGHT_INSET - button.width())
        y = max(0, (self.height() - button.height()) // 2)
        button.move(x, y)
        button.raise_()
