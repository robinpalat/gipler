"""Confirmación, migración y rollback desde GUI (AUD-001 1B.3E)."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from gipler import exclusion_preview as preview_service
from gipler.gui import exclusion_migration_dialog as dialog_module
from gipler.gui.exclusion_migration_dialog import (
    STATE_CONFIRMING,
    STATE_EMPTY,
    STATE_INVALID,
    STATE_MIGRATED,
    STATE_MIGRATION_FAILED,
    STATE_READY,
    STATE_ROLLBACK_FAILED,
    STATE_ROLLED_BACK,
    STATE_STALE,
    STATE_UNCERTAIN,
    ExclusionMigrationDialog,
)
from gipler.gui.main_window import GiplerWindow
from gipler.profile import (
    ProfileError,
    Source,
    capture_profile_configuration_hashes,
    create_exclusion_migration_snapshot,
    create_profile,
    exclusions_path,
    list_exclusion_migration_snapshots,
    load_profile,
    migrate_profile_exclusions,
    profile_path,
    save_profile,
)

APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    APP.processEvents()
    return predicate()


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _write(self, relative, content=b"x", *, work=None):
        path = os.path.join(work or self.work, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _profile(self, name="Migración", patterns=None, work=None):
        work = work or self.work
        profile = create_profile(name, work, root=self.root)
        if patterns is not None:
            profile.exclusions = list(patterns)
            save_profile(profile, self.root)
        return load_profile(profile.id, self.root)

    def _dialog(self, profile):
        dialog = ExclusionMigrationDialog(profile, root=self.root)
        dialog.show()
        self.addCleanup(self._cleanup_dialog, dialog)
        return dialog

    def _cleanup_dialog(self, dialog):
        if dialog._thread is not None and dialog._thread.isRunning():
            if dialog._worker is not None:
                dialog._worker.cancel()
            _wait_until(lambda: dialog._thread is None, 5)
        dialog.close()
        dialog.deleteLater()
        APP.processEvents()

    def _preview(self, dialog):
        dialog.start_analysis()
        self.assertTrue(
            _wait_until(
                lambda: dialog.state != "analizando"
                and dialog._thread is None
            )
        )
        return dialog.result

    def _bytes(self, path):
        with open(path, "rb") as file:
            return file.read()

    def test_successful_migration_uses_api_and_updates_state(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["dir/"])
        profile_path_before = self._bytes(profile_path(profile.id, self.root))
        exclusions_before = self._bytes(exclusions_path(profile.id, self.root))
        work_before = self._bytes(os.path.join(self.work, "other/dir/file.txt"))
        dialog = self._dialog(profile)
        changed: list[str] = []
        dialog.profile_changed.connect(changed.append)
        result = self._preview(dialog)
        self.assertEqual(dialog.state, STATE_READY)
        self.assertTrue(dialog.migrate_button.isEnabled())
        prompts: list[str] = []

        def confirm(_parent, _title, text, _buttons, _default):
            prompts.append(text)
            self.assertEqual(dialog.state, STATE_CONFIRMING)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "question", side_effect=confirm), patch(
            "gipler.profile.save_profile",
            side_effect=AssertionError("el diálogo no debe guardar directamente"),
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_MIGRATED)
        self.assertIn(
            "Migración completada", dialog.invalid_edit_status_label.text()
        )
        self.assertEqual(dialog.profile.profile_schema, 2)
        self.assertEqual(dialog.profile.exclusion_semantics, 2)
        self.assertEqual(tuple(dialog.profile.exclusions), result.patterns)
        disk = load_profile(profile.id, self.root)
        self.assertEqual(disk.profile_schema, 2)
        self.assertEqual(disk.exclusion_semantics, 2)
        self.assertEqual(tuple(disk.exclusions), result.patterns)
        self.assertIsNone(dialog.result)
        self.assertFalse(dialog.migrate_button.isEnabled())
        self.assertTrue(dialog.rollback_button.isEnabled())
        self.assertEqual(changed, [profile.id])
        self.assertEqual(len(prompts), 1)
        for text in (
            "Perfil:",
            "Semántica: 1 → 2",
            "Nuevas exclusiones:",
            "Rutas analizadas:",
            "Consecuencias:",
            "snapshot",
        ):
            self.assertIn(text, prompts[0])
        self.assertNotEqual(
            self._bytes(profile_path(profile.id, self.root)),
            profile_path_before,
        )
        self.assertNotEqual(
            self._bytes(exclusions_path(profile.id, self.root)),
            exclusions_before,
        )
        self.assertEqual(
            self._bytes(os.path.join(self.work, "other/dir/file.txt")),
            work_before,
        )
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )

    def test_confirmation_cancelled_does_not_migrate(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        api = Mock()
        with patch.object(
            dialog_module, "migrate_profile_exclusions", api
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            dialog.migrate_button.click()

        api.assert_not_called()
        self.assertEqual(dialog.state, STATE_READY)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 1)

    def test_final_revalidation_blocks_external_profile_change(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        dialog = self._dialog(profile)
        self._preview(dialog)
        changed = load_profile(profile.id, self.root)
        changed.name = "Modificado antes de confirmar"
        save_profile(changed, self.root)
        api = Mock()
        question = Mock(return_value=QMessageBox.StandardButton.Yes)
        with patch.object(
            dialog_module, "migrate_profile_exclusions", api
        ), patch.object(QMessageBox, "question", question):
            dialog.migrate_button.click()

        api.assert_not_called()
        question.assert_not_called()
        self.assertEqual(dialog.state, STATE_STALE)
        self.assertIn("obsoleta", dialog.invalid_edit_status_label.text())
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 1)

    def test_proposed_configuration_must_match_last_preview(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        dialog._proposed_patterns.append("other")
        api = Mock()
        question = Mock(return_value=QMessageBox.StandardButton.Yes)
        with patch.object(
            dialog_module, "migrate_profile_exclusions", api
        ), patch.object(QMessageBox, "question", question):
            dialog.migrate_button.click()

        api.assert_not_called()
        question.assert_not_called()
        self.assertEqual(dialog.state, STATE_STALE)

    def test_stale_inventory_blocks_migration(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        self._write("new-file-after-preview.txt")
        api = Mock()
        question = Mock(return_value=QMessageBox.StandardButton.Yes)
        with patch.object(
            dialog_module, "migrate_profile_exclusions", api
        ), patch.object(QMessageBox, "question", question):
            dialog.migrate_button.click()

        api.assert_not_called()
        question.assert_not_called()
        self.assertEqual(dialog.state, STATE_STALE)

    def test_invalid_patterns_keep_migration_disabled(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["/absolute"]))
        self._preview(dialog)

        self.assertEqual(dialog.state, STATE_INVALID)
        self.assertFalse(dialog.migrate_button.isEnabled())
        dialog.migrate_button.click()
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 1)

    def test_empty_inventory_can_be_confirmed(self):
        dialog = self._dialog(self._profile())
        result = self._preview(dialog)
        self.assertEqual(dialog.state, STATE_EMPTY)
        self.assertTrue(result.empty_inventory)
        self.assertTrue(dialog.migrate_button.isEnabled())
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()
        self.assertEqual(dialog.state, STATE_MIGRATED)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_persistence_error_is_reported_without_false_success(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        with patch.object(
            dialog_module,
            "migrate_profile_exclusions",
            side_effect=ProfileError("fallo de escritura simulado"),
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_MIGRATION_FAILED)
        self.assertIn(
            "migración falló", dialog.invalid_edit_status_label.text().casefold()
        )
        self.assertIn("fallo de escritura", dialog.error_message)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 1)
        self.assertFalse(dialog.rollback_button.isEnabled())

    def test_api_error_after_completed_write_is_reported_as_migrated(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        result = self._preview(dialog)
        real = migrate_profile_exclusions

        def completed_then_error(*args, **kwargs):
            real(*args, **kwargs)
            raise ProfileError("error posterior a la publicación")

        with patch.object(
            dialog_module,
            "migrate_profile_exclusions",
            side_effect=completed_then_error,
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_MIGRATED)
        self.assertIn("verificación confirma", dialog.status_label.text())
        disk = load_profile(dialog.profile.id, self.root)
        self.assertEqual(disk.exclusion_semantics, 2)
        self.assertEqual(tuple(disk.exclusions), result.patterns)

    def test_reload_error_after_migration_is_uncertain(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        with patch.object(
            dialog_module,
            "load_profile",
            side_effect=ProfileError("recarga simulada fallida"),
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_UNCERTAIN)
        self.assertIn("no se pudo verificar", dialog.error_message)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_verification_mismatch_is_uncertain(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        with patch.object(
            dialog,
            "_matches_state",
            return_value=False,
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_UNCERTAIN)
        self.assertIn(
            "Estado incierto", dialog.invalid_edit_status_label.text()
        )
        self.assertIn("no coincide", dialog.error_message)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_double_confirmation_executes_only_once(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        calls = []
        real = migrate_profile_exclusions

        def counted(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with patch.object(
            dialog_module,
            "migrate_profile_exclusions",
            side_effect=counted,
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.confirm_migration()
            dialog.confirm_migration()

        self.assertEqual(len(calls), 1)
        self.assertEqual(dialog.state, STATE_MIGRATED)

    def test_successful_rollback_restores_snapshot(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["dir/"])
        before_patterns = tuple(profile.exclusions)
        dialog = self._dialog(profile)
        changed: list[str] = []
        dialog.profile_changed.connect(changed.append)
        work_path = os.path.join(self.work, "other/dir/file.txt")
        work_before = self._bytes(work_path)
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            self.assertEqual(dialog.state, STATE_MIGRATED)
            dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_ROLLED_BACK)
        self.assertEqual(self._bytes(work_path), work_before)
        disk = load_profile(profile.id, self.root)
        self.assertEqual(disk.profile_schema, 1)
        self.assertEqual(disk.exclusion_semantics, 1)
        self.assertEqual(tuple(disk.exclusions), before_patterns)
        self.assertFalse(dialog.rollback_button.isEnabled())
        self.assertEqual(changed, [profile.id, profile.id])
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )

    def test_invalid_snapshot_blocks_rollback(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            snapshot = dialog._available_snapshot
            with open(
                os.path.join(snapshot.path, "manifest.json"), "wb"
            ) as file:
                file.write(b"not-json")
            api = Mock()
            with patch.object(
                dialog_module, "rollback_profile_exclusions", api
            ):
                dialog.rollback_button.click()

        api.assert_not_called()
        self.assertEqual(dialog.state, STATE_ROLLBACK_FAILED)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_snapshot_from_another_profile_blocks_rollback(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        other_work = os.path.join(self.tmp.name, "other-work")
        os.makedirs(other_work)
        other = self._profile("Otro", work=other_work)
        other_snapshot = create_exclusion_migration_snapshot(
            other.id,
            self.root,
            capture_profile_configuration_hashes(other.id, self.root),
        )
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            dialog._available_snapshot = other_snapshot
            api = Mock()
            with patch.object(
                dialog_module, "rollback_profile_exclusions", api
            ):
                dialog.rollback_button.click()

        api.assert_not_called()
        self.assertEqual(dialog.state, STATE_ROLLBACK_FAILED)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_profile_modified_after_migration_blocks_rollback(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            changed = load_profile(dialog.profile.id, self.root)
            changed.name = "Modificado tras migrar"
            save_profile(changed, self.root)
            api = Mock()
            with patch.object(
                dialog_module, "rollback_profile_exclusions", api
            ):
                dialog.rollback_button.click()

        api.assert_not_called()
        self.assertEqual(dialog.state, STATE_ROLLBACK_FAILED)
        self.assertIn("después de la migración", dialog.error_message)
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_rollback_error_is_reported_and_verified(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            with patch.object(
                dialog_module,
                "rollback_profile_exclusions",
                side_effect=ProfileError("rollback simulado fallido"),
            ):
                dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_ROLLBACK_FAILED)
        self.assertIn("continúa", dialog.status_label.text())
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 2)

    def test_rollback_error_after_completed_write_is_reported_as_restored(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        real = dialog_module.rollback_profile_exclusions

        def completed_then_error(*args, **kwargs):
            real(*args, **kwargs)
            raise ProfileError("error posterior al rollback")

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            self._preview(dialog)
            dialog.migrate_button.click()
            with patch.object(
                dialog_module,
                "rollback_profile_exclusions",
                side_effect=completed_then_error,
            ):
                dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_ROLLED_BACK)
        self.assertIn("verificación confirma", dialog.status_label.text())
        self.assertEqual(load_profile(dialog.profile.id, self.root).exclusion_semantics, 1)

    def test_close_is_blocked_during_transactional_operation(self):
        self._write("keep.txt")
        dialog = self._dialog(self._profile(patterns=["dir/"]))
        self._preview(dialog)
        real = migrate_profile_exclusions

        def during_operation(*args, **kwargs):
            dialog.close()
            self.assertTrue(dialog.isVisible())
            self.assertIn("Cierre bloqueado", dialog.status_label.text())
            return real(*args, **kwargs)

        with patch.object(
            dialog_module,
            "migrate_profile_exclusions",
            side_effect=during_operation,
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_MIGRATED)
        self.assertTrue(dialog.isVisible())

    def test_active_profile_is_reloaded_and_derived_results_invalidated(self):
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(self._restore_home, old_home)
        self._write("keep.txt")
        profile = create_profile("Activo", self.work)
        window = GiplerWindow(profile=load_profile(profile.id))
        self.addCleanup(window.close)
        old_analysis = window.profile_analysis
        window.selection_ctrl.keys.add(("src_missing", "keep.txt"))
        config_hashes = capture_profile_configuration_hashes(profile.id)

        migrate_profile_exclusions(profile.id, expected_hashes=config_hashes)
        window._on_exclusion_profile_changed(profile.id)

        self.assertEqual(window.profile.exclusion_semantics, 2)
        self.assertEqual(window.profile.profile_schema, 2)
        self.assertIsNot(window.profile_analysis, old_analysis)
        self.assertTrue(
            all(
                page.parent() is not None
                for page in window._profile_admin_pages.values()
            )
        )
        self.assertIn(
            "Perfil recargado",
            window.status.currentMessage(),
        )

    def test_failed_post_migration_reanalysis_invalidates_derived_views(self):
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(self._restore_home, old_home)
        work = os.path.join(self.tmp.name, "f01-work")
        reference = os.path.join(self.tmp.name, "f01-reference")
        os.makedirs(work)
        os.makedirs(reference)
        with open(os.path.join(work, "keep.txt"), "w", encoding="utf-8") as file:
            file.write("work")
        with open(os.path.join(reference, "keep.txt"), "w", encoding="utf-8") as file:
            file.write("reference")
        profile = create_profile("F01", work)
        profile.sources = [
            Source(
                id="src_f01",
                name="Referencia F01",
                root=reference,
            )
        ]
        save_profile(profile)
        profile = load_profile(profile.id)
        window = GiplerWindow(profile=profile)
        self.addCleanup(window.close)
        old_analysis = window.profile_analysis
        window.selection_ctrl.keys.add(("src_f01", "keep.txt"))
        window._prepared_token = object()
        window._authorized_token = object()
        migrate_profile_exclusions(
            profile.id,
            expected_hashes=capture_profile_configuration_hashes(profile.id),
        )

        with patch.object(
            window,
            "reanalyze",
            side_effect=RuntimeError("fallo de reanálisis simulado"),
        ):
            window._on_exclusion_profile_changed(profile.id)

        self.assertEqual(window.profile.exclusion_semantics, 2)
        self.assertIsNot(window.profile_analysis, old_analysis)
        self.assertEqual(window.profile_analysis.operation_rows, ())
        self.assertEqual(window.rows, [])
        self.assertEqual(window.selection_ctrl.keys, set())
        self.assertIsNone(window._prepared_token)
        self.assertIsNone(window._authorized_token)
        self.assertFalse(window.btn_execute.isEnabled())
        for page in window._profile_admin_pages.values():
            self.assertEqual(page.list.topLevelItemCount(), 0)
            self.assertIn(
                "Análisis no disponible", page.empty_label.text()
            )
        self.assertIn(
            "invalidaron las vistas derivadas",
            window.status.currentMessage(),
        )

    @staticmethod
    def _restore_home(old_home):
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home


if __name__ == "__main__":
    unittest.main()
