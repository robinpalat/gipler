"""Coverage and runtime checks for the 2D.2 GUI translation block."""

from __future__ import annotations

import ast
import csv
import os
from collections import Counter
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.gui.activity import AnalysisBusyWidget
from gipler.gui.comparison_view import ComparisonPanel
from gipler.gui.comparison_window import ComparisonWindow
from gipler.gui.exclusion_migration_dialog import ExclusionMigrationDialog
from gipler.gui.inspector import Inspector
from gipler.gui.merge_window import MergeWindow
from gipler.gui.navbutton import ComparisonContextLabel
from gipler.gui.profile_window import ProfileLauncherDialog, SourceDialog
from gipler.gui.roles import REFERENCE
from gipler.gui.scope_initialization_dialog import ScopeReviewDialog
from gipler.gui.structural_directory_dialog import StructuralDirectoryDialog
from gipler.gui.styles import make_context_label
from gipler.gui.tree_operation_dialog import TreeOperationDialog
from gipler.gui.workspace_dialogs import WorkspaceManagerDialog, WorkspaceWizard
from gipler.i18n import install_i18n, remove_i18n
from gipler.report import Row
from tests.helpers import make_profile
from tests.test_theme import _MemorySettings

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler" / "locales" / "gipler_en.ts"
TRACEABILITY = (
    ROOT
    / "docs"
    / "architecture"
    / "i18n"
    / "audit"
    / "I18N_PHASE_2D2_TRACEABILITY.csv"
)
CONTEXTS = (
    "Gipler.Navigation",
    "Gipler.Profile",
    "Gipler.Workspace",
    "Gipler.Compare",
    "Gipler.Admin",
    "Gipler.TreeOperations",
    "Gipler.Git",
    "Gipler.Copy",
    "Gipler.TUI",
)
HELPERS = {
    "_nav_text": "Gipler.Navigation",
    "_profile_text": "Gipler.Profile",
    "_workspace_text": "Gipler.Workspace",
    "_compare_text": "Gipler.Compare",
    "_admin_text": "Gipler.Admin",
    "_tree_text": "Gipler.TreeOperations",
    "_git_text": "Gipler.Git",
    "_copy_text": "Gipler.Copy",
    "_tui_text": "Gipler.TUI",
}
FILES = tuple((ROOT / "gipler" / "gui").glob("*.py"))


def _catalog() -> dict[str, dict[str, str]]:
    root = ET.parse(CATALOG).getroot()
    out: dict[str, dict[str, str]] = {}
    for context in root.findall("context"):
        name = context.findtext("name") or ""
        messages: dict[str, str] = {}
        for message in context.findall("message"):
            translation = message.find("translation")
            messages[message.findtext("source") or ""] = (
                translation.text or "" if translation is not None else ""
            )
        out[name] = messages
    return out


def _traceability() -> list[dict[str, str]]:
    with TRACEABILITY.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _helper_counts() -> Counter[tuple[str, str]]:
    found: Counter[tuple[str, str]] = Counter()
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
                found[(context, arg.value)] += 1
    return found


def _helper_literals() -> dict[str, set[str]]:
    found = {context: set() for context in CONTEXTS}
    for (context, source) in _helper_counts():
        found[context].add(source)
    return found


