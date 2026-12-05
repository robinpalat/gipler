"""P3 consolidation checks for Git status detail localization."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.gui.comparison_view import ComparisonPanel
from gipler.gui.roles import MASTER
from gipler.gui.selected_file_presentation import _detail_line
from gipler.i18n import install_i18n, remove_i18n
from gipler.report import Row, RowMeta, state_detail

APP = QApplication.instance() or QApplication([])


class GitStatusDetailLocalizationTests(unittest.TestCase):
    def setUp(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))

    def test_missing_change_and_stage_labels_are_english(self):
        missing_stage = Row(
            "x.txt", "owner", "dest", "identical", "tracked_modified", [],
            git_change="contenido",
        )
        missing_change = Row(
            "x.txt", "owner", "dest", "identical", "tracked_modified", [],
            git_stage="staged",
        )
        self.assertEqual(
            state_detail(missing_stage),
            "contenido · no staging phase",
        )
        self.assertEqual(
            state_detail(missing_change),
            "no detail · staged",
        )

    def test_permission_fallback_is_english(self):
        row = Row(
            "x.txt", "owner", "dest", "identical", "tracked_modified", [],
            perm="755→644",
            meta_a=RowMeta(exists=True, mode=0o755),
            meta_b=RowMeta(exists=True, mode=0o644),
        )
        self.assertEqual(
            state_detail(row),
            "⌀ 755→644 · executable permission changed",
        )

    def test_selected_file_detail_reuses_home_translations(self):
        row = Row(
            "x.txt", "owner", "dest", "identical", "tracked_modified", [],
            git_change="contenido",
        )
        self.assertIn("Content modified", _detail_line(row))

    def test_comparison_menu_git_actions_are_english(self):
        panel = ComparisonPanel("x", role=MASTER)
        self.addCleanup(panel.close)
        panel.operations_enabled = True
        panel.legacy_actions_enabled = True
        panel.tree_enabled = False
        panel.engine_copy_eligible_keys = set()
        row = Row(
            "x.txt", "owner", "dest", "identical", "tracked_modified", [],
            git_change="contenido",
        )
        index = type("Index", (), {"isValid": lambda self: True})()
        with (
            patch.object(panel, "_resolve", return_value=("x.txt", False, row)),
            patch.object(panel, "_copy_target_name", return_value="Dest"),
        ):
            menu = panel._context_menu_for_index(index)
        labels = [action.text() for action in menu.actions()]
        self.assertIn("Discard Git changes…", labels)
        self.assertIn("Delete…", labels)

    def test_catalog_has_new_git_detail_sources(self):
        import xml.etree.ElementTree as ET
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        for language in ("en", "es"):
            tree = ET.parse(root / f"gipler/locales/gipler_{language}.ts")
            contexts = [
                context
                for context in tree.getroot().findall("context")
                if context.findtext("name") == "Gipler.Git"
            ]
            sources = {
                message.findtext("source")
                for context in contexts
                for message in context.findall("message")
            }
            for source in (
                "sin detalle",
                "sin fase",
                "permiso de ejecución modificado",
            ):
                self.assertIn(source, sources, language)


if __name__ == "__main__":
    unittest.main()
