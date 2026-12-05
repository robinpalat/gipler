"""AUD-017/AUD-018: edición directa, guardado y transferencia de bloques."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

from gipler.gui import comparison_window as comparison_window_module
from gipler.gui.comparison_window import ComparisonWindow
from gipler.report import Row

app = QApplication.instance() or QApplication([])


def _row(path="a.txt", a="modified_in_dev", b="tracked_clean"):
    return Row(path, "núcleo", "principal", a, b, [])


class ComparisonEditingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)
        self.dev_path = os.path.join(self.dev, "a.txt")
        self.repo_path = os.path.join(self.repo, "a.txt")
        self._write(self.dev_path, "uno\ndos\ntres\n")
        self._write(self.repo_path, "uno\nDOS\ntres\n")
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.diff._edit_timer.stop()
            window.diff._pending_sides.clear()
            window.diff._dirty = {"left": False, "right": False}
            window.close()

    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def _window(self):
        window = ComparisonWindow(
            _row(), self.dev, self.repo
        )
        window.show()
        app.processEvents()
        self.windows.append(window)
        return window

    @staticmethod
    def _select_line(pane, number):
        block = pane.document().findBlockByNumber(number)
        cursor = pane.textCursor()
        cursor.setPosition(block.position())
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        pane.setTextCursor(cursor)

    def test_both_panes_edit_independently_with_dynamic_diff(self):
        window = self._window()
        left = window.diff.left
        right = window.diff.right
        self.assertFalse(left.isReadOnly())
        self.assertFalse(right.isReadOnly())

        cursor = left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.insertText("UNO")
        cursor = right.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.insertText("uno2")
        window.diff._flush_pending()
        app.processEvents()

        self.assertEqual(window.diff.side_text("left"), "UNO\ndos\ntres\n")
        self.assertEqual(window.diff.side_text("right"), "uno2\nDOS\ntres\n")
        self.assertTrue(window.diff.is_dirty("left"))
        self.assertTrue(window.diff.is_dirty("right"))
        self.assertTrue(window.isWindowModified())
        self.assertEqual(window.diff.left.markers()[0], "+")
        self.assertEqual(window.diff.right.markers()[0], "−")
        self.assertEqual(
            window.diff.left.blockCount(), window.diff.right.blockCount()
        )

    def test_insert_delete_undo_redo(self):
        window = self._window()
        left = window.diff.left
        self._select_line(left, 1)
        left.textCursor().insertText("DOS NUEVO")
        window.diff._flush_pending()
        self.assertIn("DOS NUEVO", window.diff.side_text("left"))

        window.diff.undo("left")
        self.assertIn("dos", window.diff.side_text("left"))
        self.assertNotIn("DOS NUEVO", window.diff.side_text("left"))
        window.diff.redo("left")
        self.assertIn("DOS NUEVO", window.diff.side_text("left"))

        block = left.document().findBlockByNumber(1)
        cursor = left.textCursor()
        cursor.setPosition(block.position())
        cursor.movePosition(
            QTextCursor.MoveOperation.StartOfBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.movePosition(
            QTextCursor.MoveOperation.NextBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.removeSelectedText()
        window.diff._flush_pending()
        self.assertNotIn("DOS NUEVO", window.diff.side_text("left"))

    def test_save_each_side_and_both_without_autosave(self):
        window = self._window()
        cursor = window.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertText("editado ")
        window.diff._flush_pending()
        self.assertNotIn("editado", open(self.dev_path, encoding="utf-8").read())

        self.assertTrue(window._save_side("left"))
        self.assertEqual(
            open(self.dev_path, encoding="utf-8").read(),
            "editado uno\ndos\ntres\n",
        )
        self.assertFalse(window.diff.is_dirty("left"))

        self._select_line(window.diff.right, 1)
        window.diff.right.textCursor().insertText("otro")
        window.diff._flush_pending()
        self.assertTrue(window._save_both())
        self.assertIn("otro", open(self.repo_path, encoding="utf-8").read())

    def test_save_as_uses_new_path_and_dirty_state(self):
        window = self._window()
        cursor = window.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertText("copia ")
        window.diff._flush_pending()
        target = os.path.join(self.tmp.name, "copia.txt")
        original = comparison_window_module.QFileDialog.getSaveFileName
        comparison_window_module.QFileDialog.getSaveFileName = (
            lambda *args, **kwargs: (target, "")
        )
        try:
            self.assertTrue(window._save_side("left", save_as=True))
        finally:
            comparison_window_module.QFileDialog.getSaveFileName = original
        self.assertTrue(os.path.exists(target))
        self.assertIn("copia", open(target, encoding="utf-8").read())
        self.assertFalse(window.diff.is_dirty("left"))
        self.assertEqual(window._paths["left"], target)
        self.assertEqual(
            open(self.dev_path, encoding="utf-8").read(), "uno\ndos\ntres\n"
        )

    def test_external_change_is_not_overwritten_silently(self):
        window = self._window()
        self._write(self.dev_path, "externo\n")
        cursor = window.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertText("local ")
        window.diff._flush_pending()

        original = comparison_window_module.QMessageBox.question
        comparison_window_module.QMessageBox.question = (
            lambda *args, **kwargs: comparison_window_module.QMessageBox.StandardButton.No
        )
        try:
            self.assertFalse(window._save_side("left"))
        finally:
            comparison_window_module.QMessageBox.question = original
        self.assertEqual(
            open(self.dev_path, encoding="utf-8").read(), "externo\n"
        )

        comparison_window_module.QMessageBox.question = (
            lambda *args, **kwargs: comparison_window_module.QMessageBox.StandardButton.Yes
        )
        try:
            self.assertTrue(window._save_side("left"))
        finally:
            comparison_window_module.QMessageBox.question = original
        self.assertIn("local", open(self.dev_path, encoding="utf-8").read())

    def test_transfer_lines_and_blocks_both_directions_is_reversible(self):
        window = self._window()
        self._select_line(window.diff.left, 1)
        self.assertTrue(window.diff.transfer("left", "right", replace=True))
        self.assertEqual(window.diff.side_text("right").splitlines()[1], "dos")
        window.diff.undo("right")
        self.assertEqual(window.diff.side_text("right").splitlines()[1], "DOS")

        self._select_line(window.diff.right, 1)
        window.diff.transfer("right", "left", replace=True)
        self.assertEqual(window.diff.side_text("left").splitlines()[1], "DOS")
        window.diff.undo("left")
        self.assertEqual(window.diff.side_text("left").splitlines()[1], "dos")

    def test_identical_files_can_switch_to_editable_content(self):
        self._write(self.dev_path, "igual\n")
        self._write(self.repo_path, "igual\n")
        window = ComparisonWindow(
            _row(a="identical"), self.dev, self.repo
        )
        window.show()
        app.processEvents()
        self.windows.append(window)
        self.assertIn("idéntico", window.diff.left.item(0).text())
        self.assertTrue(window.edit_action.isEnabled())
        window.edit_action.trigger()
        app.processEvents()
        self.assertTrue(window._text_available)
        self.assertFalse(window.diff.left.isReadOnly())
        self.assertFalse(window.diff.right.isReadOnly())
        self.assertEqual(window.diff.side_text("left"), "igual\n")
        cursor = window.diff.left.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.insertText("editado ")
        window.diff._flush_pending()
        self.assertTrue(window._save_side("left"))
        self.assertEqual(
            open(self.dev_path, encoding="utf-8").read(), "editado igual\n"
        )

    def test_transfer_partial_fragment_and_insert_mode(self):
        window = self._window()
        left = window.diff.left
        right = window.diff.right
        cursor = left.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(2, QTextCursor.MoveMode.KeepAnchor)
        left.setTextCursor(cursor)
        cursor = right.textCursor()
        cursor.setPosition(0)
        right.setTextCursor(cursor)
        self.assertTrue(window.diff.transfer("left", "right", replace=True))
        self.assertTrue(window.diff.side_text("right").startswith("ununo"))
        window.diff.undo("right")
        self.assertEqual(window.diff.side_text("right"), "uno\nDOS\ntres\n")

        self._select_line(left, 0)
        self.assertTrue(window.diff.transfer("left", "right", replace=False))
        self.assertTrue(window.diff.side_text("right").startswith("uno\nuno"))

    def test_transfer_updates_markers_and_navigation(self):
        window = self._window()
        self._select_line(window.diff.left, 1)
        window.diff.transfer("left", "right", replace=True)
        window.diff._flush_pending()
        self.assertEqual(window.diff.left.markers(), ("", "", ""))
        self.assertEqual(window.diff.right.markers(), ("", "", ""))
        self.assertTrue(window.diff.find_first("dos"))

        cursor = window.diff.right.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(
            QTextCursor.MoveOperation.EndOfBlock,
            QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.insertText("cambio")
        window.diff._flush_pending()
        self.assertEqual(window.diff.left.markers()[0], "+")
        self.assertEqual(window.diff.right.markers()[0], "−")


if __name__ == "__main__":
    unittest.main()
