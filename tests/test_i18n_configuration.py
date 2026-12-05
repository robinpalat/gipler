"""English/Spanish coverage for the Configuración section."""

from __future__ import annotations

import ast
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from gipler.config import save_ui_language
from gipler.i18n import install_i18n, remove_i18n
from gipler.gui.about_dialog import AboutDialog
from gipler.gui.temp_cleanup_dialog import (
    TempCleanupReportDialog,
    format_cleanup_report,
)
from gipler.temp_cleanup import CleanupReport
from tests.helpers import make_profile_window
from tests.test_theme import _MemorySettings

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler" / "locales" / "gipler_en.ts"
CONTEXT = "Gipler.Settings"
CODE_FILES = (
    ROOT / "gipler" / "gui" / "main_window.py",
    ROOT / "gipler" / "gui" / "about_dialog.py",
    ROOT / "gipler" / "gui" / "temp_cleanup_dialog.py",
)


def _messages(context: str = CONTEXT) -> list[ET.Element]:
    root = ET.parse(CATALOG).getroot()
    for item in root.findall("context"):
        if item.findtext("name") == context:
            return list(item.findall("message"))
    return []


def _source_strings() -> set[str]:
    sources: set[str] = set()
    for path in CODE_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute) or node.func.attr != "translate":
                continue
            if len(node.args) < 2:
                continue
            context = node.args[0]
            if not isinstance(context, ast.Constant) or context.value != CONTEXT:
                continue
            value = node.args[1]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                sources.add(value.value)
            elif isinstance(value, ast.IfExp):
                for branch in (value.body, value.orelse):
                    if isinstance(branch, ast.Constant):
                        sources.add(branch.value)
    return sources


class SettingsCatalogTests(unittest.TestCase):
    def test_catalog_has_no_duplicate_sources(self):
        sources = [message.findtext("source") for message in _messages()]
        self.assertEqual(len(sources), len(set(sources)))

    def test_all_code_literals_are_in_catalog_and_vice_versa(self):
        catalog = {message.findtext("source") for message in _messages()}
        code = _source_strings()
        self.assertEqual(code - catalog, set())
        self.assertEqual(catalog - code, set())

    def test_placeholders_and_plural_forms_are_preserved(self):
        for message in _messages():
            source = message.findtext("source") or ""
            translation = message.find("translation")
            self.assertIsNotNone(translation)
            self.assertEqual(translation.get("type"), None)
            forms = translation.findall("numerusform")
            if message.get("numerus") == "yes":
                self.assertIn("%n", source)
                self.assertEqual(len(forms), 2)
                for form in forms:
                    self.assertIn("%n", form.text or "")
            else:
                text = translation.text or ""
                self.assertTrue(text)
                for placeholder in ("%1", "%2", "%3"):
                    if placeholder in source:
                        self.assertIn(placeholder, text)

    def test_english_catalog_loads_and_pluralizes(self):
        state = install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))
        self.assertTrue(state.app_catalog.endswith("gipler_en.qm"))
        self.assertEqual(
            QCoreApplication.translate(CONTEXT, "Configuración"),
            "Settings",
        )
        self.assertEqual(
            QCoreApplication.translate(
                CONTEXT,
                "Recuperación terminada: %n temporal recuperado.",
                None,
                1,
            ),
            "Recovery finished: 1 temporary file recovered.",
        )
        self.assertEqual(
            QCoreApplication.translate(
                CONTEXT,
                "Recuperación terminada: %n temporal recuperado.",
                None,
                3,
            ),
            "Recovery finished: 3 temporary files recovered.",
        )


