"""GUI source creation and generated-ID collision handling (AUD-004)."""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from gipler.profile import (
    ProfileError,
    Source,
    capture_source_baseline,
    create_profile,
    load_profile,
    profile_path,
)
from gipler.gui.main_window import GiplerWindow
from gipler.gui.profile_window import SourceDialog
from gipler.gui.workspace_dialogs import WorkspaceWizard, configure_source

APP = QApplication.instance() or QApplication([])


class _FakeSourceDialog:
    result: Source | None = None

    def __init__(self, *args, **kwargs):
        pass

    def exec(self):
        return QDialog.Accepted

    def configured_source(self):
        return self.result


class SourceIdGuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_home = os.environ.get("HOME")
        self.old_xdg = os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(self._restore_environment)
        self.work = os.path.join(self.tmp.name, "work")
        self.reference = os.path.join(self.tmp.name, "reference")
        for root in (self.work, self.reference):
            os.makedirs(root)
            with open(os.path.join(root, "file.txt"), "w", encoding="utf-8") as file:
                file.write("same\n")
        self.profile = create_profile("Perfil", self.work)
        _FakeSourceDialog.result = None

    def _restore_environment(self):
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home
        if self.old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_xdg

    def test_source_dialog_retries_generated_collision(self):
        existing = Source(id="src_taken00", name="Ocupada")
        dialog = SourceDialog(None, None, [existing])
        self.addCleanup(dialog.close)
        dialog.name.setText("Nueva")
        dialog.root.setText(self.reference)
        with patch(
            "gipler.profile.new_source_id",
            side_effect=["src_taken00", "src_free000"],
        ) as generator:
            configured = dialog.configured_source()
        self.assertIsNotNone(configured)
        self.assertEqual(configured.id, "src_free000")
        self.assertEqual(generator.call_count, 2)

    def test_source_dialog_reports_generation_exhaustion(self):
        existing = Source(id="src_taken00", name="Ocupada")
        dialog = SourceDialog(None, None, [existing])
        self.addCleanup(dialog.close)
        dialog.name.setText("Nueva")
        dialog.root.setText(self.reference)
        warnings: list[tuple] = []
        with patch(
            "gipler.profile.new_source_id",
            return_value="src_taken00",
        ), patch(
            "PySide6.QtWidgets.QMessageBox.warning",
            side_effect=lambda *args, **kwargs: warnings.append(args),
        ):
            configured = dialog.configured_source()
        self.assertIsNone(configured)
        self.assertEqual(len(warnings), 1)
        self.assertIn("No se pudo generar", warnings[0][1])

    def test_configure_source_adds_new_reference(self):
        fake_source = Source(
            id="src_free000",
            name="Nueva",
            kind="rules",
            root="",
        )
        _FakeSourceDialog.result = fake_source
        with patch(
            "gipler.gui.profile_window.SourceDialog",
            _FakeSourceDialog,
        ):
            source_id = configure_source(
                self.profile, None, None, confirm_baseline=False
            )
        self.assertEqual(source_id, "src_free000")
        self.assertIs(self.profile.source("src_free000"), fake_source)

    def test_configure_source_does_not_overwrite_on_collision(self):
        existing = Source(id="src_taken00", name="Existente", kind="rules")
        self.profile.add_source(existing)
        _FakeSourceDialog.result = Source(
            id="src_taken00",
            name="Nueva",
            kind="rules",
            root="",
        )
        warnings: list[tuple] = []
        with patch(
            "gipler.gui.profile_window.SourceDialog",
            _FakeSourceDialog,
        ), patch(
            "PySide6.QtWidgets.QMessageBox.warning",
            side_effect=lambda *args, **kwargs: warnings.append(args),
        ):
            source_id = configure_source(
                self.profile, None, None, confirm_baseline=False
            )
        self.assertIsNone(source_id)
        self.assertEqual([source.name for source in self.profile.sources], ["Existente"])
        self.assertEqual(len(warnings), 1)

    def test_workspace_wizard_adds_reference_with_unique_id(self):
        wizard = WorkspaceWizard(None)
        self.addCleanup(wizard.close)
        wizard._sources = [Source(id="src_taken00", name="Ocupada", kind="rules")]
        _FakeSourceDialog.result = Source(
            id="src_free000",
            name="Nueva",
            kind="rules",
            root="",
        )
        with patch(
            "gipler.gui.profile_window.SourceDialog",
            _FakeSourceDialog,
        ):
            wizard._add_reference()
        self.assertEqual(
            [source.id for source in wizard._sources],
            ["src_taken00", "src_free000"],
        )

    def test_source_dialog_edit_does_not_generate_new_id(self):
        source = Source(
            id="src_edit000",
            name="Original",
            kind="rules",
            root="",
        )
        dialog = SourceDialog(source, None, [source])
        self.addCleanup(dialog.close)
        dialog.name.setText("Renombrada")
        with patch(
            "gipler.profile.new_source_id",
            side_effect=AssertionError("no debe generar un ID"),
        ):
            configured = dialog.configured_source()
        self.assertEqual(configured.id, "src_edit000")
        self.assertEqual(configured.name, "Renombrada")

    def test_workspace_wizard_create_persists_unique_reference(self):
        wizard = WorkspaceWizard(None)
        self.addCleanup(wizard.close)
        wizard.name_edit.setText("Wizard")
        wizard.master_edit.setText(self.work)
        wizard._sources = [
            Source(id="src_free000", name="Nueva", kind="rules", root="")
        ]
        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            wizard._create()
        self.assertIsNotNone(wizard.created_profile_id)
        saved = load_profile(wizard.created_profile_id)
        self.assertEqual([source.id for source in saved.sources], ["src_free000"])

    def test_workspace_wizard_rejects_collision_without_overwrite(self):
        wizard = WorkspaceWizard(None)
        self.addCleanup(wizard.close)
        wizard._sources = [Source(id="src_taken00", name="Existente", kind="rules")]
        _FakeSourceDialog.result = Source(
            id="src_taken00",
            name="Nueva",
            kind="rules",
            root="",
        )
        warnings: list[tuple] = []
        with patch(
            "gipler.gui.profile_window.SourceDialog",
            _FakeSourceDialog,
        ), patch(
            "PySide6.QtWidgets.QMessageBox.warning",
            side_effect=lambda *args, **kwargs: warnings.append(args),
        ):
            wizard._add_reference()
        self.assertEqual(len(wizard._sources), 1)
        self.assertEqual(wizard._sources[0].name, "Existente")
        self.assertEqual(len(warnings), 1)

    def test_create_rule_persists_unique_id(self):
        fake_self = SimpleNamespace(profile=self.profile)
        fake_self.reanalyze = lambda: setattr(fake_self, "reanalyzed", True)
        entry = SimpleNamespace(path="folder/file.txt", kind="file")
        with patch(
            "PySide6.QtWidgets.QInputDialog.getText",
            return_value=("Regla", True),
        ):
            GiplerWindow._create_rule_for_profile_entry(fake_self, entry)
        self.assertTrue(getattr(fake_self, "reanalyzed", False))
        saved = load_profile(self.profile.id)
        self.assertEqual(len(saved.sources), 1)
        self.assertTrue(saved.sources[0].id.startswith("src_"))

    def test_create_rule_generation_exhaustion_restores_profile(self):
        self.profile.add_source(Source(id="src_taken00", name="Existente", kind="rules"))
        before = list(self.profile.sources)
        fake_self = SimpleNamespace(profile=self.profile)
        fake_self.reanalyze = lambda: setattr(fake_self, "reanalyzed", True)
        entry = SimpleNamespace(path="folder/file.txt", kind="file")
        criticals: list[tuple] = []
        with patch(
            "PySide6.QtWidgets.QInputDialog.getText",
            return_value=("Regla", True),
        ), patch(
            "gipler.profile.new_source_id",
            return_value="src_taken00",
        ), patch(
            "PySide6.QtWidgets.QMessageBox.critical",
            side_effect=lambda *args, **kwargs: criticals.append(args),
        ):
            GiplerWindow._create_rule_for_profile_entry(fake_self, entry)
        self.assertEqual(self.profile.sources, before)
        self.assertEqual(len(criticals), 1)
        self.assertFalse(getattr(fake_self, "reanalyzed", False))

    def test_create_rule_save_failure_restores_sources_and_file(self):
        self.profile.add_source(Source(id="src_taken00", name="Existente", kind="rules"))
        before_sources = list(self.profile.sources)
        path = profile_path(self.profile.id)
        with open(path, "rb") as file:
            before_file = file.read()
        fake_self = SimpleNamespace(profile=self.profile)
        fake_self.reanalyze = lambda: setattr(fake_self, "reanalyzed", True)
        entry = SimpleNamespace(path="folder/file.txt", kind="file")
        criticals: list[tuple] = []
        with patch(
            "PySide6.QtWidgets.QInputDialog.getText",
            return_value=("Regla", True),
        ), patch(
            "gipler.profile.save_profile",
            side_effect=ProfileError("fallo simulado"),
        ), patch(
            "PySide6.QtWidgets.QMessageBox.critical",
            side_effect=lambda *args, **kwargs: criticals.append(args),
        ):
            GiplerWindow._create_rule_for_profile_entry(fake_self, entry)
        self.assertEqual(self.profile.sources, before_sources)
        self.assertEqual(len(criticals), 1)
        self.assertFalse(getattr(fake_self, "reanalyzed", False))
        with open(path, "rb") as file:
            self.assertEqual(file.read(), before_file)

    def test_edit_preserves_id_assignments_destinations_and_baseline(self):
        target = Source(
            id="src_target0",
            name="Destino",
            kind="rules",
            acts_as_destination=True,
            sync_destination=self.reference,
            sync_enabled=True,
        )
        source = Source(
            id="src_edit000",
            name="Original",
            kind="reference_directory",
            root=self.reference,
            destination_source_id="src_target0",
        )
        source.baseline = capture_source_baseline(
            self.work, self.reference, self.reference
        )
        self.profile.add_source(target)
        self.profile.add_source(source)
        self.profile.assign_path("file.txt", "src_edit000")
        baseline = source.baseline
        assignment = dict(self.profile.assignments)
        fake_source = Source(
            id="src_edit000",
            name="Renombrada",
            kind="reference_directory",
            root=self.reference,
            destination_source_id="src_target0",
        )
        _FakeSourceDialog.result = fake_source
        with patch(
            "gipler.gui.profile_window.SourceDialog",
            _FakeSourceDialog,
        ):
            source_id = configure_source(
                self.profile, source, None, confirm_baseline=False
            )
        self.assertEqual(source_id, "src_edit000")
        self.assertEqual(source.id, "src_edit000")
        self.assertEqual(source.name, "Renombrada")
        self.assertEqual(source.destination_source_id, "src_target0")
        self.assertEqual(source.baseline, baseline)
        self.assertEqual(self.profile.assignments, assignment)


if __name__ == "__main__":
    unittest.main()
