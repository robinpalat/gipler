"""Language selection in Configuración and product English catalog."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication

from gipler.config import load_ui_language, save_ui_language
from gipler.i18n import current_i18n, install_i18n, remove_i18n
from tests.helpers import make_profile_window
from tests.test_theme import _MemorySettings

APP = QApplication.instance() or QApplication([])


class LanguageSettingsTests(unittest.TestCase):
    def setUp(self):
        self.settings = _MemorySettings()
        self.settings_patcher = patch(
            "gipler.config.get_settings", return_value=self.settings
        )
        self.settings_patcher.start()
        self.addCleanup(self.settings_patcher.stop)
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
    def _language_menu(menu, label: str):
        return next(
            action.menu()
            for action in menu.actions()
            if action.text() == label
        )

    def test_menu_offers_stable_codes_and_marks_current_selection(self):
        window = self._window()
        language = self._language_menu(window._settings_menu(), "Idioma")
        actions = {action.text(): action for action in language.actions()}
        self.assertEqual(
            set(actions),
            {"Automático (sistema)", "Español", "English"},
        )
        self.assertTrue(actions["Automático (sistema)"].isChecked())

        save_ui_language("en")
        language = self._language_menu(window._settings_menu(), "Idioma")
        actions = {action.text(): action for action in language.actions()}
        self.assertTrue(actions["English"].isChecked())

    def test_change_from_configuration_persists_and_reports_restart(self):
        window = self._window()
        with patch(
            "PySide6.QtWidgets.QMessageBox.information"
        ) as information:
            window.apply_ui_language("en")
        self.assertEqual(load_ui_language(), "en")
        information.assert_called_once()
        args = information.call_args.args
        self.assertEqual(args[1], "Idioma")
        self.assertIn("reiniciar Gipler", args[2])

    def test_triggering_menu_action_persists_without_switching_session(self):
        window = self._window()
        language = self._language_menu(window._settings_menu(), "Idioma")
        action = next(
            action for action in language.actions() if action.text() == "English"
        )
        with patch(
            "PySide6.QtWidgets.QMessageBox.information"
        ) as information:
            action.trigger()
        self.assertEqual(load_ui_language(), "en")
        self.assertIsNone(current_i18n(APP))
        information.assert_called_once()

    def test_product_catalog_translates_language_configuration(self):
        save_ui_language("en")
        state = install_i18n(APP, preference="en", environ={})
        self.assertTrue(state.app_catalog.endswith("gipler_en.qm"))
        self.assertEqual(
            QApplication.translate("Gipler.Settings", "Idioma"),
            "Language",
        )
        window = self._window()
        language = self._language_menu(window._settings_menu(), "Language")
        actions = {action.text(): action for action in language.actions()}
        self.assertEqual(
            set(actions),
            {"Automatic (system)", "Spanish", "English"},
        )
        self.assertTrue(actions["English"].isChecked())

        with patch(
            "PySide6.QtWidgets.QMessageBox.information"
        ) as information:
            window.apply_ui_language("en")
        info_args = information.call_args.args
        self.assertEqual(info_args[1], "Language")
        self.assertIn("when Gipler restarts", info_args[2])

    def test_preference_is_shared_across_windows(self):
        first = self._window()
        with patch("PySide6.QtWidgets.QMessageBox.information"):
            first.apply_ui_language("en")
        second = self._window()
        language = self._language_menu(second._settings_menu(), "Idioma")
        actions = {action.text(): action for action in language.actions()}
        self.assertTrue(actions["English"].isChecked())

    def test_language_menu_fits_english_labels(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        window = self._window()
        menu = window._settings_menu()
        menu.adjustSize()
        language = self._language_menu(menu, "Language")
        language.adjustSize()
        metrics = QFontMetrics(language.font())
        width = language.sizeHint().width()
        for action in language.actions():
            self.assertGreaterEqual(
                width,
                metrics.horizontalAdvance(action.text()) + 24,
                action.text(),
            )

    def test_status_keeps_effective_language_for_session(self):
        save_ui_language("en")
        state = install_i18n(APP, preference="en", environ={})
        self.assertEqual(current_i18n(APP).effective_language, "en")
        # Saving a new preference must not swap translators in this session.
        with patch("PySide6.QtWidgets.QMessageBox.information"):
            self._window().apply_ui_language("es")
        self.assertEqual(current_i18n(APP).effective_language, "en")
        self.assertEqual(state.language, "en")
        self.assertEqual(load_ui_language(), "es")


if __name__ == "__main__":
    unittest.main()