class SettingsGuiTests(unittest.TestCase):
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

    @staticmethod
    def _menu_texts(window):
        menu = window._settings_menu()
        return {
            action.text(): action
            for action in menu.actions()
            if action.text()
        }

    def test_spanish_configuration_is_unchanged(self):
        save_ui_language("system")
        window = self._window()
        self.assertFalse(hasattr(window, "settings_button"))
        menu = self._menu_texts(window)
        self.assertEqual(
            set(menu),
            {
                "Apariencia", "Idioma", "Mantenimiento",
                "Coordinación duradera", "Acerca de Gipler",
            },
        )
        appearance = menu["Apariencia"].menu()
        self.assertEqual([a.text() for a in appearance.actions()], ["Oscuro", "Claro"])
        maintenance = menu["Mantenimiento"].menu()
        self.assertEqual(
            [a.text() for a in maintenance.actions()],
            ["Recuperar temporales huérfanos"],
        )
        about = AboutDialog(window)
        self.addCleanup(about.close)
        self.assertEqual(about.windowTitle(), "Acerca de Gipler")
        self.assertIn("Cerrar", [b.text() for b in about.findChildren(QPushButton)])

    def test_english_configuration_menu_and_about(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        window = self._window()
        self.assertFalse(hasattr(window, "settings_button"))
        menu = self._menu_texts(window)
        self.assertEqual(
            set(menu),
            {
                "Appearance", "Language", "Maintenance",
                "Durable coordination", "About Gipler",
            },
        )
        appearance = menu["Appearance"].menu()
        self.assertEqual([a.text() for a in appearance.actions()], ["Dark", "Light"])
        maintenance = menu["Maintenance"].menu()
        self.assertEqual(
            [a.text() for a in maintenance.actions()],
            ["Recover orphaned temporary files"],
        )
        with patch(
            "gipler.gui.about_dialog.project_info",
            return_value={
                "version": "1.0.0",
                "website": "https://example.invalid",
                "docs": "https://example.invalid/docs",
            },
        ):
            about = AboutDialog(window)
        self.addCleanup(about.close)
        self.assertEqual(about.windowTitle(), "About Gipler")
        labels = [label.text() for label in about.findChildren(QLabel)]
        self.assertIn("Version 1.0.0", labels)
        buttons = [button.text() for button in about.findChildren(QPushButton)]
        self.assertIn("Website", buttons)
        self.assertIn("Documentation", buttons)
        self.assertIn("Close", buttons)

    def test_theme_status_messages_are_localized(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        window = self._window()
        with patch.object(window.status, "showMessage") as show:
            with patch("gipler.gui.theme.apply_theme"):
                window.apply_theme("oscuro")
        show.assert_called_once_with("Theme: Graphite dark (saved)")

    def test_temp_cleanup_confirmation_is_localized(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        window = self._window()
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
                return_value=tmp,
            ) as choose, patch(
                "PySide6.QtWidgets.QMessageBox.question",
                return_value=123,
            ) as question, patch.object(
                window, "_start_temp_cleanup"
            ) as start:
                window._recover_orphan_temporaries()
        choose.assert_called_once()
        self.assertEqual(question.call_args.args[1], "Recover orphaned temporary files")
        self.assertIn("Only this directory will be inspected:", question.call_args.args[2])
        self.assertIn(tmp, question.call_args.args[2])
        start.assert_not_called()

    def test_cleanup_report_remains_spanish_without_translator(self):
        report = CleanupReport(recovered=("a.tmp",))
        text = format_cleanup_report(report, "/tmp/example")
        self.assertIn("Directorio inspeccionado: /tmp/example", text)
        self.assertIn("Recuperados (1):", text)
        self.assertIn("No se modifican archivos de destino.", text)
        dialog = TempCleanupReportDialog(report, "/tmp/example")
        self.addCleanup(dialog.close)
        self.assertEqual(
            dialog.windowTitle(),
            "Recuperación de temporales huérfanos",
        )

    def test_cleanup_report_is_fully_localized(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        report = CleanupReport(
            recovered=("a.tmp",),
            active=("b.tmp",),
            foreign=("c.tmp",),
            invalid_markers=("d.marker",),
            ambiguous=("e.tmp",),
            errors=(("", "detail"),),
        )
        text = format_cleanup_report(report, "/tmp/example")
        for expected in (
            "Directory inspected: /tmp/example",
            "Recovered (1):",
            "Active preserved (1):",
            "Foreign files preserved (1):",
            "Invalid markers preserved (1):",
            "Ambiguous cases preserved (1):",
            "Errors (1):",
            "Destination files are not modified.",
            "Protection against external processes",
        ):
            self.assertIn(expected, text)

        dialog = TempCleanupReportDialog(report, "/tmp/example")
        self.addCleanup(dialog.close)
        self.assertEqual(
            dialog.windowTitle(),
            "Orphaned temporary file recovery",
        )
        self.assertIn("Inspection completed", dialog.findChildren(QLabel)[0].text())
        self.assertIn("Directory inspected: /tmp/example", dialog.details.toPlainText())
