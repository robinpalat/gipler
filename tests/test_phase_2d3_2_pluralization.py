"""Effective Qt pluralization checks for the P-01 messages."""

from __future__ import annotations

import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication

from gipler.git_integration import GitStatus
from gipler.i18n import install_i18n, remove_i18n

APP = QCoreApplication.instance() or QCoreApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG_EN = ROOT / "gipler" / "locales" / "gipler_en.ts"
CATALOG_ES = ROOT / "gipler" / "locales" / "gipler_es.ts"


class PluralCatalogTests(unittest.TestCase):
    def _catalog(self, path: Path):
        root = ET.parse(path).getroot()
        return {
            context.findtext("name"): list(context.findall("message"))
            for context in root.findall("context")
        }

    def test_numerus_entries_have_two_forms_and_no_manual_plural_marks(self):
        for path in (CATALOG_EN, CATALOG_ES):
            contexts = self._catalog(path)
            numerus = [
                message
                for messages in contexts.values()
                for message in messages
                if message.get("numerus") == "yes"
            ]
            self.assertGreater(len(numerus), 30, path)
            for message in numerus:
                source = message.findtext("source") or ""
                self.assertNotIn("(s)", source)
                self.assertNotIn("(es)", source)
                self.assertIn("%n", source)
                forms = message.find("translation").findall("numerusform")
                self.assertEqual(len(forms), 2, source)
                self.assertTrue(all((form.text or "").strip() for form in forms), source)
                self.assertTrue(all("%n" in (form.text or "") for form in forms), source)

    def test_no_manual_plural_markers_in_product_sources(self):
        for path in (CATALOG_EN, CATALOG_ES):
            root = ET.parse(path).getroot()
            for context in root.findall("context"):
                for message in context.findall("message"):
                    source = message.findtext("source") or ""
                    self.assertNotIn("(s)", source)
                    self.assertNotIn("(es)", source)