class Phase2D2CatalogTests(unittest.TestCase):
    def test_traceability_covers_all_candidates_once(self):
        rows = _traceability()
        self.assertEqual(len(rows), 315)
        self.assertEqual({row["id"] for row in rows}, {f"C{i:03d}" for i in range(1, 316)})
        self.assertEqual(
            sum(row["categoria"] == "UI_TRANSLATABLE" for row in rows),
            313,
        )
        self.assertEqual(
            [row["id"] for row in rows if row["categoria"] == "TECHNICAL"],
            ["C001", "C072"],
        )

    def test_every_translatable_source_is_in_its_context(self):
        catalog = _catalog()
        for row in _traceability():
            if row["categoria"] != "UI_TRANSLATABLE":
                continue
            context = row["contexto"]
            source = row["texto"]
            self.assertIn(context, catalog, row["id"])
            self.assertIn(source, catalog[context], row["id"])
            self.assertEqual(catalog[context][source], row["traduccion"], row["id"])

    def test_catalog_has_no_unfinished_or_empty_candidate_translations(self):
        root = ET.parse(CATALOG).getroot()
        for context in root.findall("context"):
            for message in context.findall("message"):
                if message.get("numerus") == "yes":
                    continue
                translation = message.find("translation")
                self.assertIsNotNone(translation)
                self.assertTrue((translation.text or "").strip(), message.findtext("source"))
                self.assertIsNone(message.get("unfinished"), message.findtext("source"))

    def test_placeholders_are_preserved(self):
        catalog = _catalog()
        for context, messages in catalog.items():
            for source, translation in messages.items():
                if not translation.strip():
                    continue
                for placeholder in ("%1", "%2", "%3", "%n"):
                    if placeholder in source:
                        self.assertIn(placeholder, translation, context)

    def test_helper_literals_used_by_gui_are_in_the_catalog(self):
        catalog = _catalog()
        for context, literals in _helper_literals().items():
            self.assertEqual(literals - set(catalog.get(context, {})), set(), context)

    def test_candidate_sources_are_wired_through_helpers(self):
        expected: Counter[tuple[str, str]] = Counter()
        retired: set[tuple[str, str]] = set()
        for row in _traceability():
            if row["categoria"] != "UI_TRANSLATABLE":
                continue
            key = (row["contexto"], row["texto"])
            count = int(row.get("ocurrencias") or "1")
            if count:
                expected[key] += count
            if row.get("estado") == "retirada":
                retired.add(key)
        actual = _helper_counts()
        for key, count in expected.items():
            self.assertEqual(actual[key], count, key)
        for key in retired:
            self.assertEqual(actual[key], 0, key)

    def test_derived_dynamic_count_templates_exist(self):
        catalog = _catalog()
        expected = (
            "Nuevas exclusiones: %1",
            "Nuevas inclusiones: %1",
            "Patrones inválidos: %1",
            "Patrones ambiguos: %1",
            "Nuevas exclusiones (%1)",
            "Nuevas inclusiones (%1)",
            "Patrones inválidos (%1)",
            "Patrones ambiguos (%1)",
        )
        for source in expected:
            self.assertIn(source, catalog["Gipler.Admin"])
            self.assertIn("%1", catalog["Gipler.Admin"][source])


