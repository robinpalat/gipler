"""Catalog coverage and loading tests for Git presentation (2D.3.3.3D)."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QTranslator

from gipler.git_contracts import GitFailure, GitSeverity
from gipler.git_presentation import (
    _DEFAULT_SUCCESS_MESSAGE,
    _MESSAGES,
    _SUCCESS_MESSAGES,
    _default_translator,
    present_git_failure,
)
from gipler.i18n import APP_CATALOG_DIR, install_i18n, remove_i18n

APP = QCoreApplication.instance() or QCoreApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOGS = {
    "en": ROOT / "gipler/locales/gipler_en.ts",
    "es": ROOT / "gipler/locales/gipler_es.ts",
}
QMS = {
    "en": ROOT / "gipler/locales/gipler_en.qm",
    "es": ROOT / "gipler/locales/gipler_es.qm",
}
SOURCES = list(dict.fromkeys([
    "Git",
    *_MESSAGES.values(),
    *_SUCCESS_MESSAGES.values(),
    _DEFAULT_SUCCESS_MESSAGE,
]))
PLACEHOLDER = re.compile(r"%(?:n|\d+)")


def _git_context(path: Path) -> ET.Element:
    root = ET.parse(path).getroot()
    contexts = [
        context
        for context in root.findall("context")
        if context.findtext("name") == "Gipler.Git"
    ]
    if len(contexts) != 1:
        raise AssertionError(f"expected one Gipler.Git context in {path}, got {len(contexts)}")
    return contexts[0]


def _messages(path: Path) -> dict[str, ET.Element]:
    return {
        message.findtext("source") or "": message
        for message in _git_context(path).findall("message")
    }


def _translations(message: ET.Element) -> list[str]:
    translation = message.find("translation")
    if translation is None:
        return []
    if message.get("numerus") == "yes":
        return [form.text or "" for form in translation.findall("numerusform")]
    return [translation.text or ""]


class CatalogCoverageTests(unittest.TestCase):
    def test_all_module_sources_exist_without_duplicates(self):
        for language, path in CATALOGS.items():
            with self.subTest(language=language):
                messages = _messages(path)
                self.assertEqual(len(messages), len(_git_context(path).findall("message")))
                for source in SOURCES:
                    self.assertIn(source, messages, (language, source))
                # Reserved and invalid-alias presentation strings are not catalogued.
                self.assertNotIn("No aplica (reservado).", messages)
                self.assertNotIn("No aplica (reservado; fallback GIT_COMMAND_FAILED).", messages)
                self.assertNotIn("No aplica (alias no válido; usar UNSTAGE_FAILED).", messages)

    def test_no_unfinished_or_empty_translations(self):
        for language, path in CATALOGS.items():
            with self.subTest(language=language):
                for source, message in _messages(path).items():
                    translation = message.find("translation")
                    self.assertIsNotNone(translation, (language, source))
                    self.assertNotEqual(
                        translation.get("type"), "unfinished", (language, source)
                    )
                    values = _translations(message)
                    self.assertTrue(values, (language, source))
                    self.assertTrue(all(value.strip() for value in values), (language, source))

    def test_placeholders_match_source_and_translation(self):
        for language, path in CATALOGS.items():
            with self.subTest(language=language):
                for source, message in _messages(path).items():
                    expected = set(PLACEHOLDER.findall(source))
                    for value in _translations(message):
                        self.assertEqual(
                            set(PLACEHOLDER.findall(value)),
                            expected,
                            (language, source, value),
                        )

    def test_numerus_forms_are_valid(self):
        for language, path in CATALOGS.items():
            with self.subTest(language=language):
                for source, message in _messages(path).items():
                    if message.get("numerus") != "yes":
                        continue
                    forms = _translations(message)
                    self.assertGreaterEqual(len(forms), 2, (language, source))
                    self.assertTrue(all(form.strip() for form in forms), (language, source))

    def test_only_required_git_presentation_sources_are_added(self):
        table_path = (
            ROOT
            / "docs/architecture/i18n/I18N_PHASE_2D3_3_3B_CODE_TABLE.csv"
        )
        import csv

        with table_path.open(encoding="utf-8", newline="") as handle:
            rows = {row["code"]: row for row in csv.DictReader(handle)}
        active_sources = {
            rows[code]["message_es"]
            for code in rows
            if rows[code]["classification"]
            in {"active_dedicated", "active_generic"}
        }
        for language, path in CATALOGS.items():
            with self.subTest(language=language):
                messages = _messages(path)
                for code in (
                    "GIT_WARNING",
                    "GIT_PERMISSION_DENIED",
                    "GIT_DISCARD_FAILED",
                    "GIT_UNKNOWN",
                    "GIT_UNSTAGE_FAILED",
                ):
                    source = rows[code]["message_es"]
                    if source not in active_sources:
                        self.assertNotIn(source, messages, (language, code))


class CatalogLoadingTests(unittest.TestCase):
    def _with_catalog(self, language: str):
        translator = QTranslator()
        path = QMS[language]
        self.assertTrue(path.is_file(), path)
        self.assertTrue(translator.load(str(path)), path)
        self.assertTrue(APP.installTranslator(translator))
        return translator

    def _translate(self, source: str, n: int = -1) -> str:
        return QCoreApplication.translate("Gipler.Git", source, None, n)

    def test_english_catalog_loads_and_translates_all_required_sources(self):
        translator = self._with_catalog("en")
        try:
            for source in SOURCES:
                translated = self._translate(source)
                self.assertTrue(translated.strip(), source)
                if source != "Git":
                    self.assertNotEqual(translated, source, source)
        finally:
            APP.removeTranslator(translator)

    def test_spanish_catalog_loads_with_source_messages(self):
        translator = self._with_catalog("es")
        try:
            for source in SOURCES:
                self.assertEqual(self._translate(source), source)
        finally:
            APP.removeTranslator(translator)

    def test_timeout_placeholder_is_preserved_in_english(self):
        translator = self._with_catalog("en")
        try:
            failure = GitFailure(
                code="GIT_TIMEOUT",
                operation="fetch",
                severity=GitSeverity.ERROR,
                parameters={"timeout": 12},
            )
            presentation = present_git_failure(failure)
            self.assertIn("12 seconds", presentation.message)
            self.assertNotIn("%1", presentation.message)
        finally:
            APP.removeTranslator(translator)

    def test_missing_translation_falls_back_to_source(self):
        self.assertEqual(
            _default_translator("__gipler_missing_translation__"),
            "__gipler_missing_translation__",
        )

    def test_catalog_loading_does_not_depend_on_cwd(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                state = install_i18n(
                    APP,
                    preference="en",
                    environ={},
                    app_catalog_dir=APP_CATALOG_DIR,
                )
                self.assertTrue(state.app_catalog)
                self.assertTrue(Path(state.app_catalog).is_absolute())
                self.assertEqual(
                    self._translate("Git no pudo completar la operación."),
                    "Git could not complete the operation.",
                )
            finally:
                remove_i18n(APP)
                os.chdir(old)

    def test_package_data_includes_compiled_catalogs(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn('"locales/*.qm"', pyproject)
        self.assertIn("gipler/locales/*.qm", manifest)
        for path in QMS.values():
            self.assertTrue(path.is_file(), path)


if __name__ == "__main__":
    unittest.main()
