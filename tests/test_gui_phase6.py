"""Tests ventana de comparación (Fase usabilidad doble clic)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from gipler.gui.comparison_window import ComparisonWindow
from gipler.report import Row, RowMeta

app = QApplication.instance() or QApplication([])


def _row(path, a, b, owner="núcleo", dest="principal", inc=()):
    return Row(path, owner, dest, a, b, list(inc))


class ComparisonWindowTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.dev = os.path.join(root, "dev")
        self.repo = os.path.join(root, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def test_modified_text(self):
        with open(os.path.join(self.dev, "a.txt"), "w") as f:
            f.write("l1\nNEW\n")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("l1\nOLD\n")
        w = ComparisonWindow(_row("a.txt", "modified_in_dev", "tracked_clean"), self.dev, self.repo)
        all_text = " ".join(w.diff.left.item(r).text() for r in range(w.diff.row_count()))
        self.assertIn("NEW", all_text)
        self.assertEqual(w.diff.left.count(), w.diff.right.count())
        w.close()

    def test_identical_and_binary(self):
        with open(os.path.join(self.dev, "i.txt"), "w") as f:
            f.write("same\n")
        with open(os.path.join(self.repo, "i.txt"), "w") as f:
            f.write("same\n")
        w = ComparisonWindow(_row("i.txt", "identical", "tracked_clean"), self.dev, self.repo)
        self.assertIn("idéntico", w.diff.left.item(0).text())
        w.close()
        with open(os.path.join(self.dev, "b.bin"), "wb") as f:
            f.write(b"\x00\x01")
        with open(os.path.join(self.repo, "b.bin"), "wb") as f:
            f.write(b"\x00\x02")
        w2 = ComparisonWindow(_row("b.bin", "modified_in_dev", "tracked_clean"), self.dev, self.repo)
        self.assertIn("binario", w2.diff.left.item(0).text())
        w2.close()

    def test_new_in_dev(self):
        with open(os.path.join(self.dev, "n.txt"), "w") as f:
            f.write("x\n")
        w = ComparisonWindow(_row("n.txt", "new_in_dev", "untracked"), self.dev, self.repo)
        self.assertIn("sin contraparte", w.diff.left.item(0).text())
        w.close()

    def test_collapsed_header_contains_only_identity_and_chevron(self):
        row = _row("folder/report.txt", "modified_in_dev", "tracked_modified")
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertFalse(hasattr(w, "reference_label"))
        self.assertFalse(w.metadata_panel.isVisible())
        self.assertTrue(w.metadata_toggle.isVisible())
        visible_labels = [
            label
            for label in w.info_box.findChildren(QLabel)
            if label.isVisible()
        ]
        self.assertEqual(visible_labels, [])
        self.assertGreater(
            w.file_name_label.font().pointSizeF(),
            w.file_path_label.font().pointSizeF(),
        )
        self.assertLess(
            w.file_name_label.mapTo(w, w.file_name_label.rect().topLeft()).y(),
            w.file_path_label.mapTo(w, w.file_path_label.rect().topLeft()).y(),
        )
        info_right = w.info_box.mapTo(
            w, w.info_box.rect().topRight()
        ).x()
        toggle_right = w.metadata_toggle.mapTo(
            w, w.metadata_toggle.rect().topRight()
        ).x()
        self.assertLessEqual(abs(info_right - toggle_right), 20)
        self.assertLessEqual(w.metadata_toggle.width(), 32)
        w.close()

    def test_search_button_and_chevron_are_independent(self):
        row = _row("search.txt", "modified_in_dev", "tracked_modified")
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertTrue(w.search_button.isVisible())
        self.assertTrue(w.metadata_toggle.isVisible())
        self.assertFalse(w.search.isVisible())
        self.assertFalse(w.metadata_panel.isVisible())
        search_rect = w.search_button.rect().translated(
            w.search_button.mapTo(w, w.search_button.rect().topLeft())
        )
        toggle_rect = w.metadata_toggle.rect().translated(
            w.metadata_toggle.mapTo(
                w, w.metadata_toggle.rect().topLeft()
            )
        )
        self.assertTrue(search_rect.intersected(toggle_rect).isEmpty())
        self.assertLess(search_rect.right(), toggle_rect.left())

        w.search_button.click()
        app.processEvents()
        self.assertTrue(w.search.isVisible())
        self.assertFalse(w.metadata_toggle.isChecked())
        self.assertFalse(w.metadata_panel.isVisible())

        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        self.assertTrue(w.metadata_panel.isVisible())
        self.assertTrue(w.search.isVisible())

        w.search_button.click()
        app.processEvents()
        self.assertFalse(w.search.isVisible())
        self.assertTrue(w.metadata_toggle.isChecked())
        self.assertTrue(w.metadata_panel.isVisible())
        w.close()

    def test_metadata_columns_align_and_text_is_selectable(self):
        row = Row(
            "folder/report.txt",
            "núcleo",
            "principal",
            "modified_in_dev",
            "tracked_modified",
            ["ambiguous"],
            meta_a=RowMeta(
                exists=True,
                kind="file",
                size=3,
                mtime=1_700_000_000,
                mode=0o644,
                git_change="contenido",
                git_stage="unstaged",
            ),
            meta_b=RowMeta(
                exists=True,
                kind="file",
                size=2048,
                mtime=1_700_000_100,
                mode=0o755,
                git_change="contenido+permisos",
                git_stage="staged+unstaged",
            ),
        )
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertFalse(w.metadata_panel.isVisible())
        self.assertFalse(w.metadata_toggle.isChecked())
        self.assertIn("▸", w.metadata_toggle.text())
        self.assertLessEqual(w.metadata_toggle.width(), 32)
        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        self.assertTrue(w.metadata_panel.isVisible())
        self.assertTrue(w.metadata_toggle.isChecked())
        self.assertIn("▾", w.metadata_toggle.text())
        labels = w.findChildren(QLabel)
        texts = [label.text() for label in labels]
        for expected in (
            "Estado A · Dev",
            "Estado B · Repositorio",
            "Tamaño",
            "Fecha y hora",
            "Permisos",
            "Atributos",
            "Estado",
            "Modificado en Dev",
            "Modificado en Git",
            "3 B",
            "2.0 KiB · 2.048 B",
            "644",
            "755",
        ):
            self.assertIn(expected, texts)
        for hidden in (
            "Tipo",
            "Existencia",
            "Cambio Git",
            "Fase Git",
            "Código",
        ):
            self.assertNotIn(hidden, texts)
        self.assertGreater(w.diff.height(), w.info_box.height())
        self.assertEqual(w.file_name_label.text(), "report.txt")
        self.assertEqual(w.file_path_label.text(), "folder/report.txt")
        self.assertTrue(
            w.file_name_label.textInteractionFlags()
            & Qt.TextSelectableByMouse
        )
        self.assertTrue(
            w.file_path_label.textInteractionFlags()
            & Qt.TextSelectableByMouse
        )
        self.assertEqual(
            w.metadata_grid.itemAtPosition(0, 0).widget().text(), "Metadatos"
        )
        a_header = w.metadata_grid.itemAtPosition(0, 1).widget()
        b_header = w.metadata_grid.itemAtPosition(0, 2).widget()
        self.assertTrue(a_header.font().bold())
        self.assertTrue(b_header.font().bold())
        self.assertEqual(w.metadata_grid.horizontalSpacing(), 8)
        self.assertEqual(
            w.metadata_grid.rowCount(), 1 + len(w._metadata_rows())
        )
        self.assertEqual(
            w.metadata_grid.itemAtPosition(1, 0).widget().text(), "Estado"
        )
        a_x = a_header.mapTo(w, a_header.rect().topLeft()).x()
        a_right = a_x + a_header.width()
        b_x = b_header.mapTo(w, b_header.rect().topLeft()).x()
        self.assertGreater(b_x - a_right, 0)
        self.assertLessEqual(b_x - a_right, 20)
        self.assertEqual(
            a_header.mapTo(w, a_header.rect().topLeft()).y(),
            b_header.mapTo(w, b_header.rect().topLeft()).y(),
        )
        self.assertLess(
            a_header.mapTo(w, a_header.rect().topLeft()).x(),
            b_header.mapTo(w, b_header.rect().topLeft()).x(),
        )
        a_size = next(label for label in labels if label.text() == "3 B")
        b_size = next(
            label for label in labels if label.text() == "2.0 KiB · 2.048 B"
        )
        self.assertEqual(
            a_size.mapTo(w, a_size.rect().topLeft()).y(),
            b_size.mapTo(w, b_size.rect().topLeft()).y(),
        )
        self.assertLess(
            a_size.mapTo(w, a_size.rect().topLeft()).x(),
            b_size.mapTo(w, b_size.rect().topLeft()).x(),
        )
        self.assertFalse(a_size.font().bold())
        self.assertFalse(b_size.font().bold())
        w.close()

    def test_identical_metadata_is_omitted(self):
        meta = RowMeta(
            exists=True,
            kind="file",
            size=10,
            mtime=1_700_000_000,
            mode=0o644,
        )
        row = Row(
            "same.txt",
            "núcleo",
            "principal",
            "modified_in_dev",
            "tracked_clean",
            [],
            meta_a=meta,
            meta_b=meta,
        )
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(900, 700)
        w.show()
        app.processEvents()
        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        texts = [label.text() for label in w.findChildren(QLabel)]
        for hidden in (
            "Tipo",
            "Tamaño",
            "Fecha y hora",
            "Permisos",
            "Atributos",
            "Cambio Git",
            "Fase Git",
            "Existencia",
            "Incidencias",
            "Sin diferencias de metadatos",
        ):
            self.assertNotIn(hidden, texts)
        self.assertEqual(
            w.metadata_grid.itemAtPosition(1, 0).widget().text(), "Estado"
        )
        self.assertGreater(w.diff.height(), w.info_box.height())
        w.close()

    def test_missing_side_and_long_name_remain_legible_when_narrow(self):
        path = (
            "una/ruta/especialmente/larga/con/un/nombre-de-archivo-"
            "extraordinariamente-largo.txt"
        )
        row = Row(
            path,
            "núcleo",
            "principal",
            "new_in_dev",
            "untracked",
            [],
            meta_a=RowMeta(
                exists=True,
                kind="file",
                size=10,
                mtime=1_700_000_000,
                mode=0o644,
            ),
            meta_b=RowMeta(exists=False),
        )
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(480, 360)
        w.show()
        app.processEvents()
        self.assertFalse(w.metadata_panel.isVisible())
        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        self.assertTrue(w.metadata_panel.isVisible())
        texts = [label.text() for label in w.findChildren(QLabel)]
        self.assertIn("Estado", texts)
        self.assertIn("Existencia", texts)
        self.assertIn("Sí", texts)
        self.assertIn("No", texts)
        for hidden in (
            "Tipo",
            "Tamaño",
            "Fecha y hora",
            "Permisos",
            "Atributos",
            "Cambio Git",
            "Fase Git",
            "No disponible",
            "No aplica",
        ):
            self.assertNotIn(hidden, texts)
        self.assertEqual(w.file_name_label.text(), os.path.basename(path))
        self.assertTrue(w.file_path_label.isVisible())
        self.assertTrue(w.file_name_label.isVisible())
        self.assertEqual(w.metadata_grid.columnCount(), 3)
        w.close()


    def test_metadata_toggle_is_reversible_and_preserves_diff_state(self):
        dev_text = "\n".join(f"linea {i}" for i in range(8)) + "\n"
        repo_text = "\n".join(
            f"linea {i}" if i != 3 else "linea cambiada" for i in range(8)
        ) + "\n"
        with open(os.path.join(self.dev, "toggle.txt"), "w", encoding="utf-8") as f:
            f.write(dev_text)
        with open(os.path.join(self.repo, "toggle.txt"), "w", encoding="utf-8") as f:
            f.write(repo_text)
        row = _row("toggle.txt", "modified_in_dev", "tracked_modified")
        w = ComparisonWindow(row, self.dev, self.repo)
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertFalse(w.metadata_panel.isVisible())
        cursor = w.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.Down,
            QTextCursor.MoveMode.KeepAnchor,
            2,
        )
        w.diff.left.setTextCursor(cursor)
        selected = w.diff.left.textCursor().selectedText()
        block_count = w.diff.left.blockCount()
        last_texts = w.diff._last_texts
        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        self.assertTrue(w.metadata_panel.isVisible())
        self.assertEqual(w.diff.left.textCursor().selectedText(), selected)
        self.assertEqual(w.diff.left.blockCount(), block_count)
        self.assertEqual(w.diff._last_texts, last_texts)
        w.metadata_toggle.click()
        app.processEvents()
        app.processEvents()
        self.assertFalse(w.metadata_panel.isVisible())
        self.assertEqual(w.diff.left.textCursor().selectedText(), selected)
        self.assertEqual(w.diff.left.blockCount(), block_count)
        w.close()

    def test_diff_panes_select_copy_tabs_utf8_and_keep_independent_selection(self):
        dev_text = (
            "primera linea\n\tvalor con espacios   y ñandú\n"
            "tercera linea\n"
        )
        repo_text = "primera linea\n\tvalor anterior\ntercera linea\n"
        with open(os.path.join(self.dev, "copy.txt"), "w", encoding="utf-8") as f:
            f.write(dev_text)
        with open(os.path.join(self.repo, "copy.txt"), "w", encoding="utf-8") as f:
            f.write(repo_text)
        w = ComparisonWindow(
            _row("copy.txt", "modified_in_dev", "tracked_modified"),
            self.dev,
            self.repo,
        )
        w.resize(900, 700)
        w.show()
        w.activateWindow()
        app.processEvents()
        left = w.diff.left
        right = w.diff.right
        cursor = left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.Down,
            QTextCursor.MoveMode.KeepAnchor,
            2,
        )
        left.setTextCursor(cursor)
        left.setFocus()
        selected_left = left.textCursor().selectedText()
        self.assertIn("ñandú", selected_left)
        QTest.keyClick(left, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        copied = QApplication.clipboard().text()
        self.assertIn("ñandú", copied)
        self.assertIn("\t", copied)
        self.assertTrue(copied.startswith("primera linea"))
        self.assertNotIn("+", copied)
        self.assertNotIn("−", copied)
        right_cursor = right.textCursor()
        right_cursor.movePosition(QTextCursor.MoveOperation.Start)
        right_cursor.movePosition(
            QTextCursor.MoveOperation.Down,
            QTextCursor.MoveMode.KeepAnchor,
            1,
        )
        right.setTextCursor(right_cursor)
        self.assertEqual(left.textCursor().selectedText(), selected_left)
        self.assertNotEqual(right.textCursor().selectedText(), selected_left)
        partial = left.textCursor()
        partial.setPosition(0)
        partial.movePosition(
            QTextCursor.MoveOperation.Right,
            QTextCursor.MoveMode.KeepAnchor,
            7,
        )
        left.setTextCursor(partial)
        self.assertEqual(left.textCursor().selectedText(), "primera")
        self.assertGreater(len(left.extraSelections()), 0)
        self.assertGreater(len(right.extraSelections()), 0)
        w.close()

    def test_diff_gutter_marks_added_and_removed_lines_before_numbers(self):
        dev_text = "uno\ndos\ntres\n"
        repo_text = "uno\nviejo\ntres\n"
        with open(os.path.join(self.dev, "marks.txt"), "w", encoding="utf-8") as f:
            f.write(dev_text)
        with open(os.path.join(self.repo, "marks.txt"), "w", encoding="utf-8") as f:
            f.write(repo_text)
        w = ComparisonWindow(
            _row("marks.txt", "modified_in_dev", "tracked_modified"),
            self.dev,
            self.repo,
        )
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertEqual(w.diff.left.markers(), ("", "+", ""))
        self.assertEqual(w.diff.right.markers(), ("", "−", ""))
        marker_x, marker_width, number_x, number_width, total = (
            w.diff.left._gutter_metrics()
        )
        self.assertGreater(number_x, marker_x + marker_width)
        self.assertGreaterEqual(total, number_x + number_width)
        self.assertGreaterEqual(
            w.diff.left._line_number_area.width(), total
        )
        self.assertGreaterEqual(
            w.diff.right._line_number_area.width(),
            w.diff.right.line_number_area_width(),
        )
        w.diff.left.verticalScrollBar().setValue(0)
        cursor = w.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.Down,
            QTextCursor.MoveMode.KeepAnchor,
            2,
        )
        w.diff.left.setTextCursor(cursor)
        w.diff.left.copy()
        copied = QApplication.clipboard().text()
        self.assertIn("dos", copied)
        self.assertNotIn("+", copied)
        self.assertNotIn("−", copied)
        w.close()

    def test_diff_markers_and_numbers_survive_both_themes(self):
        from gipler.gui.theme import apply_theme, load_preference

        dev_text = "uno\ndos\ntres\n"
        repo_text = "uno\nviejo\ntres\n"
        with open(os.path.join(self.dev, "theme.txt"), "w", encoding="utf-8") as f:
            f.write(dev_text)
        with open(os.path.join(self.repo, "theme.txt"), "w", encoding="utf-8") as f:
            f.write(repo_text)
        original = load_preference()
        try:
            for theme in ("oscuro", "claro"):
                apply_theme(theme)
                w = ComparisonWindow(
                    _row("theme.txt", "modified_in_dev", "tracked_modified"),
                    self.dev,
                    self.repo,
                )
                w.resize(700, 500)
                w.show()
                app.processEvents()
                self.assertEqual(w.diff.left.markers(), ("", "+", ""))
                self.assertEqual(w.diff.right.markers(), ("", "−", ""))
                _mx, _mw, number_x, number_width, total = (
                    w.diff.left._gutter_metrics()
                )
                self.assertGreaterEqual(total, number_x + number_width)
                self.assertGreaterEqual(
                    w.diff.left._line_number_area.width(), total
                )
                w.close()
        finally:
            apply_theme(original)

    def test_diff_scroll_stays_synchronized_with_long_comparison(self):
        dev_text = "\n".join(f"linea {i} cambiada" for i in range(120))
        repo_text = "\n".join(f"linea {i} original" for i in range(120))
        with open(os.path.join(self.dev, "long.txt"), "w", encoding="utf-8") as f:
            f.write(dev_text)
        with open(os.path.join(self.repo, "long.txt"), "w", encoding="utf-8") as f:
            f.write(repo_text)
        w = ComparisonWindow(
            _row("long.txt", "modified_in_dev", "tracked_modified"),
            self.dev,
            self.repo,
        )
        w.resize(900, 700)
        w.show()
        app.processEvents()
        self.assertEqual(w.diff.left.blockCount(), w.diff.right.blockCount())
        marker_x, marker_width, number_x, number_width, total = (
            w.diff.left._gutter_metrics()
        )
        self.assertGreaterEqual(total, number_x + number_width)
        self.assertGreaterEqual(
            w.diff.left._line_number_area.width(), total
        )
        left_bar = w.diff.left.verticalScrollBar()
        right_bar = w.diff.right.verticalScrollBar()
        self.assertGreater(left_bar.maximum(), 0)
        left_bar.setValue(left_bar.maximum())
        app.processEvents()
        self.assertEqual(right_bar.value(), left_bar.value())
        left_h = w.diff.left.horizontalScrollBar()
        right_h = w.diff.right.horizontalScrollBar()
        if left_h.maximum() > 0:
            left_h.setValue(left_h.maximum())
            app.processEvents()
            self.assertEqual(right_h.value(), 0)
            self.assertTrue(w.diff.left._line_number_area.isVisible())
            self.assertGreaterEqual(
                w.diff.left._line_number_area.width(), total
            )
        w.close()

if __name__ == "__main__":
    unittest.main()
