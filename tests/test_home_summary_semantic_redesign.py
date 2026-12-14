"""Semantic Home summary redesign: scope and explicit difference categories."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.gui.psr_perspective import (
    PERSPECTIVE_ACTUAL,
    PERSPECTIVE_PSR_MASTER,
    PERSPECTIVE_PSR_REFERENCE,
)
from gipler.gui.summary_panel import SummaryPanel
from gipler.gui.theme import load_preference, semantic
from gipler.report import Row, RowMeta

from .test_gui_psr_perspectives import (
    _activate as _activate_psr,
    _close as _close_psr,
    _select,
)

app = QApplication.instance() or QApplication([])

EXPECTED_ORDER = (
    "ambito",
    "nuevos",
    "solo_referencia",
    "modificados",
    "indeterminados",
    "advertencias",
    "incidencias",
    "excluidos",
)


def _row(
    path,
    axis_a="identical",
    *,
    incidences=(),
    meta_a=None,
    meta_b=None,
):
    return Row(
        path,
        "núcleo",
        "principal",
        axis_a,
        "tracked_clean",
        list(incidences),
        meta_a=meta_a,
        meta_b=meta_b,
        selection_key=("principal", path),
    )


def _panel_with_rows(rows) -> SummaryPanel:
    panel = SummaryPanel()
    panel.set_destinations([("principal", "Principal")], "principal")
    panel.update_from(rows, [], set(), set())
    return panel


def _values(panel: SummaryPanel) -> dict[str, str]:
    return {
        key: metric._metric_value
        for key, (_label, metric) in panel.counters.items()
    }


def test_summary_order_labels_and_removed_generic_categories():
    panel = _panel_with_rows([])
    try:
        assert tuple(panel.counters) == EXPECTED_ORDER
        labels = [panel.counters[key][0] for key in EXPECTED_ORDER]
        assert labels == [
            "Archivos en ámbito",
            "Archivos nuevos",
            "Solo en Reference",
            "Archivos modificados",
            "Indeterminados",
            "Advertencias",
            "Incidencias",
            "Excluidos",
        ]
        assert not any("Relevante" in label for label in labels)
        assert not any("Mostrar todo" in label for label in labels)
        assert list(_values(panel).values()) == ["0"] * len(EXPECTED_ORDER)
    finally:
        panel.deleteLater()


def test_summary_categories_count_unique_files_with_independent_units():
    rows = [
        _row("same.txt"),
        _row("new.txt", "new_in_dev"),
        _row("ref.txt", "missing_in_dev"),
        _row("modified.txt", "modified_in_dev"),
        _row("type.txt", "not_comparable", incidences=("type_conflict",)),
        _row("not-comparable.txt", "not_comparable", incidences=("HASH_UNAVAILABLE",)),
        _row(
            "folder",
            meta_a=RowMeta(exists=True, kind="directory"),
            meta_b=RowMeta(exists=True, kind="directory"),
        ),
    ]
    panel = _panel_with_rows(rows)
    try:
        assert _values(panel) == {
            "ambito": "6",
            "nuevos": "1",
            "solo_referencia": "1",
            "modificados": "1",
            "indeterminados": "0",
            "advertencias": "0",
            "incidencias": "2",
            "excluidos": "0",
        }
        assert panel.counters["modificados"][1]._metric_color.lower() == semantic(
            load_preference(), "modified_in_dev"
        ).lower()
        assert panel.counters["nuevos"][1]._metric_color.lower() == semantic(
            load_preference(), "new_in_dev"
        ).lower()
        for key in (
            "ambito",
            "solo_referencia",
            "excluidos",
            "indeterminados",
        ):
            assert panel.counters[key][1]._metric_color.lower() == semantic(
                load_preference(), "identical"
            ).lower()
    finally:
        panel.deleteLater()


def test_type_conflict_and_not_comparable_are_not_modified_content():
    rows = [
        _row("type.txt", "not_comparable", incidences=("type_conflict",)),
        _row("unknown.txt", "not_comparable", incidences=("HASH_UNAVAILABLE",)),
    ]
    panel = _panel_with_rows(rows)
    try:
        values = _values(panel)
        assert values["modificados"] == "0"
        assert values["ambito"] == "2"
        assert values["incidencias"] == "2"
        assert panel.counters["modificados"][1].text() == "Archivos modificados: 0"
    finally:
        panel.deleteLater()


def test_zero_counters_remain_visible_and_scope_excludes_directories():
    rows = [
        _row("only.txt"),
        _row(
            "empty-folder",
            meta_a=RowMeta(exists=True, kind="directory"),
            meta_b=RowMeta(exists=True, kind="directory"),
        ),
    ]
    panel = _panel_with_rows(rows)
    try:
        values = _values(panel)
        assert values["ambito"] == "1"
        for key in (
            "nuevos",
            "solo_referencia",
            "modificados",
            "indeterminados",
            "advertencias",
            "incidencias",
            "excluidos",
        ):
            assert values[key] == "0"
            assert panel.counters[key][1].text().endswith(": 0")
    finally:
        panel.deleteLater()


def test_psr_perspective_does_not_change_home_summary_counters(tmp_path: Path):
    window, patcher, container, _accepted = _activate_psr(tmp_path)
    try:
        window._update_summary()
        before = _values(window.inicio_panel)
        _select(window, PERSPECTIVE_PSR_REFERENCE)
        after_reference = _values(window.inicio_panel)
        _select(window, PERSPECTIVE_PSR_MASTER)
        after_master = _values(window.inicio_panel)
        _select(window, PERSPECTIVE_ACTUAL)
        after_actual = _values(window.inicio_panel)
        assert after_reference == before
        assert after_master == before
        assert after_actual == before
    finally:
        _close_psr(window, patcher, container)


def test_home_summary_reprojects_on_reference_and_workspace_change(tmp_path: Path):
    from .helpers import make_profile, make_profile_window
    from gipler.profile_analysis import analyze_profile

    sources = [
        {"id": "principal", "name": "Principal", "files": {}},
        {"id": "addons", "name": "Addons", "files": {}},
    ]
    rows = [
        Row(
            "a.txt", "núcleo", "principal", "new_in_dev", "untracked", [],
            selection_key=("principal", "a.txt"),
        ),
        Row(
            "b.txt", "núcleo", "addons", "modified_in_dev", "tracked_clean", [],
            selection_key=("addons", "b.txt"),
        ),
    ]
    window, patcher = make_profile_window(
        str(tmp_path),
        rows,
        sources=sources,
        work_files={"a.txt": "a", "b.txt": "b"},
    )
    try:
        assert window._destination == "principal"
        assert _values(window.inicio_panel)["ambito"] == "1"
        assert _values(window.inicio_panel)["nuevos"] == "1"

        window.set_destination("addons")
        app.processEvents()
        values = _values(window.inicio_panel)
        assert values["ambito"] == "1"
        assert values["nuevos"] == "0"
        assert values["modificados"] == "1"

        other_root = tmp_path / "other"
        other_root.mkdir()
        other_profile, _work, _roots = make_profile(
            str(other_root),
            work_files={"new.txt": "n"},
            sources=[
                {
                    "id": "other",
                    "name": "Otra",
                    "files": {"only-ref.txt": "r"},
                }
            ],
        )
        window._apply_workspace_context(
            other_profile, analyze_profile(other_profile)
        )
        app.processEvents()
        workspace_values = _values(window.inicio_panel)
        assert workspace_values["ambito"] == "1"
        assert workspace_values["nuevos"] == "0"
        assert workspace_values["solo_referencia"] == "1"
        assert workspace_values["modificados"] == "0"
    finally:
        patcher.stop()
        window.close()


def test_summary_preserves_two_columns_and_does_not_overflow():
    panel = _panel_with_rows([_row("only.txt")])
    try:
        panel.resize(1100, 700)
        panel.show()
        app.processEvents()
        metrics = [panel.counters[key][1] for key in EXPECTED_ORDER]
        left_x = {
            metric.mapTo(panel, metric.rect().topLeft()).x()
            for metric in metrics[:4]
        }
        right_x = {
            metric.mapTo(panel, metric.rect().topLeft()).x()
            for metric in metrics[4:]
        }
        assert len(left_x) == 1
        assert len(right_x) == 1
        assert next(iter(left_x)) < next(iter(right_x))
        for metric in metrics:
            right_edge = metric.mapTo(
                panel, metric.rect().topRight()
            ).x()
            assert right_edge <= panel.width()
            assert metric.isVisible()
    finally:
        panel.deleteLater()
