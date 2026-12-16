"""Búsqueda unificada del toolbar de Diferencias (tres vistas)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtWidgets import QApplication

from tests.test_gui_psr_perspectives import _activate, _close

app = QApplication.instance() or QApplication([])


def _open(tmp_path: Path):
    window, patcher, container, _accepted = _activate(tmp_path)
    window.resize(1240, 760)
    window.show()
    app.processEvents()
    return window, patcher, container


def _add_rules(window) -> None:
    adapter = window._workspace_adapter
    reference_id = window.profile.sources[0].id
    adapter.add_membership_rule(reference_id, "REFERENCE", "excluido.txt")
    adapter.add_membership_rule(reference_id, "MASTER", "indeterminado.txt")
    # Reconstruye las páginas con las reglas nuevas (como hace la GUI real
    # tras un cambio de pertenencia).
    window._refresh_profile_admin_pages()


def _x(window, widget) -> int:
    return widget.mapTo(window, widget.rect().topLeft()).x()


def test_search_button_stays_fixed_when_field_opens(tmp_path: Path) -> None:
    window, patcher, container = _open(tmp_path)
    try:
        window._show_diferencias()
        app.processEvents()
        button = window.search_button
        before = _x(window, button)
        assert not window.search_edit.isVisible()

        button.click()
        app.processEvents()
        assert _x(window, button) == before
        assert window.search_edit.isVisible()
        edit_right = window.search_edit.mapTo(
            window, window.search_edit.rect().topRight()
        ).x()
        assert edit_right <= before

        button.click()
        app.processEvents()
        assert not window.search_edit.isVisible()
        assert _x(window, button) == before
    finally:
        _close(window, patcher, container)


def test_admin_views_share_the_toolbar_search(tmp_path: Path) -> None:
    window, patcher, container = _open(tmp_path)
    try:
        _add_rules(window)
        window._show_inspection("excluidos")
        app.processEvents()
        page = window._profile_admin_pages["excluidos"]
        # El campo propio de la lista ya no se muestra.
        assert not page.search.isVisible()

        window.search_button.setChecked(True)
        app.processEvents()
        assert window.search_edit.isVisible()

        first = page.list.topLevelItem(0)
        assert first is not None
        page.list.setCurrentItem(first)

        window.search_edit.setText("excluido")
        app.processEvents()
        # La selección no se pierde por usar la búsqueda.
        assert page.list.currentItem() is first

        window.search_edit.setText("no-coincide-nada")
        app.processEvents()
        assert all(
            page.list.topLevelItem(index).isHidden()
            for index in range(page.list.topLevelItemCount())
        )
        window.search_edit.setText("")
        app.processEvents()
        assert any(
            not page.list.topLevelItem(index).isHidden()
            for index in range(page.list.topLevelItemCount())
        )
    finally:
        _close(window, patcher, container)


def test_search_text_does_not_cross_views(tmp_path: Path) -> None:
    window, patcher, container = _open(tmp_path)
    try:
        _add_rules(window)
        window._show_inspection("excluidos")
        app.processEvents()
        window.search_button.setChecked(True)
        app.processEvents()
        window.search_edit.setText("excluido")
        app.processEvents()

        window._show_inspection("indeterminados")
        app.processEvents()
        assert window.search_edit.text() == ""
        page = window._profile_admin_pages["indeterminados"]
        assert any(
            not page.list.topLevelItem(index).isHidden()
            for index in range(page.list.topLevelItemCount())
        )
        # La etiqueta dinámica inferior sigue presentando la vista activa.
        assert window.reference_footer.message()
    finally:
        _close(window, patcher, container)
