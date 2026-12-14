"""AUD-019: combinación de archivos y protección de originales."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest

from PySide6.QtWidgets import QApplication

from gipler.gui.merge_window import MergeModel, MergeWindow

app = QApplication.instance() or QApplication([])


class MergeModelTests(unittest.TestCase):
    def test_conflicts_are_identified_and_resolved_from_both_sides(self):
        model = MergeModel.from_texts(
            "a\nb\nc\n", "a\nB\nc\nd\n"
        )
        self.assertEqual(len(model.conflicts), 2)
        self.assertEqual(len(model.pending), 2)
        self.assertIn("b", model.build_result())

        first = model.conflicts[0]
        self.assertTrue(model.resolve(first, "right"))
        self.assertIn("B", model.build_result())
        self.assertEqual(len(model.pending), 1)

        model.resolve(model.conflicts[0], "left")
        self.assertNotIn("B", model.build_result())
        model.resolve(model.conflicts[1], "right")
        self.assertIn("d", model.build_result())
        self.assertEqual(model.pending, [])

    def test_unresolved_conflicts_block_strict_result(self):
        model = MergeModel.from_texts("x\n", "y\n")
        with self.assertRaises(ValueError):
            model.build_result(require_resolved=True)
        model.resolve(model.conflicts[0], "right")
        self.assertEqual(model.build_result(require_resolved=True), "y\n")


class MergeWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.left_path = os.path.join(self.tmp.name, "left.txt")
        self.right_path = os.path.join(self.tmp.name, "right.txt")
        self._write(self.left_path, "uno\ndos\ntres\n")
        self._write(self.right_path, "uno\nDOS\ntres\ncuatro\n")
        self.window = MergeWindow(
            "uno\ndos\ntres\n",
            "uno\nDOS\ntres\ncuatro\n",
            left_path=self.left_path,
            right_path=self.right_path,
            suggested_path=os.path.join(self.tmp.name, "resultado.txt"),
        )
        self.window.show()
        app.processEvents()

    def tearDown(self):
        self.window.close()

    @staticmethod
    def _write(path, text):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def _read(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def test_resolution_result_and_manual_edit(self):
        self.assertEqual(len(self.window.model.pending), 2)
        for index in range(len(self.window.model.conflicts)):
            self.window._current_conflict = index
            self.window._resolve_current("right")
        self.assertEqual(self.window.model.pending, [])
        self.assertEqual(
            self.window.merge_text(), "uno\nDOS\ntres\ncuatro\n"
        )
        self.window.result.setPlainText("manual\n")
        self.assertEqual(self.window.merge_text(), "manual\n")

    def test_save_result_to_new_path_keeps_originals_intact(self):
        for index in range(len(self.window.model.conflicts)):
            self.window._current_conflict = index
            self.window._resolve_current("left")
        target = os.path.join(self.tmp.name, "resultado.txt")
        self.assertTrue(self.window.save_result(target))
        self.assertTrue(os.path.exists(target))
        self.assertEqual(self._read(target), "uno\ndos\ntres\n")
        self.assertEqual(self._read(self.left_path), "uno\ndos\ntres\n")
        self.assertEqual(
            self._read(self.right_path), "uno\nDOS\ntres\ncuatro\n"
        )

    def test_original_path_is_protected_without_explicit_action(self):
        for index in range(len(self.window.model.conflicts)):
            self.window._current_conflict = index
            self.window._resolve_current("right")
        self.assertFalse(self.window.save_result(self.left_path))
        self.assertEqual(self._read(self.left_path), "uno\ndos\ntres\n")
        self.assertFalse(self.window.save_result(self.right_path))
        self.assertEqual(
            self._read(self.right_path), "uno\nDOS\ntres\ncuatro\n"
        )

    def test_explicit_new_path_and_pending_conflicts(self):
        with self.assertRaises(ValueError):
            self.window.merge_text()
        target = os.path.join(self.tmp.name, "parcial.txt")
        with self.assertRaises(ValueError):
            self.window.save_result(target)
        self.assertFalse(os.path.exists(target))


if __name__ == "__main__":
    unittest.main()
