"""Migración transaccional de exclusiones (AUD-001 etapa 1B.3A)."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import unittest
from unittest.mock import patch

from gipler.ignore import SEMANTICS_COMPONENTS, SEMANTICS_LEGACY, load_exclusion_rules
from gipler.profile import (
    MAX_SCHEMA,
    ProfileError,
    capture_profile_configuration_hashes,
    create_exclusion_migration_snapshot,
    create_profile,
    exclusions_path,
    list_exclusion_migration_snapshots,
    load_exclusion_migration_snapshot,
    load_profile,
    migrate_profile_exclusions,
    rollback_profile_exclusions,
    save_profile,
)


class ExclusionMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _profile(self, name="Perfil", patterns=None):
        profile = create_profile(name, self.work, root=self.root)
        if patterns is not None:
            profile.exclusions = list(patterns)
            save_profile(profile, self.root)
        return load_profile(profile.id, self.root)

    def _read(self, profile_id, filename):
        with open(os.path.join(self.root, profile_id, filename), "rb") as file:
            return file.read()

    def test_hashes_capture_absent_and_present_exclusions(self):
        profile = self._profile("Hashes", ["dir"])
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        self.assertRegex(hashes.profile_sha256, r"^[0-9a-f]{64}$")
        self.assertRegex(hashes.exclusions_sha256, r"^[0-9a-f]{64}$")

        os.unlink(exclusions_path(profile.id, self.root))
        absent = capture_profile_configuration_hashes(profile.id, self.root)
        self.assertIsNone(absent.exclusions_sha256)

    def test_migration_preserves_patterns_and_creates_persistent_snapshot(self):
        profile = self._profile("Migrar", ["dir", " foo.txt", "é.txt"])
        before_profile = self._read(profile.id, "profile.toml")
        before_exclusions = self._read(profile.id, "exclusions.toml")
        hashes = capture_profile_configuration_hashes(profile.id, self.root)

        result = migrate_profile_exclusions(profile.id, hashes, self.root)

        self.assertFalse(result.already_migrated)
        self.assertEqual(result.profile.profile_schema, MAX_SCHEMA)
        self.assertEqual(result.profile.exclusion_semantics, SEMANTICS_COMPONENTS)
        self.assertEqual(
            result.profile.exclusions, ["dir", " foo.txt", "é.txt"]
        )
        self.assertEqual(
            load_exclusion_rules(exclusions_path(profile.id, self.root)),
            (["dir", " foo.txt", "é.txt"], SEMANTICS_COMPONENTS),
        )
        saved = load_profile(profile.id, self.root)
        self.assertEqual(saved.profile_schema, MAX_SCHEMA)
        self.assertEqual(saved.exclusion_semantics, SEMANTICS_COMPONENTS)

        snapshot = result.snapshot
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.profile_id, profile.id)
        self.assertEqual(
            os.path.basename(os.path.dirname(snapshot.path)),
            ".migration-snapshots",
        )
        self.assertEqual(
            self._read_from_snapshot(snapshot, "profile.toml"), before_profile
        )
        self.assertEqual(
            self._read_from_snapshot(snapshot, "exclusions.toml"),
            before_exclusions,
        )
        self.assertEqual(
            list_exclusion_migration_snapshots(profile.id, self.root),
            [snapshot],
        )
        self.assertEqual(
            load_exclusion_migration_snapshot(
                profile.id, snapshot.snapshot_id, self.root
            ),
            snapshot,
        )
        self.assertFalse(
            os.path.exists(
                os.path.join(self.root, profile.id, ".transaction.json")
            )
        )

    def _read_from_snapshot(self, snapshot, filename):
        with open(os.path.join(snapshot.path, filename), "rb") as file:
            return file.read()

    def test_snapshot_permissions_are_restrictive(self):
        profile = self._profile("Permisos", ["dir"])
        result = migrate_profile_exclusions(
            profile.id,
            capture_profile_configuration_hashes(profile.id, self.root),
            self.root,
        )
        snapshot = result.snapshot
        self.assertIsNotNone(snapshot)
        base = os.path.dirname(snapshot.path)
        for path in (base, snapshot.path):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o700)
        for name in ("profile.toml", "exclusions.toml", "manifest.json"):
            mode = stat.S_IMODE(os.stat(os.path.join(snapshot.path, name)).st_mode)
            self.assertEqual(mode, 0o600)

    def test_expected_hash_mismatch_aborts_without_snapshot_or_write(self):
        profile = self._profile("Cambiado", ["dir"])
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        changed = load_profile(profile.id, self.root)
        changed.name = "Cambiado de nuevo"
        save_profile(changed, self.root)
        before = self._read(profile.id, "profile.toml")

        with self.assertRaises(ProfileError):
            migrate_profile_exclusions(profile.id, hashes, self.root)

        self.assertEqual(self._read(profile.id, "profile.toml"), before)
        self.assertEqual(
            list_exclusion_migration_snapshots(profile.id, self.root), []
        )

    def test_invalid_target_pattern_aborts_without_snapshot(self):
        profile = self._profile("Inválido", ["/abs"])
        before_profile = self._read(profile.id, "profile.toml")
        before_exclusions = self._read(profile.id, "exclusions.toml")
        hashes = capture_profile_configuration_hashes(profile.id, self.root)

        with self.assertRaises(ProfileError):
            migrate_profile_exclusions(profile.id, hashes, self.root)

        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)
        self.assertEqual(
            self._read(profile.id, "exclusions.toml"), before_exclusions
        )
        self.assertEqual(
            list_exclusion_migration_snapshots(profile.id, self.root), []
        )

    def test_migration_from_schema_two_legacy_semantics_creates_snapshot(self):
        profile = self._profile("Schema dos", ["dir"])
        profile.profile_schema = MAX_SCHEMA
        save_profile(profile, self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.profile_schema, MAX_SCHEMA)
        self.assertEqual(loaded.exclusion_semantics, SEMANTICS_LEGACY)
        hashes = capture_profile_configuration_hashes(profile.id, self.root)

        result = migrate_profile_exclusions(profile.id, hashes, self.root)

        self.assertIsNotNone(result.snapshot)
        self.assertEqual(result.profile.profile_schema, MAX_SCHEMA)
        self.assertEqual(result.profile.exclusion_semantics, SEMANTICS_COMPONENTS)

    def test_migration_is_idempotent_and_does_not_duplicate_snapshot(self):
        profile = self._profile("Idempotente", ["dir"])
        first = migrate_profile_exclusions(
            profile.id,
            capture_profile_configuration_hashes(profile.id, self.root),
            self.root,
        )
        second = migrate_profile_exclusions(profile.id, root=self.root)

        self.assertFalse(first.already_migrated)
        self.assertTrue(second.already_migrated)
        self.assertIsNone(second.snapshot)
        self.assertEqual(second.profile.profile_schema, MAX_SCHEMA)
        self.assertEqual(
            list_exclusion_migration_snapshots(profile.id, self.root),
            [first.snapshot],
        )

    def test_idempotent_migration_still_checks_expected_hashes(self):
        profile = self._profile("Hash idempotente", ["dir"])
        legacy_hashes = capture_profile_configuration_hashes(
            profile.id, self.root
        )
        migrate_profile_exclusions(profile.id, legacy_hashes, self.root)

        with self.assertRaises(ProfileError):
            migrate_profile_exclusions(profile.id, legacy_hashes, self.root)

    def test_commit_failure_keeps_snapshot_and_profile_unchanged(self):
        profile = self._profile("Fallo commit", ["dir"])
        before_profile = self._read(profile.id, "profile.toml")
        before_exclusions = self._read(profile.id, "exclusions.toml")
        hashes = capture_profile_configuration_hashes(profile.id, self.root)

        with patch(
            "gipler.profile._commit_profile_documents",
            side_effect=ProfileError("fallo simulado"),
        ):
            with self.assertRaises(ProfileError):
                migrate_profile_exclusions(profile.id, hashes, self.root)

        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)
        self.assertEqual(
            self._read(profile.id, "exclusions.toml"), before_exclusions
        )
        snapshots = list_exclusion_migration_snapshots(profile.id, self.root)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].profile_sha256, hashes.profile_sha256)

    def test_migrated_profile_with_other_patterns_is_a_conflict(self):
        profile = self._profile("Conflicto", ["dir"])
        migrate_profile_exclusions(profile.id, root=self.root)
        before = self._read(profile.id, "exclusions.toml")

        with self.assertRaises(ProfileError):
            migrate_profile_exclusions(
                profile.id,
                root=self.root,
                target_patterns=["other"],
            )

        self.assertEqual(self._read(profile.id, "exclusions.toml"), before)
        self.assertEqual(
            len(list_exclusion_migration_snapshots(profile.id, self.root)), 1
        )

    def test_standalone_snapshot_honors_expected_hashes(self):
        profile = self._profile("Snapshot", ["dir"])
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        snapshot = create_exclusion_migration_snapshot(
            profile.id, self.root, hashes
        )
        self.assertEqual(snapshot.profile_sha256, hashes.profile_sha256)
        self.assertTrue(os.path.isfile(os.path.join(snapshot.path, "manifest.json")))
        with open(os.path.join(snapshot.path, "manifest.json"), encoding="utf-8") as file:
            manifest = json.load(file)
        self.assertEqual(manifest["version"], 1)
        self.assertEqual(manifest["snapshot_id"], snapshot.snapshot_id)
        self.assertEqual(manifest["profile_id"], profile.id)

        changed = load_profile(profile.id, self.root)
        changed.name = "Otro"
        save_profile(changed, self.root)
        with self.assertRaises(ProfileError):
            create_exclusion_migration_snapshot(profile.id, self.root, hashes)

    def test_rollback_restores_exact_snapshot_bytes(self):
        profile = self._profile("Rollback", ["dir", "other/"])
        before_profile = self._read(profile.id, "profile.toml")
        before_exclusions = self._read(profile.id, "exclusions.toml")
        result = migrate_profile_exclusions(profile.id, root=self.root)
        migrated_hashes = capture_profile_configuration_hashes(
            profile.id, self.root
        )

        restored = rollback_profile_exclusions(
            result.snapshot,
            expected_hashes=migrated_hashes,
        )

        self.assertEqual(restored.profile_schema, 1)
        self.assertEqual(restored.exclusion_semantics, SEMANTICS_LEGACY)
        self.assertEqual(restored.exclusions, ["dir", "other/"])
        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)
        self.assertEqual(
            self._read(profile.id, "exclusions.toml"), before_exclusions
        )
        self.assertEqual(
            list_exclusion_migration_snapshots(profile.id, self.root),
            [result.snapshot],
        )

    def test_rollback_restores_absent_exclusions_file(self):
        profile = self._profile("Sin archivo")
        os.unlink(exclusions_path(profile.id, self.root))
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        self.assertIsNone(hashes.exclusions_sha256)

        result = migrate_profile_exclusions(profile.id, hashes, self.root)
        self.assertTrue(
            os.path.isfile(exclusions_path(profile.id, self.root))
        )
        migrated_hashes = capture_profile_configuration_hashes(
            profile.id, self.root
        )
        rollback_profile_exclusions(
            result.snapshot,
            expected_hashes=migrated_hashes,
        )

        self.assertFalse(
            os.path.exists(exclusions_path(profile.id, self.root))
        )
        restored = load_profile(profile.id, self.root)
        self.assertEqual(restored.exclusions, [])
        self.assertEqual(restored.exclusion_semantics, SEMANTICS_LEGACY)
        self.assertEqual(restored.profile_schema, 1)

    def test_rollback_with_expected_mismatch_aborts(self):
        profile = self._profile("Rollback fallido", ["dir"])
        result = migrate_profile_exclusions(profile.id, root=self.root)
        expected = capture_profile_configuration_hashes(profile.id, self.root)
        changed = load_profile(profile.id, self.root)
        changed.name = "Cambiado después"
        save_profile(changed, self.root)
        before_profile = self._read(profile.id, "profile.toml")

        with self.assertRaises(ProfileError):
            rollback_profile_exclusions(
                result.snapshot,
                expected_hashes=expected,
            )

        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)

    def test_corrupt_snapshot_is_rejected(self):
        profile = self._profile("Corrupto", ["dir"])
        result = migrate_profile_exclusions(profile.id, root=self.root)
        manifest = os.path.join(result.snapshot.path, "manifest.json")
        with open(manifest, encoding="utf-8") as file:
            data = json.load(file)
        data["profile_sha256"] = "0" * 64
        with open(manifest, "w", encoding="utf-8") as file:
            json.dump(data, file)
        expected = capture_profile_configuration_hashes(profile.id, self.root)
        before_profile = self._read(profile.id, "profile.toml")

        with self.assertRaises(ProfileError):
            rollback_profile_exclusions(
                result.snapshot,
                expected_hashes=expected,
            )
        with self.assertRaises(ProfileError):
            list_exclusion_migration_snapshots(profile.id, self.root)
        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)

    def test_rollback_rejects_tampered_but_valid_toml_snapshot(self):
        profile = self._profile("Snapshot alterado", ["dir"])
        result = migrate_profile_exclusions(profile.id, root=self.root)
        snapshot_profile = os.path.join(result.snapshot.path, "profile.toml")
        with open(snapshot_profile, "rb") as file:
            original = file.read()
        tampered = original + (
            b'\n[[sources]]\n'
            b'id = "src_duplicada"\n'
            b'name = "Uno"\n'
            b'\n[[sources]]\n'
            b'id = "src_duplicada"\n'
            b'name = "Dos"\n'
        )
        with open(snapshot_profile, "wb") as file:
            file.write(tampered)
        manifest_path = os.path.join(result.snapshot.path, "manifest.json")
        with open(manifest_path, encoding="utf-8") as file:
            manifest = json.load(file)
        manifest["profile_sha256"] = hashlib.sha256(tampered).hexdigest()
        with open(manifest_path, "w", encoding="utf-8") as file:
            json.dump(manifest, file)
        expected = capture_profile_configuration_hashes(profile.id, self.root)
        before_profile = self._read(profile.id, "profile.toml")

        with self.assertRaises(ProfileError):
            rollback_profile_exclusions(
                result.snapshot,
                expected_hashes=expected,
            )

        self.assertEqual(self._read(profile.id, "profile.toml"), before_profile)

    def test_snapshot_files_cannot_be_symlinks(self):
        profile = self._profile("Enlaces", ["dir"])
        result = migrate_profile_exclusions(profile.id, root=self.root)
        target = os.path.join(self.tmp.name, "outside.toml")
        with open(target, "w", encoding="utf-8") as file:
            file.write("outside")
        os.unlink(os.path.join(result.snapshot.path, "profile.toml"))
        os.symlink(target, os.path.join(result.snapshot.path, "profile.toml"))

        with self.assertRaises(ProfileError):
            load_exclusion_migration_snapshot(
                profile.id, result.snapshot.snapshot_id, self.root
            )


if __name__ == "__main__":
    unittest.main()
