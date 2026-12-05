"""Validación estricta de exclusiones (AUD-001 etapa 1A)."""
from __future__ import annotations

import os
import tempfile
import unittest

from gipler.ignore import (
    PatternsError,
    add_pattern,
    dump_patterns,
    load_patterns,
    remove_pattern,
    save_patterns,
    validate_pattern,
    validate_patterns,
)
from gipler.profile import (
    ProfileError,
    add_exclusion,
    create_profile,
    exclusions_path,
    load_profile,
    remove_exclusion,
    save_profile,
)
from gipler.profile_analysis import analyze_profile
from gipler.workspace import scan_workspace


class ExclusionValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)
        with open(os.path.join(self.work, "file.txt"), "w", encoding="utf-8") as file:
            file.write("x")

    def _profile(self, name="Perfil"):
        return create_profile(name, self.work, root=self.root)

    def test_valid_and_whitespace_patterns_are_literal(self):
        self.assertEqual(validate_pattern("a.txt"), "a.txt")
        self.assertEqual(validate_pattern("   "), "   ")
        self.assertEqual(validate_patterns(["a.txt", "   "]), ["a.txt", "   "])
        profile = self._profile()
        add_exclusion(profile.id, " foo.txt", root=self.root)
        add_exclusion(profile.id, "bar.txt ", root=self.root)
        self.assertEqual(
            load_profile(profile.id, self.root).exclusions,
            [" foo.txt", "bar.txt "],
        )
        remove_exclusion(profile.id, " foo.txt", root=self.root)
        self.assertEqual(load_profile(profile.id, self.root).exclusions, ["bar.txt "])

    def test_empty_string_pattern_is_rejected_everywhere(self):
        for value in ("",):
            with self.subTest(value=value):
                with self.assertRaises(PatternsError):
                    validate_pattern(value)
                with self.assertRaises(PatternsError):
                    validate_patterns([value])
                with self.assertRaises(PatternsError):
                    dump_patterns([value])
        profile = self._profile()
        with self.assertRaises(ProfileError):
            add_exclusion(profile.id, "", root=self.root)

    def test_nul_pattern_is_rejected_everywhere(self):
        pattern = "a\x00b"
        with self.assertRaises(PatternsError):
            validate_pattern(pattern)
        with self.assertRaises(PatternsError):
            dump_patterns([pattern])
        profile = self._profile()
        with self.assertRaises(ProfileError):
            add_exclusion(profile.id, pattern, root=self.root)
        path = os.path.join(self.tmp.name, "nul.toml")
        with self.assertRaises(PatternsError):
            add_pattern(pattern, path)

    def test_add_exclusion_rejects_none_and_integers(self):
        profile = self._profile()
        for value in (None, 123, True):
            with self.subTest(value=value):
                with self.assertRaises(ProfileError):
                    add_exclusion(profile.id, value, root=self.root)

    def test_remove_exclusion_rejects_invalid_types(self):
        profile = self._profile()
        add_exclusion(profile.id, "a.txt", root=self.root)
        for value in (None, 123, True):
            with self.subTest(value=value):
                with self.assertRaises(ProfileError):
                    remove_exclusion(profile.id, value, root=self.root)

    def test_ignore_add_and_remove_reject_invalid_types(self):
        path = os.path.join(self.tmp.name, "exclusions.toml")
        save_patterns(["a.txt"], path)
        for value in (None, 123, True, ""):
            with self.subTest(value=value):
                with self.assertRaises(PatternsError):
                    add_pattern(value, path)
                with self.assertRaises(PatternsError):
                    remove_pattern(value, path)
        self.assertEqual(load_patterns(path), ["a.txt"])

    def test_profile_analysis_rejects_invalid_exclusions_collections(self):
        for value in (None, "a.txt", [123], [None], 123):
            with self.subTest(value=value):
                profile = self._profile(f"Análisis {value!r}")
                profile.exclusions = value
                with self.assertRaises(ProfileError):
                    analyze_profile(profile)

    def test_scan_workspace_rejects_invalid_pattern_collections(self):
        for value in ("a.txt", [123], [None], 123):
            with self.subTest(value=value):
                with self.assertRaises(PatternsError):
                    scan_workspace(self.work, value)

    def test_save_profile_rejects_invalid_exclusions_without_touching_file(self):
        for index, value in enumerate((None, "a.txt", [123], [None], 123)):
            with self.subTest(value=value):
                profile = self._profile(f"Guardado {index}")
                path = exclusions_path(profile.id, self.root)
                with open(path, "rb") as file:
                    before = file.read()
                profile.exclusions = value
                with self.assertRaises(ProfileError):
                    save_profile(profile, self.root)
                with open(path, "rb") as file:
                    self.assertEqual(file.read(), before)

    def test_invalid_exclusions_file_is_not_an_empty_list(self):
        profile = self._profile()
        path = exclusions_path(profile.id, self.root)
        with open(path, "wb") as file:
            file.write(b'[exclude]\npatterns = ["a\\u0000b"]\n')
        with self.assertRaises(ProfileError):
            load_profile(profile.id, self.root)
        with self.assertRaises(ProfileError):
            add_exclusion(profile.id, "ok/", root=self.root)
        self.assertEqual(
            open(path, "rb").read(),
            b'[exclude]\npatterns = ["a\\u0000b"]\n',
        )

    def test_profile_and_ignore_agree_on_whitespace_policy(self):
        path = os.path.join(self.tmp.name, "agreement.toml")
        save_patterns(["   "], path)
        self.assertEqual(load_patterns(path), ["   "])
        profile = self._profile("Acuerdo")
        add_exclusion(profile.id, "   ", root=self.root)
        self.assertEqual(load_profile(profile.id, self.root).exclusions, ["   "])
        with self.assertRaises(PatternsError):
            add_pattern("", path)
        with self.assertRaises(ProfileError):
            add_exclusion(profile.id, "", root=self.root)


if __name__ == "__main__":
    unittest.main()
