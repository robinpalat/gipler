"""Etiquetas contextuales independientes en los dos pies de Diferencias."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

from tests.test_gui_psr_perspectives import _activate, _close

app = QApplication.instance() or QApplication([])


def test_footer_labels_are_independent_and_view_aware(tmp_path: Path) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        window._show_diferencias()
        app.processEvents()

        master = window.master_footer.message()
        reference = window.reference_footer.message()
        assert master.startswith("Maestro: ")
        assert "disponible" in master
        assert "Archivos: " in master
        assert "visibles" in reference
        assert "seleccionados" in reference

        # Vista administrativa: sólo la vista activa, sin repetir el mensaje
        # global de la comparación.
        window._show_inspection("excluidos")
        app.processEvents()
        assert window.reference_footer.message() == "Excluidos"
        assert window.master_footer.message().startswith("Maestro: ")

        window._show_inspection("indeterminados")
        app.processEvents()
        assert window.reference_footer.message() == "Indeterminados"

        # Los valores del pie de referencia se actualizan dinámicamente.
        window._show_inspection("todos")
        app.processEvents()
        before = window.reference_footer.message()
        window.search_button.setChecked(True)
        window.search_edit.setText("a.txt")
        app.processEvents()
        assert window.reference_footer.message() != before
    finally:
        _close(window, patcher, container)


def test_difference_footer_typography_matches_home_status(
    tmp_path: Path,
) -> None:
    window, patcher, container, _accepted = _activate(tmp_path)
    try:
        window.resize(1240, 760)
        window.show()
        window._show_inicio()
        app.processEvents()
        home_font = window.status.font().toString()
        home_color = window.status.palette().color(
            QPalette.ColorRole.WindowText
        )

        window._show_diferencias()
        app.processEvents()
        for footer in (window.master_footer, window.reference_footer):
            assert footer.label.font().toString() == home_font
            assert footer.label.palette().color(
                footer.label.foregroundRole()
            ) == home_color
    finally:
        _close(window, patcher, container)
