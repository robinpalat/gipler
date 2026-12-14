"""Visual states for completed analyses without visible results."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.report import Row
from gipler_engine.contracts.results import Freshness, Validity
from tests.helpers import make_profile_window

APP = QApplication.instance() or QApplication([])


def _window(tmp_path):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "ref", "name": "Ref", "files": {}}],
    )
    window.show()
    APP.processEvents()
    window._set_analysis_activity(False)
    APP.processEvents()
    return window, patcher


def _complete_empty_analysis(window):
    window.rows = []
    window._engine_busy = False
    window._engine_result = SimpleNamespace(
        validity=Validity.COMPLETE,
        freshness=Freshness.CURRENT,
    )
    window.tree_model.set_rows([], window._destination)
    window.proxy.apply()
    window.repo_proxy.apply()
    window._show_diferencias()
    window._update_counter()
    APP.processEvents()


def test_differences_shows_designed_empty_state_after_complete_analysis(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        _complete_empty_analysis(window)
        for panel in (window.dev_panel, window.dest_panel):
            assert panel.empty_label.text() == "No se encontraron diferencias"
            assert panel.empty_label.isVisible()
            assert panel.empty_icon.isVisible()
            assert panel.tree.isHidden()
    finally:
        patcher.stop()
        window.close()


def test_differences_does_not_claim_no_differences_without_result(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window.rows = []
        window._engine_result = None
        window._engine_busy = False
        window.tree_model.set_rows([], window._destination)
        window.proxy.apply()
        window.repo_proxy.apply()
        with patch.object(
            window, "_engine_analysis_supported", return_value=True
        ):
            window._show_diferencias()
            window._update_counter()
        APP.processEvents()
        for panel in (window.dev_panel, window.dest_panel):
            assert panel.empty_label.text() == ""
            assert panel.empty_label.isHidden()
    finally:
        patcher.stop()
        window.close()

def test_relevant_home_positive_empty_state(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        panel = window.inicio_panel
        panel.set_analysis_completed(True)
        panel.set_master_has_entries(True)
        panel._classifications = ()
        panel._rows = []
        panel._analysis = None
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("relevantes")
        )
        panel._render_classifications()
        APP.processEvents()
        assert panel.empty_state.text() == ""
        assert panel.empty_state_detail.text() == (
            "No hay archivos relevantes pendientes de revisión"
        )
        assert panel.empty_state_icon.pixmap() is not None
        assert not panel.empty_state_box.isHidden()
        assert not panel.selectors.isHidden()
    finally:
        patcher.stop()
        window.close()


def test_relevant_home_positive_state_requires_nonempty_master(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        panel = window.inicio_panel
        panel.set_analysis_completed(True)
        panel.set_master_has_entries(False)
        panel._classifications = ()
        panel._rows = []
        panel._analysis = None
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("relevantes")
        )
        panel._render_classifications()
        APP.processEvents()
        assert panel.empty_state.text() == "El directorio maestro está vacío."
    finally:
        patcher.stop()
        window.close()


def test_positive_state_is_only_for_relevant_view(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        panel = window.inicio_panel
        panel.set_analysis_completed(True)
        panel.set_master_has_entries(True)
        panel._classifications = ()
        panel._rows = []
        panel._analysis = None
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("advertencias")
        )
        panel._render_classifications()
        APP.processEvents()
        assert panel.empty_state.text() == "No hay advertencias."
    finally:
        patcher.stop()
        window.close()

def test_all_in_order_hides_right_sections_actions_and_keeps_geometry(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        panel = window.inicio_panel
        identity_before = panel.workspace_identity_row.mapTo(
            panel, panel.workspace_identity_row.rect().topLeft()
        )
        summary_before = panel.status_header.mapTo(
            panel, panel.status_header.rect().topLeft()
        )
        splitter_before = tuple(panel._panel_splitter.sizes())
        sync_hidden_before = panel.btn_sync.isHidden()
        plan_hidden_before = panel.btn_plan_operations.isHidden()

        panel.set_analysis_completed(True)
        panel.set_master_has_entries(True)
        panel._classifications = ()
        panel._rows = []
        panel._analysis = None
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("relevantes")
        )
        panel._render_classifications()
        APP.processEvents()

        assert panel.empty_state.text() == ""
        assert panel.file_section.isHidden()
        assert panel.copy_section.isHidden()
        assert panel.btn_sync.isHidden()
        assert panel.btn_plan_operations.isHidden()
        assert panel.workspace_identity_row.mapTo(
            panel, panel.workspace_identity_row.rect().topLeft()
        ) == identity_before
        assert panel.status_header.mapTo(
            panel, panel.status_header.rect().topLeft()
        ) == summary_before
        assert tuple(panel._panel_splitter.sizes()) == splitter_before

        panel.set_analysis_completed(True)
        row = Row(
            "a.txt", "n", "ref", "new_in_dev", "untracked", [],
            selection_key=("ref", "a.txt"),
        )
        panel.update_from([row], [], set(), set())
        APP.processEvents()
        assert not panel.file_section.isHidden()
        assert not panel.copy_section.isHidden()
        assert not panel.foot.isHidden()
        assert panel.btn_sync.isHidden() is sync_hidden_before
        assert panel.btn_plan_operations.isHidden() is plan_hidden_before
        assert panel.workspace_identity_row.mapTo(
            panel, panel.workspace_identity_row.rect().topLeft()
        ) == identity_before
        assert panel.status_header.mapTo(
            panel, panel.status_header.rect().topLeft()
        ) == summary_before
        assert tuple(panel._panel_splitter.sizes()) == splitter_before
    finally:
        patcher.stop()
        window.close()

def test_non_relevant_home_views_hide_details_and_actions(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        window._set_analysis_activity(False)
        row = Row(
            "a.txt", "n", "ref", "new_in_dev", "untracked", [],
            selection_key=("ref", "a.txt"),
        )
        panel = window.inicio_panel
        panel.update_from([row], [], set(), set())
        panel.set_analysis_completed(True)
        APP.processEvents()
        relevant_views = {"relevantes"}
        views = (
            "faltantes_maestro",
            "faltantes_referencia",
            "excluidos",
            "indeterminados",
            "advertencias",
            "incidencias",
            "bloqueos_copia",
            "todo",
        )
        for view in views:
            panel.view_selector.setCurrentIndex(
                panel.view_selector.findData(view)
            )
            APP.processEvents()
            assert panel.file_section.isHidden(), view
            assert panel.copy_section.isHidden(), view
            assert panel.btn_sync.isHidden(), view
            assert panel.btn_plan_operations.isHidden(), view
            assert not panel.status_header.isHidden(), view

        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("relevantes")
        )
        APP.processEvents()
        assert not panel.file_section.isHidden()
        assert not panel.copy_section.isHidden()
        assert not panel.status_header.isHidden()
    finally:
        patcher.stop()
        window.close()