class EffectiveTranslationTests(unittest.TestCase):
    def setUp(self):
        remove_i18n(APP)
        self.addCleanup(lambda: remove_i18n(APP))

    def _install(self, language: str):
        state = install_i18n(APP, preference=language, environ={})
        self.assertTrue(state.app_catalog.endswith(f"gipler_{language}.qm"))
        return state

    def test_navigation_plural_forms_in_spanish_and_english(self):
        expected = {
            "es": (
                "Seleccionado: 1 archivo elegible visible.",
                "Seleccionados: 2 archivos elegibles visibles.",
            ),
            "en": (
                "Selected: 1 eligible visible file.",
                "Selected: 2 eligible visible files.",
            ),
        }
        for language in ("es", "en"):
            self._install(language)
            self.assertEqual(
                QCoreApplication.translate(
                    "Gipler.Navigation",
                    "Seleccionado: %n archivo elegible visible.",
                    None,
                    1,
                ),
                expected[language][0],
            )
            self.assertEqual(
                QCoreApplication.translate(
                    "Gipler.Navigation",
                    "Seleccionado: %n archivo elegible visible.",
                    None,
                    2,
                ),
                expected[language][1],
            )

    def test_copy_message_preserves_additional_parameters(self):
        for language, n, expected in (
            ("es", 1, "Se ejecutará 1 operación segura de Master a Ref."),
            ("es", 3, "Se ejecutarán 3 operaciones seguras de Master a Ref."),
            ("en", 1, "1 safe operation will run from Master to Ref."),
            ("en", 3, "3 safe operations will run from Master to Ref."),
        ):
            self._install(language)
            text = QCoreApplication.translate(
                "Gipler.Copy",
                "Se ejecutará %n operación segura de Master a %1.",
                None,
                n,
            ).replace("%1", "Ref")
            self.assertEqual(text, expected)

    def test_git_summary_uses_numerus_for_each_count(self):
        self._install("es")
        status = GitStatus(
            repository="repo",
            staged=1,
            modified=2,
            unmerged=3,
            upstream="origin",
            ahead=0,
            behind=0,
        )
        self.assertEqual(
            status.state_summary,
            "1 preparado · 2 modificados · 3 conflictos · al día",
        )
        self._install("en")
        status = GitStatus(
            repository="repo",
            staged=1,
            modified=2,
            unmerged=3,
            upstream="origin",
            ahead=0,
            behind=0,
        )
        self.assertEqual(
            status.state_summary,
            "1 staged · 2 modified · 3 conflicts · up to date",
        )

    def test_profile_workspace_and_tree_forms(self):
        for language, n, expected in (
            ("es", 0, "No se pudieron cargar 0 espacios de trabajo."),
            ("es", 1, "No se pudo cargar 1 espacio de trabajo."),
            ("es", 2, "No se pudieron cargar 2 espacios de trabajo."),
            ("en", 0, "Could not load 0 workspaces."),
            ("en", 1, "Could not load 1 workspace."),
            ("en", 2, "Could not load 2 workspaces."),
        ):
            self._install(language)
            self.assertEqual(
                QCoreApplication.translate(
                    "Gipler.Profile",
                    "No se pudo cargar %n espacio de trabajo.",
                    None,
                    n,
                ),
                expected,
            )

        self._install("es")
        translated = QCoreApplication.translate(
            "Gipler.TreeOperations",
            "Se eliminará %n archivo del lado %1.",
            None,
            2,
        ).replace("%1", "Reference")
        self.assertEqual(
            translated,
            "Se eliminarán 2 archivos del lado Reference.",
        )
        translated = QCoreApplication.translate(
            "Gipler.Workspace",
            "%n directorio de referencia",
            None,
            1,
        )
        self.assertEqual(translated, "1 directorio de referencia")
        translated = QCoreApplication.translate(
            "Gipler.Workspace",
            "%n directorio de referencia",
            None,
            2,
        )
        self.assertEqual(translated, "2 directorios de referencia")


    def test_engine_tree_and_workspace_presentations_use_compiled_forms(self):
        from types import SimpleNamespace

        from gipler.gui.engine_operations import operation_result_message
        from gipler.gui.engine_tree_operations import tree_result_message
        from gipler.gui.profile_window import EstablishBaselineDialog
        from gipler.gui.workspace_dialogs import _reference_count_text

        self._install("en")
        result = SimpleNamespace(
            results=[
                {"state": "SUCCEEDED", "published": True},
                {"state": "SUCCEEDED", "published": True},
            ]
        )
        self.assertIn(
            "Execution completed: 2 published files.",
            operation_result_message(result),
        )
        tree = SimpleNamespace(
            state="COMPLETED",
            incorporated_files=("a", "b"),
            updated_files=(),
            deleted_files=(),
            created_directories=(),
            directory_results=(),
            failed_elements=(),
            blocked_elements=(),
            not_executed_elements=(),
            not_selected_elements=(),
            unchanged_elements=(),
        )
        message = tree_result_message(tree)
        self.assertIn("incorporated: 2", message)
        self.assertIn("created directories: 0", message)
        self.assertEqual(
            _reference_count_text(SimpleNamespace(sources=[1, 2])),
            "2 reference directories",
        )
        self.assertEqual(
            EstablishBaselineDialog._quantity(2, "archivo", "archivos"),
            "2 files",
        )


    def test_english_plural_forms_load_from_compiled_catalog(self):
        self._install("en")
        self.assertEqual(
            QCoreApplication.translate(
                "Gipler.Settings",
                "Recuperación terminada: %n temporal recuperado.",
                None,
                1,
            ),
            "Recovery finished: 1 temporary file recovered.",
        )
        self.assertEqual(
            QCoreApplication.translate(
                "Gipler.Settings",
                "Recuperación terminada: %n temporal recuperado.",
                None,
                2,
            ),
            "Recovery finished: 2 temporary files recovered.",
        )


if __name__ == "__main__":
    unittest.main()
