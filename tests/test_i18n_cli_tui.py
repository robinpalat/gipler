"""English/Spanish behavior for CLI and TUI presentation."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.i18n import install_i18n, remove_i18n
from gipler.report import Row, render_profile
from gipler.tui import ProfileState
from tests.helpers import make_profile
from tests.test_theme import _MemorySettings

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler" / "locales" / "gipler_en.ts"


class CliTuiI18nTests(unittest.TestCase):
    def setUp(self):
        self.settings = _MemorySettings()
        self.settings_patch = __import__("unittest.mock").mock.patch(
            "gipler.config.get_settings", return_value=self.settings
        )
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        remove_i18n(APP)
        self.addCleanup(lambda: remove_i18n(APP))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.profile, self.work, self.roots = make_profile(
            self.tmp.name,
            work_files={"a.txt": "same\n", "local.txt": "local\n"},
            sources=[{"name": "Ref", "files": {"a.txt": "same\n"}}],
        )

    def _install_english(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})

    def test_cli_help_spanish_and_english(self):
        from gipler.cli import main

        spanish = io.StringIO()
        with contextlib.redirect_stdout(spanish):
            with self.assertRaises(SystemExit) as exit_info:
                main(["--lang", "es", "--help"])
        self.assertEqual(exit_info.exception.code, 0)
        self.assertIn("Informe de análisis comparativo", spanish.getvalue())
        self.assertIn("system,es,en,C", spanish.getvalue().replace(" ", ""))

        english = io.StringIO()
        with contextlib.redirect_stdout(english):
            with self.assertRaises(SystemExit) as exit_info:
                main(["--lang", "en", "--help"])
        self.assertEqual(exit_info.exception.code, 0)
        text = english.getvalue()
        self.assertIn("Comparative analysis report", text)
        self.assertIn("Interface language", text)
        self.assertIn("--lang", text)
        self.assertIn("system,es,en,C", text.replace(" ", ""))
        # Command names and values are stable identifiers.
        self.assertIn("analyze-profile", text)
        self.assertIn("profile-list", text)

        tui_help = io.StringIO()
        with contextlib.redirect_stdout(tui_help):
            with self.assertRaises(SystemExit):
                main(["--lang", "en", "tui", "--help"])
        self.assertIn("--demo", tui_help.getvalue())
        self.assertIn("Persisted profile ID", tui_help.getvalue())

    def test_cli_human_report_is_english_but_row_line_is_stable(self):
        self._install_english()
        row = Row(
            "a.txt",
            "Ref",
            "ref",
            "identical",
            "tracked_clean",
            [],
        )
        text = render_profile(
            "Perfil", self.work, {"src": "Ref"}, {"src": (row,)}
        )
        self.assertIn("# Gipler — analysis report", text)
        self.assertIn("Working directory:", text)
        self.assertIn("States:", text)
        self.assertIn("dueño=", text)
        self.assertIn("destino=", text)
        self.assertIn("permisos_dev_repo=", text) if row.perm else None

    def test_tui_navigation_and_detail_are_english(self):
        self._install_english()
        state = ProfileState(self.profile)
        self.assertIn("Home", state.view_label("inicio"))
        self.assertIn("Excluded", state.view_label("excluidos"))
        state.active_view = "source:src_000000"
        listing = state.render_list()
        self.assertIn("=== Gipler TUI", listing)
        self.assertIn("items:", listing)
        self.assertIn("sources=", listing)
        detail = state.render_detail()
        for label in ("Path:", "Type:", "Metadata:", "Membership:", "Sources:"):
            self.assertIn(label, detail)
        self.assertNotIn("Ruta:", detail)

    def test_tui_spanish_remains_source_language(self):
        state = ProfileState(self.profile)
        self.assertEqual(state.view_label("inicio"), "Inicio")
        state.active_view = "source:src_000000"
        self.assertIn("fuentes=", state.render_list())
        self.assertIn("Ruta:", state.render_detail())

    def test_catalog_cli_tui_contexts_and_placeholders(self):
        root = ET.parse(CATALOG).getroot()
        contexts = {
            context.findtext("name"): list(context.findall("message"))
            for context in root.findall("context")
        }
        for name in ("Gipler.CLI", "Gipler.TUI"):
            self.assertIn(name, contexts)
            sources = [message.findtext("source") for message in contexts[name]]
            self.assertEqual(len(sources), len(set(sources)), name)
            for message in contexts[name]:
                source = message.findtext("source") or ""
                translation = message.find("translation")
                self.assertTrue((translation.text or "").strip())
                for placeholder in ("%1", "%2", "%3"):
                    if placeholder in source:
                        self.assertIn(placeholder, translation.text or "", source)


if __name__ == "__main__":
    unittest.main()
