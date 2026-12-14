"""Arranque y coherencia GUI para perfiles defectuosos (AUD-003 etapa 2)."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from gipler.profile import (
    create_profile,
    last_profile_id,
    profile_path,
    profiles_root,
    set_last_profile_id,
)
from gipler.gui.main_window import (
    GiplerWindow,
    _load_profile_after_selection,
    _startup_workspace,
)
from gipler.gui.profile_window import ProfileLauncherDialog
from gipler.gui.workspace_dialogs import WorkspaceManagerDialog

APP = QApplication.instance() or QApplication([])


class _FakeManager:
    instances: list["_FakeManager"] = []
    selection: str | None = None

    def __init__(self, active_profile_id=None, parent=None):
        self.active_profile_id = active_profile_id
        self.activate_requested = self
        self._callback = None
        self.accepted = False
        _FakeManager.instances.append(self)

    def connect(self, callback) -> None:
        self._callback = callback

    def accept(self) -> None:
        self.accepted = True

    def exec(self):
        if _FakeManager.selection:
            if self._callback is not None:
                self._callback(_FakeManager.selection)
            return QDialog.Accepted
        return QDialog.Rejected


class ProfileStartupTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.old_home = os.environ.get("HOME")
        self.old_xdg = os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ["HOME"] = self.home.name
        self.addCleanup(self._restore_environment)
        self.work = os.path.join(self.home.name, "work")
        os.makedirs(self.work)
        _FakeManager.instances = []
        _FakeManager.selection = None

    def _restore_environment(self) -> None:
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home
        if self.old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_xdg

    def _write_bad(self, profile_id: str = "bad000000001", text: str | None = None) -> str:
        directory = os.path.join(profiles_root(), profile_id)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "profile.toml")
        with open(path, "w", encoding="utf-8") as file:
            file.write(text if text is not None else "esto no es toml = = =\n")
        return path

    def _startup(self):
        warnings: list[tuple] = []
        criticals: list[tuple] = []
        with patch(
            "PySide6.QtWidgets.QMessageBox.warning",
            side_effect=lambda *args, **kwargs: warnings.append(args),
        ), patch(
            "PySide6.QtWidgets.QMessageBox.critical",
            side_effect=lambda *args, **kwargs: criticals.append(args),
        ), patch(
            "gipler.gui.workspace_dialogs.WorkspaceManagerDialog",
            _FakeManager,
        ):
            profile = _startup_workspace()
        return profile, warnings, criticals

    @staticmethod
    def _warning_text(warnings: list[tuple]) -> str:
        return "\n".join(str(item[2]) for item in warnings if len(item) > 2)

    def test_healthy_plus_corrupt_informs_and_keeps_healthy_available(self):
        good = create_profile("Bueno", self.work)
        bad_path = self._write_bad()
        with open(bad_path, "rb") as file:
            before = file.read()
        profile, warnings, criticals = self._startup()
        self.assertIsNotNone(profile)
        self.assertEqual(profile.id, good.id)
        self.assertEqual(criticals, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("bad000000001", self._warning_text(warnings))
        self.assertEqual(_FakeManager.instances, [])
        self.assertEqual(last_profile_id(), good.id)
        with open(bad_path, "rb") as file:
            self.assertEqual(file.read(), before)

    def test_valid_last_profile_still_warns_about_corrupt_profiles(self):
        good = create_profile("Bueno", self.work)
        set_last_profile_id(good.id)
        self._write_bad()
        profile, warnings, criticals = self._startup()
        self.assertEqual(profile.id, good.id)
        self.assertEqual(criticals, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("bad000000001", self._warning_text(warnings))
        self.assertEqual(_FakeManager.instances, [])

    def test_invalid_last_profile_falls_back_to_healthy_profile(self):
        good = create_profile("Bueno", self.work)
        bad = "bad000000001"
        self._write_bad(bad)
        set_last_profile_id(bad)
        profile, warnings, criticals = self._startup()
        self.assertEqual(profile.id, good.id)
        self.assertEqual(criticals, [])
        self.assertEqual(len(warnings), 1)
        text = self._warning_text(warnings)
        self.assertIn(bad, text)
        self.assertIn("Se abrirá", text)
        self.assertEqual(_FakeManager.instances, [])
        self.assertEqual(last_profile_id(), good.id)

    def test_only_corrupt_profiles_warn_and_open_manager(self):
        self._write_bad()
        profile, warnings, criticals = self._startup()
        self.assertIsNone(profile)
        self.assertEqual(criticals, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("bad000000001", self._warning_text(warnings))
        self.assertEqual(len(_FakeManager.instances), 1)

    def test_stale_last_without_profiles_keeps_initial_flow(self):
        profile = create_profile("Bueno", self.work)
        set_last_profile_id(profile.id)
        shutil.rmtree(os.path.dirname(profile_path(profile.id)))
        result, warnings, criticals = self._startup()
        self.assertIsNone(result)
        self.assertEqual(warnings, [])
        self.assertEqual(criticals, [])
        self.assertEqual(_FakeManager.instances, [])

    def test_no_profiles_preserves_initial_flow(self):
        profile, warnings, criticals = self._startup()
        self.assertIsNone(profile)
        self.assertEqual(warnings, [])
        self.assertEqual(criticals, [])
        self.assertEqual(_FakeManager.instances, [])

    def test_final_load_race_is_controlled_and_returns_to_manager(self):
        good = create_profile("Bueno", self.work)
        bad = self._write_bad()
        _FakeManager.selection = good.id
        criticals: list[tuple] = []
        with patch(
            "PySide6.QtWidgets.QMessageBox.critical",
            side_effect=lambda *args, **kwargs: criticals.append(args),
        ), patch(
            "gipler.gui.workspace_dialogs.WorkspaceManagerDialog",
            _FakeManager,
        ):
            profile = _load_profile_after_selection("bad000000001")
        self.assertEqual(profile.id, good.id)
        self.assertEqual(len(criticals), 1)
        self.assertEqual(len(_FakeManager.instances), 1)
        self.assertEqual(last_profile_id(), good.id)
        self.assertTrue(os.path.isfile(bad))

    def test_manager_uses_full_profile_validation(self):
        good = create_profile("Bueno", self.work)
        bad = create_profile("Malo", self.work)
        path = profile_path(bad.id)
        with open(path, encoding="utf-8") as file:
            text = file.read()
        with open(path, "w", encoding="utf-8") as file:
            file.write(text.replace('theme = "oscuro"', "theme = []"))
        dialog = WorkspaceManagerDialog(None)
        self.addCleanup(dialog.close)
        self.assertIn(good.id, dialog._metadata_cache)
        self.assertTrue(dialog._metadata_cache[good.id].available)
        self.assertIn(bad.id, dialog._metadata_cache)
        self.assertFalse(dialog._metadata_cache[bad.id].available)
        self.assertIn("view.theme", dialog._metadata_cache[bad.id].error)

    def test_workspace_menu_does_not_offer_strictly_invalid_profile(self):
        good = create_profile("Bueno", self.work)
        bad = create_profile("Malo", self.work)
        path = profile_path(bad.id)
        with open(path, encoding="utf-8") as file:
            text = file.read()
        with open(path, "w", encoding="utf-8") as file:
            file.write(text.replace('theme = "oscuro"', "theme = []"))
        window = GiplerWindow(profile=good)
        self.addCleanup(window.close)
        menu = window._workspace_menu()
        change_menu = next(
            action.menu()
            for action in menu.actions()
            if action.text() == "Cambiar espacio de trabajo"
        )
        invalid_actions = [
            action for action in change_menu.actions() if bad.id in action.text()
        ]
        self.assertEqual(len(invalid_actions), 1)
        self.assertFalse(invalid_actions[0].isEnabled())

    def test_launcher_reports_invalid_profiles_without_listing_them(self):
        good = create_profile("Bueno", self.work)
        self._write_bad()
        dialog = ProfileLauncherDialog()
        self.addCleanup(dialog.close)
        dialog.show()
        APP.processEvents()
        self.assertEqual(dialog.profiles.count(), 1)
        self.assertEqual(dialog.profiles.itemData(0), good.id)
        self.assertTrue(dialog.invalid_label.isVisible())
        self.assertIn("bad000000001", dialog.invalid_label.text())
        self.assertIn("bad000000001", dialog.invalid_label.toolTip())


if __name__ == "__main__":
    unittest.main()
