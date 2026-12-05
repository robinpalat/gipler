"""Recuperación persistente de migraciones (AUD-001-CORR-B)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from gipler.gui.exclusion_migration_dialog import (
    RECOVERY_INCOMPATIBLE_METADATA,
    RECOVERY_INVALID_SNAPSHOT,
    RECOVERY_MISSING_METADATA,
    RECOVERY_PROFILE_CHANGED,
    RECOVERY_RECOVERABLE,
    RECOVERY_SUPERSEDED,
    STATE_MIGRATED,
    STATE_ROLLED_BACK,
    STATE_ROLLBACK_FAILED,
    STATE_UNCERTAIN,
    ExclusionMigrationDialog,
)
from gipler.profile import (
    ProfileError,
    capture_profile_configuration_hashes,
    create_exclusion_migration_snapshot,
    create_profile,
    list_exclusion_migration_records,
    list_exclusion_migration_snapshots,
    load_exclusion_migration_record,
    load_profile,
    migrate_profile_exclusions,
    profile_path,
    rollback_profile_exclusions,
    save_profile,
)

APP = QApplication.instance() or QApplication([])


class PersistentRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _write(self, relative, content=b"x"):
        path = os.path.join(self.work, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _profile(self, name="Recuperación", patterns=None):
        profile = create_profile(name, self.work, root=self.root)
        if patterns is not None:
            profile.exclusions = list(patterns)
            save_profile(profile, self.root)
        return load_profile(profile.id, self.root)

    def _migrate(self, profile, with_record=True):
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        if with_record:
            return migrate_profile_exclusions(
                profile.id, expected_hashes=hashes, root=self.root
            )
        return migrate_profile_exclusions(
            profile.id, expected_hashes=hashes, root=self.root
        )

    def _dialog(self, profile):
        dialog = ExclusionMigrationDialog(profile, root=self.root)
        dialog.show()
        self.addCleanup(self._cleanup_dialog, dialog)
        return dialog

    def _cleanup_dialog(self, dialog):
        dialog.close()
        dialog.deleteLater()
        APP.processEvents()

    def _record_path(self, snapshot):
        return os.path.join(snapshot.path, "migration.json")

    def _bytes(self, path):
        with open(path, "rb") as file:
            return file.read()

    def _preview(self, dialog):
        dialog.start_analysis()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            APP.processEvents()
            if dialog.state != "analizando" and dialog._thread is None:
                return dialog.result
            time.sleep(0.01)
        self.fail("la previsualización no terminó")

    def test_reopen_enables_verified_rollback_and_preserves_workspace(self):
        self._write("keep.txt", b"workspace")
        profile = self._profile(patterns=["dir/"])
        work_before = self._bytes(os.path.join(self.work, "keep.txt"))
        migration = self._migrate(profile)
        record = load_exclusion_migration_record(
            profile.id, migration.snapshot.snapshot_id, self.root
        )
        self.assertIsNotNone(record)
        self.assertRegex(record.migration_id, r"^[0-9a-f]{32}$")
        self.assertEqual(record.snapshot_id, migration.snapshot.snapshot_id)
        self.assertEqual(record.profile_id, profile.id)
        self.assertEqual(record.pre_state, (1, 1, ("dir/",)))
        self.assertEqual(record.post_state, (2, 2, ("dir/",)))
        self.assertEqual(
            record.post_hashes,
            capture_profile_configuration_hashes(profile.id, self.root),
        )

        reopened = load_profile(profile.id, self.root)
        dialog = self._dialog(reopened)
        self.assertEqual(len(dialog.recovery_options), 1)
        self.assertEqual(
            dialog.recovery_options[0].status, RECOVERY_RECOVERABLE
        )
        self.assertTrue(dialog.rollback_button.isEnabled())
        self.assertIn("Recuperable", dialog.recovery_status_label.text())
        changed: list[str] = []
        dialog.profile_changed.connect(changed.append)

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch(
            "gipler.profile.save_profile",
            side_effect=AssertionError("la GUI no debe guardar directamente"),
        ):
            dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_ROLLED_BACK)
        restored = load_profile(profile.id, self.root)
        self.assertEqual(restored.profile_schema, 1)
        self.assertEqual(restored.exclusion_semantics, 1)
        self.assertEqual(tuple(restored.exclusions), ("dir/",))
        self.assertEqual(changed, [profile.id])
        self.assertEqual(
            self._bytes(os.path.join(self.work, "keep.txt")), work_before
        )
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )
        self.assertIsNotNone(
            load_exclusion_migration_record(
                profile.id, migration.snapshot.snapshot_id, self.root
            )
        )

    def test_multiple_migrations_keep_distinct_identity_and_latest_selection(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        first = self._migrate(profile)
        first_record = load_exclusion_migration_record(
            profile.id, first.snapshot.snapshot_id, self.root
        )
        rollback_profile_exclusions(
            first.snapshot,
            expected_hashes=first_record.post_hashes,
            root=self.root,
        )
        second = self._migrate(load_profile(profile.id, self.root))
        second_record = load_exclusion_migration_record(
            profile.id, second.snapshot.snapshot_id, self.root
        )
        self.assertNotEqual(
            first_record.migration_id, second_record.migration_id
        )
        self.assertNotEqual(first.snapshot.snapshot_id, second.snapshot.snapshot_id)
        self.assertEqual(first_record.post_hashes, second_record.post_hashes)
        self.assertEqual(
            len(list_exclusion_migration_records(profile.id, self.root)), 2
        )

        dialog = self._dialog(load_profile(profile.id, self.root))
        self.assertEqual(dialog.recovery_combo.count(), 2)
        statuses = [option.status for option in dialog.recovery_options]
        self.assertIn(RECOVERY_RECOVERABLE, statuses)
        self.assertIn(RECOVERY_SUPERSEDED, statuses)
        superseded = next(
            index
            for index, option in enumerate(dialog.recovery_options)
            if option.status == RECOVERY_SUPERSEDED
        )
        recoverable = next(
            index
            for index, option in enumerate(dialog.recovery_options)
            if option.status == RECOVERY_RECOVERABLE
        )
        dialog.recovery_combo.setCurrentIndex(superseded)
        self.assertFalse(dialog.rollback_button.isEnabled())
        dialog.recovery_combo.setCurrentIndex(recoverable)
        self.assertTrue(dialog.rollback_button.isEnabled())

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.rollback_button.click()
        self.assertEqual(dialog.state, STATE_ROLLED_BACK)
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 1)
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 2
        )

    def test_snapshot_without_metadata_does_not_enable_rollback(self):
        self._write("keep.txt")
        profile = self._profile()
        create_exclusion_migration_snapshot(
            profile.id,
            self.root,
            capture_profile_configuration_hashes(profile.id, self.root),
        )
        dialog = self._dialog(profile)

        self.assertEqual(len(dialog.recovery_options), 1)
        self.assertEqual(
            dialog.recovery_options[0].status, RECOVERY_MISSING_METADATA
        )
        self.assertFalse(dialog.rollback_button.isEnabled())
        self.assertIn("Metadatos ausentes", dialog.recovery_status_label.text())

    def test_corrupt_snapshot_is_isolated_from_valid_recovery(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        first = self._migrate(profile)
        second = create_exclusion_migration_snapshot(
            profile.id,
            self.root,
            capture_profile_configuration_hashes(profile.id, self.root),
        )
        with open(os.path.join(second.path, "manifest.json"), "wb") as file:
            file.write(b"corrupt-manifest")
        report: list[tuple[str, str]] = []
        snapshots = list_exclusion_migration_snapshots(
            profile.id, self.root, report=report
        )
        self.assertEqual([snapshot.snapshot_id for snapshot in snapshots], [first.snapshot.snapshot_id])
        self.assertEqual([item[0] for item in report], [second.snapshot_id])

        dialog = self._dialog(load_profile(profile.id, self.root))
        statuses = [option.status for option in dialog.recovery_options]
        self.assertIn(RECOVERY_RECOVERABLE, statuses)
        self.assertIn(RECOVERY_INVALID_SNAPSHOT, statuses)
        self.assertTrue(dialog.rollback_button.isEnabled())

    def test_incompatible_metadata_blocks_rollback(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        migration = self._migrate(profile)
        record_path = self._record_path(migration.snapshot)
        with open(record_path, "w", encoding="utf-8") as file:
            json.dump({"version": 99}, file)
        dialog = self._dialog(load_profile(profile.id, self.root))

        self.assertEqual(
            dialog.recovery_options[0].status,
            RECOVERY_INCOMPATIBLE_METADATA,
        )
        self.assertFalse(dialog.rollback_button.isEnabled())
        with self.assertRaises(ProfileError):
            load_exclusion_migration_record(
                profile.id, migration.snapshot.snapshot_id, self.root
            )
        self.assertTrue(os.path.isfile(
            os.path.join(migration.snapshot.path, "manifest.json")
        ))

    def test_profile_changed_after_migration_blocks_reopened_rollback(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        self._migrate(profile)
        changed = load_profile(profile.id, self.root)
        changed.name = "Modificado después"
        save_profile(changed, self.root)
        dialog = self._dialog(load_profile(profile.id, self.root))

        self.assertEqual(
            dialog.recovery_options[0].status, RECOVERY_PROFILE_CHANGED
        )
        self.assertFalse(dialog.rollback_button.isEnabled())
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 2)

    def test_profile_changed_between_validation_and_confirmation_is_blocked(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        self._migrate(profile)
        dialog = self._dialog(load_profile(profile.id, self.root))
        self.assertTrue(dialog.rollback_button.isEnabled())

        def confirm(_parent, _title, _text, _buttons, _default):
            changed = load_profile(profile.id, self.root)
            changed.name = "Cambio durante confirmación"
            save_profile(changed, self.root)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "question", side_effect=confirm):
            dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_UNCERTAIN)
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 2)
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )

    def test_metadata_write_failure_is_not_registered_as_recoverable(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        with patch(
            "gipler.profile._write_migration_record_locked",
            side_effect=ProfileError("fallo de metadatos simulado"),
        ):
            with self.assertRaises(ProfileError):
                migrate_profile_exclusions(
                    profile.id, expected_hashes=hashes, root=self.root
                )

        persisted = load_profile(profile.id, self.root)
        self.assertEqual(persisted.exclusion_semantics, 2)
        snapshots = list_exclusion_migration_snapshots(profile.id, self.root)
        self.assertEqual(len(snapshots), 1)
        self.assertIsNone(
            load_exclusion_migration_record(
                profile.id, snapshots[0].snapshot_id, self.root
            )
        )
        dialog = self._dialog(persisted)
        self.assertEqual(
            dialog.recovery_options[0].status, RECOVERY_MISSING_METADATA
        )
        self.assertFalse(dialog.rollback_button.isEnabled())

    def test_metadata_failure_keeps_migration_but_blocks_session_rollback(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        dialog = self._dialog(profile)
        self._preview(dialog)
        writer = Mock(side_effect=ProfileError("fallo de metadata simulado"))
        with patch(
            "gipler.profile._write_migration_record_locked",
            writer,
        ), patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.migrate_button.click()

        self.assertEqual(dialog.state, STATE_MIGRATED)
        persisted = load_profile(profile.id, self.root)
        self.assertEqual(persisted.exclusion_semantics, 2)
        self.assertEqual(persisted.profile_schema, 2)
        snapshots = list_exclusion_migration_snapshots(profile.id, self.root)
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(
            os.path.exists(os.path.join(snapshots[0].path, "migration.json"))
        )
        self.assertIsNone(
            load_exclusion_migration_record(
                profile.id, snapshots[0].snapshot_id, self.root
            )
        )
        self.assertIsNone(dialog._available_snapshot)
        self.assertIsNone(dialog._post_migration_hashes)
        self.assertIsNone(dialog._pre_migration_state)
        self.assertIsNone(dialog._migrated_state)
        self.assertIsNone(dialog._selected_migration_id)
        self.assertFalse(dialog.rollback_button.isEnabled())
        self.assertIn(
            "Migración completada", dialog.recovery_status_label.text()
        )
        self.assertIn(
            "rollback no disponible", dialog.recovery_status_label.text().casefold()
        )
        self.assertIn(
            "Migración completada", dialog.status_label.text()
        )
        self.assertIn(
            "no hay rollback disponible", dialog.status_label.text().casefold()
        )
        self.assertEqual(writer.call_count, 1)
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 2)
        if dialog.recovery_combo.count():
            dialog.recovery_combo.setCurrentIndex(0)
            self.assertFalse(dialog.rollback_button.isEnabled())

    def test_metadata_read_error_is_isolated_and_non_destructive(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        migration = self._migrate(profile)
        record_path = self._record_path(migration.snapshot)
        with open(record_path, "wb") as file:
            file.write(b"not-json")
        snapshot_before = self._bytes(
            os.path.join(migration.snapshot.path, "manifest.json")
        )
        dialog = self._dialog(load_profile(profile.id, self.root))

        self.assertEqual(
            dialog.recovery_options[0].status,
            RECOVERY_INCOMPATIBLE_METADATA,
        )
        self.assertFalse(dialog.rollback_button.isEnabled())
        self.assertEqual(
            self._bytes(os.path.join(migration.snapshot.path, "manifest.json")),
            snapshot_before,
        )

    def test_rollback_error_after_reopen_remains_verifiable(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        self._migrate(profile)
        dialog = self._dialog(load_profile(profile.id, self.root))
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch(
            "gipler.gui.exclusion_migration_dialog.rollback_profile_exclusions",
            side_effect=ProfileError("rollback simulado fallido"),
        ):
            dialog.rollback_button.click()

        self.assertEqual(dialog.state, STATE_ROLLBACK_FAILED)
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 2)
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )

    def test_rollback_between_validation_and_confirmation_is_not_executed(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        self._migrate(profile)
        dialog = self._dialog(load_profile(profile.id, self.root))

        def confirm(_parent, _title, _text, _buttons, _default):
            changed = load_profile(profile.id, self.root)
            changed.name = "Cambio entre validación y confirmación"
            save_profile(changed, self.root)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "question", side_effect=confirm):
            dialog.rollback_button.click()

        self.assertIn(dialog.state, (STATE_ROLLBACK_FAILED, STATE_UNCERTAIN))
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 2)


if __name__ == "__main__":
    unittest.main()
