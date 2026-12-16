"""Navigation: Inicio is primary and inspection modes share one page."""
from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QComboBox, QTabBar, QTabWidget

from gipler.report import Row
from tests.helpers import make_profile_window

APP = QApplication.instance() or QApplication([])

SOURCES = [
    {"id": "uno", "name": "Uno", "files": {"ref-only.txt": "ref"}},
    {"id": "dos", "name": "Dos", "files": {}},
]


def _window(tmp_path):
    rows = [
        Row(
            "a.txt", "núcleo", "uno", "new_in_dev", "untracked", [],
            selection_key=("uno", "a.txt"),
        ),
    ]
    window, patcher = make_profile_window(
        str(tmp_path),
        rows,
        sources=SOURCES,
        work_files={"a.txt": "a"},
    )
    window.show()
    APP.processEvents()
    return window, patcher


def test_inicio_is_primary_and_has_no_permanent_tabs(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        assert window.nav_buttons == {}
        assert window.admin_buttons == {}
        assert not hasattr(window, "nav_toolbar")
        assert not window.findChildren(QTabBar)
        assert not window.findChildren(QTabWidget)
        assert window.stacked.currentWidget() is window.inicio_panel
        assert all(
            not page.isVisible()
            for page in window._profile_admin_pages.values()
        )
        keys = [
            window.axis_a_box.itemData(index)
            for index in range(window.axis_a_box.count())
        ]
        assert "excluidos" in keys
        assert "indeterminados" in keys
        APP.processEvents()
        button = window.inicio_panel.btn_inspection
        selector = window.inicio_panel.view_selector
        # El selector Inicio/Diferencias va inmediatamente tras Espacio de
        # trabajo, antes de los combos.
        assert button.mapTo(window, QPoint(0, 0)).x() < selector.mapTo(
            window, QPoint(0, 0)
        ).x()
        workspace = window.workspace_button
        assert workspace.parent() is window.inicio_panel.selectors
        assert workspace.mapTo(window, QPoint(0, 0)).x() < button.mapTo(
            window, QPoint(0, 0)
        ).x()
        assert button.mapTo(window, QPoint(0, 0)).x() < window.inicio_panel.repository_selector.mapTo(
            window, QPoint(0, 0)
        ).x()
        assert not hasattr(window, "settings_button")
        menu = window._workspace_menu()
        settings_action = next(
            action for action in menu.actions()
            if action.text() == "Configuración"
        )
        self_index = menu.actions().index(settings_action)
        assert menu.actions()[self_index - 1].isSeparator()
    finally:
        patcher.stop()
        window.close()


def test_differences_button_opens_and_back_returns_to_inicio(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window.inicio_panel.btn_inspection.click()
        APP.processEvents()
        assert window.stacked.currentWidget() is window.compare_page
        assert window.axis_a_box.currentData() == "diferencias"
        assert window._inspection_view == "todos"
        assert window.inspection_content_stack.currentWidget() is (
            window.comparison_content
        )
        assert len(window.filter_bar.findChildren(QComboBox)) == 3
        assert window.reference_selector is not window.inicio_panel.repository_selector
        window.inspection_back_button.click()
        APP.processEvents()
        assert window.stacked.currentWidget() is window.inicio_panel
    finally:
        patcher.stop()
        window.close()


def test_excluded_and_indeterminate_modes_use_two_columns_and_empty_states(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window._show_inspection("excluidos")
        APP.processEvents()
        assert window.inspection_content_stack.currentWidget() is (
            window.admin_inspection_splitter
        )
        assert not window.admin_master_panel.has_alternate_content()
        assert window.admin_reference_panel.has_alternate_content()
        assert window.admin_reference_panel._alternate_widget is (
            window._profile_admin_pages["excluidos"]
        )
        assert window.admin_master_panel.empty_label.text() == (
            "No aplicable\nEsta vista no utiliza el directorio maestro"
        )
        assert window.admin_master_panel.empty_label.isVisible()
        assert window._profile_admin_pages["excluidos"].isVisible()

        window._show_inspection("indeterminados")
        APP.processEvents()
        assert window.admin_master_panel.has_alternate_content()
        assert not window.admin_reference_panel.has_alternate_content()
        assert window.admin_master_panel._alternate_widget is (
            window._profile_admin_pages["indeterminados"]
        )
        assert window.admin_reference_panel.empty_label.text() == (
            "No aplicable\nEsta vista no utiliza el directorio de referencia"
        )
        assert window.admin_reference_panel.empty_label.isVisible()
        assert window._profile_admin_pages["indeterminados"].isVisible()
    finally:
        patcher.stop()
        window.close()


def test_changing_view_clears_selection_without_running_operations(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window._show_inspection("todos")
        window.selection_ctrl.add(("uno", "a.txt"))
        APP.processEvents()
        assert window.selection_ctrl.keys

        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("excluidos")
        )
        APP.processEvents()
        assert window._inspection_view == "excluidos"
        assert not window.selection_ctrl.keys
        assert not window.ops_cache

        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("todos")
        )
        APP.processEvents()
        assert window._inspection_view == "todos"
        assert window.inspection_content_stack.currentWidget() is (
            window.comparison_content
        )
    finally:
        patcher.stop()
        window.close()


def test_reference_change_refreshes_inspection_pages(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        old_page = window._profile_admin_pages["excluidos"]
        window.set_destination("dos")
        APP.processEvents()
        window._show_inspection("excluidos")
        APP.processEvents()
        assert window._admin_pages_destination == "dos"
        assert window._profile_admin_pages["excluidos"] is not old_page
        assert window.admin_reference_panel.title_label.full_text() == (
            window._reference_title("dos")
        )
    finally:
        patcher.stop()
        window.close()

def test_inspection_reference_selector_is_synchronized_with_home(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        home = window.inicio_panel.repository_selector
        inspection = window.reference_selector
        assert [
            inspection.itemData(i) for i in range(inspection.count())
        ] == [home.itemData(i) for i in range(home.count())]
        assert inspection.currentData() == home.currentData() == "uno"

        home.setCurrentIndex(home.findData("dos"))
        APP.processEvents()
        assert window._destination == "dos"
        assert inspection.currentData() == "dos"
        assert home.currentData() == "dos"

        inspection.setCurrentIndex(inspection.findData("uno"))
        APP.processEvents()
        assert window._destination == "uno"
        assert inspection.currentData() == "uno"
        assert home.currentData() == "uno"
    finally:
        patcher.stop()
        window.close()


def test_reference_change_from_inspection_does_not_duplicate_analysis(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        inspection = window.reference_selector
        with patch.object(
            window, "set_destination", wraps=window.set_destination
        ) as change:
            inspection.setCurrentIndex(inspection.findData("dos"))
            APP.processEvents()
        assert change.call_count == 1
        assert window._destination == "dos"
        assert window.inicio_panel.repository_selector.currentData() == "dos"
    finally:
        patcher.stop()
        window.close()


def test_reference_selection_survives_navigation_between_views(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window.reference_selector.setCurrentIndex(
            window.reference_selector.findData("dos")
        )
        APP.processEvents()
        window._show_inicio()
        APP.processEvents()
        assert window._destination == "dos"
        window._show_diferencias()
        APP.processEvents()
        assert window._destination == "dos"
        assert window.reference_selector.currentData() == "dos"
        assert window.inicio_panel.repository_selector.currentData() == "dos"
    finally:
        patcher.stop()
        window.close()

def test_toolbars_share_first_control_and_combo_geometry(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        home = window.inicio_panel
        home_first = home.repository_selector.mapTo(
            window, home.repository_selector.rect().topLeft()
        ).x()
        home_widths = {
            home.repository_selector.width(),
            home.view_selector.width(),
        }
        assert home.page_selector.height() == home.view_selector.height()
        assert home.page_selector.mapTo(window, QPoint(0, 0)).y() == (
            home.view_selector.mapTo(window, QPoint(0, 0)).y()
        )
        window._show_diferencias()
        APP.processEvents()
        diff_first = window.reference_selector.mapTo(
            window, window.reference_selector.rect().topLeft()
        ).x()
        diff_widths = {
            window.reference_selector.width(),
            window.axis_a_box.width(),
            window.axis_b_box.width(),
        }
        assert home_first == diff_first
        assert home_widths == diff_widths
        assert window.inspection_page_selector.height() == window.axis_a_box.height()
        assert window.inspection_page_selector.mapTo(window, QPoint(0, 0)).y() == (
            window.axis_a_box.mapTo(window, QPoint(0, 0)).y()
        )
        assert len(home_widths) == 1
        assert window.inspection_back_button.text() == "Inicio"
        assert window.inspection_back_button.size() == (
            window.inicio_panel.btn_inspection.size()
        )
        assert window.inspection_back_button.isEnabled()
    finally:
        patcher.stop()
        window.close()
