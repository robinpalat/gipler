"""Regressions for Home comparison context and administrative counters."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.classification import HomeView
from gipler.gui.navbutton import ComparisonContextLabel
from gipler.gui.summary_panel import SummaryPanel
from gipler.profile import save_profile
from gipler.profile_analysis import analyze_profile

from .helpers import make_profile, make_profile_window
from .test_gui_psr_acceptance import _activate, _close, _wait_engine

app = QApplication.instance() or QApplication([])


def _metric_value(window, view: HomeView) -> str:
    return window.inicio_panel.counters[str(view)][1]._metric_value


def _admin_paths(window) -> tuple[set[str], set[str]]:
    entries = window._engine_admin_entries()
    excluded = {entry.relative_path for entry in entries if "E_R" in entry.origins}
    indeterminate = {
        entry.relative_path
        for entry in entries
        if "I_R" in entry.origins
    }
    return excluded, indeterminate


def _collect_admin_view_paths(page, origins: set[str] | None = None) -> set[str]:
    paths: set[str] = set()

    def visit(node) -> None:
        if node.entry is not None:
            origin = getattr(node.entry, "origin", "")
            if origin and (origins is None or origin in origins):
                paths.add(node.path)
        for child in node.children:
            visit(child)

    for root in page._hierarchy:
        visit(root)
    return paths


def test_comparison_context_tracks_reference_tab_and_workspace(tmp_path: Path):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[
            {"id": "one", "name": "Uno", "files": {}},
            {"id": "two", "name": "Dos", "files": {}},
        ],
        work_files={},
    )
    try:
        window.resize(1440, 900)
        window.show()
        app.processEvents()
        label = window.comparison_context_label
        master = os.path.basename(window.profile.work_dir)
        assert label.context_text() == f"{master} ↔ ref_Uno"
        assert window.profile.work_dir in label.toolTip()
        assert window._repo_root_for("one") in label.toolTip()

        window.set_destination("two")
        app.processEvents()
        assert label.context_text() == f"{master} ↔ ref_Dos"

        window._show_diferencias()
        assert label.context_text() == f"{master} ↔ ref_Dos"
        window._show_profile_admin("indeterminados")
        assert label.context_text() == f"{master} ↔ ref_Dos"
        window._show_inicio()
        assert label.context_text() == f"{master} ↔ ref_Dos"

        other_root = tmp_path / "other"
        other_root.mkdir()
        profile, work, _roots = make_profile(
            str(other_root),
            work_files={"x.txt": "x"},
            sources=[{"id": "other", "name": "Otra", "files": {}}],
        )
        new_work = other_root / "MasterOtro"
        os.rename(work, new_work)
        profile.work_dir = str(new_work)
        save_profile(profile)
        window._apply_workspace_context(profile, analyze_profile(profile))
        app.processEvents()
        assert label.context_text() == "MasterOtro ↔ ref_Otra"
        assert str(new_work) in label.toolTip()
    finally:
        patcher.stop()
        window.close()


def test_comparison_context_elides_long_names_and_keeps_full_tooltip():
    widget = ComparisonContextLabel()
    try:
        master = "Directorio-Master-con-un-nombre-extraordinariamente-largo"
        reference = "Referencia-con-otro-nombre-igualmente-largo"
        widget.set_context(master, reference, "/tmp/master", "/tmp/reference")
        assert widget.context_text() == f"{master} ↔ {reference}"
        assert master in widget.toolTip()
        assert reference in widget.toolTip()
        assert "/tmp/master" in widget.toolTip()
        assert "/tmp/reference" in widget.toolTip()
        first, second = widget.elided_names(150)
        assert first.endswith("…") or second.endswith("…")
        assert first != master or second != reference
        assert first or second
    finally:
        widget.close()


def test_engine_admin_counters_match_admin_views_and_update_after_rules(
    tmp_path: Path,
):
    window, patcher, container = _activate(tmp_path)
    try:
        assert _metric_value(window, HomeView.EXCLUDED) == "0"
        assert _metric_value(window, HomeView.INDETERMINATE) == "0"

        adapter = window._workspace_adapter
        adapter.add_membership_rule("principal", "REFERENCE", "e-rule.txt")
        adapter.add_membership_rule("principal", "REFERENCE", "vendor")
        adapter.add_membership_rule("principal", "REFERENCE", "vendor/lib.txt")
        adapter.add_membership_rule("principal", "MASTER", "i-rule.txt")
        adapter.add_membership_rule("principal", "MASTER", "vendor")
        from gipler_engine.contracts.dto import InitialScopeDTO

        adapter.update_reference_scope(
            "principal",
            InitialScopeDTO(
                state="COMPLETE",
                excluded_master_paths=(
                    "tests/a.txt",
                    "i-rule.txt",
                ),
            ),
        )
        window._invalidate_after_membership_change()
        _wait_engine(window)

        excluded, indeterminate = _admin_paths(window)
        assert window._engine_admin_counts() == (
            len(excluded),
            len(indeterminate),
        )
        assert _metric_value(window, HomeView.EXCLUDED) == str(len(excluded))
        assert _metric_value(window, HomeView.INDETERMINATE) == str(
            len(indeterminate)
        )
        assert len(excluded) == 3
        assert len(indeterminate) == 2

        excluded_page = window._profile_admin_pages["excluidos"]
        indeterminate_page = window._profile_admin_pages["indeterminados"]
        assert _collect_admin_view_paths(excluded_page) == excluded
        assert _collect_admin_view_paths(
            indeterminate_page, {"I_R"}
        ) == indeterminate
        assert _collect_admin_view_paths(
            indeterminate_page, {"X_R"}
        ) == {"tests/a.txt", "i-rule.txt"}

        adapter.remove_membership_rule(
            "principal", "REFERENCE", "vendor/lib.txt"
        )
        window._invalidate_after_membership_change()
        _wait_engine(window)
        excluded_after, indeterminate_after = _admin_paths(window)
        assert window._engine_admin_counts() == (
            len(excluded_after),
            len(indeterminate_after),
        )
        assert _metric_value(window, HomeView.EXCLUDED) == str(
            len(excluded_after)
        )
        assert _metric_value(window, HomeView.INDETERMINATE) == str(
            len(indeterminate_after)
        )
    finally:
        _close(window, patcher, container)


def test_admin_counts_show_unknown_when_engine_context_is_unavailable():
    panel = SummaryPanel()
    try:
        panel.set_engine_admin_counts(None, None)
        assert panel.counters[str(HomeView.EXCLUDED)][1]._metric_value == "—"
        assert (
            panel.counters[str(HomeView.INDETERMINATE)][1]._metric_value
            == "—"
        )
        panel.clear_engine_admin_counts()
        assert panel.counters[str(HomeView.EXCLUDED)][1]._metric_value == "0"
        assert (
            panel.counters[str(HomeView.INDETERMINATE)][1]._metric_value == "0"
        )
    finally:
        panel.close()


def test_comparison_context_moves_to_home_summary_header(tmp_path: Path):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "one", "name": "Uno", "files": {}}],
        work_files={},
    )
    try:
        window.resize(1440, 900)
        window.show()
        app.processEvents()

        label = window.comparison_context_label
        panel = window.inicio_panel
        header = panel.status_header
        assert label is panel.workspace_identity_label
        assert not hasattr(window, "nav_toolbar")
        assert len(window.findChildren(ComparisonContextLabel)) == 1
        assert not hasattr(window, "comparison_context_separator")
        assert label.isVisible()
        assert header.isVisible()

        def geometry(widget):
            top_left = widget.mapTo(window, widget.rect().topLeft())
            return (
                top_left.x(),
                top_left.y(),
                top_left.x() + widget.width(),
                top_left.y() + widget.height(),
            )

        left, top, right, bottom = geometry(label)
        header_left, header_top, _header_right, _header_bottom = geometry(header)
        list_left, list_top, _list_right, _list_bottom = geometry(panel.list)
        panel_left = panel.mapTo(window, panel.rect().topLeft()).x()
        panel_right = panel.mapTo(window, panel.rect().topRight()).x()
        assert panel_left <= left < right <= panel_right
        # La franja se sitúa encima de la lista de archivos.
        assert bottom < list_top
        assert left == list_left
        assert header.isVisible()
        assert window.global_refresh_button.isVisible()
        assert (
            window.global_refresh_button.parent()
            is panel.workspace_identity_action_host
        )
        refresh = window.global_refresh_button
        refresh_left = refresh.mapTo(window, refresh.rect().topLeft()).x()
        assert refresh_left - right == 8

        window.resize(900, 700)
        app.processEvents()
        left, top, right, bottom = geometry(label)
        _list_left, list_top, _list_right, _list_bottom = geometry(panel.list)
        assert label.isVisible()
        assert right > left
        assert bottom < list_top

        label.set_context(
            "Directorio-Master-con-un-nombre-extraordinariamente-largo",
            "Referencia-con-otro-nombre-igualmente-largo",
            "/tmp/master",
            "/tmp/reference",
        )
        app.processEvents()
        first, second = label.elided_names(label.width())
        assert first.endswith("…") or second.endswith("…")
    finally:
        patcher.stop()
        window.close()
