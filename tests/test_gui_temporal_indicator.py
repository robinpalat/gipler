"""GUI regression tests for the PSR temporal evidence indicator."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from gipler.gui.models.comparison_tree import (
    TEMPORAL_INDICATOR_ROLE,
    TEMPORAL_TOOLTIP,
    ComparisonTreeModel,
)
from gipler.gui.models.filter_model import FilterModel
from gipler.gui.temporal_indicator import TemporalIndicatorDelegate
from gipler.gui.theme import PALETTES, semantic
from gipler.report import Row

app = QApplication.instance() or QApplication([])


def _row(path: str, axis_a: str, temporal_state: str = "") -> Row:
    return Row(
        path, "núcleo", "principal", axis_a, "CONTENT_DIFFERENT", [],
        temporal_state=temporal_state,
    )


def _index(model, path: str):
    def walk(parent):
        for row in range(model.rowCount(parent)):
            index = model.index(row, 0, parent)
            node = model.node_at(index)
            if node.path == path:
                return index
            found = walk(index)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


def _model(theme: str = "oscuro") -> ComparisonTreeModel:
    model = ComparisonTreeModel(
        [
            _row("newer.txt", "modified_in_dev", "MASTER_APPARENTLY_NEWER"),
            _row("unknown.txt", "modified_in_dev", "UNDETERMINED"),
            _row("ordinary.txt", "modified_in_dev"),
            _row("new.txt", "new_in_dev", "MASTER_APPARENTLY_NEWER"),
            _row("missing.txt", "missing_in_dev", "MASTER_APPARENTLY_NEWER"),
            _row("type.txt", "not_comparable", "MASTER_APPARENTLY_NEWER"),
        ],
        "principal",
    )
    model.semantic_theme = theme
    return model


def _contrast(left: str, right: str) -> float:
    def channel(value: int) -> float:
        value /= 255.0
        return value / 12.92 if value <= 0.04045 else (
            (value + 0.055) / 1.055
        ) ** 2.4

    def luminance(color: str) -> float:
        color = QColor(color)
        return (
            0.2126 * channel(color.red())
            + 0.7152 * channel(color.green())
            + 0.0722 * channel(color.blue())
        )

    first, second = sorted((luminance(left), luminance(right)))
    return (second + 0.05) / (first + 0.05)


def test_temporal_indicator_role_is_limited_to_master_newer_modified_rows() -> None:
    for theme in ("oscuro", "claro"):
        model = _model(theme)
        newer = _index(model, "newer.txt")
        unknown = _index(model, "unknown.txt")
        ordinary = _index(model, "ordinary.txt")
        new = _index(model, "new.txt")
        missing = _index(model, "missing.txt")
        type_conflict = _index(model, "type.txt")

        indicator = model.data(newer, TEMPORAL_INDICATOR_ROLE)
        assert indicator is not None
        assert indicator.name().lower() == semantic(
            theme, "modified_in_dev"
        ).lower()
        assert model.data(unknown, TEMPORAL_INDICATOR_ROLE) is None
        assert model.data(ordinary, TEMPORAL_INDICATOR_ROLE) is None
        assert model.data(new, TEMPORAL_INDICATOR_ROLE) is None
        assert model.data(missing, TEMPORAL_INDICATOR_ROLE) is None
        assert model.data(type_conflict, TEMPORAL_INDICATOR_ROLE) is None

        assert model.data(newer, Qt.ForegroundRole).name().lower() == semantic(
            theme, "modified_in_dev"
        ).lower()
        assert model.data(unknown, Qt.ForegroundRole).name().lower() == semantic(
            theme, "modified_in_dev"
        ).lower()

        tooltip = model.data(newer, Qt.ToolTipRole)
        assert TEMPORAL_TOOLTIP in tooltip
        assert "newer.txt" in tooltip
        assert TEMPORAL_TOOLTIP not in model.data(unknown, Qt.ToolTipRole)


def test_temporal_indicator_does_not_change_name_or_other_columns() -> None:
    model = _model()
    newer = _index(model, "newer.txt")
    assert model.data(newer, Qt.DisplayRole) == "newer.txt"
    assert model.data(model.index(newer.row(), 1, newer.parent()), Qt.DisplayRole) == "CONTENT_DIFFERENT"
    assert model.data(model.index(newer.row(), 1, newer.parent()), TEMPORAL_INDICATOR_ROLE) is None


def test_temporal_indicator_color_tracks_theme_and_selected_contrast() -> None:
    for theme in ("oscuro", "claro"):
        base = QColor(semantic(theme, "modified_in_dev"))
        highlight = QColor(PALETTES[theme]["seleccion"])
        selected = TemporalIndicatorDelegate.indicator_color(
            base, selected=True, highlight=highlight
        )
        assert selected.name() != base.name()
        assert _contrast(selected.name(), highlight.name()) >= 4.5


def test_temporal_indicator_does_not_change_filter_order_or_flags() -> None:
    plain = [
        _row("b.txt", "modified_in_dev"),
        _row("a.txt", "modified_in_dev"),
        _row("c.txt", "new_in_dev"),
    ]
    marked = [
        _row("b.txt", "modified_in_dev", "MASTER_APPARENTLY_NEWER"),
        _row("a.txt", "modified_in_dev"),
        _row("c.txt", "new_in_dev"),
    ]
    first = ComparisonTreeModel(plain, "principal")
    second = ComparisonTreeModel(marked, "principal")
    first_proxy = FilterModel()
    second_proxy = FilterModel()
    first_proxy.setSourceModel(first)
    second_proxy.setSourceModel(second)
    for proxy in (first_proxy, second_proxy):
        proxy.set_criteria(
            axis_a="modified_in_dev",
            axis_b=None,
            incidences=False,
            search="",
            owner="",
            exclude_identical=False,
        )

    def visible_paths(proxy):
        paths = []

        def walk(parent):
            for row in range(proxy.rowCount(parent)):
                index = proxy.index(row, 0, parent)
                source = proxy.mapToSource(index)
                paths.append(source.model().node_at(source).path)
                walk(index)

        walk(QModelIndex())
        return paths

    assert visible_paths(first_proxy) == visible_paths(second_proxy)
    for path in ("a.txt", "b.txt", "c.txt"):
        source_index = _index(first, path)
        other_index = _index(second, path)
        assert first.flags(source_index) == second.flags(other_index)
        assert first.data(source_index, Qt.DisplayRole) == second.data(
            other_index, Qt.DisplayRole
        )
