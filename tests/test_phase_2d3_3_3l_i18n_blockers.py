"""Coverage tests for the 3L GUI i18n blocker closure."""

from __future__ import annotations

import ast
import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.git_contracts import GitDiagnostic
from gipler.git_integration import classify_git_failure
from gipler.i18n import install_i18n, remove_i18n

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler/locales/gipler_en.ts"
METHODS = {
    "setText",
    "setWindowTitle",
    "setInformativeText",
    "setDetailedText",
    "setToolTip",
    "setPlaceholderText",
    "addAction",
    "addButton",
    "showMessage",
    "warning",
    "critical",
    "information",
    "question",
}
TECHNICAL = {"Gipler"}


def _sources() -> set[str]:
    root = ET.parse(CATALOG).getroot()
    return {
        message.findtext("source") or ""
        for context in root.findall("context")
        for message in context.findall("message")
    }


def _raw_visible_literals() -> list[tuple[str, int, str]]:
    sources = _sources()
    found = []
    for path in sorted((ROOT / "gipler/gui").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in METHODS:
                continue
            for arg in node.args:
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and len(arg.value) > 2
                    and any(char.isalpha() for char in arg.value)
                    and arg.value not in sources
                    and arg.value not in TECHNICAL
                ):
                    found.append((path.name, node.lineno, arg.value))
                    break
    return found


class GuiCoverageBlockerTests(unittest.TestCase):
    def test_no_raw_visible_literals_outside_catalog(self):
        self.assertEqual(_raw_visible_literals(), [])

    def test_specific_blocker_strings_are_catalogued(self):
        sources = _sources()
        for source in (
            "Ejecutar copia (%1)",
            "Sincronizar",
            "Sincronizar: %1",
            "Confirmar descarte",
            "Operación en curso",
            "Seleccione un directorio existente y accesible.",
        ):
            self.assertIn(source, sources)

    def test_both_catalogs_compile_sources_without_unfinished(self):
        for language in ("en", "es"):
            root = ET.parse(ROOT / f"gipler/locales/gipler_{language}.ts").getroot()
            for context in root.findall("context"):
                sources = [m.findtext("source") or "" for m in context.findall("message")]
                self.assertEqual(len(sources), len(set(sources)), (language, context.findtext("name")))
                for message in context.findall("message"):
                    translation = message.find("translation")
                    self.assertIsNotNone(translation)
                    self.assertNotEqual(translation.get("type"), "unfinished")
                    if message.get("numerus") == "yes":
                        forms = [f.text or "" for f in translation.findall("numerusform")]
                        self.assertTrue(forms)
                        self.assertTrue(all(form.strip() for form in forms), message.findtext("source"))
                    else:
                        self.assertTrue((translation.text or "").strip(), message.findtext("source"))


class GitClassificationStabilityTests(unittest.TestCase):
    def test_known_auth_network_and_push_are_stable_en_es(self):
        cases = {
            "AUTHENTICATION_FAILED": (
                "fatal: Authentication failed",
                "fatal: no se pudo autenticar con el remoto",
            ),
            "REMOTE_CONNECTION_FAILED": (
                "fatal: unable to access: Could not resolve host",
                "fatal: no se pudo conectar con el remoto",
            ),
            "PUSH_REJECTED": (
                "! [rejected] main -> main (non-fast-forward)",
                "! [rechazado] main -> main",
            ),
        }
        for expected, (english, spanish) in cases.items():
            en = classify_git_failure(
                "fetch" if expected != "PUSH_REJECTED" else "push",
                GitDiagnostic(
                    command=("git",),
                    returncode=128,
                    stderr=english,
                    phase="operation",
                ),
            )
            es = classify_git_failure(
                "fetch" if expected != "PUSH_REJECTED" else "push",
                GitDiagnostic(
                    command=("git",),
                    returncode=128,
                    stderr=spanish,
                    phase="operation",
                ),
            )
            self.assertEqual(en.code, expected, english)
            self.assertEqual(es.code, en.code, spanish)

    def test_unknown_localized_text_has_same_generic_fallback(self):
        en = classify_git_failure(
            "fetch", GitDiagnostic(stderr="fatal: unknown transport", returncode=128)
        )
        es = classify_git_failure(
            "fetch", GitDiagnostic(stderr="fatal: transporte desconocido", returncode=128)
        )
        self.assertEqual(en.code, "GIT_COMMAND_FAILED")
        self.assertEqual(es.code, en.code)


class GuiLanguageRuntimeTests(unittest.TestCase):
    def setUp(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))

    def test_sync_and_copy_helpers_resolve_english(self):
        from gipler.gui.main_window import _home_text

        self.assertEqual(_home_text("Sincronizar"), "Synchronize")
        self.assertEqual(
            _home_text("Ejecutar copia (%1)").replace("%1", "3"),
            "Execute copy (3)",
        )


if __name__ == "__main__":
    unittest.main()
