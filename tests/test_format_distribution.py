"""Pruebas de la vista Formatos (AUD-002 etapa 3)."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QPushButton,
    QToolButton,
)

from gipler.format_distribution import (
    NO_EXTENSION_KEY,
    build_distribution,
    distribution_for_analysis,
    normalized_extension,
)
from gipler.gui.main_window import GiplerWindow
from gipler.profile import Source, create_profile, load_profile, save_profile
from gipler.profile_analysis import analyze_profile
from gipler.workspace import scan_workspace

APP = QApplication.instance() or QApplication([])


def _write(root: str, relative: str, content: str = "") -> None:
    path = os.path.join(root, *relative.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        file.write(content)


def _link(root: str, relative: str, target: str) -> None:
    path = os.path.join(root, *relative.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    os.symlink(target, path)


class FormatExtensionRulesTests(unittest.TestCase):
    def test_normalized_extension_rules(self):
        self.assertEqual(normalized_extension("a/b/file.IDMND"), ".idmnd")
        self.assertEqual(normalized_extension("archive.tar.gz"), ".gz")
        self.assertEqual(normalized_extension("unknown.weird"), ".weird")
        self.assertEqual(normalized_extension("README"), "")
        self.assertEqual(normalized_extension(".env"), "")
        self.assertEqual(normalized_extension("trailing."), "")
        self.assertEqual(normalized_extension("dir/file."), "")

    def test_entries_without_physical_file_are_ignored(self):
        class Entry:
            def __init__(self, path, kind, exists=True):
                self.path = path
                self.ftype = kind
                self.exists = exists

        rows = build_distribution(
            [
                Entry("a.py", "file"),
                Entry("b.py", "file", exists=False),
                Entry("folder", "dir"),
                Entry("link.txt", "symlink"),
            ],
            [],
        )
        self.assertEqual(
            [(row.extension, row.master, row.reference) for row in rows],
            [(".py", 1, 0), (".txt", 1, 0)],
        )


class FormatDistributionAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        self.reference = os.path.join(self.tmp.name, "reference")
        os.makedirs(self.work)
        os.makedirs(self.reference)

        for relative in (
            "doc.idmnd",
            "page.html",
            "image.png",
            "script.py",
            "style.css",
            "app.js",
            "data.tsv",
            "custom.unknownext",
            "README",
            "trailing.",
            "UPPER.PNG",
            ".hidden.png",
            ".env",
            "excluded.log",
            "folder/nested.md",
            "folder/deep/other.py",
            "bundle.js/inner.qq",
        ):
            _write(self.work, relative, relative)
        _link(self.work, "alias.txt", "doc.idmnd")
        _link(self.work, "dirlink", "folder")

        for relative in (
            "doc.idmnd",
            "page.html",
            "image.png",
            "script.py",
            "style.css",
            "app.js",
            "refonly.unknownext2",
            "refonly.css",
            ".secret.js",
            "UPPER.PNG",
            "folder/nested.md",
            "refonly.xyz",
            "noext",
            "trailing.",
        ):
            _write(self.reference, relative, relative)
        _link(self.reference, "ref-alias.py", "page.html")
        _link(self.reference, "refdirlink", "folder")

        self.second = os.path.join(self.tmp.name, "reference-2")
        os.makedirs(self.second)
        _write(self.second, "doc.idmnd", "doc")
        _write(self.second, "second.zzz", "second")
        _write(self.second, "second.PNG", "png")

        profile = create_profile("Formatos", self.work, root=self.root)
        profile.exclusions = ["excluded.log"]
        profile.sources = [
            Source(
                id="src_format",
                name="Referencia",
                kind="reference_directory",
                root=self.reference,
                enabled=True,
                order=0,
                acts_as_recognizer=True,
                acts_as_destination=True,
                sync_enabled=True,
                sync_destination=self.reference,
            ),
            Source(
                id="src_second",
                name="Referencia 2",
                kind="reference_directory",
                root=self.second,
                enabled=True,
                order=1,
                acts_as_recognizer=True,
                acts_as_destination=True,
                sync_enabled=True,
                sync_destination=self.second,
            ),
        ]
        save_profile(profile, self.root)
        self.profile = load_profile(profile.id, self.root)
        self.analysis = analyze_profile(self.profile)

    def _rows(self):
        return {
            row.extension: (row.master, row.reference)
            for row in distribution_for_analysis(
                self.analysis, "src_format"
            )
        }

    def test_union_rules_and_counts(self):
        rows = self._rows()
        self.assertEqual(rows[".idmnd"], (1, 1))
        self.assertEqual(rows[".html"], (1, 1))
        self.assertEqual(rows[".png"], (3, 2))
        self.assertEqual(rows[".py"], (2, 2))
        self.assertEqual(rows[".css"], (1, 2))
        self.assertEqual(rows[".js"], (1, 2))
        self.assertEqual(rows[".qq"], (1, 0))
        self.assertEqual(rows[".tsv"], (1, 0))
        self.assertEqual(rows[".txt"], (1, 0))
        self.assertEqual(rows[".log"], (1, 0))
        self.assertEqual(rows[".md"], (1, 1))
        self.assertEqual(rows[".unknownext"], (1, 0))
        self.assertEqual(rows[".unknownext2"], (0, 1))
        self.assertEqual(rows[".xyz"], (0, 1))
        self.assertEqual(rows[NO_EXTENSION_KEY], (4, 3))
        self.assertNotIn(".PNG", rows)

    def test_symlink_targets_are_not_followed(self):
        rows = self._rows()
        self.assertEqual(rows[".txt"], (1, 0))
        self.assertEqual(rows[".md"], (1, 1))
        self.assertEqual(rows[".idmnd"], (1, 1))
        self.assertEqual(rows[NO_EXTENSION_KEY], (4, 3))

    def test_totals_match_physical_inventories(self):
        rows = distribution_for_analysis(self.analysis, "src_format")
        master_total = sum(row.master for row in rows)
        reference_total = sum(row.reference for row in rows)

        inventory = scan_workspace(self.work, ["excluded.log"])
        expected_master = sum(
            1
            for entry in (*inventory.included, *inventory.excluded)
            if entry.kind != "directory"
        )
        self.assertEqual(master_total, expected_master)
        self.assertEqual(master_total, 19)

        expected_reference = 0
        for current, dirnames, filenames in os.walk(
            self.reference, followlinks=False
        ):
            dirnames[:] = [name for name in dirnames if name != ".git"]
            expected_reference += len(filenames)
            expected_reference += sum(
                1
                for name in dirnames
                if os.path.islink(os.path.join(current, name))
            )
        self.assertEqual(reference_total, expected_reference)
        self.assertEqual(reference_total, 16)

    def test_only_one_reference_inventory_changes_counts(self):
        rows = {
            row.extension: (row.master, row.reference)
            for row in distribution_for_analysis(self.analysis, "src_second")
        }
        self.assertEqual(rows[".idmnd"], (1, 1))
        self.assertEqual(rows[".zzz"], (0, 1))
        self.assertEqual(rows[".png"], (3, 1))
        self.assertEqual(rows[".tsv"], (1, 0))
        self.assertEqual(rows[".html"], (1, 0))

    def test_reference_inventory_is_complete_not_rows_based(self):
        inventory = self.analysis.reference_inventories["src_format"]
        paths = {entry.path for entry in inventory if entry.exists}
        self.assertIn("refonly.xyz", paths)
        self.assertIn(".secret.js", paths)
        self.assertIn("ref-alias.py", paths)
        self.assertIn("refdirlink", paths)
        self.assertTrue(
            next(entry for entry in inventory if entry.path == "refdirlink")
            .link_is_dir
        )
        self.assertNotIn("missing-file.py", paths)

    def test_ordering_is_stable_and_no_extension_is_last(self):
        rows = distribution_for_analysis(self.analysis, "src_format")
        labels = [row.extension for row in rows]
        self.assertEqual(labels[-1], NO_EXTENSION_KEY)
        self.assertEqual(labels, sorted(labels[:-1], key=str.casefold) + [labels[-1]])


class FormatViewGuiTests(unittest.TestCase):
    def setUp(self):
        FormatDistributionAnalysisTests.setUp(self)

    def _window(self):
        window = GiplerWindow(profile=load_profile(self.profile.id, self.root))
        self.addCleanup(window.close)
        window._show_diferencias()
        return window

    def _select_view(self, window, mode: str):
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData(mode))

    def _panel_rows(self, window, side: str):
        model = (
            window.format_left_model
            if side == "left"
            else window.format_right_model
        )
        return dict(model.rows())

    def _tree_rows(self, panel):
        tree = panel.tree
        model = tree.model()
        return [
            [model.index(row, column).data() for column in range(model.columnCount())]
            for row in range(model.rowCount())
        ]

    def test_uses_existing_panels_without_own_reference_selector(self):
        window = self._window()
        self.assertGreaterEqual(window.axis_a_box.findData("formatos"), 0)
        self._select_view(window, "formatos")
        self.assertEqual(window._view_mode, "formatos")
        self.assertIs(window.dev_panel.tree.model(), window.format_left_model)
        self.assertIs(window.dest_panel.tree.model(), window.format_right_model)
        self.assertFalse(hasattr(window, "format_panel"))
        self.assertEqual(window.dev_panel.findChildren(QComboBox), [])
        self.assertEqual(window.dest_panel.findChildren(QComboBox), [])
        self.assertTrue(window.axis_b_box.isHidden())
        self.assertFalse(window.filter_button.isHidden())
        self.assertTrue(window.filter_label.isHidden())
        self.assertTrue(window.sync_toolbar_controls.isHidden())
        self.assertEqual(window.axis_b_box.itemText(0), "Todos los formatos")

    def test_left_panel_is_master_and_right_is_active_reference(self):
        window = self._window()
        self._select_view(window, "formatos")
        left = self._panel_rows(window, "left")
        right = self._panel_rows(window, "right")
        self.assertEqual(window.dev_panel.title_label.full_text(), "Maestro")
        self.assertEqual(
            window.dest_panel.title_label.full_text(),
            window._reference_title(window._destination),
        )
        self.assertEqual(left[".idmnd"], 1)
        self.assertEqual(left[".png"], 3)
        self.assertEqual(left[".py"], 2)
        self.assertEqual(left[".tsv"], 1)
        self.assertEqual(left[NO_EXTENSION_KEY], 4)
        self.assertEqual(right[".idmnd"], 1)
        self.assertEqual(right[".png"], 2)
        self.assertEqual(right[".py"], 2)
        self.assertEqual(right[".css"], 2)
        self.assertNotIn(".tsv", right)
        self.assertEqual(self._tree_rows(window.dev_panel)[0][0], ".css")
        self.assertEqual(self._tree_rows(window.dest_panel)[0][0], ".css")

    def test_exclusive_extensions_appear_only_in_their_panel(self):
        window = self._window()
        self._select_view(window, "formatos")
        left = self._panel_rows(window, "left")
        right = self._panel_rows(window, "right")
        self.assertIn(".tsv", left)
        self.assertNotIn(".tsv", right)
        self.assertIn(".xyz", right)
        self.assertNotIn(".xyz", left)
        self.assertIn(".unknownext", left)
        self.assertNotIn(".unknownext", right)
        self.assertIn(".unknownext2", right)
        self.assertNotIn(".unknownext2", left)

    def test_no_copy_sync_or_file_selection(self):
        window = self._window()
        self._select_view(window, "formatos")
        for panel in (window.dev_panel, window.dest_panel):
            tree = panel.tree
            self.assertEqual(
                tree.selectionMode(),
                QAbstractItemView.SelectionMode.NoSelection,
            )
            self.assertEqual(
                tree.contextMenuPolicy(),
                Qt.ContextMenuPolicy.NoContextMenu,
            )
            self.assertTrue(all(
                button.objectName() == "globalIconButton"
                for button in panel.findChildren(QToolButton)
                if button.isVisible()
            ))
            self.assertEqual(panel.findChildren(QPushButton), [])
            model = tree.model()
            for row in range(model.rowCount()):
                flags = model.flags(model.index(row, 0))
                self.assertFalse(flags & Qt.ItemFlag.ItemIsSelectable)

    def test_reference_change_from_inicio_updates_both_panels(self):
        window = self._window()
        self._select_view(window, "formatos")
        window._show_inicio()
        selector = window.inicio_panel.repository_selector
        self.assertGreaterEqual(selector.findData("src_second"), 0)
        selector.setCurrentIndex(selector.findData("src_second"))
        self.assertEqual(window._destination, "src_second")
        window._show_diferencias()
        left = self._panel_rows(window, "left")
        right = self._panel_rows(window, "right")
        self.assertEqual(left[".idmnd"], 1)
        self.assertEqual(left[".tsv"], 1)
        self.assertEqual(right[".idmnd"], 1)
        self.assertEqual(right[".zzz"], 1)
        self.assertNotIn(".tsv", right)
        self.assertNotIn(".js", right)

    def test_leaving_view_restores_comparison_and_filters(self):
        window = self._window()
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("archivos")
        )
        window.search_button.setChecked(True)
        window.search_edit.setText("shared")
        self._select_view(window, "formatos")
        self.assertFalse(window.filter_button.isHidden())
        self.assertTrue(window.axis_b_box.isHidden())
        self._select_view(window, "diferencias")
        self.assertEqual(window._view_mode, "diferencias")
        self.assertIs(window.dev_panel.tree.model(), window.proxy)
        self.assertIs(window.dest_panel.tree.model(), window.repo_proxy)
        self.assertEqual(window.dev_panel.title_label.full_text(), "Dev")
        self.assertEqual(
            window.dev_panel.tree.contextMenuPolicy(),
            Qt.ContextMenuPolicy.CustomContextMenu,
        )
        self.assertFalse(window.filter_button.isHidden())
        self.assertFalse(window.search_edit.isHidden())
        self.assertEqual(window.axis_b_box.currentData(), "archivos")
        self.assertEqual(window.search_edit.text(), "shared")
        self.assertIsNone(window._format_view_state)

    def test_workspace_context_updates_format_data(self):
        window = self._window()
        self._select_view(window, "formatos")
        other_work = os.path.join(self.tmp.name, "other-work")
        os.makedirs(other_work)
        _write(other_work, "only.aaa", "aaa")
        other_profile = create_profile("Otro", other_work)
        other_analysis = analyze_profile(other_profile)
        window._apply_workspace_context(other_profile, other_analysis)
        self._select_view(window, "formatos")
        left = self._panel_rows(window, "left")
        right = self._panel_rows(window, "right")
        self.assertEqual(left[".aaa"], 1)
        self.assertNotIn(".tsv", left)
        self.assertEqual(right, {})


if __name__ == "__main__":
    unittest.main()
