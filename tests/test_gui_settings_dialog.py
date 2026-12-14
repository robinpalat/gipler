"""Global settings access through the workspace menu and modal dialog."""
from __future__ import annotations

import os
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.gui.settings_dialog import SettingsDialog
from tests.helpers import make_profile_window

APP = QApplication.instance() or QApplication([])


def _window(tmp_path):
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "ref", "name": "Ref", "files": {}}],
    )
    window.show()
    APP.processEvents()
    return window, patcher


def test_settings_live_in_workspace_menu_with_separator(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        menu = window._workspace_menu()
        settings = next(
            action for action in menu.actions()
            if action.text() == "Configuración"
        )
        index = menu.actions().index(settings)
        assert menu.actions()[index - 1].isSeparator()
        about = menu.actions()[index + 1]
        assert about.text() == "Acerca de Gipler"
        assert not hasattr(window, "settings_button")
    finally:
        patcher.stop()
        window.close()


def test_settings_opens_a_single_modal_dialog(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        menu = window._workspace_menu()
        settings = next(
            action for action in menu.actions()
            if action.text() == "Configuración"
        )
        with patch.object(SettingsDialog, "exec", return_value=0) as execute:
            settings.trigger()
            settings.trigger()
        assert execute.call_count == 2
        assert window._settings_dialog is None
    finally:
        patcher.stop()
        window.close()


def test_settings_dialog_exposes_existing_preferences(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        dialog = SettingsDialog(window)
        try:
            assert dialog.isModal()
            assert dialog.windowTitle() == "Configuración"
            assert [dialog.theme_box.itemData(i) for i in range(2)] == [
                "oscuro", "claro",
            ]
            assert [
                dialog.language_box.itemData(i)
                for i in range(dialog.language_box.count())
            ] == ["system", "es", "en"]
            assert dialog.recover_button.text() == (
                "Recuperar temporales huérfanos"
            )
            assert dialog.authority_button.text() == "Coordinación duradera"
            assert dialog.close_button.text() == "Cerrar"
            assert not hasattr(dialog, "about_button")
            assert dialog.width() <= 520
        finally:
            dialog.close()
    finally:
        patcher.stop()
        window.close()


def test_settings_dialog_emits_theme_and_language_changes(tmp_path):
    window, patcher = _window(tmp_path)
    try:
        dialog = SettingsDialog(window)
        themes: list[str] = []
        languages: list[str] = []
        dialog.theme_changed.connect(themes.append)
        dialog.language_changed.connect(languages.append)
        try:
            dialog.theme_box.setCurrentIndex(
                dialog.theme_box.findData("claro")
            )
            dialog.language_box.setCurrentIndex(
                dialog.language_box.findData("en")
            )
            assert themes == ["claro"]
            assert languages == ["en"]
        finally:
            dialog.close()
    finally:
        patcher.stop()
        window.close()

def test_about_opens_from_workspace_menu_without_settings_dialog(tmp_path):
    from gipler.gui.about_dialog import AboutDialog

    window, patcher = _window(tmp_path)
    try:
        menu = window._workspace_menu()
        about = next(
            action for action in menu.actions()
            if action.text() == "Acerca de Gipler"
        )
        with patch.object(AboutDialog, "exec", return_value=0) as execute:
            about.trigger()
        assert execute.call_count == 1
        assert window._settings_dialog is None
    finally:
        patcher.stop()
        window.close()
