"""Translation coverage for main navigation, Inicio, Diferencias and admin views."""

from __future__ import annotations

import ast
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.gui import profile_hierarchy
from gipler.i18n import install_i18n, remove_i18n
from tests.helpers import make_profile_window
from tests.test_theme import _MemorySettings

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler" / "locales" / "gipler_en.ts"
CONTEXTS = ("Gipler.Navigation", "Gipler.Home", "Gipler.Compare", "Gipler.Admin")
HELPERS = {
    "_nav_text": "Gipler.Navigation",
    "_home_text": "Gipler.Home",
    "_compare_text": "Gipler.Compare",
    "_admin_text": "Gipler.Admin",
}
FILES = (
    ROOT / "gipler" / "gui" / "main_window.py",
    ROOT / "gipler" / "gui" / "summary_panel.py",
    ROOT / "gipler" / "gui" / "selected_file_presentation.py",
    ROOT / "gipler" / "gui" / "comparison_view.py",
    ROOT / "gipler" / "gui" / "profile_window.py",
    ROOT / "gipler" / "gui" / "profile_hierarchy.py",
)


def _context_messages() -> dict[str, list[ET.Element]]:
    root = ET.parse(CATALOG).getroot()
    return {
        context.findtext("name"): list(context.findall("message"))
        for context in root.findall("context")
    }


def _helper_literals() -> dict[str, set[str]]:
    found = {context: set() for context in CONTEXTS}
    for path in FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            context = HELPERS.get(node.func.id)
            if context is None or not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found[context].add(arg.value)
            elif isinstance(arg, ast.IfExp):
                for branch in (arg.body, arg.orelse):
                    if isinstance(branch, ast.Constant):
                        found[context].add(branch.value)
    return found


class MainCatalogTests(unittest.TestCase):
    def test_contexts_are_present_and_unique(self):
        messages = _context_messages()
        for context in CONTEXTS:
            self.assertIn(context, messages)
            sources = [message.findtext("source") for message in messages[context]]
            self.assertEqual(len(sources), len(set(sources)), context)
            for message in messages[context]:
                translation = message.find("translation")
                self.assertIsNotNone(translation)
                if message.get("numerus") == "yes":
                    forms = translation.findall("numerusform")
                    self.assertEqual(len(forms), 2, message.findtext("source"))
                    self.assertTrue(
                        all((form.text or "").strip() for form in forms),
                        message.findtext("source"),
                    )
                else:
                    self.assertTrue(
                        (translation.text or "").strip(),
                        message.findtext("source"),
                    )

    def test_placeholders_are_preserved_in_main_contexts(self):
        for context in CONTEXTS:
            for message in _context_messages()[context]:
                source = message.findtext("source") or ""
                translation = message.find("translation")
                texts = (
                    [form.text or "" for form in translation.findall("numerusform")]
                    if message.get("numerus") == "yes"
                    else [translation.text or ""]
                )
                for placeholder in ("%1", "%2", "%3", "%n"):
                    if placeholder in source:
                        for text in texts:
                            self.assertIn(placeholder, text, source)

    def test_all_helper_literals_are_in_the_catalog(self):
        messages = _context_messages()
        for context, literals in _helper_literals().items():
            catalog = {message.findtext("source") for message in messages[context]}
            self.assertEqual(literals - catalog, set(), context)