class Phase2D2RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.settings = _MemorySettings()
        self.patcher = patch("gipler.config.get_settings", return_value=self.settings)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        remove_i18n(APP)
        self.addCleanup(lambda: remove_i18n(APP))

    def _install_english(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})

    def _close(self, widget):
        widget.close()
        widget.deleteLater()

    def test_profile_and_workspace_dialogs_are_english(self):
        self._install_english()
        launcher = ProfileLauncherDialog()
        self.addCleanup(self._close, launcher)
        self.assertEqual(launcher.windowTitle(), "Open Gipler workspace")
        self.assertEqual(launcher.create_button.text(), "Create workspace…")
        self.assertEqual(launcher.open_button.text(), "Open")

        source = SourceDialog()
        self.addCleanup(self._close, source)
        self.assertEqual(source.name.toolTip(), "Visible name of this reference.")
        self.assertEqual(
            source.root.toolTip(),
            "Physical directory that Gipler compares with the master directory.",
        )
        self.assertEqual(source.save_button.text(), "Save Reference")

        manager = WorkspaceManagerDialog(None)
        self.addCleanup(self._close, manager)
        self.assertEqual(manager.windowTitle(), "Workspaces")
        self.assertEqual(manager.add_button.text(), "+ Add workspace")

        wizard = WorkspaceWizard()
        self.addCleanup(self._close, wizard)
        self.assertEqual(wizard.windowTitle(), "New workspace")
        self.assertEqual(wizard.back_button.text(), "Back")
        self.assertEqual(wizard.next_button.text(), "Next")
        self.assertEqual(wizard.create_button.text(), "Create workspace")

    def test_comparison_merge_and_operational_dialogs_are_english(self):
        self._install_english()
        panel = ComparisonPanel("Reference", role=REFERENCE)
        self.addCleanup(self._close, panel)
        self.assertEqual(panel.folder_icon.accessibleName(), "Directory")

        with tempfile.TemporaryDirectory() as tmp:
            for name in ("dev", "ref"):
                os.makedirs(os.path.join(tmp, name))
            for name in ("dev", "ref"):
                with open(os.path.join(tmp, name, "a.txt"), "w", encoding="utf-8") as handle:
                    handle.write("same\n")
            row = Row("a.txt", "Ref", "ref", "identical", "tracked_clean", [])
            window = ComparisonWindow(
                row, os.path.join(tmp, "dev"), os.path.join(tmp, "ref")
            )
            self.addCleanup(self._close, window)
            self.assertEqual(window.search.placeholderText(), "Search in differences…")
            self.assertEqual(window.search_close.accessibleName(), "Close search")

        merge = MergeWindow("same\n", "same\n")
        self.addCleanup(self._close, merge)
        self.assertEqual(merge.conflict_label.text(), "No conflicts")

        tree = TreeOperationDialog()
        self.addCleanup(self._close, tree)
        self.assertEqual(tree.windowTitle(), "Tree plan")
        self.assertEqual(tree.summary.text(), "No tree plan.")
        self.assertEqual(tree.authorize_btn.text(), "Authorize selection")
        self.assertEqual(tree.execute_btn.text(), "Execute authorized tree")
        self.assertEqual(tree.clear_selection_btn.text(), "Deselect all")

        scope = ScopeReviewDialog("Scope", "Subtitle", [])
        self.addCleanup(self._close, scope)
        self.assertEqual(scope.clear_button.text(), "Deselect all")
        self.assertEqual(scope.details.text(), "Select a path to review its scope.")

        structural = StructuralDirectoryDialog("Ref", [])
        self.addCleanup(self._close, structural)
        self.assertEqual(structural.windowTitle(), "Exclude structural directory")
        self.assertEqual(
            structural.details.text(), "Select a directory to review its scope."
        )

    def test_exclusion_counts_and_tabs_are_english_and_dynamic(self):
        self._install_english()
        with tempfile.TemporaryDirectory() as tmp:
            profile, _work, _roots = make_profile(
                tmp, sources=[{"id": "src_0", "name": "Ref"}]
            )
            dialog = ExclusionMigrationDialog(profile)
            self.addCleanup(self._close, dialog)
            self.assertEqual(dialog.windowTitle(), "Exclusion migration preview")
            self.assertEqual(dialog.new_exclusions_label.text(), "New exclusions: 0")
            self.assertEqual(dialog.new_inclusions_label.text(), "New inclusions: 0")
            self.assertEqual(dialog.invalid_patterns_label.text(), "Invalid patterns: 0")
            self.assertEqual(dialog.ambiguous_patterns_label.text(), "Ambiguous patterns: 0")
            self.assertEqual(dialog.tabs.tabText(0), "New exclusions (0)")
            self.assertEqual(dialog.tabs.tabText(3), "Ambiguous patterns (0)")

    def test_miscellaneous_gui_labels_are_english(self):
        self._install_english()
        activity = AnalysisBusyWidget()
        self.addCleanup(self._close, activity)
        self.assertEqual(activity.label.text(), "Analyzing content…")

        context = ComparisonContextLabel()
        self.addCleanup(self._close, context)
        self.assertEqual(context.accessibleName(), "Comparison context")

        label = make_context_label("x")
        self.addCleanup(self._close, label)
        self.assertEqual(label.accessibleName(), "Contextual information")

        inspector = Inspector()
        self.addCleanup(self._close, inspector)
        self.assertEqual(inspector.tabs.tabText(0), "Summary")
        self.assertEqual(inspector.tabs.tabText(2), "Information")

    def test_spanish_remains_source_language(self):
        remove_i18n(APP)
        tree = TreeOperationDialog()
        self.addCleanup(self._close, tree)
        self.assertEqual(tree.windowTitle(), "Plan de árbol")
        self.assertEqual(tree.summary.text(), "Sin plan de árbol.")
        launcher = ProfileLauncherDialog()
        self.addCleanup(self._close, launcher)
        self.assertEqual(launcher.windowTitle(), "Abrir espacio de trabajo de Gipler")


if __name__ == "__main__":
    unittest.main()
