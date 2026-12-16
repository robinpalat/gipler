"""Geometría compartida del área de archivos: franja, cabecera y anclaje."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from gipler.report import Row, RowMeta

from tests.test_gui_engine_main_flow import _window

app = QApplication.instance() or QApplication([])


def _row(path: str) -> Row:
    return Row(
        path, "núcleo", "uno", "new_in_dev", "", [],
        selection_key=("uno", path),
        meta_a=RowMeta(exists=True, kind="file"),
        meta_b=RowMeta(exists=False),
    )


def _grey_extent(window, widget, x_offset: int = 10):
    """(top, bottom, height) del fondo gris realmente pintado."""
    image = window.grab().toImage()
    top_left = widget.mapTo(window, QPoint(0, 0))
    x = top_left.x() + x_offset
    background = image.pixelColor(x, top_left.y() - 6)
    ys = [
        y
        for y in range(top_left.y() - 8, top_left.y() + widget.height() + 8)
        if image.pixelColor(x, y) != background
    ]
    assert ys, "no se detectó fondo pintado"
    return min(ys), max(ys), max(ys) - min(ys) + 1


def test_identity_background_height_and_centering(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "uno", "name": "Uno", "files": {}},
    ])
    try:
        window.resize(1280, 800)
        window.show()
        window._show_inicio()
        app.processEvents()
        label = window.inicio_panel.workspace_identity_label
        top, bottom, height = _grey_extent(window, label)
        assert height == 28
        # Centrado respecto de la etiqueta (iconos y texto).
        label_top = label.mapTo(window, QPoint(0, 0)).y()
        label_center = label_top + label.height() // 2
        assert top <= label_center <= bottom

        # La etiqueta de Diferencias no se modifica.
        window._show_diferencias()
        app.processEvents()
        _top, _bottom, differences_height = _grey_extent(
            window, window.dev_panel.directory_header
        )
        assert differences_height == 26
    finally:
        patcher.stop()
        window.close()


def test_top_structure_is_anchored_with_and_without_rows(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from tests.helpers import make_profile_window

    def positions(count: int, case: str) -> tuple:
        base = tmp_path / case
        master = base / "master"
        reference = base / "reference"
        master.mkdir(parents=True)
        reference.mkdir()
        rows = []
        files = {}
        for index in range(count):
            name = f"f{index}.txt"
            (master / name).write_text("x", encoding="utf-8")
            files[name] = "x"
            rows.append(_row(name))
        with patch(
            "gipler.profile.profiles_root",
            return_value=str(base / "profiles"),
        ):
            window, patcher = make_profile_window(
                str(base), rows,
                sources=[{"id": "uno", "name": "Uno", "files": {}}],
                work_files=files,
            )
        try:
            window.resize(1280, 800)
            window.show()
            window._show_inicio()
            app.processEvents()
            panel = window.inicio_panel
            assert panel.list.isVisible() == bool(count)
            return (
                panel.workspace_identity_row.mapTo(window, QPoint(0, 0)).y(),
                panel.list_header.mapTo(window, QPoint(0, 0)).y(),
                panel.list_header_divider.mapTo(window, QPoint(0, 0)).y(),
            )
        finally:
            patcher.stop()
            window.close()

    populated = positions(3, "populated")
    empty = positions(0, "empty")
    # La cantidad de archivos no desplaza la franja ni la cabecera.
    assert populated == empty


def test_differences_file_area_left_margins_match_home(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QModelIndex, Qt
    from tests.helpers import make_profile_window

    folder_row = Row(
        "folder/visible.txt", "principal", "principal", "new_in_dev", "", [],
        selection_key=("principal", "folder/visible.txt"),
        meta_a=RowMeta(exists=True, kind="file"),
        meta_b=RowMeta(exists=False, kind="file"),
    )
    root_row = Row(
        "visible-root.txt", "principal", "principal", "new_in_dev", "", [],
        selection_key=("principal", "visible-root.txt"),
        meta_a=RowMeta(exists=True, kind="file"),
        meta_b=RowMeta(exists=False, kind="file"),
    )
    window, patcher = make_profile_window(
        str(tmp_path),
        [folder_row, root_row],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
        write_files=False,
    )
    try:
        window.resize(1280, 800)
        window.show()
        window._show_diferencias()
        app.processEvents()

        panel = window.dev_panel
        tree = panel.tree
        model = tree.model()

        def find_path(
            path: str,
            search_model,
            parent=QModelIndex(),
        ):
            for row in range(search_model.rowCount(parent)):
                index = search_model.index(row, 0, parent)
                if search_model.data(
                    index, Qt.ItemDataRole.UserRole + 1
                ) == path:
                    return index
                nested = find_path(path, search_model, index)
                if nested.isValid():
                    return nested
            return QModelIndex()

        folder = find_path("folder", model)
        root_file = find_path("visible-root.txt", model)
        assert folder.isValid() and root_file.isValid()
        tree.expand(folder)
        app.processEvents()
        assert tree.isExpanded(folder)
        assert model.rowCount(folder) > 0
        assert tree.visualRect(model.index(0, 0, folder)).isValid()

        panel_left = panel.mapTo(window, QPoint(0, 0)).x()
        outer_content = window.inspection_content_stack.parentWidget()
        outer_left = outer_content.mapTo(window, QPoint(0, 0)).x()
        outer_margins = outer_content.layout().contentsMargins()
        assert (
            outer_margins.left(),
            outer_margins.top(),
            outer_margins.right(),
            outer_margins.bottom(),
        ) == (5, 8, 21, 9)
        assert panel_left - outer_left == 5
        directory_left = panel.directory_header.mapTo(
            window, QPoint(0, 0)
        ).x()
        viewport_left = tree.viewport().mapTo(window, QPoint(0, 0)).x()
        header_left = tree.header().mapTo(window, QPoint(0, 0)).x()
        root_cell_left = (
            viewport_left + tree.visualRect(root_file).left()
        )
        assert directory_left - panel_left == 12
        assert directory_left - outer_left == 17
        assert viewport_left == directory_left
        assert header_left == directory_left
        assert tree.width() == panel.width() - 12
        assert tree.header().width() == tree.width()
        assert tree.indentation() == 12
        assert root_cell_left - panel_left == 24

        reference = window.dest_panel
        reference_tree = reference.tree
        reference_model = reference_tree.model()
        reference_folder = find_path("folder", reference_model)
        assert reference_folder.isValid()
        assert reference_model.rowCount(reference_folder) > 0
        reference_tree.expand(reference_folder)
        app.processEvents()
        assert reference_tree.isExpanded(reference_folder)
        reference_child = reference_model.index(0, 0, reference_folder)
        assert reference_child.isValid()
        assert reference_tree.visualRect(reference_child).isValid()

        reference_panel_left = reference.mapTo(
            window, QPoint(0, 0)
        ).x()
        reference_directory_left = reference.directory_header.mapTo(
            window, QPoint(0, 0)
        ).x()
        reference_header_left = reference_tree.header().mapTo(
            window, QPoint(0, 0)
        ).x()
        reference_viewport_left = reference_tree.viewport().mapTo(
            window, QPoint(0, 0)
        ).x()
        reference_tree_left = reference_tree.mapTo(
            window, QPoint(0, 0)
        ).x()
        assert reference_directory_left - reference_panel_left == 17
        assert reference_header_left - reference_panel_left == 17
        assert reference_viewport_left - reference_panel_left == 17
        assert reference_tree_left - reference_panel_left == 5
        assert reference_tree.indentation() == 12

        image = window.grab().toImage()
        header = tree.header()
        header_pos = header.mapTo(window, QPoint(0, 0))
        header_text_x = _rendered_ink_left(
            image,
            panel_left,
            panel_left + 140,
            header_pos.y(),
            header_pos.y() + header.height() - 1,
        )
        root_rect = tree.visualRect(root_file)
        root_top = tree.viewport().mapTo(
            window, QPoint(0, root_rect.top())
        ).y()
        root_text_x = _rendered_ink_left(
            image,
            panel_left,
            panel_left + 140,
            root_top + 2,
            root_top + root_rect.height() - 2,
        )
        assert 27 <= root_text_x - panel_left <= 28
        assert abs(header_text_x - root_text_x) <= 2
    finally:
        patcher.stop()
        window.close()


def _rendered_ink_left(image, x0: int, x1: int, y0: int, y1: int) -> int:
    background = image.pixelColor(x1 - 1, (y0 + y1) // 2)
    for x in range(x0, x1):
        for y in range(y0, y1):
            color = image.pixelColor(x, y)
            if max(
                abs(color.red() - background.red()),
                abs(color.green() - background.green()),
                abs(color.blue() - background.blue()),
            ) > 25:
                return x
    raise AssertionError("No rendered text found in the measured region")


def test_home_outer_left_margin_moves_identity_header_and_list_together(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "uno", "name": "Uno", "files": {}},
    ])
    try:
        window.resize(1280, 800)
        window.show()
        window._show_inicio()
        app.processEvents()

        panel = window.inicio_panel
        panel_left = panel.mapTo(window, QPoint(0, 0)).x()
        aligned_left = panel_left + 17
        positions = (
            panel.workspace_identity_row,
            panel.list_header,
            panel.list.viewport(),
        )
        assert tuple(
            widget.mapTo(window, QPoint(0, 0)).x() for widget in positions
        ) == (aligned_left, aligned_left, aligned_left)

        content = panel._panel_splitter.parentWidget()
        outer_margins = content.layout().contentsMargins()
        assert (
            outer_margins.left(),
            outer_margins.top(),
            outer_margins.right(),
            outer_margins.bottom(),
        ) == (5, 8, 21, 9)
        left_pane = panel.list_header_area.parentWidget().parentWidget()
        inner_margins = left_pane.layout().contentsMargins()
        assert (
            inner_margins.left(),
            inner_margins.top(),
            inner_margins.right(),
            inner_margins.bottom(),
        ) == (12, 9, 12, 9)
        assert panel.list_header.layout().contentsMargins().left() == 4
        assert "padding: 5px 8px 5px 4px" in panel.list.styleSheet()
        assert tuple(
            widget.mapTo(window, QPoint(0, 0)).y() for widget in positions
        ) == (67, 105, 105)
    finally:
        patcher.stop()
        window.close()