class MainViewTests(unittest.TestCase):
    def setUp(self):
        self.settings = _MemorySettings()
        self.patcher = patch("gipler.config.get_settings", return_value=self.settings)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        remove_i18n(APP)
        self.addCleanup(lambda: remove_i18n(APP))

    def _window(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        window, patcher = make_profile_window(
            tmp.name, [], sources=[{"id": "src_0", "name": "Src"}]
        )
        self.addCleanup(patcher.stop)
        self.addCleanup(window.close)
        return window

    def _install_english(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})

    def test_english_navigation_filters_home_and_headers(self):
        self._install_english()
        window = self._window()
        self.assertEqual(window.inicio_panel.btn_inspection.text(), "Differences")
        self.assertEqual(
            window.axis_a_box.itemText(
                window.axis_a_box.findData("excluidos")
            ),
            "Excluded",
        )
        self.assertEqual(
            window.axis_a_box.itemText(
                window.axis_a_box.findData("indeterminados")
            ),
            "Indeterminate",
        )
        self.assertEqual(
            window.inspection_back_button.toolTip(), "Back to Home"
        )
        self.assertEqual(window.inspection_back_button.text(), "Home")
        self.assertFalse(hasattr(window, "settings_button"))
        settings_action = next(
            action
            for action in window._workspace_menu().actions()
            if action.text() == "Settings"
        )
        self.assertIsNotNone(settings_action)
        self.assertEqual(
            [window.axis_a_box.itemText(i) for i in range(window.axis_a_box.count())][:5],
            ["All", "New in master", "Modified in master", "Identical", "Missing in master"],
        )
        self.assertEqual(
            [window.axis_b_box.itemText(i) for i in range(window.axis_b_box.count())][:4],
            ["All", "Files", "Directories", "Symbolic links"],
        )
        self.assertEqual(window.visible_counter.text(), "Visible: 0 · Selected: 0")
        self.assertEqual(window.search_edit.placeholderText(), "Search by name or path…")
        self.assertEqual(window.dev_panel.title_label.full_text(), "Master")
        for panel, expected in (
            (window.dev_panel, ["Name", "Destination status", "Warnings"]),
            (window.dest_panel, ["Name", "Git status", "Warnings"]),
        ):
            model = panel.tree.model()
            self.assertEqual(
                [model.headerData(i, Qt.Horizontal) for i in range(3)],
                expected,
            )

        summary = window.inicio_panel
        self.assertEqual(
            [summary.view_selector.itemText(i) for i in range(summary.view_selector.count())],
            [
                "Relevant files",
                "Missing in master",
                "Missing in reference",
                "Excluded",
                "Indeterminate",
                "Warnings",
                "Issues",
                "Copy blockers",
                "Show all",
            ],
        )
        self.assertIn("Files in scope: 0", summary.counters["ambito"][1].text())
        self.assertIn("Excluded: 0", summary.counters["excluidos"][1].text())
        self.assertEqual(summary.empty_state.text(), "The master directory is empty.")
        self.assertEqual(summary.btn_select_all.text(), "Select all")
        self.assertEqual(summary.btn_deselect_all.text(), "Deselect all")

        window._show_inicio()
        self.assertIn("Home: global summary", window.status.currentMessage())
        window._show_diferencias()
        self.assertIn("Differences:", window.status.currentMessage())
        window._show_profile_admin("excluidos")
        self.assertIn("Files excluded from the workspace", window.status.currentMessage())

    def test_english_admin_pages_and_plural_words(self):
        self._install_english()
        window = self._window()
        page = window._profile_admin_pages["excluidos"]
        self.assertEqual(page.search.placeholderText(), "Search by path…")
        self.assertEqual(page.empty_label.text(), "No excluded files")
        self.assertEqual(page.restore_button.text(), "Restore exclusion")
        self.assertEqual(page.preview_migration_button.text(), "Preview migration…")
        self.assertEqual(
            profile_hierarchy._quantity(1, "archivo", "archivos"),
            "1 file",
        )
        self.assertEqual(
            profile_hierarchy._quantity(2, "archivo", "archivos"),
            "2 files",
        )

    def test_spanish_main_labels_remain_source_language(self):
        window = self._window()
        self.assertEqual(window.inicio_panel.btn_inspection.text(), "Diferencias")
        self.assertEqual(
            window.axis_a_box.itemText(
                window.axis_a_box.findData("excluidos")
            ),
            "Excluidos",
        )
        self.assertEqual(
            window.axis_a_box.itemText(
                window.axis_a_box.findData("indeterminados")
            ),
            "Indeterminados",
        )
        self.assertEqual(window.axis_a_box.itemText(0), "Todos")
        self.assertEqual(window.inicio_panel.view_selector.itemText(0), "Archivos relevantes")
        self.assertEqual(window.inicio_panel.empty_state.text(), "El directorio maestro está vacío.")
        self.assertIn("Vista:", window.status.currentMessage())

    def test_item_data_and_persisted_values_are_not_translated(self):
        self._install_english()
        window = self._window()
        self.assertEqual(window.inicio_panel.btn_inspection.text(), "Differences")
        self.assertEqual(window.axis_a_box.itemData(0), "todos")
        self.assertEqual(window.inicio_panel.view_selector.itemData(0), "relevantes")
        self.assertEqual(window._profile_admin_pages["excluidos"].mode, "excluded")
