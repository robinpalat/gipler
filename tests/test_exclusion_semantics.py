"""Semántica versionada de exclusiones (AUD-001 etapa 1B.1)."""
from __future__ import annotations

import os
import tempfile
import unittest

from gipler.ignore import (
    DEFAULT_SEMANTICS,
    SEMANTICS_COMPONENTS,
    SEMANTICS_LEGACY,
    PatternsError,
    add_pattern,
    dump_patterns,
    is_excluded,
    load_exclusion_rules,
    load_patterns,
    preview_exclusion_migration,
    remove_pattern,
    save_patterns,
    validate_pattern,
    validate_patterns,
)
from gipler.profile import (
    Profile,
    ProfileError,
    Source,
    add_exclusion,
    create_profile,
    exclusions_path,
    load_profile,
    list_workspace_metadata,
    profile_path,
    save_profile,
)
from gipler.profile_analysis import analyze_profile
from gipler.workspace import scan_workspace


class ExclusionSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _profile(self, name="Perfil"):
        return create_profile(name, self.work, root=self.root)

    def test_legacy_semantics_remains_unchanged(self):
        paths = [
            "dir",
            "dir/file.txt",
            "other/dir",
            "other/dir/file.txt",
            "x/other/dir",
            "x/other/dir/file.txt",
            "x/dir/file.txt",
        ]
        expected = {
            "dir": {"dir", "dir/file.txt", "other/dir", "x/other/dir"},
            "dir/": {"dir", "dir/file.txt"},
            "other/dir": {"other/dir", "other/dir/file.txt", "x/other/dir"},
            "other/dir/": {"other/dir", "other/dir/file.txt"},
            "dir/file.txt": {
                "dir/file.txt",
                "other/dir/file.txt",
                "x/other/dir/file.txt",
                "x/dir/file.txt",
            },
        }
        for pattern, wanted in expected.items():
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    {path for path in paths if is_excluded(path, [pattern], semantics=SEMANTICS_LEGACY)},
                    wanted,
                )

    def test_component_semantics(self):
        paths = [
            "dir",
            "dir/file.txt",
            "other/dir",
            "other/dir/file.txt",
            "x/dir/file.txt",
            "foo/dirx.txt",
        ]
        self.assertTrue(is_excluded("dir", ["dir"], semantics=SEMANTICS_COMPONENTS))
        self.assertTrue(
            is_excluded("other/dir/file.txt", ["dir"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertTrue(
            is_excluded("x/dir/file.txt", ["dir/"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertFalse(
            is_excluded("foo/dirx.txt", ["dir"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertTrue(
            is_excluded("other/dir/file.txt", ["other/dir"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertFalse(
            is_excluded("x/other/dir/file.txt", ["other/dir"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertTrue(
            is_excluded("dir/file.txt", ["dir/file.txt"], semantics=SEMANTICS_COMPONENTS)
        )
        self.assertFalse(
            is_excluded("x/dir/file.txt", ["dir/file.txt"], semantics=SEMANTICS_COMPONENTS)
        )

    def test_component_validation(self):
        accepted = ("dir", "dir/", "foo bar", "   ", "é.txt", "foo/bar", "*.txt")
        rejected = ("", "/foo", "C:/foo", "C:\\foo", "./foo", "../foo", "foo//bar", "a\x00b")
        for pattern in accepted:
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    validate_pattern(pattern, semantics=SEMANTICS_COMPONENTS),
                    pattern,
                )
        for pattern in rejected:
            with self.subTest(pattern=pattern):
                with self.assertRaises(PatternsError):
                    validate_pattern(pattern, semantics=SEMANTICS_COMPONENTS)

    def test_wildcards_remain_literal(self):
        paths = ["a.txt", "a1.txt", "a[1].txt", "a?b.txt", "*.txt"]
        for pattern in ("*.txt", "a[1].txt", "a?b.txt"):
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    {path for path in paths if is_excluded(path, [pattern], semantics=SEMANTICS_COMPONENTS)},
                    {pattern},
                )
        self.assertFalse(
            is_excluded("a.txt", ["*.txt"], semantics=SEMANTICS_COMPONENTS)
        )

    def test_spaces_and_unicode_are_not_normalized(self):
        self.assertTrue(is_excluded(" foo.txt", [" foo.txt"], semantics=2))
        self.assertFalse(is_excluded(" foo.txt", ["foo.txt"], semantics=2))
        self.assertTrue(is_excluded("é.txt", ["é.txt"], semantics=2))
        self.assertFalse(is_excluded("e\u0301.txt", ["é.txt"], semantics=2))
        self.assertFalse(is_excluded("é.txt", ["e\u0301.txt"], semantics=2))

    def test_semantics_one_absent_explicit_and_two_files(self):
        path = os.path.join(self.tmp.name, "rules.toml")
        save_patterns(["dir"], path)
        self.assertEqual(load_exclusion_rules(path), (["dir"], SEMANTICS_LEGACY))
        with open(path, "w", encoding="utf-8") as file:
            file.write('semantics = 1\n\n[exclude]\npatterns = ["dir"]\n')
        self.assertEqual(load_exclusion_rules(path), (["dir"], SEMANTICS_LEGACY))
        with open(path, "w", encoding="utf-8") as file:
            file.write('semantics = 2\n\n[exclude]\npatterns = ["dir"]\n')
        self.assertEqual(load_exclusion_rules(path), (["dir"], SEMANTICS_COMPONENTS))
        self.assertEqual(load_patterns(path), ["dir"])

    def test_invalid_semantics_version_is_rejected(self):
        path = os.path.join(self.tmp.name, "rules.toml")
        for value in ('"1"', "3", "true", "1.0"):
            with self.subTest(value=value):
                with open(path, "w", encoding="utf-8") as file:
                    file.write(f"semantics = {value}\n\n[exclude]\npatterns = []\n")
                with self.assertRaises(PatternsError):
                    load_exclusion_rules(path)

    def test_profile_defaults_to_legacy(self):
        profile = self._profile()
        self.assertEqual(profile.exclusion_semantics, DEFAULT_SEMANTICS)
        save_profile(profile, self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusion_semantics, SEMANTICS_LEGACY)
        with open(exclusions_path(profile.id, self.root), encoding="utf-8") as file:
            self.assertNotIn("semantics", file.read())
        with open(os.path.join(self.root, profile.id, "profile.toml"), encoding="utf-8") as file:
            self.assertIn("schema = 1", file.read())

    def test_profile_semantics_two_round_trip_and_idempotence(self):
        profile = self._profile("Componentes")
        profile.exclusions = ["dir"]
        profile.exclusion_semantics = SEMANTICS_COMPONENTS
        profile.profile_schema = 2
        save_profile(profile, self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusion_semantics, SEMANTICS_COMPONENTS)
        self.assertEqual(loaded.exclusions, ["dir"])
        with open(os.path.join(self.root, profile.id, "profile.toml"), encoding="utf-8") as file:
            self.assertIn("schema = 2", file.read())
        self.assertEqual(
            load_exclusion_rules(exclusions_path(profile.id, self.root)),
            (["dir"], SEMANTICS_COMPONENTS),
        )
        save_profile(loaded, self.root)
        loaded_again = load_profile(profile.id, self.root)
        self.assertEqual(loaded_again.exclusions, ["dir"])
        self.assertEqual(loaded_again.exclusion_semantics, SEMANTICS_COMPONENTS)
        first = analyze_profile(loaded)
        second = analyze_profile(load_profile(profile.id, self.root))
        self.assertEqual(
            [(entry.path, entry.exclusion_rule) for entry in first.inventory.excluded],
            [(entry.path, entry.exclusion_rule) for entry in second.inventory.excluded],
        )

    def test_explicit_semantics_one_profile_loads_as_legacy(self):
        profile = self._profile("Uno explícito")
        path = exclusions_path(profile.id, self.root)
        with open(path, "w", encoding="utf-8") as file:
            file.write('semantics = 1\n\n[exclude]\npatterns = ["dir"]\n')
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusion_semantics, SEMANTICS_LEGACY)
        self.assertEqual(loaded.exclusions, ["dir"])

    def _rewrite_profile_schema(self, profile, schema: str) -> None:
        path = profile_path(profile.id, self.root)
        with open(path, encoding="utf-8") as file:
            text = file.read()
        with open(path, "w", encoding="utf-8") as file:
            file.write(text.replace("schema = 1", f"schema = {schema}", 1))

    def test_schema_two_legacy_semantics_preserves_schema_on_edit_and_save(self):
        for semantics in (None, SEMANTICS_LEGACY):
            with self.subTest(semantics=semantics):
                profile = self._profile(f"Schema {semantics}")
                self._rewrite_profile_schema(profile, "2")
                if semantics is not None:
                    with open(
                        exclusions_path(profile.id, self.root),
                        "w",
                        encoding="utf-8",
                    ) as file:
                        file.write(
                            f"semantics = {semantics}\n\n[exclude]\npatterns = []\n"
                        )
                loaded = load_profile(profile.id, self.root)
                self.assertEqual(loaded.profile_schema, 2)
                self.assertEqual(loaded.exclusion_semantics, SEMANTICS_LEGACY)
                loaded.name = f"Editado {semantics}"
                save_profile(loaded, self.root)
                saved = load_profile(profile.id, self.root)
                self.assertEqual(saved.profile_schema, 2)
                self.assertEqual(saved.exclusion_semantics, SEMANTICS_LEGACY)
                with open(
                    profile_path(profile.id, self.root), encoding="utf-8"
                ) as file:
                    self.assertIn("schema = 2", file.read())

    def test_schema_one_legacy_semantics_stays_one(self):
        profile = self._profile("Schema uno")
        self.assertEqual(profile.profile_schema, 1)
        save_profile(profile, self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.profile_schema, 1)
        with open(profile_path(profile.id, self.root), encoding="utf-8") as file:
            self.assertIn("schema = 1", file.read())

    def test_metadata_reflects_exclusion_validity_and_schema(self):
        legacy = self._profile("Legacy metadata")
        save_profile(legacy, self.root)
        valid_metadata = {
            item.id: item for item in list_workspace_metadata(self.root)
        }
        self.assertTrue(valid_metadata[legacy.id].available)

        schema_two = self._profile("Schema two metadata")
        self._rewrite_profile_schema(schema_two, "2")
        save_profile(load_profile(schema_two.id, self.root), self.root)
        metadata = {
            item.id: item for item in list_workspace_metadata(self.root)
        }
        self.assertTrue(metadata[schema_two.id].available)

        incompatible = self._profile("Incompatible metadata")
        with open(
            exclusions_path(incompatible.id, self.root),
            "w",
            encoding="utf-8",
        ) as file:
            file.write('semantics = 2\n\n[exclude]\npatterns = ["dir"]\n')
        metadata = {
            item.id: item for item in list_workspace_metadata(self.root)
        }
        self.assertFalse(metadata[incompatible.id].available)
        self.assertIn("semantics=2", metadata[incompatible.id].error)
        with self.assertRaises(ProfileError):
            load_profile(incompatible.id, self.root)

        invalid_patterns = self._profile("Invalid patterns metadata")
        self._rewrite_profile_schema(invalid_patterns, "2")
        with open(
            exclusions_path(invalid_patterns.id, self.root),
            "w",
            encoding="utf-8",
        ) as file:
            file.write('semantics = 2\n\n[exclude]\npatterns = ["/abs"]\n')
        report: list[tuple[str, str]] = []
        metadata = {
            item.id: item
            for item in list_workspace_metadata(self.root, report=report)
        }
        self.assertFalse(metadata[invalid_patterns.id].available)
        self.assertIn(invalid_patterns.id, metadata)

    def test_metadata_isolates_invalid_profiles(self):
        good = self._profile("Bueno metadata")
        bad = self._profile("Malo metadata")
        with open(exclusions_path(bad.id, self.root), "w", encoding="utf-8") as file:
            file.write("not valid toml")
        metadata = {
            item.id: item for item in list_workspace_metadata(self.root)
        }
        self.assertTrue(metadata[good.id].available)
        self.assertFalse(metadata[bad.id].available)

    def test_semantics_two_invalid_patterns_are_not_empty_lists(self):
        profile = self._profile("Patrón inválido")
        profile.exclusion_semantics = SEMANTICS_COMPONENTS
        profile.profile_schema = 2
        profile.exclusions = ["/abs"]
        path = profile_path(profile.id, self.root)
        with open(path, "rb") as file:
            before = file.read()
        with self.assertRaises(ProfileError):
            save_profile(profile, self.root)
        with open(path, "rb") as file:
            self.assertEqual(file.read(), before)

        self._rewrite_profile_schema(profile, "2")
        with open(exclusions_path(profile.id, self.root), "w", encoding="utf-8") as file:
            file.write('semantics = 2\n\n[exclude]\npatterns = ["/abs"]\n')
        with self.assertRaises(ProfileError):
            load_profile(profile.id, self.root)

    def test_save_patterns_preserves_semantics_without_explicit_argument(self):
        path = os.path.join(self.tmp.name, "preserve.toml")
        save_patterns(["dir"], path, semantics=SEMANTICS_COMPONENTS)
        patterns = load_patterns(path)
        self.assertEqual(patterns, ["dir"])
        save_patterns(patterns, path)
        self.assertEqual(
            load_exclusion_rules(path),
            (["dir"], SEMANTICS_COMPONENTS),
        )

        legacy_path = os.path.join(self.tmp.name, "legacy.toml")
        save_patterns(["dir"], legacy_path)
        save_patterns(load_patterns(legacy_path), legacy_path)
        self.assertEqual(
            load_exclusion_rules(legacy_path),
            (["dir"], SEMANTICS_LEGACY),
        )

    def test_save_patterns_new_file_defaults_to_legacy_and_explicit_change_works(self):
        path = os.path.join(self.tmp.name, "new.toml")
        save_patterns(["dir"], path)
        self.assertEqual(load_exclusion_rules(path), (["dir"], SEMANTICS_LEGACY))
        save_patterns(["other"], path, semantics=SEMANTICS_COMPONENTS)
        self.assertEqual(
            load_exclusion_rules(path),
            (["other"], SEMANTICS_COMPONENTS),
        )

    def test_save_patterns_rejects_corrupt_existing_file_without_overwriting(self):
        path = os.path.join(self.tmp.name, "corrupt.toml")
        with open(path, "wb") as file:
            file.write(b"[exclude\npatterns = [")
        before = open(path, "rb").read()
        with self.assertRaises(PatternsError):
            save_patterns(["dir"], path)
        self.assertEqual(open(path, "rb").read(), before)

    def test_add_and_remove_pattern_preserve_semantics_two(self):
        path = os.path.join(self.tmp.name, "modify.toml")
        save_patterns(["dir"], path, semantics=SEMANTICS_COMPONENTS)
        add_pattern("other", path)
        remove_pattern("dir", path)
        self.assertEqual(
            load_exclusion_rules(path),
            (["other"], SEMANTICS_COMPONENTS),
        )

    def test_semantics_two_requires_schema_two(self):
        profile = self._profile("Incompatible")
        path = exclusions_path(profile.id, self.root)
        with open(path, "w", encoding="utf-8") as file:
            file.write('semantics = 2\n\n[exclude]\npatterns = ["dir"]\n')
        with self.assertRaises(ProfileError):
            load_profile(profile.id, self.root)

    def test_semantics_two_add_exclusion_uses_target_policy(self):
        profile = self._profile("Altas")
        profile.exclusion_semantics = SEMANTICS_COMPONENTS
        profile.profile_schema = 2
        save_profile(profile, self.root)
        add_exclusion(profile.id, "dir/", root=self.root)
        with self.assertRaises(ProfileError):
            add_exclusion(profile.id, "/abs", root=self.root)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusions, ["dir/"])
        self.assertEqual(loaded.exclusion_semantics, SEMANTICS_COMPONENTS)

    def test_scan_workspace_uses_semantics_two(self):
        os.makedirs(os.path.join(self.work, "other", "dir"))
        with open(os.path.join(self.work, "other", "dir", "file.txt"), "w", encoding="utf-8") as file:
            file.write("x")
        legacy = scan_workspace(self.work, ["dir"], semantics=SEMANTICS_LEGACY)
        modern = scan_workspace(self.work, ["dir"], semantics=SEMANTICS_COMPONENTS)
        self.assertNotIn("other/dir/file.txt", {entry.path for entry in legacy.excluded})
        self.assertIn("other/dir/file.txt", {entry.path for entry in modern.excluded})

    def test_analysis_uses_profile_semantics_for_references(self):
        reference = os.path.join(self.tmp.name, "reference")
        destination = os.path.join(self.tmp.name, "destination")
        os.makedirs(os.path.join(self.work, "dir"))
        os.makedirs(os.path.join(reference, "other", "dir"))
        os.makedirs(os.path.join(destination, "dir"))
        with open(os.path.join(self.work, "dir", "work.txt"), "w", encoding="utf-8") as file:
            file.write("x")
        with open(os.path.join(reference, "other", "dir", "ref.txt"), "w", encoding="utf-8") as file:
            file.write("x")
        with open(os.path.join(destination, "dir", "dst.txt"), "w", encoding="utf-8") as file:
            file.write("x")
        profile = Profile(
            id="semantic0001",
            name="Semántica",
            work_dir=self.work,
            sources=[
                Source(
                    id="src_ref00001",
                    name="Ref",
                    root=reference,
                    sync_destination=destination,
                    sync_enabled=True,
                    acts_as_destination=True,
                )
            ],
            exclusions=["dir"],
            exclusion_semantics=SEMANTICS_COMPONENTS,
        )
        analysis = analyze_profile(profile)
        excluded = {entry.path for entry in analysis.excluded_entries}
        self.assertIn("dir/work.txt", excluded)
        self.assertIn("other/dir/ref.txt", excluded)
        self.assertIn("dir/dst.txt", excluded)

    def test_preview_reports_changes_invalid_and_ambiguous(self):
        paths = [
            "dir/file.txt",
            "other/dir/file.txt",
            "x/dir/file.txt",
            "a.txt",
        ]
        excluded = preview_exclusion_migration(paths, ["dir"])
        self.assertIn("other/dir/file.txt", excluded.newly_excluded)
        self.assertIn("x/dir/file.txt", excluded.newly_excluded)
        self.assertIn("dir", excluded.ambiguous_patterns)

        included = preview_exclusion_migration(paths, ["dir/file.txt"])
        self.assertIn("x/dir/file.txt", included.newly_included)
        self.assertIn("dir/file.txt", included.ambiguous_patterns)

        invalid = preview_exclusion_migration(paths, ["/abs", "foo//bar"])
        self.assertEqual(len(invalid.invalid_patterns), 2)
        self.assertGreater(excluded.total_changes, 0)

    def test_preview_does_not_write_and_is_deterministic(self):
        paths = ["dir/file.txt", "other/dir/file.txt"]
        preview = preview_exclusion_migration(paths, ["dir"])
        self.assertEqual(preview.newly_excluded, ("other/dir/file.txt",))
        self.assertEqual(preview.newly_included, ())
        self.assertEqual(preview.total_changes, 1)
        self.assertEqual(
            preview_exclusion_migration(paths, ["dir"]),
            preview,
        )


if __name__ == "__main__":
    unittest.main()
